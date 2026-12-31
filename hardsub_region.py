# -*- coding: utf-8 -*-
"""内嵌硬字幕区域检测与封面避障放置建议（纯 CPU，零 OCR / 零 GPU / 不播放音频）。

原理（纯 numpy 图像启发式，不识字）：
1. ffmpeg 抽取若干时间点缩略图（RGB24 原始字节直接进 numpy，无需 PIL）；
2. 提取「白字/黄字高亮 + 相邻深色描边」像素，过滤小连通笔画（面积/宽高/填充率约束）；
3. 把笔画像素与横向字符簇映射到细网格（24x32），聚合成 4x4 宏观网格与滑动横带模板；
4. 统计跨帧位置持续性，对候选框做连通域数、横向跨度、行数、局部聚集度打分并收紧边界；
5. 结果按 (abspath, mtime, size) 原子写入 JSON 缓存。
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

__all__ = ['detect_subtitle_region', 'suggest_cover_placement', 'analyze_pil_frames',
           'detect_embedded_music_visual', 'detect_embedded_for_video',
           'get_cached_embedded', 'put_cached_embedded']

try:
    import paths as _paths
    HERE = _paths.project_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, 'curated_playlists', 'hardsub_region_cache.json')
CACHE_VERSION = 1
CACHE_MAX_ITEMS = 2000

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
GRID_R, GRID_C = 24, 32
THUMB_W = 640  # 缩略图宽度：比 480 稍宽，保证中英小字号双语字幕的笔画不被缩放糊掉

_LOCK = threading.RLock()
_KEY_LOCKS = {}
_NP = None
_FF_CACHE = None
_ALT_FF_CACHE = None

_ZONES = ('bottom', 'top', 'top_left', 'top_right', 'middle',
          'bottom_left', 'bottom_right')


def _get_numpy():
    """惰性导入 numpy；兼容 3.13 主进程从 runtime_pkgs 加载（不长期污染 sys.path）。"""
    global _NP
    if _NP is not None:
        return _NP
    try:
        import numpy as np
        _NP = np
        return _NP
    except Exception:
        pass

    pkgs_dir = os.path.join(HERE, 'runtime_pkgs')
    if os.path.isdir(os.path.join(pkgs_dir, 'numpy')):
        # 临时挂到 sys.path 末尾导入并预热常用子模块，随后恢复原 sys.path
        old_path = list(sys.path)
        try:
            if pkgs_dir not in sys.path:
                sys.path.append(pkgs_dir)
            import numpy as np
            _ = np.zeros((2, 2)).cumsum(0)
            _ = np.pad(np.zeros((3, 3)), 1)
            _ = np.median(np.array([1.0, 2.0]))
            _NP = np
            return _NP
        except Exception:
            _NP = None
        finally:
            sys.path[:] = old_path
    return None


def _find_ffmpeg():
    """查找项目自带 ffmpeg（tools/ffmpeg.exe 等），再退化到 PATH 与 imageio_ffmpeg。"""
    global _FF_CACHE
    if _FF_CACHE and os.path.isfile(_FF_CACHE):
        return _FF_CACHE
    cands = [
        os.environ.get('FFMPEG'),
        os.path.join(HERE, 'ffmpeg.exe'),
        os.path.normpath(os.path.join(HERE, '..', 'tools', 'ffmpeg.exe')),
        os.path.normpath(os.path.join(os.path.dirname(HERE), 'tools', 'ffmpeg.exe')),
    ]
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', '')
        if meipass:
            cands.insert(1, os.path.join(meipass, 'ffmpeg.exe'))
    cands.append(shutil.which('ffmpeg'))
    for c in cands:
        if c and os.path.isfile(c):
            _FF_CACHE = c
            return _FF_CACHE
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            _FF_CACHE = p
            return _FF_CACHE
    except Exception:
        pass
    return None


def _alt_ffmpeg():
    """ffmpeg.exe 被占用返回 rc=5 时，复制一份到临时目录再执行（借鉴项目内 karaoke 的做法）。"""
    global _ALT_FF_CACHE
    if _ALT_FF_CACHE and os.path.isfile(_ALT_FF_CACHE):
        return _ALT_FF_CACHE
    ff = _find_ffmpeg()
    if not ff:
        return None
    try:
        dst = os.path.join(tempfile.gettempdir(), '_bm_hardsub_ff_%d.exe' % os.getpid())
        shutil.copy2(ff, dst)
        _ALT_FF_CACHE = dst
        return dst
    except Exception:
        return None


def _run_ff(cmd, timeout_sec):
    """无窗口运行 ffmpeg，绝不弹黑框；超时也保留已输出的部分原始帧字节。"""
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=max(1.0, float(timeout_sec)),
                           creationflags=NO_WIN)
        return p.returncode, (p.stdout or b''), (p.stderr or b'')
    except subprocess.TimeoutExpired as e:
        return -999, (e.stdout or b''), (e.stderr or b'')
    except Exception:
        return -1, b'', b''


def _probe(video_path, timeout_sec=5.0):
    """用 ffmpeg -i 的横幅快速拿时长、宽高比（考虑 SAR 与旋转元数据），耗时约 0.05s。"""
    ff = _find_ffmpeg()
    if not ff:
        return None, None
    cmd = [ff, '-hide_banner', '-nostdin', '-i', video_path]
    rc, out, err = _run_ff(cmd, timeout_sec)
    if rc == 5:
        alt = _alt_ffmpeg()
        if alt:
            cmd[0] = alt
            rc, out, err = _run_ff(cmd, timeout_sec)
    txt = (err or b'').decode('utf-8', 'ignore')
    dur = None
    m = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', txt)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        if dur <= 0:
            dur = None
    aspect = None
    for line in txt.splitlines():
        if 'Video:' not in line:
            continue
        mm = re.search(r'(\d{2,5})x(\d{2,5})', line)
        if not mm:
            continue
        w, h = int(mm.group(1)), int(mm.group(2))
        if w <= 0 or h <= 0:
            continue
        a = w / float(h)
        ms = re.search(r'\[SAR\s+(\d+):(\d+)\]', line)
        if ms and int(ms.group(1)) > 0 and int(ms.group(2)) > 0:
            a = a * (int(ms.group(1)) / float(int(ms.group(2))))
        mr = re.search(r'rotation of\s+(-?[\d.]+)', txt)
        if mr:
            rot = abs(float(mr.group(1))) % 180.0
            if 45.0 < rot < 135.0:
                a = 1.0 / a
        aspect = a
        break
    return dur, aspect


def _sample_times(dur, n):
    """在片头片尾留出余量，均匀取 n 个时间点（秒）。"""
    n = max(3, int(n))
    if dur and dur > 0.2:
        if dur < 6.0:
            lo, hi = dur * 0.06, min(dur * 0.86, dur - 0.12)
        else:
            lo, hi = dur * 0.05, min(dur * 0.92, dur - 0.3)
        hi = max(lo + 0.02, hi)
        ts = [lo + (hi - lo) * i / float(n - 1) for i in range(n)]
        return [max(0.0, min(max(0.0, dur - 0.08), t)) for t in ts]
    return [2.0 + 5.0 * i for i in range(n)]


def _dedup(arr):
    """去掉完全重复解码出的帧（快速定位模式下多个时间点可能落在同一关键帧）。"""
    np = _get_numpy()
    if not len(arr):
        return arr
    keep = []
    subs = []
    for i in range(len(arr)):
        s = arr[i, ::4, ::4, :]
        if not any(np.array_equal(s, prev) for prev in subs):
            keep.append(i)
            subs.append(s)
    return arr[keep]


def _subsample(raw, fb):
    nf = len(raw) // fb if fb > 0 else 0
    return raw[:nf * fb], nf


def _multi_seek_extract(ff, video_path, ts, W, H, accurate, timeout_sec):
    """单条 ffmpeg 多输入定位抽帧：每个输入只取 1 帧，concat 后输出连续 RGB 字节。"""
    np = _get_numpy()
    n = len(ts)
    cmd = [ff, '-nostdin', '-hide_banner', '-loglevel', 'error']
    for t in ts:
        cmd += ['-ss', '%.3f' % max(0.0, t)]
        if not accurate:
            cmd += ['-noaccurate_seek']
        cmd += ['-hwaccel', 'none', '-threads', '2', '-i', video_path]
    parts = []
    ins = []
    for k in range(n):
        parts.append('[%d:v]trim=end_frame=1,scale=%d:%d:flags=bilinear,setsar=1,setpts=PTS-STARTPTS,format=rgb24[v%d]'
                     % (k, W, H, k))
        ins.append('[v%d]' % k)
    parts.append('%sconcat=n=%d:v=1:a=0[out]' % (''.join(ins), n))
    cmd += ['-filter_complex', ';'.join(parts), '-map', '[out]',
            '-an', '-sn', '-dn', '-fps_mode', 'passthrough',
            '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
    rc, raw, err = _run_ff(cmd, timeout_sec)
    if rc == 5:
        alt = _alt_ffmpeg()
        if alt:
            cmd[0] = alt
            rc, raw, err = _run_ff(cmd, timeout_sec)
    fb = W * H * 3
    raw, nf = _subsample(raw, fb)
    if nf == 0:
        return None
    return np.frombuffer(raw, dtype=np.uint8).reshape(nf, H, W, 3)


def _seq_extract(ff, video_path, dur, samples, W, H, timeout_sec):
    """顺序解码一小段兜底（限制解码时长上限，保证大 GOP / 短时长文件也能出多帧）。"""
    np = _get_numpy()
    n = max(3, int(samples))
    if dur and dur > 0:
        start = dur * 0.05
        max_span = 20.0 if dur > 120.0 else 45.0
        span = min(max(0.4, dur - start - 0.1), max_span)
    else:
        start, span = 0.0, min(20.0, 2.0 * n)
    if span < 0.3:
        start = 0.0
        span = max(0.3, (dur or 1.0) * 0.9)
    fps = max(0.05, n / max(0.2, span))
    cmd = [ff, '-nostdin', '-hide_banner', '-loglevel', 'error',
           '-ss', '%.3f' % max(0.0, start), '-hwaccel', 'none', '-threads', '2',
           '-i', video_path, '-t', '%.3f' % span,
           '-vf', 'fps=%.6f,scale=%d:%d:flags=bilinear,setsar=1' % (fps, W, H),
           '-an', '-sn', '-dn', '-frames:v', str(n),
           '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
    rc, raw, err = _run_ff(cmd, timeout_sec)
    if rc == 5:
        alt = _alt_ffmpeg()
        if alt:
            cmd[0] = alt
            rc, raw, err = _run_ff(cmd, timeout_sec)
    fb = W * H * 3
    raw, nf = _subsample(raw, fb)
    if nf == 0:
        return None
    return np.frombuffer(raw, dtype=np.uint8).reshape(nf, H, W, 3)


def _extract_frames(video_path, dur, aspect, samples, timeout_sec):
    """带全局时间预算的三级抽帧：快速关键帧定位 -> 精确时间点定位 -> 有界顺序解码。"""
    np = _get_numpy()
    t_start = time.monotonic()
    deadline = t_start + max(3.0, float(timeout_sec))
    W = THUMB_W
    H = max(32, int(round(W / max(0.2, float(aspect)) / 2.0)) * 2)
    n = max(3, min(16, int(samples or 8)))
    ts = _sample_times(dur, n)

    ff = _find_ffmpeg()
    if not ff:
        return None, '未找到 ffmpeg 可执行文件', aspect
    need = max(3, (n + 1) // 2)
    best = None

    def _consider(arr):
        nonlocal best
        if arr is None or len(arr) == 0:
            return
        u = _dedup(arr)
        if best is None or len(u) > len(best):
            best = u

    # 1) 关键帧快速定位（解码量极小）
    rem = deadline - time.monotonic()
    if rem > 0.8:
        arr1 = _multi_seek_extract(ff, video_path, ts, W, H, False,
                                   min(8.0, max(1.5, rem * 0.45)))
        _consider(arr1)

    # 2) 短视频或关键帧过稀时，按精确时间点定位（仅对 <=120s 视频做，避免超长 GOP 拖慢）
    if (best is None or len(best) < need) and dur and 0 < dur <= 120.0:
        rem = deadline - time.monotonic()
        if rem > 1.6:
            arr2 = _multi_seek_extract(ff, video_path, ts, W, H, True,
                                       min(10.0, max(1.5, rem - 1.2)))
            _consider(arr2)

    # 3) 仍不足 3 帧时，做有界顺序解码兜底
    if best is None or len(best) < 3:
        rem = deadline - time.monotonic()
        if rem > 1.0:
            arr3 = _seq_extract(ff, video_path, dur, n, W, H, min(12.0, max(1.0, rem - 0.5)))
            if arr3 is not None:
                _consider(arr3)

    if best is None or len(best) == 0:
        return None, '抽帧失败或超时（未解出有效画面）', aspect
    real_aspect = W / float(best.shape[1])
    return best, '', real_aspect


# ---------------------------------------------------------------------------
# 纯 numpy 图像启发式特征
# ---------------------------------------------------------------------------

def _box_mean(arr, r):
    """积分图求 (2r+1) 方形邻域均值（O(N) 计算局部亮度/密度）。"""
    np = _get_numpy()
    if r <= 0:
        return arr
    p = np.pad(arr.astype(np.float32), r, mode='edge')
    s = np.zeros((p.shape[0] + 1, p.shape[1] + 1), np.float64)
    s[1:, 1:] = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    return ((s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]) / float(k * k)).astype(np.float32)


def _dilate(mask, iters=1):
    """8 邻域膨胀（纯 numpy 位移实现）。"""
    np = _get_numpy()
    out = mask
    for _ in range(max(1, int(iters))):
        p = np.pad(out, 1, mode='constant', constant_values=False)
        out = (p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:] |
               p[:-2, :-2] | p[:-2, 2:] | p[2:, :-2] | p[2:, 2:])
    return out


def _cc_list(mask):
    """RLE + 并查集求 8 连通域：返回 [(面积, x0, y0, x1, y1)]（闭区间像素坐标）。"""
    np = _get_numpy()
    h, w = mask.shape
    parent = []
    info = []
    runs_prev = []
    ids_prev = []

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for y in range(h):
        row = mask[y]
        if not row.any():
            runs_prev, ids_prev = [], []
            continue
        r8 = row.astype(np.int8)
        d = np.diff(np.concatenate(([0], r8, [0])))
        xs = np.flatnonzero(d)
        runs = list(zip(xs[0::2].tolist(), (xs[1::2] - 1).tolist()))
        ids = []
        j = 0
        for (x0, x1) in runs:
            cid = len(parent)
            parent.append(cid)
            info.append([x1 - x0 + 1, x0, y, x1, y])
            ids.append(cid)
            while j < len(runs_prev) and runs_prev[j][1] < x0 - 1:
                j += 1
            k = j
            while k < len(runs_prev) and runs_prev[k][0] <= x1 + 1:
                ra, rb = find(ids_prev[k]), find(cid)
                if ra != rb:
                    if info[ra][0] < info[rb][0]:
                        ra, rb = rb, ra
                    parent[rb] = ra
                    info[ra][0] += info[rb][0]
                    info[rb][0] = 0
                    info[ra][1] = min(info[ra][1], info[rb][1])
                    info[ra][2] = min(info[ra][2], info[rb][2])
                    info[ra][3] = max(info[ra][3], info[rb][3])
                    info[ra][4] = max(info[ra][4], info[rb][4])
                k += 1
        runs_prev = runs
        ids_prev = ids
    return [tuple(it) for it in info if it[0] > 0]


def _stroke_features(rgb):
    """提取单帧文字笔画掩码与小连通笔画列表（白/黄高亮 + 相邻深描边）。"""
    np = _get_numpy()
    H, W = rgb.shape[:2]
    s = W / 640.0
    a = rgb.astype(np.float32)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    chroma = mx - mn
    loc = _box_mean(lum, max(4, int(round(8 * s))))

    # 白字（或略高于局部背景的浅灰白字）与黄字
    white = (chroma <= 70) & ((lum >= 170) | ((lum >= 148) & (lum - loc >= 48)))
    yellow = (r >= 165) & (g >= 140) & ((r - b) >= 48) & ((g - b) >= 32)
    bright = white | yellow
    # 相邻绝对深描边：白字黑边的典型结构，同时排除灰墙上的低对比标语
    dark = lum <= 95
    near_dark = _dilate(dark, max(1, int(round(2 * s))))
    bfrac = _box_mean(bright.astype(np.float32), max(3, int(round(6 * s))))
    cand = bright & near_dark & (bfrac <= 0.60)

    kept = []
    mask = np.zeros_like(cand)
    for (area, x0, y0, x1, y1) in _cc_list(cand):
        cw, ch = x1 - x0 + 1, y1 - y0 + 1
        fill = area / float(cw * ch)
        rwh = cw / float(ch)
        if area < max(4, int(5 * s * s)) or area > int(700 * s * s):
            continue
        if cw > int(50 * s) or ch > int(38 * s):
            continue
        if fill < 0.22 or fill > 0.86 or rwh > 5.0 or rwh < 0.16:
            continue
        hn = ch / float(H)
        if hn < 0.011 or hn > 0.095:
            continue
        kept.append((area, x0, y0, x1, y1, cw, ch, fill))
        mask[y0:y1 + 1, x0:x1 + 1] |= cand[y0:y1 + 1, x0:x1 + 1]
    return mask, kept


def _integral(a):
    np = _get_numpy()
    s = np.zeros((a.shape[0] + 1, a.shape[1] + 1), np.float64)
    s[1:, 1:] = a.cumsum(0).cumsum(1)
    return s


def _build_frame_grid(m, kept, H, W):
    """把笔画像素密度与横向字符簇桥接映射到 24x32 细网格，返回网格能量、活跃格、行信息。"""
    np = _get_numpy()
    ii = _integral(m.astype(np.float64))
    ys = np.array([(r * H) // GRID_R for r in range(GRID_R + 1)], dtype=np.int64)
    xs = np.array([(c * W) // GRID_C for c in range(GRID_C + 1)], dtype=np.int64)
    y0a, y1a = ys[:-1, None], ys[1:, None]
    x0a, x1a = xs[:-1][None, :], xs[1:][None, :]
    csum = ii[y1a, x1a] - ii[y0a, x1a] - ii[y1a, x0a] + ii[y0a, x0a]
    area = ((ys[1:] - ys[:-1])[:, None] * (xs[1:] - xs[:-1])[None, :]).astype(np.float64)
    g = np.minimum(1.0, (csum / np.maximum(1.0, area)) / 0.20)

    line_info = []
    if kept:
        items = sorted([((x0 + x1) * 0.5 / W, (y0 + y1) * 0.5 / H, cw / float(W), ch / float(H))
                        for (area_c, x0, y0, x1, y1, cw, ch, fill) in kept])
        med_w = float(np.median([it[2] for it in items]))
        med_h = float(np.median([it[3] for it in items]))
        tol_y = min(0.034, max(0.020, 0.80 * med_h))
        gap_x = min(0.075, max(0.034, 2.8 * med_w))
        rows = []
        for it in items:
            placed = False
            for row in rows:
                if abs(it[1] - row['cy']) <= tol_y:
                    row['items'].append(it)
                    row['cy'] = sum(x[1] for x in row['items']) / len(row['items'])
                    placed = True
                    break
            if not placed:
                rows.append({'cy': it[1], 'items': [it]})

        line_mask = np.zeros_like(g)
        cy_fine = (np.arange(GRID_R) + 0.5) / GRID_R
        cx_fine = (np.arange(GRID_C) + 0.5) / GRID_C
        for row in rows:
            its = sorted(row['items'])
            cur = []
            clusters = []
            for it in its:
                if cur and it[0] - cur[-1][0] > gap_x:
                    if len(cur) >= 3:
                        clusters.append(cur)
                    cur = [it]
                else:
                    cur.append(it)
            if len(cur) >= 3:
                clusters.append(cur)
            for cl in clusters:
                xs_c = [c[0] for c in cl]
                cy_c = sum(c[1] for c in cl) / len(cl)
                mh = sum(c[3] for c in cl) / len(cl)
                x0c, x1c = min(xs_c), max(xs_c)
                line_info.append((cy_c, x0c, x1c, len(cl), mh))
                rsel = np.abs(cy_fine - cy_c) <= max(0.018, 0.62 * mh)
                csel = (cx_fine >= x0c - 0.5 / GRID_C) & (cx_fine <= x1c + 0.5 / GRID_C)
                boost = min(0.55, 0.24 + 0.012 * len(cl))
                sub = line_mask[np.ix_(rsel, csel)]
                line_mask[np.ix_(rsel, csel)] = np.maximum(sub, boost)
        g = np.maximum(g, line_mask)
    return g, (g >= 0.18), line_info


def _close_1d(arr, max_gap):
    """一维形态学闭运算：桥接不超过 max_gap 个 False 的小缝隙（跨行/跨词空隙）。"""
    np = _get_numpy()
    a = list(arr)
    n = len(a)
    i = 0
    while i < n:
        if a[i]:
            j = i
            while j < n and a[j]:
                j += 1
            k = j
            while k < n and not a[k]:
                k += 1
            if k < n and (k - j) <= max_gap:
                for t in range(j, k):
                    a[t] = True
            i = k
        else:
            i += 1
    return np.array(a, dtype=bool)


def _zone_of(box):
    """由归一化框中心与边缘位置映射到预定义字幕方位。"""
    x, y, w, h = box
    cx, cy = x + w * 0.5, y + h * 0.5
    leftish = (cx < 0.40 and x < 0.22)
    rightish = (cx > 0.60 and x + w > 0.78)
    if cy < 0.34:
        if leftish:
            return 'top_left'
        if rightish:
            return 'top_right'
        return 'top'
    if cy > 0.64:
        if leftish:
            return 'bottom_left'
        if rightish:
            return 'bottom_right'
        return 'bottom'
    return 'middle'


def _iou_rect(b1, b2):
    x, y, w, h = b1
    x2, y2, w2, h2 = b2
    ix = max(0.0, min(x + w, x2 + w2) - max(x, x2))
    iy = max(0.0, min(y + h, y2 + h2) - max(y, y2))
    inter = ix * iy
    uni = w * h + w2 * h2 - inter
    return inter / uni if uni > 0 else 0.0


def _analyze_frames(arr):
    """多帧聚合分析，返回最优候选字典列表（按综合得分降序）及 4x4 网格能量均值。"""
    np = _get_numpy()
    nf, H, W = arr.shape[:3]
    masks, kepts, gs, acts, lines_all = [], [], [], [], []
    for i in range(nf):
        m, kp = _stroke_features(arr[i])
        g, act, linfo = _build_frame_grid(m, kp, H, W)
        masks.append(m)
        kepts.append(kp)
        gs.append(g)
        acts.append(act)
        lines_all.append(linfo)
    masks = np.array(masks)
    gs = np.array(gs)
    acts = np.array(acts)
    energy = gs.mean(axis=0)

    # 4x4 宏观网格能量（用于诊断与候选模板）
    macro4 = []
    for gr in range(4):
        row = []
        for gc in range(4):
            row.append(round(float(energy[gr * 6:(gr + 1) * 6, gc * 8:(gc + 1) * 8].mean()), 3))
        macro4.append(row)

    # 候选模板：16 个 4x4 网格单元 + 多尺度滑动横带（左/中/右对齐，覆盖任意位置字幕）
    templates = []
    for gr in range(4):
        for gc in range(4):
            x0 = max(0.0, gc * 0.25 - 0.02)
            y0 = max(0.0, gr * 0.25 - 0.02)
            x1 = min(1.0, (gc + 1) * 0.25 + 0.02)
            y1 = min(1.0, (gr + 1) * 0.25 + 0.02)
            templates.append((x0, y0, x1 - x0, y1 - y0))
    for bh in (0.10, 0.14, 0.20):
        for by_c in np.linspace(0.05, 0.95, 25):
            y0 = max(0.0, by_c - bh / 2.0)
            y1 = min(1.0, by_c + bh / 2.0)
            for bw in (0.32, 0.56, 0.86):
                for ax in ('l', 'c', 'r'):
                    x0 = 0.02 if ax == 'l' else (0.98 - bw if ax == 'r' else (1.0 - bw) * 0.5)
                    x1 = min(1.0, max(x0 + 0.05, x0 + bw))
                    templates.append((x0, y0, x1 - x0, y1 - y0))

    ii_e = np.array([_integral(g) for g in gs])
    ii_a = np.array([_integral(a.astype(np.float64)) for a in acts])

    def grid_rect_stats(x, y, w, h):
        c0 = max(0, min(GRID_C - 1, int(round(x * GRID_C))))
        c1 = max(c0 + 1, min(GRID_C, int(round((x + w) * GRID_C))))
        r0 = max(0, min(GRID_R - 1, int(round(y * GRID_R))))
        r1 = max(r0 + 1, min(GRID_R, int(round((y + h) * GRID_R))))
        nc = (c1 - c0) * (r1 - r0)
        es = ii_e[:, r1, c1] - ii_e[:, r0, c1] - ii_e[:, r1, c0] + ii_e[:, r0, c0]
        asum = ii_a[:, r1, c1] - ii_a[:, r0, c1] - ii_a[:, r1, c0] + ii_a[:, r0, c0]
        hit = asum >= max(3.0, 0.08 * nc)
        pers = float(hit.mean())
        emean = float(es.mean() / nc)
        return emean * (0.20 + 0.80 * pers), pers, emean

    cand_list = []
    for (x, y, w, h) in templates:
        sc, pers, emean = grid_rect_stats(x, y, w, h)
        if pers >= 0.20 and emean >= 0.03:
            cand_list.append((sc, (x, y, w, h)))
    cand_list.sort(key=lambda t: t[0], reverse=True)

    # 非极大值抑制，保留位置分散的前 10 个候选带
    shortlist = []
    for sc, rect in cand_list:
        x, y, w, h = rect
        dup = False
        for _, r2 in shortlist:
            x2, y2, w2, h2 = r2
            ix = max(0.0, min(x + w, x2 + w2) - max(x, x2))
            iy = max(0.0, min(y + h, y2 + h2) - max(y, y2))
            iou = (ix * iy) / max(1e-9, w * h + w2 * h2 - ix * iy)
            if iou > 0.30 or (abs((y + h / 2) - (y2 + h2 / 2)) < 0.05 and ix > 0.4 * min(w, w2)):
                dup = True
                break
        if not dup:
            shortlist.append((sc, rect))
        if len(shortlist) >= 10:
            break

    results = []
    ys_px = np.array([(r * H) // GRID_R for r in range(GRID_R + 1)])
    xs_px = np.array([(c * W) // GRID_C for c in range(GRID_C + 1)])
    cy_fine = (np.arange(GRID_R) + 0.5) / GRID_R
    cx_fine = (np.arange(GRID_C) + 0.5) / GRID_C

    for sc_c, (x, y, w, h) in shortlist:
        # 1) 细网格行投影与列投影收紧出候选带
        ex0, ex1 = max(0.0, x - 0.04), min(1.0, x + w + 0.04)
        ey0, ey1 = max(0.0, y - 0.035), min(1.0, y + h + 0.035)
        rsel = np.where((cy_fine >= ey0) & (cy_fine <= ey1))[0]
        csel = np.where((cx_fine >= ex0) & (cx_fine <= ex1))[0]
        if not len(rsel) or not len(csel):
            continue
        row_s = energy[np.ix_(rsel, csel)].mean(axis=1)
        pk_idx = int(np.argmax(row_s))
        rthr = max(0.06, 0.28 * row_s[pk_idx])
        ron = _close_1d(row_s >= rthr, 1)
        a = pk_idx
        while a > 0 and ron[a - 1]:
            a -= 1
        b = pk_idx
        while b + 1 < len(ron) and ron[b + 1]:
            b += 1
        r0_f, r1_f = int(rsel[a]), int(rsel[b])

        sub_e = energy[r0_f:r1_f + 1, :]
        wx0, wx1 = max(0.0, ex0 - 0.06), min(1.0, ex1 + 0.06)
        wcsel = np.where((cx_fine >= wx0) & (cx_fine <= wx1))[0]
        col_s = sub_e[:, wcsel].mean(axis=0)
        cthr = max(0.05, 0.22 * float(col_s.max()))
        con = _close_1d(col_s >= cthr, 1)
        best_seg = None
        i = 0
        while i < len(con):
            if con[i]:
                j = i
                while j < len(con) and con[j]:
                    j += 1
                gx0, gx1 = int(wcsel[i]), int(wcsel[j - 1])
                seg_cx = cx_fine[gx0:gx1 + 1]
                overlap = float(np.sum((seg_cx >= x) & (seg_cx <= x + w)))
                sc_seg = float(col_s[i:j].mean()) * overlap + 0.01 * overlap
                if best_seg is None or sc_seg > best_seg[0]:
                    best_seg = (sc_seg, gx0, gx1)
                i = j
            else:
                i += 1
        if best_seg is None:
            continue
        _, c0_f, c1_f = best_seg

        ix0, ix1 = xs_px[c0_f] / float(W), xs_px[c1_f + 1] / float(W)
        iy0, iy1 = ys_px[r0_f] / float(H), ys_px[r1_f + 1] / float(H)

        # 2) 用活跃帧连通块边缘的中位数进一步贴合字幕边界
        cx0i, cx1i = int(round(ix0 * W)), int(round(ix1 * W))
        cy0i, cy1i = int(round(iy0 * H)), int(round(iy1 * H))
        area0 = max(1, (cx1i - cx0i) * (cy1i - cy0i))
        cnts0 = np.array([int(m[cy0i:cy1i, cx0i:cx1i].sum()) for m in masks], np.float64)
        act0 = np.where(cnts0 >= max(24.0, 0.006 * area0))[0]

        px0, px1, py0, py1 = ix0, ix1, iy0, iy1
        if len(act0):
            xmin_l, xmax_l, ymin_l, ymax_l, ch_l = [], [], [], [], []
            for fi in act0:
                cin = [k for k in kepts[fi]
                       if (ix0 <= ((k[1] + k[3]) * 0.5 / W) <= ix1 and iy0 <= ((k[2] + k[4]) * 0.5 / H) <= iy1)]
                if len(cin) >= 2:
                    xmin_l.append(min(k[1] for k in cin) / float(W))
                    xmax_l.append(max(k[3] for k in cin) / float(W))
                    ymin_l.append(min(k[2] for k in cin) / float(H))
                    ymax_l.append(max(k[4] for k in cin) / float(H))
                    ch_l.append(float(np.median([k[6] / float(H) for k in cin])))
            if xmin_l:
                pad_y = 0.34 * float(np.median(ch_l))
                pad_x = 0.012
                px0 = max(0.0, float(np.median(xmin_l)) - pad_x)
                px1 = min(1.0, float(np.median(xmax_l)) + pad_x)
                py0 = max(0.0, float(np.median(ymin_l)) - pad_y)
                py1 = min(1.0, float(np.median(ymax_l)) + pad_y)

        bw, bh = px1 - px0, py1 - py0
        if bw < 0.05 or bh < 0.02:
            continue

        # 3) 统计精修框的多帧持续率、笔画密度、字符数、横向跨度、行数与静态程度
        bx0, bx1 = int(round(px0 * W)), int(round(px1 * W))
        by0, by1 = int(round(py0 * H)), int(round(py1 * H))
        area_px = max(1, (bx1 - bx0) * (by1 - by0))
        cnts = np.array([int(m[by0:by1, bx0:bx1].sum()) for m in masks], np.float64)
        act_m = cnts >= max(24.0, 0.006 * area_px)
        persist = float(act_m.mean())
        dens_act = float(cnts[act_m].mean() / area_px) if act_m.any() else 0.0
        total_m = masks.sum(axis=(1, 2)).astype(np.float64)
        bg_dens = float((total_m - cnts).mean() / max(1, W * H - area_px))
        loc_ratio = (dens_act + 0.001) / (bg_dens + 0.002)

        ncomp_list, ch_list, span_list, dyn_list = [], [], [], []
        act_idx = np.where(act_m)[0]
        for ii2 in act_idx:
            comps_in = [k for k in kepts[ii2]
                        if (px0 <= ((k[1] + k[3]) * 0.5 / W) <= px1 and py0 <= ((k[2] + k[4]) * 0.5 / H) <= py1)]
            ncomp_list.append(len(comps_in))
            if comps_in:
                ch_list.extend([k[6] / float(H) for k in comps_in])
                cxs = [(k[1] + k[3]) * 0.5 / W for k in comps_in]
                span_list.append(max(cxs) - min(cxs))
        ncomp = float(np.median(ncomp_list)) if ncomp_list else 0.0
        char_h = float(np.median(ch_list)) if ch_list else 0.0
        x_span = float(np.median(span_list)) if span_list else 0.0

        nlines_l = []
        for ii2 in act_idx:
            nl = 0
            for (lcy, lx0, lx1, ln, lmh) in lines_all[ii2]:
                if py0 <= lcy <= py1:
                    ov = max(0.0, min(px1, lx1) - max(px0, lx0))
                    if ov >= 0.3 * max(1e-6, lx1 - lx0):
                        nl += 1
            nlines_l.append(nl)
        nlines = int(round(float(np.median(nlines_l)))) if nlines_l else 0

        for a_i in range(len(act_idx) - 1):
            i0, i1 = act_idx[a_i], act_idx[a_i + 1]
            ma, mb = masks[i0][by0:by1, bx0:bx1], masks[i1][by0:by1, bx0:bx1]
            uni = np.logical_or(ma, mb).sum()
            if uni > 0:
                dyn_list.append(1.0 - float(np.logical_and(ma, mb).sum() / uni))
        dyn = float(np.mean(dyn_list)) if dyn_list else 0.0

        mass_s = min(1.0, dens_act / 0.05)
        pers_s = min(1.0, persist / 0.65)
        loc_s = min(1.0, max(0.0, (loc_ratio - 2.0) / 8.0))
        cnt_s = min(1.0, max(0.0, (ncomp - 3.0) / 13.0))
        span_s = min(1.0, max(0.0, (x_span - 0.05) / 0.22))
        line_s = 0.0 if nlines < 1 else (0.75 if nlines == 1 else 1.0)
        score = 0.20 * mass_s + 0.26 * pers_s + 0.10 * loc_s + 0.20 * cnt_s + 0.12 * span_s + 0.12 * line_s

        # 角标水印抑制：极边缘、窄单行的静态小文字带（如右上角 bilibili 水印）降权，
        # 不直接排除，避免真正的角部字幕被误杀（多行、宽句或会换词的角部字幕不受影响）
        cy_c = py0 + bh * 0.5
        wm_like = (bw < 0.28 and bh < 0.08 and nlines <= 1
                   and (cy_c < 0.13 or cy_c > 0.87)
                   and (px1 > 0.92 or px0 < 0.08)
                   and dyn < 0.20)
        if wm_like:
            score *= 0.45

        results.append({
            'box': (px0, py0, bw, bh), 'zone': _zone_of((px0, py0, bw, bh)),
            'score': score, 'persist': persist, 'dens': dens_act, 'loc': loc_ratio,
            'ncomp': ncomp, 'nlines': nlines, 'span': x_span, 'char_h': char_h,
            'wm': wm_like, 'n_frames': nf,
        })

    results.sort(key=lambda d: d['score'], reverse=True)
    dedup_res = []
    for d in results:
        if any(_iou_rect(d['box'], e['box']) > 0.55 for e in dedup_res):
            continue
        dedup_res.append(d)
        if len(dedup_res) >= 5:
            break
    return dedup_res, macro4


# ---------------------------------------------------------------------------
# 缓存读写
# ---------------------------------------------------------------------------

def _key_lock(key):
    with _LOCK:
        lk = _KEY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _KEY_LOCKS[key] = lk
        return lk


def _cache_read():
    try:
        if not os.path.isfile(CACHE_FILE):
            return {}
        with open(CACHE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get('items'), dict):
            return data['items']
        return {}
    except Exception:
        return {}


def _cache_write(items):
    """原子写缓存文件：先写临时文件再 os.replace，避免并发读到半个 JSON。"""
    tmp = None
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        if len(items) > CACHE_MAX_ITEMS:
            keys = list(items.keys())[-int(CACHE_MAX_ITEMS * 0.75):]
            items = {k: items[k] for k in keys}
        tmp = '%s.tmp.%d.%d' % (CACHE_FILE, os.getpid(), threading.get_ident())
        payload = {'version': CACHE_VERSION, 'items': items}
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CACHE_FILE)
        return True
    except Exception:
        if tmp and os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
        return False


def _clean_result(d):
    """把检测结果规整为纯 Python 原生类型，并保证坐标范围合法。"""
    ok = bool(d.get('ok', False))
    has = bool(d.get('has_subtitle', False)) and ok
    conf = max(0.0, min(1.0, float(d.get('confidence', 0.0) or 0.0)))
    asp = float(d.get('aspect') or (16.0 / 9.0))
    if not math.isfinite(asp) or asp <= 0.05:
        asp = 16.0 / 9.0
    asp = round(asp, 4)
    box_out = None
    zone_out = None
    if has and isinstance(d.get('box'), dict):
        b = d['box']
        x = max(0.0, min(1.0, float(b.get('x', 0.0))))
        y = max(0.0, min(1.0, float(b.get('y', 0.0))))
        w = max(0.0, min(1.0 - x, float(b.get('w', 0.0))))
        h = max(0.0, min(1.0 - y, float(b.get('h', 0.0))))
        box_out = {'x': round(x, 4), 'y': round(y, 4), 'w': round(w, 4), 'h': round(h, 4)}
        zone_out = d.get('zone') if d.get('zone') in _ZONES else _zone_of((x, y, w, h))
    else:
        has = False
        if not ok:
            conf = 0.0
        else:
            conf = min(conf, 0.49)
    return {
        'ok': ok,
        'has_subtitle': has,
        'confidence': round(conf, 4),
        'box': box_out,
        'zone': zone_out if has else None,
        'aspect': asp,
        'msg': str(d.get('msg') or ''),
        # 本模块所有检测均为纯 CPU numpy + ffmpeg 抽帧，不依赖 CUDA/torch/OCR；
        # 无 N 卡机器与有卡机器走完全相同的代码路径（只是 CPU 占用高一些）。
        'engine': 'cpu',
    }


def _valid_cached(res):
    if not isinstance(res, dict):
        return False
    need = ('ok', 'has_subtitle', 'confidence', 'box', 'zone', 'aspect', 'msg')
    return all(k in res for k in need) and bool(res.get('ok'))


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------

def detect_subtitle_region(video_path, duration=None, samples=8, timeout_sec=20):
    """检测本地视频是否含内嵌硬字幕并给出字幕区域（纯 CPU、零 OCR、零 GPU）。

    参数：
      video_path : 本地视频文件路径（str 或 PathLike）
      duration   : 可选已知时长（秒），会与容器探测时长取较小值防止越界 seek
      samples    : 抽帧时间点数量（默认 8，内部限制在 3~16）
      timeout_sec: 总超时预算（秒，默认 20），到期尽量利用已抽到的帧返回结果

    返回 dict：
      ok           : 分析流程是否成功完成（False 时不写缓存，便于稍后重试）
      has_subtitle : 是否检出跨多帧持续的硬字幕带
      confidence   : 「含硬字幕」方向的置信度 0~1（与 has_subtitle 同向：检出时较高，未检出时较低）
      box          : {'x','y','w','h'} 归一化字幕外接框，无字幕或失败时为 None
      zone         : 'bottom'|'top'|'top_left'|'top_right'|'middle'|'bottom_left'|'bottom_right'|None
      aspect       : 画面宽高比 W/H（供 suggest_cover_placement 换算封面高度）
      msg          : 中文诊断说明
    """
    try:
        vp = os.path.abspath(os.fspath(video_path))
    except Exception as e:
        return _clean_result({'ok': False, 'msg': '视频路径无效：%s' % str(e)[:60]})

    if not os.path.isfile(vp):
        return _clean_result({'ok': False, 'aspect': 16.0 / 9.0, 'msg': '视频文件不存在：%s' % vp})

    try:
        st = os.stat(vp)
        cache_key = '%s|%s|%s' % (vp, st.st_mtime, st.st_size)
    except Exception:
        cache_key = '%s|0|0' % vp

    n_samples = max(3, min(16, int(samples or 8)))
    tmo = max(3.0, float(timeout_sec or 20))

    # 缓存读取（命中且未超时参数显著变化直接返回）
    lk = _key_lock(cache_key)
    with lk:
        items = _cache_read()
        ent = items.get(cache_key)
        if isinstance(ent, dict) and ent.get('v') == CACHE_VERSION and _valid_cached(ent.get('result')):
            out = dict(ent['result'])
            out['box'] = dict(out['box']) if isinstance(out.get('box'), dict) else None
            return out

        res = _detect_uncached(vp, duration, n_samples, tmo)
        clean = _clean_result(res)
        if clean['ok']:
            with _LOCK:
                latest = _cache_read()
                latest[cache_key] = {'v': CACHE_VERSION, 'samples': n_samples,
                                     'ts': time.time(), 'result': clean}
                _cache_write(latest)
        return clean


def _detect_uncached(vp, duration, samples, timeout_sec):
    t0 = time.monotonic()
    dur_probe, asp_probe = _probe(vp, timeout_sec=min(5.0, max(2.0, timeout_sec * 0.3)))
    asp = asp_probe if (asp_probe and asp_probe > 0.05) else (16.0 / 9.0)

    dur_use = dur_probe
    try:
        d_in = float(duration) if duration is not None else None
    except Exception:
        d_in = None
    if d_in and d_in > 0:
        dur_use = min(d_in, dur_probe) if dur_probe and dur_probe > 0 else d_in

    arr, err_msg, real_aspect = _extract_frames(vp, dur_use, asp, samples, timeout_sec)
    # 输出画面的实际宽高比（已经过缩放且去掉 SAR 影响）
    asp_out = real_aspect if real_aspect and real_aspect > 0.05 else asp

    if arr is None or len(arr) < 2:
        return {'ok': False, 'has_subtitle': False, 'confidence': 0.0, 'aspect': asp_out,
                'msg': err_msg or ('有效画面帧不足（仅 %d 帧）' % (0 if arr is None else len(arr)))}

    try:
        cands, macro4 = _analyze_frames(arr)
    except Exception as e:
        return {'ok': False, 'has_subtitle': False, 'confidence': 0.0, 'aspect': asp_out,
                'msg': '画面像素分析异常：%s' % str(e)[:80]}

    elapsed = time.monotonic() - t0
    nf = len(arr)
    best = cands[0] if cands else None
    has = _passes_subtitle_gates(best, min_persist=0.25, min_hits=2)

    if has:
        conf = min(0.98, max(0.56, best['score']))
        b = best['box']
        msg = ('检出持续字幕带（%s）：%d/%d 帧命中（持续率 %.0f%%），笔画密度 %.1f%%，'
               '字符连通块中位数 %.0f，横向跨度 %.0f%%，耗时 %.2fs'
               % (best['zone'], int(round(best['persist'] * nf)), nf, best['persist'] * 100,
                  best['dens'] * 100, best['ncomp'], best['span'] * 100, elapsed))
        return {'ok': True, 'has_subtitle': True, 'confidence': conf, 'box': {
            'x': b[0], 'y': b[1], 'w': b[2], 'h': b[3]}, 'zone': best['zone'],
            'aspect': asp_out, 'msg': msg}

    if best:
        conf = min(0.49, max(0.05, best['score'] * 0.85))
        msg = ('未确认持续硬字幕带：最优候选分 %.2f（持续率 %.0f%%、连通块 %.1f、行数 %d、跨度 %.0f%%、密度 %.1f%%），'
               '未达字幕门槛，耗时 %.2fs'
               % (best['score'], best['persist'] * 100, best['ncomp'], best['nlines'],
                  best['span'] * 100, best['dens'] * 100, elapsed))
    else:
        conf = 0.05
        msg = '未检出显著横排文字笔画带（4x4 网格最大能量 %.3f），耗时 %.2fs' % (
            max(max(r) for r in macro4) if macro4 else 0.0, elapsed)
    return {'ok': True, 'has_subtitle': False, 'confidence': conf, 'box': None,
            'zone': None, 'aspect': asp_out, 'msg': msg}


def _passes_subtitle_gates(best, min_persist, min_hits):
    """统一字幕判定门槛：视频抽帧与内存 PIL 帧共用同一套核心判据。

    除综合分外，要求持续命中帧数/比例达标、字符连通块数足够（>=6，排除零星亮点/小图标）、
    至少成行（nlines>=1）、横向字符跨度>=8%、字高>=1.3% 画面高、紧框内笔画密度>=4.5%；
    对低持续率（<45%，间歇出现）的候选带额外要求笔画密度>=7.5% 且连通块>=8，防背景高光偶然重叠误判。
    """
    if not best:
        return False
    hit_cnt = int(round(best['persist'] * best.get('n_frames', 0)))
    dens_ok = (best['dens'] >= 0.075 and best['ncomp'] >= 8) if best['persist'] < 0.45 else True
    return bool(best['score'] >= 0.56
                and best['persist'] >= min_persist - 1e-6
                and hit_cnt >= int(min_hits)
                and best['ncomp'] >= 6 and best['nlines'] >= 1
                and best['span'] >= 0.08 and best['char_h'] >= 0.013
                and best['dens'] >= 0.045 and dens_ok)


def analyze_pil_frames(pil_images):
    """对内存中的 PIL.Image 帧列表（如前端 canvas 抓取的约 4 帧 480x270）直接检测硬字幕。

    纯内存计算、纯 CPU（numpy），不读写磁盘缓存。返回字段与 detect_subtitle_region 完全一致：
    ok / has_subtitle / confidence / box / zone / aspect / msg。

    注意前端抓帧间隔较短（约 0.65s，4 帧总跨度约 2s）：
      - 持续门槛改为「至少命中 min_hits 帧」：nf>=4 时取 >=2 帧命中（4 帧里 >=2 帧同区域命中即算持续，
        单帧一闪而过的 MV 大字/弹字因仅 1 帧命中而被拒绝）；
      - 帧内容不变不会加动态分（算法本身不依赖换词变化加分），只依赖横排笔画簇的位置稳定性。
    """
    np = _get_numpy()
    if np is None:
        return _clean_result({'ok': False, 'aspect': 16.0 / 9.0, 'msg': 'numpy 不可用'})

    try:
        raw_list = list(pil_images or [])
    except Exception:
        return _clean_result({'ok': False, 'aspect': 16.0 / 9.0, 'msg': 'pil_images 必须是可迭代的 PIL.Image 列表'})

    # 过滤空元素并限制最多分析 16 帧（均匀抽样保持时间覆盖）
    items = [im for im in raw_list if im is not None]
    if len(items) > 16:
        idx = np.linspace(0, len(items) - 1, 16).round().astype(int).tolist()
        items = [items[i] for i in sorted(set(idx))]
    if not items:
        return _clean_result({'ok': False, 'aspect': 16.0 / 9.0, 'msg': '未提供有效 PIL 图像帧'})

    # 先统一为 RGB 并按首张尺寸对齐，组成 uint8 4D 数组 (N, H, W, 3)
    rgb_list = []
    target_size = None
    for im in items:
        try:
            im_rgb = im.convert('RGB') if hasattr(im, 'convert') else im
            if target_size is None:
                w0, h0 = int(im_rgb.size[0]), int(im_rgb.size[1])
                target_size = (max(1, w0), max(1, h0))
            if (int(im_rgb.size[0]), int(im_rgb.size[1])) != target_size:
                im_rgb = im_rgb.resize(target_size)
            a = np.asarray(im_rgb, dtype=np.uint8)
            if a.ndim == 3 and a.shape[2] == 3:
                rgb_list.append(a)
        except Exception:
            continue

    if not rgb_list:
        return _clean_result({'ok': False, 'aspect': 16.0 / 9.0, 'msg': 'PIL 图像转 RGB 数组失败'})

    arr = np.stack(rgb_list, axis=0)
    nf, H, W = arr.shape[:3]
    aspect = W / float(H) if H > 0 else (16.0 / 9.0)
    if nf < 2 or W < 32 or H < 32:
        return _clean_result({'ok': False, 'aspect': aspect,
                              'msg': '有效帧不足或画面过小（nf=%d, 尺寸=%dx%d，至少需 2 帧）' % (nf, W, H)})

    # 近邻帧持续门槛：4 帧 -> >=2 帧命中（持续率>=50%）；5 帧 -> >=2 帧；>=6 帧按比例约 1/3
    if nf >= 4:
        min_hits = max(2, int(math.ceil(nf * 0.34)))
    else:
        min_hits = min(2, nf)
    min_persist = min_hits / float(nf)

    try:
        cands, macro4 = _analyze_frames(arr)
    except Exception as e:
        return _clean_result({'ok': False, 'aspect': aspect,
                              'msg': 'PIL 帧像素分析异常：%s' % str(e)[:80]})

    best = cands[0] if cands else None
    has = _passes_subtitle_gates(best, min_persist=min_persist, min_hits=min_hits)
    hits = int(round(best['persist'] * nf)) if best else 0

    if has:
        conf = min(0.98, max(0.56, best['score']))
        b = best['box']
        msg = ('内存帧检出字幕带（%s，%dx%d）：%d/%d 帧同区域命中（间隔较短，按 >=%d 帧持续判定），'
               '笔画密度 %.1f%%，连通块中位 %.0f，横向跨度 %.0f%%'
               % (best['zone'], W, H, hits, nf, min_hits, best['dens'] * 100,
                  best['ncomp'], best['span'] * 100))
        return _clean_result({'ok': True, 'has_subtitle': True, 'confidence': conf, 'box': {
            'x': b[0], 'y': b[1], 'w': b[2], 'h': b[3]}, 'zone': best['zone'],
            'aspect': aspect, 'msg': msg})

    if best:
        conf = min(0.49, max(0.05, best['score'] * 0.85))
        msg = ('内存帧未确认持续字幕：最优候选分 %.2f（命中 %d/%d 帧，要求 >=%d 帧且持续率 >=%.0f%%；'
               '连通块 %.1f、行数 %d、跨度 %.0f%%、密度 %.1f%%）'
               % (best['score'], hits, nf, min_hits, min_persist * 100, best['ncomp'],
                  best['nlines'], best['span'] * 100, best['dens'] * 100))
    else:
        conf = 0.05
        msg = '内存帧未检出显著横排文字笔画带（%d 帧，4x4 网格最大能量 %.3f）' % (
            nf, max(max(r) for r in macro4) if macro4 else 0.0)
    return _clean_result({'ok': True, 'has_subtitle': False, 'confidence': conf, 'box': None,
                          'zone': None, 'aspect': aspect, 'msg': msg})


def _inter_area(x0, y0, w0, h0, rx, ry, rw, rh):
    ix = max(0.0, min(x0 + w0, rx + rw) - max(x0, rx))
    iy = max(0.0, min(y0 + h0, ry + rh) - max(y0, ry))
    return ix * iy


def suggest_cover_placement(region_dict, cover_size_ratio=0.24):
    """根据字幕区域给出封面不挡字幕的归一化放置位置（纯 Python，瞬时完成）。

    坐标约定（务必按此解释返回值）：
      size  : 封面正方形边长占「画面宽度」的比例（即 cover_size_ratio，带外环直径约为 1.15*size）。
      align : 水平锚点方式——
              'left'   时 x 为封面左边缘 left；
              'right'  时 x 为封面右边缘 right（left = x - size）；
              'center' 时 x 为封面水平中心 cx（left = x - size/2）。
      y     : 恒为封面上边缘 top（left/top 按 size、画面宽高比换算）。
      反推公式：left = x (left) / x - size (right) / x - size/2 (center)，top = y；
                封面中心 cx = left + size/2，cy = top + size*aspect/2（aspect 取 region_dict['aspect']）。

    放置策略：优先保证封面矩形与字幕 box 交集最小（字典序严格优先），再避开文字外扩安全边距与
    1.15 倍外环特效、尽量让外环留在画面内并留出边距，最后偏向常规底部偏左位置。无字幕时放底部偏左常规位。
    """
    rd = region_dict if isinstance(region_dict, dict) else {}
    try:
        aspect = float(rd.get('aspect') or (16.0 / 9.0))
    except Exception:
        aspect = 16.0 / 9.0
    if not math.isfinite(aspect) or aspect <= 0.05:
        aspect = 16.0 / 9.0
    aspect = max(0.25, min(4.5, aspect))

    try:
        size = float(cover_size_ratio if cover_size_ratio is not None else 0.24)
    except Exception:
        size = 0.24
    if not math.isfinite(size) or size <= 0:
        size = 0.24
    # 保证封面边长合理且不超出画面高度
    size = max(0.05, min(size, 0.6, 0.90 / aspect))

    w_cov = size
    h_cov = size * aspect
    hw_ring = 0.5 * 1.15 * size
    hh_ring = 0.5 * 1.15 * size * aspect

    margin_x, margin_y = 0.025, 0.025

    def _clamp_center(v, half, margin):
        lo = min(half + margin, 0.5)
        hi = max(1.0 - half - margin, 0.5)
        if lo > hi:
            lo, hi = hi, lo
        return max(lo, min(hi, v))

    # 常规默认位置：底部偏左，封面与外环均不出画面、四周留边距
    cx_def = _clamp_center(hw_ring + 0.03, hw_ring, 0.03)
    cy_def = _clamp_center(1.0 - hh_ring - 0.04, hh_ring, 0.04)

    box = rd.get('box') if isinstance(rd.get('box'), dict) else None
    has_box = False
    bx = by = bw = bh = 0.0
    if box and rd.get('has_subtitle', True):
        try:
            bx, by = float(box['x']), float(box['y'])
            bw, bh = float(box['w']), float(box['h'])
            if bw > 0.002 and bh > 0.002 and all(math.isfinite(v) for v in (bx, by, bw, bh)):
                bx = max(0.0, min(1.0, bx))
                by = max(0.0, min(1.0, by))
                bw = max(0.002, min(1.0 - bx, bw))
                bh = max(0.002, min(1.0 - by, bh))
                has_box = True
        except Exception:
            has_box = False

    # 生成候选封面左上角（x/y 均直接按「左边缘/上边缘」范围生成，保证封面本体不出画面且留边距）
    x_lo = max(0.0, min(margin_x, (1.0 - w_cov) * 0.5))
    x_hi = max(x_lo, min(1.0 - w_cov, 1.0 - w_cov - margin_x))
    y_lo = max(0.0, min(margin_y, (1.0 - h_cov) * 0.5))
    y_hi = max(y_lo, min(1.0 - h_cov, 1.0 - h_cov - margin_y))

    xl_def = max(x_lo, min(x_hi, cx_def - w_cov * 0.5))
    yt_def = max(y_lo, min(y_hi, cy_def - h_cov * 0.5))
    xs_left = [x_lo + (x_hi - x_lo) * i / 30.0 for i in range(31)] + [x_lo, x_hi, xl_def]
    ys_top = [y_lo + (y_hi - y_lo) * i / 30.0 for i in range(31)] + [y_lo, y_hi, yt_def]
    # 含精确默认左上角对（确保无字幕或避让代价相同时严格回到默认位）
    pairs = [(max(0.0, min(1.0 - w_cov, xl)), max(0.0, min(1.0 - h_cov, yt)))
             for xl in xs_left for yt in ys_top]

    # 字幕框外扩安全余量（让封面边缘不要紧贴字形描边）
    pad_x, pad_y = 0.015, 0.012
    pbx = max(0.0, bx - pad_x) if has_box else 0.0
    pby = max(0.0, by - pad_y) if has_box else 0.0
    pbx1 = min(1.0, bx + bw + pad_x) if has_box else 0.0
    pby1 = min(1.0, by + bh + pad_y) if has_box else 0.0
    pbw, pbh = max(0.0, pbx1 - pbx), max(0.0, pby1 - pby)

    best_cost = None
    best_lt = None
    for (xl, yt) in pairs:
        cx = xl + w_cov * 0.5
        cy = yt + h_cov * 0.5

        # 封面与外环所占区域是否越出画面（外环允许轻微贴边，封面严格不出画面）
        ring_out = 0.0
        ring_out += max(0.0, (hw_ring + 0.01) - cx) * (2 * hh_ring)
        ring_out += max(0.0, cx - (1.0 - hw_ring - 0.01)) * (2 * hh_ring)
        ring_out += max(0.0, (hh_ring + 0.015) - cy) * (2 * hw_ring)
        ring_out += max(0.0, cy - (1.0 - hh_ring - 0.015)) * (2 * hw_ring)

        dist_cost = ((cx - cx_def) ** 2 + (cy - cy_def) ** 2)
        # 轻微避开画面正中人脸区域（仅作同分时的 tie-break）
        if abs(cx - 0.5) < 0.18 and abs(cy - 0.48) < 0.2:
            dist_cost += 0.015

        if has_box:
            inter_cov = _inter_area(xl, yt, w_cov, h_cov, bx, by, bw, bh)
            inter_pad = _inter_area(xl, yt, w_cov, h_cov, pbx, pby, pbw, pbh)
            inter_ring = _inter_area(cx - hw_ring, cy - hh_ring, 2 * hw_ring, 2 * hh_ring,
                                     bx, by, bw, bh)
            # 字典序优先级：封面∩字幕最小 > 封面∩安全边距最小 > 外环∩字幕最小 > 外环越界最小 > 靠近常规位
            cost = (round(inter_cov, 7), round(inter_pad, 6), round(inter_ring, 6),
                    round(ring_out, 5), round(dist_cost, 6))
        else:
            cost = (0, 0, 0, round(ring_out, 5), round(dist_cost, 6))

        if best_cost is None or cost < best_cost:
            best_cost = cost
            best_lt = (xl, yt)

    x_left, y_top = best_lt
    x_left = max(0.0, min(1.0 - size, x_left))
    y_top = max(0.0, min(1.0 - h_cov, y_top))

    if x_left <= 0.14:
        align = 'left'
        x_out = x_left
    elif (1.0 - (x_left + size)) <= 0.14:
        align = 'right'
        x_out = x_left + size
    else:
        align = 'center'
        x_out = x_left + size * 0.5

    return {'x': round(max(0.0, min(1.0, x_out)), 4),
            'y': round(max(0.0, min(1.0, y_top)), 4),
            'size': round(max(0.0, min(1.0, size)), 4),
            'align': align}


# ===========================================================================
# 内嵌音乐画面元素检测（纯 CPU numpy 启发式，零 OCR / 零 GPU / 不开模型）
# ---------------------------------------------------------------------------
# 目标：判断视频画面里是否已经有「类似封面 / 唱片 / 人头像 / 音乐可视化」的元素，
# 命中时前端可把我们自己的封面/唱片引去隐去，避免和视频自带内容重叠。
# 四类候选（每帧独立检测，再跨帧按框聚类，同一候选框需在 >=50% 帧出现）：
#   disc         : 大尺寸圆盘（圆周边缘投票定圆心/半径 + 圆周连续性 + 径向梯度一致 + 内部纹理/对比）
#   avatar       : 肤色椭圆人脸/人像（YCbCr 肤色阈值 + 连通域形状 + 内部五官边缘密度）
#   visualizer   : 规则等距竖条/横条频谱柱（列/行梯度峰值间距规则性 + 峰值高度 + 能量带集中度）
#   square_cover : 高纹理高色彩方形/圆角缩略图（滑窗边缘密度 + 色彩丰富度 + 与周边纹理对比）
# 阈值保守：宁可漏报（继续显示我们自己的封面）也不乱隐去。
# ===========================================================================

EMB_CACHE_VERSION = 1
EMB_CACHE_FILE = os.path.join(HERE, 'curated_playlists', 'embedded_visual_cache.json')
EMB_CACHE_MAX_ITEMS = 2000
EMB_KINDS = ('disc', 'avatar', 'visualizer', 'square_cover')
EMB_CONF_GATE = 0.55          # 最终判 found 的最低置信度（前端还会再设自己的阈值）
EMB_MIN_PERSIST = 0.50        # 同一候选框至少出现在一半帧里


def _empty_embedded(msg=''):
    return {
        'ok': True, 'found': False, 'kind': 'none', 'confidence': 0.0,
        'box': None, 'area_ratio': 0.0, 'n_frames': 0, 'hits': 0, 'msg': str(msg or ''),
        'engine': 'cpu',
    }


def _lb(a=0.0):
    """数值安全裁剪到 [0,1]。"""
    try:
        v = float(a)
    except Exception:
        return 0.0
    if not math.isfinite(v):
        return 0.0
    return max(0.0, min(1.0, v))


def _frame_ctx(rgb):
    """单帧公共特征：浮点 RGB、亮度、平滑亮度梯度（与像素坐标一一对齐）。"""
    np = _get_numpy()
    a = rgb.astype(np.float32)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    p = np.pad(lum, 1, mode='edge')
    s = (p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:] +
         p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:] +
         p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]) / 9.0
    ps = np.pad(s, 1, mode='edge')
    gx = (ps[1:-1, 2:] - ps[1:-1, :-2]) * 0.5
    gy = (ps[2:, 1:-1] - ps[:-2, 1:-1]) * 0.5
    mag = np.hypot(gx, gy)
    return {'rgb': a, 'lum': lum, 'gx': gx, 'gy': gy, 'mag': mag}


# ---------------------------- a) 圆形唱片 / CD ----------------------------

def _verify_disc(rgb, ctx, cx, cy, r, thr):
    """验证一个圆心/半径候选：圆周连续性 + 径向梯度一致 + 内部纹理/色彩/对比。"""
    np = _get_numpy()
    H, W = rgb.shape[:2]
    mag, gx, gy, lum = ctx['mag'], ctx['gx'], ctx['gy'], ctx['lum']
    K = 96
    ang = np.linspace(0.0, 2.0 * math.pi, K, endpoint=False)
    cos_a, sin_a = np.cos(ang), np.sin(ang)
    best = None
    for dr in (-2.0, 0.0, 2.0):
        rr = r + dr
        if rr < 8.0:
            continue
        for dx in (-2.0, 0.0, 2.0):
            for dy in (-2.0, 0.0, 2.0):
                ccx, ccy = cx + dx, cy + dy
                vals = []
                for rb in (rr - 1.5, rr, rr + 1.5):
                    px = np.clip(np.round(ccx + rb * cos_a).astype(np.int32), 0, W - 1)
                    py = np.clip(np.round(ccy + rb * sin_a).astype(np.int32), 0, H - 1)
                    vals.append(mag[py, px])
                mb = np.max(np.stack(vals, 0), axis=0)
                sc = float(mb.mean())
                if best is None or sc > best[0]:
                    best = (sc, ccx, ccy, rr, mb)
    if best is None:
        return None
    sc, cx, cy, r, m_band = best
    # 逐角度在 [0.86r, 1.14r] 内找最强边缘半径：圆形半径一致，椭圆/方框/杂乱纹理半径发散
    rads = np.arange(max(6.0, r * 0.86), r * 1.14 + 0.01, 1.0)
    rmat = np.zeros((len(rads), K), np.float32)
    for k, rb in enumerate(rads):
        px = np.clip(np.round(cx + rb * cos_a).astype(np.int32), 0, W - 1)
        py = np.clip(np.round(cy + rb * sin_a).astype(np.int32), 0, H - 1)
        rmat[k] = mag[py, px]
    best_k = np.argmax(rmat, axis=0)
    best_g = rmat[best_k, np.arange(K)]
    edge_ang = best_g >= max(7.0, 0.50 * thr)
    cov = float(edge_ang.mean())
    if cov < 0.70 or int(edge_ang.sum()) < 12:
        return None
    r_found = rads[best_k][edge_ang]
    r_cv = float(r_found.std() / max(1e-3, float(r_found.mean())))
    if r_cv > 0.055:
        return None
    r_use = float(np.median(r_found))
    best_rb = rads[best_k]
    px = np.clip(np.round(cx + best_rb * cos_a).astype(np.int32), 0, W - 1)
    py = np.clip(np.round(cy + best_rb * sin_a).astype(np.int32), 0, H - 1)
    g_x, g_y = gx[py, px], gy[py, px]
    gm = np.hypot(g_x, g_y)
    radial = np.abs((g_x * cos_a + g_y * sin_a) / np.maximum(gm, 1e-3))
    align = float(radial[edge_ang].mean())
    if align < 0.58:
        return None
    r = r_use
    area = math.pi * r * r / float(W * H)
    if area < 0.03 or area > 0.45:
        return None

    yy, xx = np.ogrid[0:H, 0:W]
    dist2 = (xx - cx) ** 2 + (yy - cy) ** 2
    inside = dist2 <= (0.86 * r) ** 2
    ring = (dist2 >= (1.10 * r) ** 2) & (dist2 <= (1.34 * r) ** 2)
    if int(inside.sum()) < 80 or int(ring.sum()) < 80:
        return None
    a = ctx['rgb']
    lum_in = lum[inside]
    lum_ring = lum[ring]
    std_in = float(lum_in.std())
    col_std = float(np.mean([a[..., c][inside].std() for c in range(3)]))
    d_rgb = float(np.mean([abs(float(a[..., c][inside].mean()) - float(a[..., c][ring].mean())) for c in range(3)]))
    edge_ratio = sc / max(1e-3, float(mag.mean()))
    # 圆周边缘相对圆内平均梯度的强度：真唱片/圆盘有一圈清晰轮廓，马赛克/杂纹理内部和圆周一样乱
    rim_ratio = float(np.median(best_g[edge_ang])) / max(1.0, float(mag[inside].mean()))
    if not (std_in >= 13.0 or col_std >= 15.0 or d_rgb >= 16.0):
        return None
    if edge_ratio < 1.45 or d_rgb < 8.0 or rim_ratio < 1.9:
        return None
    cov_s = _lb((cov - 0.60) / 0.36)
    align_s = _lb((align - 0.52) / 0.40)
    tex_s = _lb(max(std_in / 34.0, col_std / 40.0, d_rgb / 40.0))
    er_s = _lb((edge_ratio - 1.35) / 3.0)
    circ_s = 1.0 - min(1.0, r_cv / 0.065)
    area_s = 1.0 - min(1.0, abs(area - 0.16) / 0.30)
    conf = 0.25 * cov_s + 0.20 * align_s + 0.18 * circ_s + 0.15 * tex_s + 0.10 * er_s + 0.12 * _lb((rim_ratio - 1.5) / 5.0)
    conf = conf * 0.92 + 0.08 * area_s
    if conf < EMB_CONF_GATE:
        return None
    x0 = max(0.0, (cx - r) / float(W))
    y0 = max(0.0, (cy - r) / float(H))
    w = min(1.0 - x0, 2.0 * r / float(W))
    h = min(1.0 - y0, 2.0 * r / float(H))
    return {'kind': 'disc', 'box': (x0, y0, w, h), 'conf': min(0.96, conf), 'area_ratio': area,
            'cov': round(cov, 3), 'align': round(align, 3), 'std': round(std_in, 1),
            'col_std': round(col_std, 1), 'd_rgb': round(d_rgb, 1),
            'edge_ratio': round(edge_ratio, 2), 'r_cv': round(r_cv, 3), 'rim_ratio': round(rim_ratio, 2),
            'r': round(r, 1)}


def _detect_disc_candidates(rgb, ctx):
    """圆形唱片/CD 检测：边缘梯度方向投票找圆心/半径，再做圆周验证。"""
    np = _get_numpy()
    H, W = rgb.shape[:2]
    if H < 64 or W < 64:
        return []
    mag, gx, gy = ctx['mag'], ctx['gx'], ctx['gy']
    thr = max(9.0, float(np.percentile(mag, 80)))
    ys, xs = np.nonzero(mag >= thr)
    n = len(xs)
    if n < 100:
        return []
    if n > 5000:
        sel = np.linspace(0, n - 1, 5000).astype(np.int64)
        xs, ys = xs[sel], ys[sel]
    gxv, gyv = gx[ys, xs], gy[ys, xs]
    mv = np.maximum(1e-3, mag[ys, xs])
    ux, uy = gxv / mv, gyv / mv
    xf, yf = xs.astype(np.float32), ys.astype(np.float32)
    rmin = max(12, int(math.ceil(math.sqrt(0.03 * W * H / math.pi))))
    rmax = min(int(0.49 * H), int(math.floor(math.sqrt(0.45 * W * H / math.pi))))
    if rmax <= rmin:
        return []
    step = max(3, int(round((rmax - rmin) / 14.0)))
    radii = list(range(rmin, rmax + 1, step))
    cell = 6.0
    ncells = int(W / cell) + 1
    cands = []
    for r in radii:
        for sgn in (1.0, -1.0):
            ccx = xf + sgn * r * ux
            ccy = yf + sgn * r * uy
            ok = (ccx >= 0) & (ccx < W) & (ccy >= 0) & (ccy < H)
            if int(ok.sum()) < 24:
                continue
            qx = (ccx[ok] / cell).astype(np.int32)
            qy = (ccy[ok] / cell).astype(np.int32)
            key = qy * ncells + qx
            uk, cnts = np.unique(key, return_counts=True)
            top = int(np.argmax(cnts))
            votes = int(cnts[top])
            if votes < 20:
                continue
            kk = int(uk[top])
            kx, ky = kk % ncells, kk // ncells
            cands.append((votes, r, (kx + 0.5) * cell, (ky + 0.5) * cell))
    if not cands:
        return []
    cands.sort(key=lambda t: -t[0])
    picked = []
    for votes, r, cx, cy in cands[:48]:
        dup = False
        for _, r2, cx2, cy2 in picked:
            if abs(r - r2) <= step and math.hypot(cx - cx2, cy - cy2) <= max(10.0, 0.25 * r):
                dup = True
                break
        if dup:
            continue
        picked.append((votes, r, cx, cy))
        if len(picked) >= 6:
            break
    out = []
    for votes, r, cx, cy in picked:
        res = _verify_disc(rgb, ctx, cx, cy, float(r), thr)
        if res:
            out.append(res)
    return out


# ---------------------------- b) 人头像 / 人像 ----------------------------

def _detect_avatar_candidates(rgb, ctx):
    """肤色椭圆人脸/人像：YCbCr 肤色团块 + 连通域形状约束 + 内部五官边缘密度。"""
    np = _get_numpy()
    H, W = rgb.shape[:2]
    if H < 64 or W < 64:
        return []
    a, lum, mag = ctx['rgb'], ctx['lum'], ctx['mag']
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    Y = 0.299 * r + 0.587 * g + 0.114 * b
    Cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    Cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    skin = (Y >= 55.0) & (Y <= 242.0) & (Cb >= 78.0) & (Cb <= 126.0) & (Cr >= 134.0) & (Cr <= 172.0)
    H2, W2 = H // 2, W // 2
    if H2 < 16 or W2 < 16:
        return []
    sk2 = skin[:H2 * 2, :W2 * 2].reshape(H2, 2, W2, 2).mean(axis=(1, 3))
    sk_b = _box_mean(sk2.astype(np.float32), 2) >= 0.55
    if int(sk_b.sum()) < 40:
        return []
    comps = sorted(_cc_list(sk_b), key=lambda t: -t[0])
    out = []
    for (area2, x0, y0, x1, y1) in comps[:4]:
        cw, ch = (x1 - x0 + 1), (y1 - y0 + 1)
        fill = area2 / float(max(1, cw * ch))
        bx0, by0, bx1, by1 = x0 * 2, y0 * 2, min(W - 1, (x1 + 1) * 2 - 1), min(H - 1, (y1 + 1) * 2 - 1)
        bw, bh = (bx1 - bx0 + 1), (by1 - by0 + 1)
        area_ratio = bw * bh / float(W * H)
        if area_ratio < 0.03 or area_ratio > 0.42:
            continue
        if fill < 0.45 or fill > 0.93:
            continue
        rwh = bw / float(max(1, bh))
        if rwh < 0.50 or rwh > 1.18:
            continue
        cx_b, cy_b = (bx0 + bx1) * 0.5 / W, (by0 + by1) * 0.5 / H
        if cy_b < 0.10 or cy_b > 0.86:
            continue
        icx, icy = int(round((bx0 + bx1) * 0.5)), int(round((by0 + by1) * 0.5))
        hw, hh = max(4, int(round(bw * 0.36))), max(4, int(round(bh * 0.36)))
        iy0, iy1 = max(0, icy - hh), min(H, icy + hh)
        ix0, ix1 = max(0, icx - hw), min(W, icx + hw)
        if ix1 - ix0 < 6 or iy1 - iy0 < 6:
            continue
        core_mag = mag[iy0:iy1, ix0:ix1]
        core_skin = skin[iy0:iy1, ix0:ix1]
        edge_d = float((core_mag >= 10.0).mean())
        skin_f = float(core_skin.mean())
        if edge_d < 0.020 or skin_f < 0.38:
            continue
        box_skin = float(skin[by0:by1 + 1, bx0:bx1 + 1].mean())
        if box_skin < 0.42:
            continue
        fill_s = _lb((fill - 0.42) / 0.34)
        asp_s = 1.0 - min(1.0, abs(rwh - 0.80) / 0.42)
        area_s = 1.0 - min(1.0, abs(area_ratio - 0.12) / 0.24)
        edge_s = _lb((edge_d - 0.015) / 0.055)
        skin_s = _lb((skin_f - 0.35) / 0.40)
        conf = 0.24 * fill_s + 0.18 * asp_s + 0.12 * area_s + 0.26 * edge_s + 0.20 * skin_s
        if conf < EMB_CONF_GATE:
            continue
        out.append({'kind': 'avatar', 'box': (bx0 / float(W), by0 / float(H), bw / float(W), bh / float(H)),
                    'conf': min(0.94, conf), 'area_ratio': area_ratio,
                    'edge_d': round(edge_d, 3), 'fill': round(fill, 2)})
    return out


# ---------------------------- c) 音乐可视化频谱柱 ----------------------------

def _viz_axis(lum, vertical):
    """沿一个方向找规则等距高对比条带（vertical=True 找竖条，False 找横条）。

    判据（保守）：列梯度峰值 >=8；峰值序列自相关有强周期；相邻峰两两配成「条」后
    条中心间距高度规则（变异系数小）；能量带集中；条带方向上梯度远大于垂直方向
    （抑制棋盘格/马赛克/文字/圆盘辐条）。
    """
    np = _get_numpy()
    L = lum if vertical else lum.T
    H, W = L.shape
    if W < 64 or H < 48:
        return None
    g = np.abs(np.diff(L, axis=1))
    colg = g.mean(axis=0)
    n = len(colg)
    base = float(np.median(colg))
    thr = max(0.8, base * 1.6)
    pk = np.flatnonzero((colg[1:-1] > colg[:-2]) & (colg[1:-1] >= colg[2:]) & (colg[1:-1] >= thr)) + 1
    if len(pk) < 9:
        return None
    c = colg - colg.mean()
    var = float((c * c).mean())
    if var < 0.15:
        return None
    best_lag, best_ac = 0, 0.0
    for lag in range(4, min(48, n // 2) + 1):
        v = float((c[:-lag] * c[lag:]).mean() / var)
        if v > best_ac:
            best_ac, best_lag = v, lag
    if best_ac < 0.45 or best_lag < 4:
        return None
    # 峰值两两配对成「条」（同一根条的两条边沿间距 <= 0.65 周期）
    pairs = []
    i = 0
    while i < len(pk) - 1:
        if pk[i + 1] - pk[i] <= 0.65 * best_lag:
            pairs.append((int(pk[i]), int(pk[i + 1])))
            i += 2
        else:
            i += 1
    if len(pairs) < 6:
        return None
    centers = np.array([(a + b) * 0.5 for a, b in pairs], dtype=np.float32)
    d = np.diff(centers)
    med_sp = float(np.median(d))
    if med_sp < 4.5 or med_sp > 48.0:
        return None
    cv_d = float(d.std() / max(1e-3, float(d.mean())))
    reg = float((np.abs(d - med_sp) <= 0.25 * med_sp).mean())
    if cv_d > 0.18 or reg < 0.80:
        return None
    x0, x1 = int(pairs[0][0]), int(pairs[-1][1])
    span = (x1 - x0) / float(W)
    if span < 0.30:
        return None
    peak_h = float(np.median(colg[pk]))
    if peak_h < max(1.2, base * 1.5):
        return None
    re = g[:, max(0, x0 - 1):min(g.shape[1], x1 + 1)].mean(axis=1)
    re_max = float(re.max())
    if re_max <= 0.6:
        return None
    band = re >= max(0.35 * re_max, base * 1.1)
    best = None
    i = 0
    while i < H:
        if band[i]:
            j = i
            while j < H and band[j]:
                j += 1
            sc = float(re[i:j].sum())
            if best is None or sc > best[0]:
                best = (sc, i, j - 1)
            i = j
        else:
            i += 1
    if best is None:
        return None
    _, by0, by1 = best
    bh = by1 - by0 + 1
    if bh < max(10, int(0.10 * H)):
        return None
    conc = float(re[by0:by1 + 1].sum() / max(1e-6, float(re.sum())))
    if conc < 0.42:
        return None
    # 各向异性：条带方向梯度明显强于垂直方向（马赛克/棋盘/文字/辐条不满足）
    gy_full = np.abs(np.diff(L, axis=0))
    bx0, bx1 = max(0, x0 - 1), min(g.shape[1], x1 + 1)
    gx_m = float(g[by0:by1 + 1, bx0:bx1].mean())
    gy_m = float(gy_full[by0:by1 + 1, bx0:bx1].mean())
    aniso = gy_m / max(1e-3, gx_m)
    if aniso > 0.50:
        return None
    n_bars = len(pairs)
    reg_s = _lb((0.18 - cv_d) / 0.16)
    n_s = _lb((n_bars - 5) / 12.0)
    con_s = _lb((peak_h / max(1e-3, base) - 1.3) / 3.2)
    span_s = _lb((span - 0.28) / 0.45)
    band_s = _lb(bh / (0.32 * H))
    conf = 0.28 * reg_s + 0.22 * n_s + 0.20 * con_s + 0.14 * span_s + 0.16 * band_s
    if conf < EMB_CONF_GATE:
        return None
    if vertical:
        x0n, x1n, y0n, y1n = x0 / float(W), (x1 + 1) / float(W), by0 / float(H), (by1 + 1) / float(H)
    else:
        # 横条：列方向对应原始 y，行方向对应原始 x
        x0n, x1n, y0n, y1n = by0 / float(W), (by1 + 1) / float(W), x0 / float(H), (x1 + 1) / float(H)
    x0n = max(0.0, min(1.0, x0n)); y0n = max(0.0, min(1.0, y0n))
    bw, bh2 = min(1.0 - x0n, x1n - x0n), min(1.0 - y0n, y1n - y0n)
    if bw < 0.05 or bh2 < 0.03:
        return None
    return {'kind': 'visualizer', 'box': (x0n, y0n, bw, bh2), 'conf': min(0.94, conf),
            'area_ratio': bw * bh2, 'bars': n_bars, 'sp': round(med_sp, 1),
            'reg': round(reg, 3), 'aniso': round(aniso, 2)}


def _detect_visualizer_candidates(rgb, ctx):
    """音乐可视化：竖条 / 横条两方向各试一次，取各自通过的候选。"""
    out = []
    for vertical in (True, False):
        try:
            res = _viz_axis(ctx['lum'], vertical)
        except Exception:
            res = None
        if res:
            out.append(res)
    return out


# ---------------------------- d) 方形 / 圆角专辑封面缩略图 ----------------------------

def _detect_square_cover_candidates(rgb, ctx):
    """稳定高纹理/高色彩方块：滑窗积分图统计边缘密度、色彩丰富度、与周边纹理对比。"""
    np = _get_numpy()
    H, W = rgb.shape[:2]
    if H < 64 or W < 64:
        return []
    a, lum, mag = ctx['rgb'], ctx['lum'], ctx['mag']
    ethr = max(13.0, float(np.percentile(mag, 72)))
    E = (mag >= ethr).astype(np.float64)
    chroma = a.max(axis=2) - a.min(axis=2)
    r, g, b = a[..., 0].astype(np.float64), a[..., 1].astype(np.float64), a[..., 2].astype(np.float64)
    ii_e = _integral(E)
    ii_c = _integral(chroma.astype(np.float64))
    ii_r, ii_r2 = _integral(r), _integral(r * r)
    ii_g, ii_g2 = _integral(g), _integral(g * g)
    ii_b, ii_b2 = _integral(b), _integral(b * b)
    tot_area = float(W * H)
    tot_e = float(E.sum())
    raw = []
    for t in (0.24, 0.30, 0.36, 0.42, 0.50, 0.58, 0.68, 0.78):
        side = max(24, int(round(t * H)))
        if side >= W - 4 or side >= H - 4:
            continue
        area_n = side * side
        ar = area_n / tot_area
        if ar < 0.04 or ar > 0.40:
            continue
        stride = max(8, side // 5)
        xs = np.arange(2, W - side - 2, stride, dtype=np.int32)
        ys = np.arange(2, H - side - 2, stride, dtype=np.int32)
        if not len(xs) or not len(ys):
            continue
        X0, Y0 = np.meshgrid(xs, ys)
        X1, Y1 = X0 + side, Y0 + side
        se = ii_e[Y1, X1] - ii_e[Y0, X1] - ii_e[Y1, X0] + ii_e[Y0, X0]
        e_in = se / area_n
        e_out = (tot_e - se) / max(1.0, tot_area - area_n)
        ratio = e_in / np.maximum(1e-4, e_out)
        sc = ii_c[Y1, X1] - ii_c[Y0, X1] - ii_c[Y1, X0] + ii_c[Y0, X0]
        chroma_m = sc / area_n
        ok = (e_in >= 0.115) & (ratio >= 2.1) & (chroma_m >= 14.0)
        if not ok.any():
            continue
        idxs = np.argwhere(ok)
        sr = ii_r[Y1, X1] - ii_r[Y0, X1] - ii_r[Y1, X0] + ii_r[Y0, X0]
        sr2 = ii_r2[Y1, X1] - ii_r2[Y0, X1] - ii_r2[Y1, X0] + ii_r2[Y0, X0]
        sg = ii_g[Y1, X1] - ii_g[Y0, X1] - ii_g[Y1, X0] + ii_g[Y0, X0]
        sg2 = ii_g2[Y1, X1] - ii_g2[Y0, X1] - ii_g2[Y1, X0] + ii_g2[Y0, X0]
        sb = ii_b[Y1, X1] - ii_b[Y0, X1] - ii_b[Y1, X0] + ii_b[Y0, X0]
        sb2 = ii_b2[Y1, X1] - ii_b2[Y0, X1] - ii_b2[Y1, X0] + ii_b2[Y0, X0]
        for (iy, ix) in idxs:
            x0, y0 = int(X0[iy, ix]), int(Y0[iy, ix])
            # 至少留一条边不贴边框（避免整屏/半屏被当成缩略图）
            edges_touched = int(x0 <= 3) + int(y0 <= 3) + int(x0 + side >= W - 3) + int(y0 + side >= H - 3)
            if edges_touched >= 2:
                continue
            ein = float(e_in[iy, ix])
            rat = float(ratio[iy, ix])
            cm = float(chroma_m[iy, ix])
            mr = float(sr[iy, ix]) / area_n
            mg = float(sg[iy, ix]) / area_n
            mb = float(sb[iy, ix]) / area_n
            vr = max(0.0, float(sr2[iy, ix]) / area_n - mr * mr)
            vg = max(0.0, float(sg2[iy, ix]) / area_n - mg * mg)
            vb = max(0.0, float(sb2[iy, ix]) / area_n - mb * mb)
            col_std = (math.sqrt(vr) + math.sqrt(vg) + math.sqrt(vb)) / 3.0
            if col_std < 24.0:
                continue
            ec_s = _lb((ein - 0.10) / 0.22)
            rat_s = _lb((rat - 1.6) / 3.2)
            col_s = _lb((cm - 10.0) / 34.0)
            std_s = _lb((col_std - 22.0) / 36.0)
            area_s = 1.0 - min(1.0, abs(ar - 0.13) / 0.30)
            conf = 0.25 * ec_s + 0.25 * rat_s + 0.17 * col_s + 0.13 * std_s + 0.20 * area_s
            if conf < EMB_CONF_GATE:
                continue
            # 排序偏置：同样高分时优先完整包住缩略图的大框，避免只截到一小块
            rank = conf * (0.80 + 0.20 * min(1.0, ar / 0.12))
            raw.append({'kind': 'square_cover',
                        'box': (x0 / float(W), y0 / float(H), side / float(W), side / float(H)),
                        'conf': min(0.94, conf), 'rank': rank, 'area_ratio': ar,
                        'e_in': round(ein, 3), 'ratio': round(rat, 2), 'chroma': round(cm, 1),
                        'col_std': round(col_std, 1)})
    if not raw:
        return []
    raw.sort(key=lambda d: -d['rank'])
    out = []
    for d in raw:
        if any(_iou_rect(d['box'], e['box']) > 0.30 for e in out):
            continue
        out.append(d)
        if len(out) >= 2:
            break
    return out


# ---------------------------- 多帧聚合与对外接口 ----------------------------

def _iou_norm(b1, b2):
    x1, y1, w1, h1 = b1
    x2, y2, w2, h2 = b2
    ix = max(0.0, min(x1 + w1, x2 + w2) - max(x1, x2))
    iy = max(0.0, min(y1 + h1, y2 + h2) - max(y1, y2))
    inter = ix * iy
    uni = w1 * h1 + w2 * h2 - inter
    return inter / uni if uni > 0 else 0.0


def _coerce_rgb_frames(frames, max_frames=8):
    """把 PIL.Image / 兼容对象 / ndarray 列表统一成 uint8 (N,H,W,3)；与 analyze_pil_frames 同类输入。"""
    np = _get_numpy()
    if frames is None:
        return None, '未提供有效帧'
    try:
        if isinstance(frames, np.ndarray) and frames.ndim == 4:
            raw_list = list(frames)
        else:
            raw_list = list(frames)
    except Exception:
        return None, 'frames 必须是可迭代的帧列表'
    raw_list = [im for im in raw_list if im is not None]
    if not raw_list:
        return None, '未提供有效帧'
    if len(raw_list) > max_frames:
        idx = np.linspace(0, len(raw_list) - 1, max_frames).round().astype(int).tolist()
        raw_list = [raw_list[i] for i in sorted(set(idx))]
    rgb_list = []
    target_size = None
    for im in raw_list:
        try:
            if isinstance(im, np.ndarray):
                a = im
                if a.ndim != 3 or a.shape[2] != 3:
                    continue
                if target_size is None:
                    target_size = (int(a.shape[1]), int(a.shape[0]))
                elif (int(a.shape[1]), int(a.shape[0])) != target_size:
                    continue
                rgb_list.append(a.astype(np.uint8, copy=False))
                continue
            im_rgb = im.convert('RGB') if hasattr(im, 'convert') else im
            if target_size is None:
                target_size = (max(1, int(im_rgb.size[0])), max(1, int(im_rgb.size[1])))
            if (int(im_rgb.size[0]), int(im_rgb.size[1])) != target_size:
                im_rgb = im_rgb.resize(target_size)
            a = np.asarray(im_rgb, dtype=np.uint8)
            if a.ndim == 3 and a.shape[2] == 3:
                rgb_list.append(a)
        except Exception:
            continue
    if not rgb_list:
        return None, '帧转 RGB 数组失败'
    if len(rgb_list) > max_frames:
        idx = np.linspace(0, len(rgb_list) - 1, max_frames).round().astype(int).tolist()
        rgb_list = [rgb_list[i] for i in sorted(set(idx))]
    try:
        return np.stack(rgb_list, axis=0), ''
    except Exception as e:
        return None, '帧尺寸不一致：%s' % str(e)[:60]


def _ref_box_of(ref_cover):
    """ref_cover 可为 {'x','y','w','h'} 或 (x,y,w,h)，归一化坐标；无效返回 None。"""
    if ref_cover is None:
        return None
    try:
        if isinstance(ref_cover, dict):
            b = (float(ref_cover.get('x', 0)), float(ref_cover.get('y', 0)),
                 float(ref_cover.get('w', 0)), float(ref_cover.get('h', 0)))
        else:
            b = tuple(float(v) for v in list(ref_cover)[:4])
        if len(b) != 4 or any((not math.isfinite(v)) for v in b):
            return None
        if b[2] <= 0.001 or b[3] <= 0.001:
            return None
        return (max(0.0, b[0]), max(0.0, b[1]), max(0.0, min(1.0, b[2])), max(0.0, min(1.0, b[3])))
    except Exception:
        return None


def _dedup_overlap_cands(cands):
    """同一帧内：若低优先类与高优先类框大量重叠，丢掉低优先类（视觉频谱不是专辑缩略图等）。"""
    prio = {'disc': 0, 'visualizer': 1, 'avatar': 2, 'square_cover': 3}
    cands = sorted(cands, key=lambda d: (prio.get(d['kind'], 9), -d['conf']))
    kept = []
    for c in cands:
        drop = False
        for k in kept:
            if k['kind'] == c['kind']:
                continue
            if prio.get(k['kind'], 9) < prio.get(c['kind'], 9) and _iou_norm(c['box'], k['box']) >= 0.45 and k['conf'] >= 0.75 * c['conf']:
                drop = True
                break
        if not drop:
            kept.append(c)
    return kept


def _cluster_embedded(per_frame, nf, min_hits):
    """跨帧聚类：同一候选框在 >= min_hits 帧出现才保留。"""
    clusters = []
    for fi, cands in enumerate(per_frame):
        for c in cands:
            box = c['box']
            placed = False
            for cl in clusters:
                if cl['kind'] != c['kind'] or fi in cl['frames']:
                    continue
                mb = cl['box']
                cx1, cy1 = box[0] + box[2] * 0.5, box[1] + box[3] * 0.5
                cx2, cy2 = mb[0] + mb[2] * 0.5, mb[1] + mb[3] * 0.5
                a1, a2 = max(1e-6, box[2] * box[3]), max(1e-6, mb[2] * mb[3])
                if _iou_norm(box, mb) >= 0.40 or (math.hypot(cx1 - cx2, cy1 - cy2) <= 0.07 and 0.60 <= a1 / a2 <= 1.67):
                    cl['frames'].add(fi)
                    cl['boxes'].append(box)
                    cl['confs'].append(float(c['conf']))
                    k = len(cl['boxes'])
                    cl['box'] = tuple(sum(b[j] for b in cl['boxes']) / k for j in range(4))
                    placed = True
                    break
            if not placed:
                clusters.append({'kind': c['kind'], 'frames': {fi}, 'boxes': [box],
                                 'confs': [float(c['conf'])], 'box': box})
    out = []
    for cl in clusters:
        hits = len(cl['frames'])
        if hits < min_hits:
            continue
        mean_conf = sum(cl['confs']) / hits
        persist = hits / float(max(1, nf))
        conf = mean_conf * (0.72 + 0.28 * persist)
        box = cl['box']
        out.append({'kind': cl['kind'], 'box': box, 'confidence': max(0.0, min(0.98, conf)),
                    'mean_conf': round(mean_conf, 4), 'hits': hits, 'nf': nf,
                    'area_ratio': box[2] * box[3]})
    out.sort(key=lambda d: -d['confidence'])
    return out


def detect_embedded_music_visual(frames, ref_cover=None):
    """检测视频帧里是否已经有唱片/人头像/音乐可视化/方形专辑封面等「音乐画面元素」。

    参数：
      frames    : 4~8 帧图像列表（PIL.Image / 带 __array__ 和 size 的兼容对象 / ndarray），
                  与 analyze_pil_frames 接受的帧对象同型；超过 8 帧均匀抽样。
      ref_cover : 可选，我们自己的封面归一化框 {'x','y','w','h'}；与它 IoU>=0.65 的候选会被忽略。

    返回 dict：
      ok        : 分析流程是否完成
      found     : 是否检出跨帧持续（>=50% 帧）的音乐画面元素
      kind      : 'disc'|'avatar'|'visualizer'|'square_cover'|'none'
      confidence: 0~1（found 时 >= EMB_CONF_GATE；未命中时 < 0.5）
      box       : {'x','y','w','h'} 归一化外接框，未命中为 None
      area_ratio: 框面积占画面比例（未命中为 0）
      n_frames / hits / msg : 诊断字段
    """
    np = _get_numpy()
    if np is None:
        r = _empty_embedded('numpy 不可用')
        r['ok'] = False
        return r
    try:
        arr, err = _coerce_rgb_frames(frames, max_frames=8)
    except Exception as e:
        r = _empty_embedded('帧解析异常：%s' % str(e)[:80])
        r['ok'] = False
        return r
    if arr is None:
        r = _empty_embedded(err)
        r['ok'] = False
        return r
    nf, H, W = arr.shape[:3]
    if H < 48 or W < 64:
        r = _empty_embedded('画面过小（%dx%d）' % (W, H))
        r['ok'] = False
        return r
    min_hits = max(1, int(math.ceil(nf * EMB_MIN_PERSIST - 1e-6)))
    if nf >= 3:
        min_hits = max(2, min_hits)
    ref_box = _ref_box_of(ref_cover)
    per_frame = []
    for i in range(nf):
        rgb = arr[i]
        try:
            ctx = _frame_ctx(rgb)
        except Exception:
            per_frame.append([])
            continue
        cands = []
        for fn in (_detect_disc_candidates, _detect_avatar_candidates,
                   _detect_visualizer_candidates, _detect_square_cover_candidates):
            try:
                cands.extend(fn(rgb, ctx) or [])
            except Exception:
                continue
        cands = [c for c in cands if c.get('box') and c.get('conf', 0.0) >= EMB_CONF_GATE]
        if ref_box is not None:
            # 参考框（我们自己的封面）覆盖的候选一律忽略：IoU 大，或候选大部分落在参考框内部
            def _ref_hit(c):
                b = c['box']
                if _iou_norm(b, ref_box) >= 0.65:
                    return True
                ix = max(0.0, min(b[0] + b[2], ref_box[0] + ref_box[2]) - max(b[0], ref_box[0]))
                iy = max(0.0, min(b[1] + b[3], ref_box[1] + ref_box[3]) - max(b[1], ref_box[1]))
                inter = ix * iy
                small = max(1e-9, min(b[2] * b[3], ref_box[2] * ref_box[3]))
                return inter / small >= 0.60
            cands = [c for c in cands if not _ref_hit(c)]
        try:
            cands = _dedup_overlap_cands(cands)
        except Exception:
            pass
        per_frame.append(cands)

    ranked = _cluster_embedded(per_frame, nf, min_hits)
    best = ranked[0] if ranked else None
    if best and best['confidence'] >= EMB_CONF_GATE:
        b = best['box']
        x = _lb(b[0]); y = _lb(b[1])
        w = min(1.0 - x, max(0.0, float(b[2])))
        h = min(1.0 - y, max(0.0, float(b[3])))
        top = [{'kind': d['kind'], 'confidence': round(d['confidence'], 4), 'hits': d['hits'],
                'box': {'x': round(_lb(d['box'][0]), 4), 'y': round(_lb(d['box'][1]), 4),
                        'w': round(max(0.0, d['box'][2]), 4), 'h': round(max(0.0, d['box'][3]), 4)}}
               for d in ranked[:3]]
        return {
            'ok': True, 'found': True, 'kind': best['kind'],
            'confidence': round(max(0.0, min(0.98, best['confidence'])), 4),
            'box': {'x': round(x, 4), 'y': round(y, 4), 'w': round(w, 4), 'h': round(h, 4)},
            'area_ratio': round(w * h, 4), 'n_frames': nf, 'hits': best['hits'],
            'candidates': top,
            'msg': '检出内嵌画面元素：%s，%d/%d 帧一致，置信度 %.2f' % (
                best['kind'], best['hits'], nf, best['confidence']),
        }
    raw_conf = best['confidence'] if best else 0.0
    return {
        'ok': True, 'found': False, 'kind': 'none',
        'confidence': round(min(0.45, raw_conf * 0.80), 4),
        'box': None, 'area_ratio': 0.0, 'n_frames': nf, 'hits': 0, 'candidates': [],
        'msg': '未检出稳定的唱片/人头像/音乐可视化/方形封面元素（%d 帧）' % nf,
    }


# ---------------------------- 缓存（key + 版本） ----------------------------

def _emb_cache_read():
    try:
        if not os.path.isfile(EMB_CACHE_FILE):
            return {}
        with open(EMB_CACHE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get('version') == EMB_CACHE_VERSION and isinstance(data.get('items'), dict):
            return data['items']
        return {}
    except Exception:
        return {}


def _emb_cache_write(items):
    tmp = None
    try:
        os.makedirs(os.path.dirname(EMB_CACHE_FILE), exist_ok=True)
        if len(items) > EMB_CACHE_MAX_ITEMS:
            keys = list(items.keys())[-int(EMB_CACHE_MAX_ITEMS * 0.75):]
            items = {k: items[k] for k in keys}
        tmp = '%s.tmp.%d.%d' % (EMB_CACHE_FILE, os.getpid(), threading.get_ident())
        payload = {'version': EMB_CACHE_VERSION, 'items': items}
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, EMB_CACHE_FILE)
        return True
    except Exception:
        if tmp and os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
        return False


def _valid_embedded(res):
    return (isinstance(res, dict) and all(k in res for k in ('found', 'kind', 'confidence', 'box', 'area_ratio'))
            and bool(res.get('ok', True)))


def get_cached_embedded(cache_key):
    """按缓存键读取内嵌元素检测结果；版本不匹配或无效返回 None。"""
    if not cache_key:
        return None
    try:
        items = _emb_cache_read()
        ent = items.get(str(cache_key))
        if isinstance(ent, dict) and ent.get('v') == EMB_CACHE_VERSION and _valid_embedded(ent.get('result')):
            return dict(ent['result'])
    except Exception:
        pass
    return None


def put_cached_embedded(cache_key, result):
    """写入内嵌元素检测缓存（原子写，键需自带版本号或由本函数拼接版本）。"""
    if not cache_key or not _valid_embedded(result):
        return False
    try:
        with _LOCK:
            items = _emb_cache_read()
            items[str(cache_key)] = {'v': EMB_CACHE_VERSION, 'ts': time.time(), 'result': dict(result)}
            return _emb_cache_write(items)
    except Exception:
        return False


def detect_embedded_for_video(video_path, duration=None, samples=6, timeout_sec=20):
    """对本地缓存视频抽帧并检测内嵌音乐画面元素；结果按 (路径, mtime, size, 缓存版本) 落盘缓存。"""
    np = _get_numpy()
    if np is None:
        r = _empty_embedded('numpy 不可用')
        r['ok'] = False
        return r
    try:
        vp = os.path.abspath(os.fspath(video_path))
    except Exception as e:
        r = _empty_embedded('视频路径无效：%s' % str(e)[:60])
        r['ok'] = False
        return r
    if not os.path.isfile(vp):
        r = _empty_embedded('视频文件不存在：%s' % vp)
        r['ok'] = False
        return r
    try:
        st = os.stat(vp)
        ck = 'vid|%s|%s|%s|v%s' % (vp, st.st_mtime, st.st_size, EMB_CACHE_VERSION)
    except Exception:
        ck = 'vid|%s|0|0|v%s' % (vp, EMB_CACHE_VERSION)
    lk = _key_lock('emb:' + ck)
    with lk:
        hit = get_cached_embedded(ck)
        if hit is not None:
            return hit
        tmo = max(3.0, float(timeout_sec or 20))
        dur_probe, asp_probe = _probe(vp, timeout_sec=min(5.0, max(2.0, tmo * 0.3)))
        asp = asp_probe if (asp_probe and asp_probe > 0.05) else (16.0 / 9.0)
        dur_use = dur_probe
        try:
            d_in = float(duration) if duration is not None else None
        except Exception:
            d_in = None
        if d_in and d_in > 0:
            dur_use = min(d_in, dur_probe) if dur_probe and dur_probe > 0 else d_in
        n = max(4, min(8, int(samples or 6)))
        arr, err, _asp = _extract_frames(vp, dur_use, asp, n, tmo)
        if arr is None or len(arr) < 1:
            r = _empty_embedded(err or '抽帧失败')
            r['ok'] = False
            return r
        if len(arr) > 8:
            idx = np.linspace(0, len(arr) - 1, 8).round().astype(int).tolist()
            arr = arr[sorted(set(idx))]
        res = detect_embedded_music_visual(arr)
        if res.get('ok'):
            put_cached_embedded(ck, res)
        return res
