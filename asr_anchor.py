#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立子进程：用本地 faster-whisper 识别音频人声时间锚点/逐字时间轴，供歌词自动对轴使用。
用法：python asr_anchor.py <out_json> <audio_src_or_url> <max_sec> <is_local> [full] [lang]
  max_sec <= 0 表示不截断（识别全曲）；lang 支持 'ja'/'zh'/'en' 等强制语种，缺省/'auto' 为自动检测。

可靠性保证（跨硬件分发）：
- 运行库未安装 / 模型未下载 / 音频解码失败 / 识别异常时，都会把 {'ok': False, 'error': ..., 'code': ...}
  写入 out_json 后正常退出（返回码 0），绝不裸崩让主进程只拿到空 stderr；
- 有 N 卡但 CUDA 推理链路不完整（如缺 cublas/cudnn DLL）时，GPU 初始化或 transcribe 生成器迭代任一步骤
  抛错都会清空半成品，自动回退 CPU int8 + beam_size=1 重新完整识别；
- 模型选择统一走 hw_policy.resolve_asr_model_dir（无 CUDA 自动兜底时降级 Small）。
"""
import os
import sys
import json
import time
import re
import subprocess

try:
    import paths as _paths
    HERE = _paths.project_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def find_ff():
    import paths
    import shutil
    cands = [
        paths.resource_path('ffmpeg.exe'),
        os.path.join(os.path.dirname(os.path.abspath(paths.SOURCE_DIR)), 'tools', 'ffmpeg.exe'),
        os.path.join(paths.SOURCE_DIR, 'tools', 'ffmpeg.exe'),
        os.path.join(HERE, 'tools', 'ffmpeg.exe'),
    ]
    for c in cands:
        try:
            if c and os.path.isfile(c):
                return c
        except Exception:
            continue
    return shutil.which('ffmpeg') or ''


def _has_model_bin(d):
    try:
        if not d or not os.path.isdir(d):
            return False
        mp = os.path.join(d, 'model.bin')
        return os.path.isfile(mp) and os.path.getsize(mp) > 50 * 1024 * 1024 and bool(
            os.path.exists(os.path.splitdrive(os.path.abspath(d))[0] + os.sep)
            if os.path.splitdrive(os.path.abspath(d))[0] else True)
    except Exception:
        return False


def resolve_model_dir(manual=False):
    """模型目录：hw_policy 统一解析（含 active_model.json 多位置校验 + 无 CUDA 自动降级 Small），
    梯度策略模式（BM_ASR_TIER_ACTIVE=1）优先使用策略指定的 BM_ASR_MODEL_DIR，
    兜底 BM_ASR_MODEL_DIR / asr_setup.effective_model_dir()。"""
    try:
        if os.environ.get('BM_ASR_TIER_ACTIVE') == '1':
            tier_d = (os.environ.get('BM_ASR_MODEL_DIR') or '').strip()
            if _has_model_bin(tier_d):
                return tier_d
    except Exception:
        pass
    try:
        import hw_policy
        d = hw_policy.resolve_asr_model_dir(manual=bool(manual))
        if _has_model_bin(d):
            return d
    except Exception:
        pass
    env_d = (os.environ.get('BM_ASR_MODEL_DIR') or '').strip()
    if _has_model_bin(env_d):
        return env_d
    try:
        import asr_setup
        ed = asr_setup.effective_model_dir()
        if _has_model_bin(ed):
            return ed
    except Exception:
        pass
    return ''


def _setup_runtime_imports():
    """加载外置 faster-whisper 运行库（按当前解释器 ABI 挑选），返回 (np, WhisperModel, err_str)。"""
    try:
        import asr_worker
        asr_worker.setup_runtime_paths()
    except Exception:
        pass
    # 补充外置 pkgs_dir（仅当其 ctranslate2 pyd 与当前解释器 ABI 匹配时放到最前，防止 cp 版本串扰）
    try:
        import asr_setup
        pk = asr_setup.pkgs_dir()
        tag = 'cp%d%d' % sys.version_info[:2]
        ct_dir = os.path.join(pk, 'ctranslate2')
        if os.path.isdir(ct_dir) and any(fn.endswith('.pyd') and tag in fn for fn in os.listdir(ct_dir)):
            if pk in sys.path:
                sys.path.remove(pk)
            sys.path.insert(0, pk)
            for sub in ('', 'ctranslate2', 'av'):
                dp = os.path.join(pk, sub) if sub else pk
                if os.path.isdir(dp):
                    try:
                        os.add_dll_directory(dp)
                    except Exception:
                        pass
    except Exception:
        pass
    try:
        import numpy as np
        from faster_whisper import WhisperModel
        return np, WhisperModel, ''
    except Exception as e:
        return None, None, repr(e)


def _write_json(out_path, data):
    d = os.path.dirname(os.path.abspath(out_path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = '%s.tmp.%d' % (out_path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, out_path)


def _write_prog(prog_path, data):
    if not prog_path:
        return
    try:
        tmp = prog_path + '.tmp.%d' % os.getpid()
        with open(tmp, 'w', encoding='utf-8') as pf:
            json.dump(data, pf, ensure_ascii=False)
        os.replace(tmp, prog_path)
    except Exception:
        pass


def _rm_prog(prog_path):
    try:
        if prog_path and os.path.isfile(prog_path):
            os.remove(prog_path)
    except Exception:
        pass


def _fail(out_path, prog_path, err, code=''):
    _rm_prog(prog_path)
    payload = {'ok': False, 'error': str(err or '未知错误')[:400]}
    if code:
        payload['code'] = str(code)
    try:
        _write_json(out_path, payload)
    except Exception as e:
        sys.stderr.write('write out_path failed: %r\n' % e)
    return 0


def _transcribe_all(model, device, compute_type, beam_size, stage_name, prog_path, t0,
                    pcm, sr, total_s, full_mode, force_lang):
    """在独立局部变量中完整消费 transcribe 生成器（延迟到迭代阶段的 CUDA 异常也在此暴露）。"""
    lines = []
    all_chars = []
    langs = []
    rec_stage = stage_name or ('GPU识别歌词' if device == 'cuda' else '本机识别歌词')

    if full_mode:
        # W93-A 推进窗（用户方案）：不再按固定 120s 机械切分整段识别，
        # 而是每累计识别满 20 句就「截断」当前窗口，下一窗从当前窗口后半段（50%）继续，
        # 重叠区按时间去重；单窗最长 240s 限制喂给模型的上下文，避免长视频越到后面越差。
        # 环境变量可调：BM_ANCHOR_WIN_SEGS=0 关闭（回退旧固定 120s 切分）、
        # BM_ANCHOR_WIN_MAX_SEC 调单窗上限。
        try:
            win_segs = int(os.environ.get('BM_ANCHOR_WIN_SEGS') or 20)
        except Exception:
            win_segs = 20
        try:
            win_max = float(os.environ.get('BM_ANCHOR_WIN_MAX_SEC') or 240.0)
        except Exception:
            win_max = 240.0
        win_max = max(60.0, min(600.0, win_max)) if win_max > 0 else 0.0
        min_adv = 2.0        # 下一窗起点至少前进秒数，防止极短句窗口原地打转
        n_windows = 0
        cut_by_segs = 0

        def _write_prog_full(done_sec, n_lines, si, n_total):
            now_t = time.time()
            pct = min(99, max(5, int(min(total_s, done_sec) / max(1.0, total_s) * 98)))
            _write_prog(prog_path, {
                'stage': rec_stage, 'done_sec': round(min(total_s, done_sec), 1),
                'total_sec': round(total_s, 1), 'pct': pct,
                'slice': si, 'total_slices': n_total, 'lines': n_lines,
                'took_so_far': round(now_t - t0, 2), 'device': device, 'compute': compute_type,
                'beam_size': beam_size,
            })

        if win_segs > 0 and win_max > 0:
            est_slices = max(1, int((total_s + win_max / 2 - 1) // (win_max / 2)))
            _write_prog(prog_path, {
                'stage': rec_stage, 'done_sec': 0, 'total_sec': round(total_s, 1), 'pct': 4,
                'slice': 0, 'total_slices': est_slices, 'lines': 0,
                'took_so_far': round(time.time() - t0, 2), 'device': device, 'compute': compute_type,
                'beam_size': beam_size,
            })
            win_start = 0.0
            covered = 0.0        # 已合并片段的全局结束时间（重叠去重游标）
            last_done_sec = 0.0
            last_prog_t = 0.0
            while win_start < total_s - 0.5:
                win_end = min(total_s, win_start + win_max)
                i0 = int(win_start * sr)
                i1 = int(win_end * sr)
                if i1 - i0 < sr * 0.5:
                    break
                segs, info = model.transcribe(pcm[i0:i1], beam_size=beam_size, vad_filter=False,
                                              condition_on_previous_text=False, word_timestamps=True,
                                              language=force_lang)
                n_windows += 1
                lang = force_lang or getattr(info, 'language', '') or ''
                if lang:
                    langs.append(lang)
                off = win_start
                cnt = 0
                cut = None
                last_done = 0.0
                try:
                    for s in segs:
                        txt = (s.text or '').strip()
                        st = off + float(s.start)
                        et = off + max(float(s.end), float(s.start) + 0.3)
                        if covered > 0 and et <= covered + 0.4:
                            continue          # 完全落在上一窗重叠区（已识别过），不计句数不产出
                        if txt:
                            cnt += 1
                        for w in (getattr(s, 'words', None) or []):
                            wt = str(getattr(w, 'word', '') or '')
                            cs = [ch for ch in wt if re.match(r'[\w\u4e00-\u9fff\u3040-\u30ff]', ch)]
                            if not cs:
                                continue
                            ws = off + float(getattr(w, 'start', s.start) or s.start)
                            we = off + float(getattr(w, 'end', s.end) or s.end)
                            if we <= ws:
                                we = ws + 0.12 * len(cs)
                            if covered > 0 and ws < covered - 0.2:
                                continue      # 跨重叠区的重复字符丢掉，避免逐字时间轴重复
                            for ci, ch in enumerate(cs):
                                all_chars.append([ch.lower(),
                                                  round(ws + (we - ws) * ci / len(cs), 3),
                                                  round(ws + (we - ws) * (ci + 1) / len(cs), 3)])
                        if txt:
                            lines.append([round(st, 2), txt, round(et, 2)])
                            if et > covered:
                                covered = et
                        if cnt >= win_segs:
                            cut = et
                            break             # 满 20 句即截断：余下片段丢弃，下一窗从后半段继续
                        cur_done = et
                        now_t = time.time()
                        if cur_done > last_done + 0.05 or now_t - last_prog_t >= 0.8:
                            last_done = max(last_done, cur_done)
                            last_prog_t = now_t
                            _write_prog_full(max(covered, cur_done), len(lines), n_windows, est_slices)
                finally:
                    try:
                        _close = getattr(segs, 'close', None)
                        if _close:
                            _close()
                    except Exception:
                        pass
                last_done_sec = max(last_done_sec, min(win_end, cut if cut else win_end))
                last_prog_t = time.time()
                _write_prog_full(max(covered, last_done_sec), len(lines), n_windows, est_slices)
                hit = cut is not None
                if hit:
                    cut_by_segs += 1
                reached_end = win_end >= total_s - 0.5
                nxt = win_start + ((cut if cut else win_end) - win_start) / 2.0
                if nxt < win_start + min_adv:
                    nxt = win_start + min_adv
                if not hit and reached_end:
                    break                     # 已识别到音频末尾且未截断，结束
                win_start = nxt
            out_lines = [[x[0], x[1], x[2]] for x in lines]
            out_lines.sort(key=lambda x: x[0])
            all_chars.sort(key=lambda c: c[1])
            return {
                'lines': out_lines, 'chars': all_chars, 'langs': langs,
                'lang': (force_lang or (langs[0] if langs else '')), 'full': True,
                'window': {'segs': win_segs, 'max_sec': win_max,
                           'windows': n_windows, 'cut_by_segs': cut_by_segs},
            }

        slice_sec = 120.0
        n_slices = max(1, int((total_s + slice_sec - 1) // slice_sec))
        last_prog_t = 0.0
        last_done_sec = 0.0
        _write_prog(prog_path, {
            'stage': rec_stage, 'done_sec': 0, 'total_sec': round(total_s, 1), 'pct': 4,
            'slice': 0, 'total_slices': n_slices, 'lines': 0,
            'took_so_far': round(time.time() - t0, 2), 'device': device, 'compute': compute_type,
            'beam_size': beam_size,
        })
        for si in range(n_slices):
            i0 = int(si * slice_sec * sr)
            i1 = min(len(pcm), int(min(total_s, (si + 1) * slice_sec) * sr))
            if i1 - i0 < sr * 5:
                continue
            segs, info = model.transcribe(pcm[i0:i1], beam_size=beam_size, vad_filter=False,
                                         condition_on_previous_text=False, word_timestamps=True,
                                         language=force_lang)
            lang = force_lang or getattr(info, 'language', '') or ''
            if lang:
                langs.append(lang)
            off = i0 / float(sr)
            for s in segs:
                txt = (s.text or '').strip()
                st = round(off + float(s.start), 2)
                et = round(off + float(s.end), 2)
                for w in (getattr(s, 'words', None) or []):
                    wt = str(getattr(w, 'word', '') or '')
                    cs = [ch for ch in wt if re.match(r'[\w\u4e00-\u9fff\u3040-\u30ff]', ch)]
                    if not cs:
                        continue
                    ws = off + float(getattr(w, 'start', s.start) or s.start)
                    we = off + float(getattr(w, 'end', s.end) or s.end)
                    if we <= ws:
                        we = ws + 0.12 * len(cs)
                    for ci, ch in enumerate(cs):
                        all_chars.append([ch.lower(),
                                          round(ws + (we - ws) * ci / len(cs), 3),
                                          round(ws + (we - ws) * (ci + 1) / len(cs), 3)])
                if txt:
                    lines.append([st, txt, et])
                cur_done = min(i1 / float(sr), max(last_done_sec, off + float(s.end)))
                now_t = time.time()
                if cur_done > last_done_sec + 0.05 or now_t - last_prog_t >= 0.8:
                    last_done_sec = max(last_done_sec, cur_done)
                    last_prog_t = now_t
                    pct = min(99, max(5, int(last_done_sec / max(1.0, total_s) * 98)))
                    _write_prog(prog_path, {
                        'stage': rec_stage, 'done_sec': round(last_done_sec, 1),
                        'total_sec': round(total_s, 1), 'pct': pct,
                        'slice': si + 1, 'total_slices': n_slices, 'lines': len(lines),
                        'took_so_far': round(now_t - t0, 2),
                        'device': device, 'compute': compute_type, 'beam_size': beam_size,
                    })
            last_done_sec = max(last_done_sec, i1 / float(sr))
            last_prog_t = time.time()
            _write_prog(prog_path, {
                'stage': rec_stage, 'done_sec': round(min(total_s, last_done_sec), 1),
                'total_sec': round(total_s, 1),
                'pct': min(99, max(5, int(min(total_s, last_done_sec) / max(1.0, total_s) * 98))),
                'slice': si + 1, 'total_slices': n_slices, 'lines': len(lines),
                'took_so_far': round(time.time() - t0, 2), 'device': device, 'compute': compute_type,
                'beam_size': beam_size,
            })
        out_lines = [[x[0], x[1], x[2]] for x in lines]
        out_lines.sort(key=lambda x: x[0])
        all_chars.sort(key=lambda c: c[1])
        return {
            'lines': out_lines, 'chars': all_chars, 'langs': langs,
            'lang': (force_lang or (langs[0] if langs else '')), 'full': True,
        }

    _write_prog(prog_path, {
        'stage': rec_stage, 'done_sec': 0, 'total_sec': round(total_s, 1), 'pct': 5,
        'slice': 0, 'total_slices': 1, 'lines': 0,
        'took_so_far': round(time.time() - t0, 2), 'device': device, 'compute': compute_type,
        'beam_size': beam_size,
    })
    segs, info = model.transcribe(pcm, beam_size=beam_size, vad_filter=False,
                                 condition_on_previous_text=False, language=force_lang)
    last_done_sec = 0.0
    last_prog_t = 0.0
    for s in segs:
        txt = (s.text or '').strip()
        if txt:
            lines.append([round(float(s.start), 2), txt])
        cur_done = min(total_s, max(last_done_sec, float(s.end)))
        now_t = time.time()
        if cur_done > last_done_sec + 0.05 or now_t - last_prog_t >= 0.5:
            last_done_sec = cur_done
            last_prog_t = now_t
            pct = min(99, max(5, int(last_done_sec / max(1.0, total_s) * 95 + 4)))
            _write_prog(prog_path, {
                'stage': rec_stage, 'done_sec': round(last_done_sec, 1),
                'total_sec': round(total_s, 1), 'pct': pct,
                'slice': 0, 'total_slices': 1, 'lines': len(lines),
                'took_so_far': round(now_t - t0, 2), 'device': device, 'compute': compute_type,
                'beam_size': beam_size,
            })
    return {
        'lines': lines, 'chars': [], 'langs': [],
        'lang': (force_lang or getattr(info, 'language', '') or ''), 'full': False,
    }


def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else ''
    if not out_path:
        sys.stderr.write('asr_anchor: missing out_path argument\n')
        return 1
    prog_path = out_path + '.prog'
    _rm_prog(prog_path)
    t0 = time.time()
    try:
        if len(sys.argv) < 3:
            return _fail(out_path, prog_path, '参数不足', 'bad_args')
        src = sys.argv[2]
        try:
            max_sec = float(sys.argv[3]) if len(sys.argv) > 3 else 150.0
        except Exception:
            max_sec = 150.0
        is_local = (sys.argv[4] == '1') if len(sys.argv) > 4 else False
        full_mode = (sys.argv[5] == 'full') if len(sys.argv) > 5 else False
        force_lang = ''
        if len(sys.argv) > 6 and sys.argv[6]:
            force_lang = str(sys.argv[6]).strip()
        if not force_lang:
            force_lang = (os.environ.get('BM_ASR_LANG') or '').strip()
        if force_lang.lower() in ('auto', 'none', 'null', '0'):
            force_lang = ''
        force_lang = force_lang.lower() or None

        est_total = max_sec if max_sec and max_sec > 0 else 0.0
        _write_prog(prog_path, {
            'stage': '检查识别环境', 'done_sec': 0, 'total_sec': est_total, 'pct': 1,
            'slice': 0, 'total_slices': 0, 'lines': 0, 'took_so_far': 0.0,
            'device': '', 'compute': '',
        })

        np, WhisperModel, rt_err = _setup_runtime_imports()
        if np is None or WhisperModel is None:
            return _fail(out_path, prog_path,
                         '本地识别组件尚未安装或运行库加载失败，可在「✨ AI引擎」安装后使用（%s）' % (rt_err or '')[:160],
                         'runtime_missing')

        tier_active = (os.environ.get('BM_ASR_TIER_ACTIVE') == '1')
        manual_model = bool(force_lang) or (os.environ.get('BM_ASR_MANUAL_MODEL') == '1') or tier_active
        model_dir = resolve_model_dir(manual=manual_model)
        if not _has_model_bin(model_dir):
            return _fail(out_path, prog_path,
                         '本地识别模型尚未下载或文件不完整，可在「✨ AI引擎」安装后使用',
                         'model_missing')

        ff = find_ff()
        if not ff:
            return _fail(out_path, prog_path, 'no ffmpeg', 'ffmpeg_missing')
        _write_prog(prog_path, {
            'stage': '提取音频', 'done_sec': 0, 'total_sec': est_total, 'pct': 2,
            'slice': 0, 'total_slices': 0, 'lines': 0, 'took_so_far': round(time.time() - t0, 2),
            'device': '', 'compute': '',
        })
        headers = []
        if not is_local:
            headers = ['-headers', 'Referer: https://www.bilibili.com/\r\nUser-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36\r\n']
        cmd = [ff, '-nostdin', '-v', 'error'] + headers + ['-i', src]
        if max_sec and max_sec > 0:
            cmd += ['-t', str(int(max_sec))]
        cmd += ['-vn', '-ac', '1', '-ar', '16000', '-f', 's16le', 'pipe:1']
        try:
            ff_timeout = max(120, int(max_sec) + 90) if max_sec and max_sec > 0 else 900
            pr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=ff_timeout)
            raw = pr.stdout or b''
        except Exception as e:
            return _fail(out_path, prog_path, 'ffmpeg: %r' % e, 'ffmpeg_error')
        if len(raw) < 16000 * 20:
            return _fail(out_path, prog_path, 'audio too short', 'audio_short')
        pcm = np.frombuffer(raw[:len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        sr = 16000
        total_s = len(pcm) / float(sr)

        try:
            import hw_policy
            cpu_n = hw_policy.effective_cpu_count()
            has_cuda_hw = hw_policy.has_cuda()
        except Exception:
            cpu_n = os.cpu_count() or 4
            has_cuda_hw = True
        cpu_threads = min(8, max(2, int(cpu_n or 4) // 2))
        try:
            env_threads = int(os.environ.get('BM_ASR_CPU_THREADS') or 0)
            if 2 <= env_threads <= 32:
                cpu_threads = env_threads
        except Exception:
            pass
        prefer_dev = (os.environ.get('BM_ASR_DEVICE') or 'auto').lower()
        want_cuda = prefer_dev in ('auto', 'cuda', 'gpu') and bool(has_cuda_hw)
        if prefer_dev in ('cpu', 'none', 'off') and tier_active:
            want_cuda = False

        def _env_beam(default_b):
            try:
                b = int(os.environ.get('BM_ASR_BEAM') or 0)
                if 1 <= b <= 8:
                    return b
            except Exception:
                pass
            return int(default_b)

        def _gpu_ct_env():
            ct = str(os.environ.get('BM_ASR_COMPUTE') or 'float16').strip().lower()
            return ct if ct in ('float16', 'int8_float16', 'int8', 'float32') else 'float16'

        def _cpu_ct_env():
            ct = str(os.environ.get('BM_ASR_COMPUTE') or 'int8').strip().lower()
            return ct if ct in ('int8', 'float32') else 'int8'

        out_res = None
        used_device = 'cpu'
        used_ct = 'int8'
        used_beam = 1
        gpu_err = ''
        model = None

        if want_cuda:
            gpu_ct = _gpu_ct_env()
            gpu_beam = _env_beam(2 if full_mode else 1)
            _write_prog(prog_path, {
                'stage': '加载识别模型（GPU）', 'done_sec': 0, 'total_sec': round(total_s, 1), 'pct': 3,
                'slice': 0, 'total_slices': 0, 'lines': 0,
                'took_so_far': round(time.time() - t0, 2), 'device': 'cuda', 'compute': gpu_ct, 'beam_size': gpu_beam,
            })
            try:
                # 故障注入测试开关（仅用于验证 GPU->CPU 回退链路，正常用户环境不会设置）
                if os.environ.get('BM_ASR_SIM_GPU_FAIL') == '1':
                    raise RuntimeError('simulated GPU failure for fallback test (BM_ASR_SIM_GPU_FAIL=1)')
                import ctranslate2 as _ct2
                if int(_ct2.get_cuda_device_count() or 0) <= 0:
                    raise RuntimeError('CUDA device count is 0')
                model = WhisperModel(model_dir, device='cuda', compute_type=gpu_ct)
                out_res = _transcribe_all(model, 'cuda', gpu_ct, gpu_beam,
                                          'GPU识别歌词', prog_path, t0,
                                          pcm, sr, total_s, full_mode, force_lang)
                used_device, used_ct, used_beam = 'cuda', gpu_ct, gpu_beam
            except Exception as ge:
                gpu_err = repr(ge)[:280]
                sys.stderr.write('[asr_anchor] GPU 识别异常，回退 CPU int8：%s\n' % gpu_err)
                try:
                    del model
                except Exception:
                    pass
                model = None
                try:
                    import gc
                    gc.collect()
                except Exception:
                    pass
                out_res = None

        if out_res is None:
            # CPU 路径（含无卡直走 CPU、梯度 eco 档指定 CPU 与 GPU 异常回退）
            cpu_ct = _cpu_ct_env()
            cpu_beam = _env_beam(1)
            cpu_stage = 'GPU异常回退CPU识别' if gpu_err else '本机识别歌词'
            _write_prog(prog_path, {
                'stage': cpu_stage, 'done_sec': 0, 'total_sec': round(total_s, 1), 'pct': 4,
                'slice': 0, 'total_slices': 0, 'lines': 0,
                'took_so_far': round(time.time() - t0, 2), 'device': 'cpu', 'compute': cpu_ct, 'beam_size': cpu_beam,
            })
            try:
                model = WhisperModel(model_dir, device='cpu', compute_type=cpu_ct, cpu_threads=cpu_threads)
                out_res = _transcribe_all(model, 'cpu', cpu_ct, cpu_beam, cpu_stage, prog_path, t0,
                                          pcm, sr, total_s, full_mode, force_lang)
                used_device, used_ct, used_beam = 'cpu', cpu_ct, cpu_beam
            except Exception as ce:
                msg = repr(ce)[:260]
                if gpu_err:
                    msg = ('GPU异常(%s)后回退CPU仍失败(%s)' % (gpu_err[:110], msg))[:380]
                return _fail(out_path, prog_path, '识别失败：' + msg, 'transcribe_failed')

        model_dir_used = model_dir
        real_model_id = ''
        try:
            import hw_policy as _hwp_m
            real_model_id = str(_hwp_m._classify_model_id(model_dir_used, '') or '')
        except Exception:
            base_nm = os.path.basename(os.path.abspath(model_dir_used)).lower()
            real_model_id = ('turbo' if 'turbo' in base_nm else ('medium' if 'medium' in base_nm else 'small'))
        model_sig = ''
        try:
            import media_tier_policy as _mtp
            model_sig = _mtp.make_asr_sig(model_dir_used, real_model_id, used_device, used_ct, used_beam)
        except Exception:
            model_sig = (os.environ.get('BM_ASR_TIER_SIG') or '')
        payload = {
            'ok': True, 'lines': out_res['lines'],
            'lang': out_res.get('lang') or (force_lang or ''),
            'took': round(time.time() - t0, 2),
            'device': used_device, 'compute': used_ct,
            'beam_size': int(used_beam),
            'model_id': real_model_id,
            'model_sig': model_sig,
            'tier_sep': str(os.environ.get('BM_ASR_TIER_SEP') or 'mix'),
        }
        if full_mode:
            payload.update({
                'gmv_asr_v': 2, 'chars': out_res.get('chars') or [],
                'langs': out_res.get('langs') or [], 'dur': round(total_s, 2),
            })
            if out_res.get('window'):
                payload['window'] = out_res['window']
        if gpu_err:
            payload['gpu_fallback'] = True
            payload['gpu_error'] = gpu_err[:200]
        if tier_active:
            payload['tier_active'] = True
        if (os.environ.get('BM_ASR_TIER_ACTIVE') != '1'):
            try:
                import hw_policy
                info = hw_policy.effective_asr_model_info(manual=manual_model)
                if (info or {}).get('downgraded_for_cpu'):
                    payload['model_downgraded_for_cpu'] = True
            except Exception:
                pass
        payload['model_dir'] = model_dir_used
        _write_json(out_path, payload)
        _rm_prog(prog_path)
        return 0
    except Exception as e:
        return _fail(out_path, prog_path, 'asr_anchor 未预期异常：%r' % e, 'exception')


if __name__ == '__main__':
    sys.exit(main() or 0)
