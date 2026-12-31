#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""算力任务性能统计：汇总系统 CPU/内存/GPU 负载与各模块正在进行的耗时任务进度。

公开接口：
  overview() -> {
    'ok': True, 'ts': float,
    'sys': {'cpu_pct', 'mem_used_mb', 'mem_total_mb', 'gpu_pct', 'gpu_mem_mb', 'gpu_name'},
    'tasks': [ {'kind', 'kind_name', 'key', 'name', 'stage', 'pct', 'elapsed', 'eta', 'extra', ...} ]
  }
"""
import ctypes
import json
import os
import re
import time
import threading
import subprocess

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

_LOCK = threading.RLock()
_PSUTIL = {'tried': False, 'mod': None}
_CPU_SAMPLE = {'ts': 0.0, 'cpu_pct': None, 'idle': 0, 'total': 0, 'init': False}
_GPU_CACHE = {'ts': 0.0, 'data': None}
_COMP_DONE_SEEN = {}   # compilation job key -> first seen done ts
_AI_DONE_SEEN = {}     # karaoke ai key -> first seen done ts


# ------------------------- 系统 CPU / 内存 / GPU -------------------------

def _get_psutil():
    if _PSUTIL['tried']:
        return _PSUTIL['mod']
    _PSUTIL['tried'] = True
    # 绝不把其它 Python ABI 的 site-packages 塞进主服务 sys.path（会导致 pyd ABI 冲突），
    # 只用当前解释器自身或项目 runtime_pkgs 中同 ABI 的 psutil。
    try:
        import sys
        try:
            import paths as _paths
            _pt_dir = _paths.resource_root()
        except Exception:
            _pt_dir = os.path.dirname(os.path.abspath(__file__))
        cands = [os.path.join(_pt_dir, 'runtime_pkgs')]
        try:
            import paths as _paths
            cands.append(os.path.join(_paths.dir('asr'), 'runtime_pkgs'))
        except Exception:
            pass
        for pkgs in cands:
            try:
                if pkgs and os.path.isdir(os.path.join(pkgs, 'psutil')) and pkgs not in sys.path:
                    sys.path.append(pkgs)
            except Exception:
                pass
        import psutil as _p
        _p.cpu_percent(interval=None)
        _PSUTIL['mod'] = _p
    except Exception:
        _PSUTIL['mod'] = None
    return _PSUTIL['mod']


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ('dwLength', ctypes.c_ulong),
        ('dwMemoryLoad', ctypes.c_ulong),
        ('ullTotalPhys', ctypes.c_ulonglong),
        ('ullAvailPhys', ctypes.c_ulonglong),
        ('ullTotalPageFile', ctypes.c_ulonglong),
        ('ullAvailPageFile', ctypes.c_ulonglong),
        ('ullTotalVirtual', ctypes.c_ulonglong),
        ('ullAvailVirtual', ctypes.c_ulonglong),
        ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
    ]


def _win_cpu_mem_fallback():
    cpu_pct = None
    mem_used = None
    mem_total = None
    try:
        k32 = ctypes.windll.kernel32
        k32.GetSystemTimes.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)] * 3
        k32.GetSystemTimes.restype = ctypes.c_int
        idle = ctypes.c_ulonglong(0)
        kernel = ctypes.c_ulonglong(0)
        user = ctypes.c_ulonglong(0)
        if k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            # kernel 包含 idle，因此总时间 = kernel + user，忙时 = 总时间 - idle
            tot_all = kernel.value + user.value
            busy = tot_all - idle.value
            now = time.time()
            s = _CPU_SAMPLE
            if not s['init']:
                time.sleep(0.12)
                idle2 = ctypes.c_ulonglong(0); kernel2 = ctypes.c_ulonglong(0); user2 = ctypes.c_ulonglong(0)
                if k32.GetSystemTimes(ctypes.byref(idle2), ctypes.byref(kernel2), ctypes.byref(user2)):
                    tot2 = kernel2.value + user2.value
                    if tot2 - tot_all > 0:
                        cpu_pct = max(0.0, min(100.0, ((tot2 - tot_all) - (idle2.value - idle.value)) * 100.0 / (tot2 - tot_all)))
                    tot_all, idle.value = tot2, idle2.value
            if s['init'] and (tot_all - s['total']) > 0 and cpu_pct is None:
                dt_all = tot_all - s['total']
                dt_idle = idle.value - s['idle']
                cpu_pct = max(0.0, min(100.0, (dt_all - dt_idle) * 100.0 / dt_all))
            if cpu_pct is None and s.get('cpu_pct') is not None and now - s.get('ts', 0) < 30:
                cpu_pct = s['cpu_pct']
            s.update({'ts': now, 'total': tot_all, 'idle': idle.value, 'init': True, 'cpu_pct': cpu_pct})
    except Exception:
        pass
    try:
        m = _MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            mem_total = m.ullTotalPhys / 1048576.0
            mem_used = (m.ullTotalPhys - m.ullAvailPhys) / 1048576.0
    except Exception:
        pass
    return cpu_pct, mem_used, mem_total


def _sys_cpu_mem():
    p = _get_psutil()
    if p is not None:
        try:
            cpu = float(p.cpu_percent(interval=None))
            vm = p.virtual_memory()
            return cpu, float(vm.used) / 1048576.0, float(vm.total) / 1048576.0
        except Exception:
            pass
    cpu, mu, mt = _win_cpu_mem_fallback()
    return cpu, mu, mt


def _sim_no_gpu():
    try:
        return (os.environ.get('BM_SIM_NO_GPU') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    except Exception:
        return False


def _has_nvidia_gpu():
    if _sim_no_gpu():
        return False
    try:
        import hw_policy
        return bool(hw_policy.has_nvidia())
    except Exception:
        pass
    # 回退：nvidia-smi 是否存在可用
    return bool(_nvidia_smi_exe())


def _nvidia_smi_exe():
    import shutil
    for c in (
        shutil.which('nvidia-smi'),
        os.path.join(os.environ.get('ProgramFiles') or r'C:\Program Files', 'NVIDIA Corporation', 'NVSMI', 'nvidia-smi.exe'),
        os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'System32', 'nvidia-smi.exe'),
    ):
        try:
            if c and os.path.isfile(c):
                return c
        except Exception:
            pass
    return ''


def _parse_gpu_num(s):
    try:
        t = str(s or '').strip().strip('[]').upper()
        if t in ('N/A', '', 'NA', 'NONE'):
            return None
        v = float(t)
        return v if v == v else None
    except Exception:
        return None


def _gpu_stats():
    sim = _sim_no_gpu()
    now = time.time()
    with _LOCK:
        if _GPU_CACHE['data'] is not None and now - _GPU_CACHE['ts'] < 2.0 and _GPU_CACHE.get('sim') == sim:
            return dict(_GPU_CACHE['data'])
    out = {'gpu_pct': None, 'gpu_mem_mb': None, 'gpu_name': ''}
    exe = _nvidia_smi_exe() if (not sim and _has_nvidia_gpu()) else ''
    if exe:
        try:
            r = subprocess.run(
                [exe, '--query-gpu=name,utilization.gpu,memory.used', '--format=csv,noheader,nounits'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4, creationflags=NO_WIN,
            )
            if r.returncode == 0 and r.stdout:
                line = r.stdout.decode('utf-8', 'replace').strip().splitlines()[0]
                parts = [x.strip() for x in line.split(',')]
                if len(parts) >= 3:
                    out['gpu_name'] = parts[0] or ''
                    out['gpu_pct'] = _parse_gpu_num(parts[1])
                    out['gpu_mem_mb'] = _parse_gpu_num(parts[2])
        except Exception:
            pass
    with _LOCK:
        _GPU_CACHE.update({'ts': now, 'data': dict(out), 'sim': sim})
    return out


# ------------------------- 各业务任务采集 -------------------------

def _f(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _eta_from(pct, elapsed):
    pct = _f(pct, 0)
    elapsed = _f(elapsed, 0)
    if 3.0 < pct < 99.0 and elapsed > 1.0:
        return max(1.0, elapsed * (100.0 - pct) / pct)
    return None


def _is_pathish_name(s):
    s = str(s or '').strip()
    if not s:
        return False
    low = s.lower()
    if ':\\' in s or s.startswith('\\\\') or '/' in s or '\\' in s:
        return True
    if low.endswith(('.json', '.prog', '.m4a', '.mp3', '.mp4', '.wav', '.flac', '.part', '.tmp')):
        return True
    if '.local_asr_run.' in low or '.langprobe_run.' in low or '.asr_chars.' in low:
        return True
    return False


def _clean_align_key(key):
    s = str(key or '').strip()
    m = re.search(r'(BV[0-9A-Za-z]{10}(?:[_#]p\d+)?)', s)
    if m:
        return m.group(1)
    if _is_pathish_name(s):
        return s[:40]
    return s.split('.')[0][:80]


def _lookup_song_title_local(key):
    """只从内存 / 本地缓存 / 本地 sqlite 查歌名，绝不发起网络请求或触发识别。"""
    import sys
    keys = []
    for k in (str(key or '').strip(), _clean_align_key(key)):
        if k and k not in keys:
            keys.append(k)
        m = re.search(r'(BV[0-9A-Za-z]{10})', k or '')
        if m and m.group(1) not in keys:
            keys.append(m.group(1))
    if not keys:
        return ''
    # 1) pre_gen 已同步的队列标题（内存）
    try:
        pg = sys.modules.get('pre_gen')
        tmap = getattr(pg, '_TITLES', None) if pg is not None else None
        if isinstance(tmap, dict):
            for k in keys:
                v = tmap.get(k)
                if v and isinstance(v, str) and not _is_pathish_name(v):
                    return v.strip()
    except Exception:
        pass
    # 2) 内存曲目表（cache_media._title_for_key_memory）
    try:
        import cache_media as _cm
        fn = getattr(_cm, '_title_for_key_memory', None)
        if callable(fn):
            for k in keys:
                v = fn(k)
                if v and isinstance(v, str) and not _is_pathish_name(v):
                    return v.strip()
    except Exception:
        pass
    # 3) 歌词缓存里的 match / title 字段（本地 JSON）
    try:
        import lyrics as _lyr
        for k in keys:
            c = _lyr._read_cache(k)
            if isinstance(c, dict):
                for fk in ('title', 'match'):
                    v = c.get(fk)
                    if v and isinstance(v, str) and not _is_pathish_name(v):
                        return v.strip()
    except Exception:
        pass
    # 4) 本地播放历史 sqlite（只读连接）
    try:
        import sqlite3
        import paths as _paths
        dbp = _paths.db_path()
        bv0 = None
        for k in keys:
            m = re.search(r'(BV[0-9A-Za-z]{10})', k)
            if m:
                bv0 = m.group(1)
                break
        if bv0 and dbp and os.path.isfile(dbp):
            con = sqlite3.connect('file:%s?mode=ro' % str(dbp).replace('\\', '/'), uri=True, timeout=0.5)
            try:
                row = con.execute('SELECT title FROM events WHERE bvid=? AND title IS NOT NULL ORDER BY ts DESC LIMIT 1',
                                  (bv0,)).fetchone()
                if row and row[0]:
                    t = str(row[0]).strip()
                    if t and not _is_pathish_name(t):
                        return t
            finally:
                con.close()
    except Exception:
        pass
    return ''


def _strip_path_to_label(s):
    """路径兜底：取文件名去扩展名；若还是临时缓存串则返回空让上层用中文兜底名。"""
    s = str(s or '').strip()
    base = os.path.basename(s.replace('\\', '/'))
    for ext in ('.json', '.prog', '.m4a', '.mp3', '.mp4', '.wav', '.flac'):
        if base.lower().endswith(ext):
            base = base[:-len(ext)]
            break
    base = re.sub(r'\.(local_asr_run|langprobe_run|anchor_asr|linewise_asr|asr_chars|asr)(\..*)?$', '', base, flags=re.I)
    base = re.sub(r'\.(json|wav|mp3)$', '', base, flags=re.I).strip()
    if not base or base.isdigit() or _is_pathish_name(base):
        return ''
    return base[:80]


def _readable_task_name(key, raw_name='', kind='align', fallback='本地曲目歌词识别'):
    raw_s = str(raw_name or '').strip()
    if raw_s and not _is_pathish_name(raw_s) and not re.match(r'^BV[0-9A-Za-z]{10}[._]', raw_s):
        return raw_s[:80]
    t = _lookup_song_title_local(key or raw_s)
    if t:
        return t[:80]
    lbl = _strip_path_to_label(raw_s or key)
    if lbl and not re.match(r'^BV[0-9A-Za-z]{10}', lbl):
        return lbl
    return fallback


def _mk_task(kind, kind_name, key, name, stage, pct, elapsed=None, eta=None, extra=None, state='running', **kw):
    pct = max(0.0, min(100.0, _f(pct, 0)))
    el = max(0.0, _f(elapsed, 0.0)) if elapsed is not None else None
    if eta is None and state == 'running' and el is not None:
        eta = _eta_from(pct, el)
    k_out = _clean_align_key(key) if kind in ('align', 'asr', 'lyric') else str(key or '')
    if _is_pathish_name(name) or ('.local_asr_run.' in str(name or '')) or ('.langprobe_run.' in str(name or '')):
        fb = '本地曲目歌词识别' if kind in ('align', 'asr', 'lyric') else '后台任务'
        n_out = _readable_task_name(key, name, kind, fallback=fb)
    else:
        n_out = str(name or k_out or '任务')[:80]
    st_out = str(stage or '')
    if ':\\' in st_out or st_out.lower().endswith(('.json', '.prog')):
        st_out = '歌词识别中' if kind in ('align', 'asr', 'lyric') else '处理中'
    t = {
        'kind': kind,
        'kind_name': kind_name,
        'key': str(k_out),
        'name': n_out,
        'stage': st_out,
        'pct': round(pct, 1),
        'elapsed': round(el, 1) if el is not None else None,
        'eta': round(eta, 1) if eta is not None else None,
        'state': state,
        'extra': extra if isinstance(extra, dict) else {},
    }
    for k, v in kw.items():
        t[k] = v
        if k in ('device', 'speed_mbps', 'downloaded_mb', 'total_mb'):
            t['extra'].setdefault(k, v)
    return t


def _collect_lyric_align(tasks, comp_running_keys):
    import lyrics as lyrmod
    seen_keys = set()

    # 1) 另一代理实现的 get_active_align_tasks()
    fn = getattr(lyrmod, 'get_active_align_tasks', None)
    if callable(fn):
        try:
            raw = fn() or []
            items = raw.values() if isinstance(raw, dict) else raw
            if isinstance(raw, dict) and not isinstance(items, list):
                # values 视图转成 (key, val) 便于补 key
                norm = []
                for k, v in raw.items():
                    if isinstance(v, dict):
                        vv = dict(v)
                        vv.setdefault('key', k)
                        norm.append(vv)
                items = norm
            for it in items:
                if not isinstance(it, dict):
                    continue
                st = str(it.get('state') or it.get('status') or 'running').lower()
                if st in ('done', 'error', 'idle', 'cancelled') and not it.get('active'):
                    continue
                k = str(it.get('key') or it.get('bvid') or it.get('id') or '')
                ck_disp = _clean_align_key(k)
                seen_keys.add(k)
                seen_keys.add(ck_disp)
                el = it.get('elapsed')
                if el is None and it.get('started'):
                    el = time.time() - _f(it.get('started'), time.time())
                nm_disp = _readable_task_name(ck_disp or k, it.get('title') or it.get('name') or '',
                                              'align', fallback='本地曲目歌词识别')
                tasks.append(_mk_task(
                    'align', '打轴识别', ck_disp,
                    nm_disp,
                    it.get('stage') or it.get('detail') or '歌词打轴中',
                    it.get('pct', it.get('percent', 0)),
                    elapsed=el, eta=it.get('eta'),
                    device=it.get('device') or ('GPU' if it.get('compute') == 'float16' else ''),
                    state='running',
                ))
        except Exception:
            pass

    # 2) 扫描 LYRIC_DIR 下最近 15 分钟内的 *.prog（排除串烧 GMV 的 prog，避免与 compilation 任务重复）
    ldir = getattr(lyrmod, 'LYRIC_DIR', None)
    if not ldir or not os.path.isdir(ldir):
        return
    now = time.time()
    try:
        names = os.listdir(ldir)
    except Exception:
        return
    for fn_name in names:
        if not fn_name.endswith('.prog'):
            continue
        # 串烧合成内部发起的整片人声识别已由 compilation 任务完整上报
        if '.gmv_asr' in fn_name:
            continue
        pp = os.path.join(ldir, fn_name)
        try:
            st = os.stat(pp)
        except OSError:
            continue
        mtime = st.st_mtime
        age = now - mtime
        if age > 900:
            continue
        out_json = pp[:-5]  # xxx.json.prog -> xxx.json
        stem = out_json[:-5] if out_json.endswith('.json') else out_json
        # 推出曲目 key（去掉 .anchor_asr / .linewise_asr / .asr / .gmv 等后缀）
        base_key = stem
        for suf in ('.anchor_asr', '.linewise_asr', '.asr_chars', '.asr'):
            if base_key.endswith(suf):
                base_key = base_key[:-len(suf)]
                break
        if base_key in comp_running_keys or base_key in seen_keys or stem in seen_keys:
            continue

        # 最终 json 已写出且 prog 已停止更新 → 孤儿 prog 跳过
        if age > 5:
            cand = [out_json]
            if base_key:
                for ext in ('.asr.json', '.asr_chars.json', '.linewise_asr.json', '.anchor_asr.json'):
                    cand.append(os.path.join(ldir, base_key + ext))
            done_found = False
            for cp in cand:
                try:
                    if os.path.isfile(cp) and os.path.getmtime(cp) >= mtime - 2:
                        done_found = True
                        break
                except OSError:
                    pass
            if done_found:
                continue
            # 长时间未刷新的 prog（>4 分钟）视为中断残留
            if age > 240:
                continue

        try:
            with open(pp, 'r', encoding='utf-8') as pf:
                d = json.load(pf)
            if not isinstance(d, dict):
                continue
        except Exception:
            continue

        pct = d.get('pct')
        if pct is None:
            tot = _f(d.get('total_sec'), 0)
            pct = (_f(d.get('done_sec'), 0) / tot * 100.0) if tot > 0 else 0
        stage = str(d.get('stage') or '语音识别中')
        tslices = int(_f(d.get('total_slices'), 0))
        sidx = int(_f(d.get('slice'), 0))
        if tslices > 1 and sidx > 0:
            stage = '%s · 片段 %d/%d' % (stage, min(sidx, tslices), tslices)
        dev_raw = str(d.get('device') or '').lower()
        dev = 'GPU' if dev_raw in ('cuda', 'gpu') else ('CPU' if dev_raw == 'cpu' else '')
        el = d.get('took_so_far')
        if el is None:
            el = max(0.0, age)
        key_disp = _clean_align_key(base_key or stem)
        if key_disp in seen_keys or base_key in seen_keys:
            continue
        seen_keys.add(base_key)
        seen_keys.add(stem)
        seen_keys.add(key_disp)
        name_disp = _readable_task_name(key_disp or base_key, '', 'align', fallback='本地曲目歌词识别')
        if '.langprobe' in stem.lower():
            stage_disp = '语种快速探测中' if not d.get('stage') else stage
            name_disp = '语种探测 · ' + name_disp
        else:
            stage_disp = stage
        tasks.append(_mk_task(
            'align', '打轴识别', key_disp, name_disp, stage_disp, pct,
            elapsed=el, device=dev,
            extra={'lines': d.get('lines'), 'compute': d.get('compute') or ''},
            state='running',
        ))


def _collect_compilation(tasks):
    try:
        import compilation
    except Exception:
        return
    jobs = getattr(compilation, '_JOBS', None)
    if not isinstance(jobs, dict):
        return
    lock = getattr(compilation, '_LOCK', None)
    now = time.time()
    with _LOCK:
        alive_keys = set()
        if lock is not None:
            try:
                with lock:
                    items = list(jobs.items())
            except Exception:
                items = []
        else:
            items = list(jobs.items())
        for k, j in items:
            if not isinstance(j, dict):
                continue
            st = str(j.get('state') or '')
            alive_keys.add(k)
            if st == 'running':
                _COMP_DONE_SEEN.pop(k, None)
                pct = j.get('pct', 0)
                el = max(0.0, now - _f(j.get('started'), now))
                name = j.get('title') or j.get('cur_name') or k
                stage = j.get('cur_name') or '串烧歌词合成中'
                extra = {}
                if j.get('total_seg'):
                    extra['seg'] = '%s/%s' % (j.get('done_seg', 0), j.get('total_seg'))
                tasks.append(_mk_task(
                    'comp', '串烧合成', k, name if name != k else ('串烧 ' + str(k)[:14]),
                    stage, pct, elapsed=el, state='running', extra=extra,
                ))
            elif st == 'done':
                first = _COMP_DONE_SEEN.get(k)
                if first is None:
                    _COMP_DONE_SEEN[k] = now
                    first = now
                if now - first <= 2.5:
                    el = max(0.0, _f(j.get('took'), first - _f(j.get('started'), first)))
                    tasks.append(_mk_task(
                        'comp', '串烧合成', k, '串烧 ' + str(k)[:14],
                        j.get('cur_name') or '串烧歌词已生成', 100,
                        elapsed=el, state='done',
                    ))
        for dk in list(_COMP_DONE_SEEN.keys()):
            if dk not in alive_keys:
                _COMP_DONE_SEEN.pop(dk, None)


def _collect_song_id(tasks):
    try:
        import song_id
    except Exception:
        return
    status_map = getattr(song_id, '_STATUS', None)
    active_states = getattr(song_id, 'ACTIVE_STATES', ('queued', 'extracting', 'recognizing', 'origin', 'lyrics'))
    items = []
    if isinstance(status_map, dict):
        try:
            items = list(status_map.items())
        except Exception:
            items = []
    now = time.time()
    rough_pct = {'queued': 5, 'extracting': 25, 'recognizing': 50, 'origin': 78, 'lyrics': 90}
    for k, st in items:
        if not isinstance(st, dict) or str(k).startswith('__'):
            continue
        state = st.get('state')
        if state not in active_states or st.get('skipped'):
            continue
        if state == 'queued' and now - _f(st.get('ts'), now) > 600:
            continue
        pct = st.get('pct')
        if pct is None:
            pct = rough_pct.get(state, 30)
        started = st.get('started') or st.get('ts') or now
        title = st.get('title') or st.get('song') or ''
        name = ('识曲 · ' + str(title)[:24]) if title else ('识曲 · ' + str(k)[:12])
        tasks.append(_mk_task(
            'songid', '听歌识曲', k, name,
            st.get('stage') or '识曲中', pct,
            elapsed=max(0.0, now - _f(started, now)),
            state='running',
        ))


def _collect_karaoke_ai(tasks):
    try:
        import karaoke
    except Exception:
        return
    fn = getattr(karaoke, 'get_ai_progress', None)
    if not callable(fn):
        return
    try:
        raw = fn()
    except Exception:
        return
    items = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                vv = dict(v)
                vv.setdefault('key', k)
                items.append(vv)
    elif isinstance(raw, list):
        items = [x for x in raw if isinstance(x, dict)]
    now = time.time()
    for d in items:
        st = str(d.get('state') or 'running')
        k = str(d.get('key') or '')
        started = _f(d.get('started'), now)
        el = d.get('elapsed')
        if el is None:
            el = max(0.0, now - started) if started else 0.0
        if st == 'running':
            _AI_DONE_SEEN.pop(k, None)
            tasks.append(_mk_task(
                'sep', 'AI 消音', k, d.get('title') or ('AI 消音 · ' + str(k)[:12]),
                d.get('stage') or 'AI 人声分离中', d.get('pct', 0),
                elapsed=el, device=d.get('device') or '', state='running',
            ))
        elif st == 'done':
            first = _AI_DONE_SEEN.get(k)
            if first is None:
                _AI_DONE_SEEN[k] = now
                first = now
            if now - first <= 3.0:
                tasks.append(_mk_task(
                    'sep', 'AI 消音', k, d.get('title') or ('AI 消音 · ' + str(k)[:12]),
                    'AI 人声分离完成', 100, elapsed=el, state='done',
                ))
    with _LOCK:
        for dk in list(_AI_DONE_SEEN.keys()):
            if now - _AI_DONE_SEEN[dk] > 4.0:
                _AI_DONE_SEEN.pop(dk, None)


def _collect_installs(tasks):
    try:
        import ai_packs
        raw = ai_packs.get_install_tasks() or []
    except Exception:
        raw = []
    for d in raw:
        if not isinstance(d, dict):
            continue
        st = str(d.get('state') or 'running')
        if st != 'running':
            continue
        pct = d.get('pct', 0)
        el = d.get('elapsed')
        if el is None and d.get('started'):
            el = max(0.0, time.time() - _f(d.get('started'), time.time()))
        sp = d.get('speed_mbps') or 0
        dmb = d.get('downloaded_mb') or 0
        tmb = d.get('total_mb') or 0
        eta = None
        if sp and sp > 0.05 and tmb and tmb > dmb:
            eta = (tmb - dmb) / sp
        stage = d.get('stage') or '安装中'
        if tmb and sp:
            stage = '%s · %.1f MB/s' % (stage, sp)
        tasks.append(_mk_task(
            'install', 'AI 安装', d.get('id') or 'pack', d.get('name') or 'AI 组件安装',
            stage, pct, elapsed=el, eta=eta, state='running',
            speed_mbps=round(sp, 2), downloaded_mb=round(dmb, 1), total_mb=round(tmb, 1),
        ))


def overview() -> dict:
    now = time.time()
    cpu, mu, mt = _sys_cpu_mem()
    gs = _gpu_stats()
    sys_info = {
        'cpu_pct': round(cpu, 1) if cpu is not None else None,
        'mem_used_mb': round(mu, 0) if mu is not None else None,
        'mem_total_mb': round(mt, 0) if mt is not None else None,
        'gpu_pct': gs.get('gpu_pct'),
        'gpu_mem_mb': gs.get('gpu_mem_mb'),
        'gpu_name': gs.get('gpu_name') or '',
    }

    tasks = []
    # 先读 compilation 运行中的 key，避免 lyrics 的 prog 与其重复计入
    comp_running = set()
    try:
        import compilation
        jobs = getattr(compilation, '_JOBS', {}) or {}
        for k, j in list(jobs.items()):
            if isinstance(j, dict) and j.get('state') == 'running':
                comp_running.add(k)
    except Exception:
        pass

    for fn in (
        lambda: _collect_lyric_align(tasks, comp_running),
        lambda: _collect_compilation(tasks),
        lambda: _collect_song_id(tasks),
        lambda: _collect_karaoke_ai(tasks),
        lambda: _collect_installs(tasks),
    ):
        try:
            fn()
        except Exception:
            pass

    return {
        'ok': True,
        'ts': now,
        'sys': sys_info,
        'tasks': tasks,
    }
