#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨硬件自适应与自动降级策略中枢（纯标准库，所有公开函数保证不抛异常）。

覆盖范围：
- NVIDIA / CUDA 可用性探测（支持 BM_SIM_NO_GPU=1 强制模拟无卡纯 CPU 环境）；
- CPU 核心数模拟（BM_SIM_CPU_CORES=<n>）与内存容量读取；
- 本地 ASR 运行库就绪检查（短 TTL 缓存，安装后可快速被识别）；
- active_model.json 多候选位置读取 + 盘符/model.bin 严格校验 + 无 CUDA 自动降级 Small；
- EXE 重入（--bm-asr-anchor）与源码模式 ABI 匹配 Python 解释器选择（cp311/cp313 pyd 标签匹配）；
- K 歌 AI 人声分离运行时探测摘要（workflow_summary 供 /api/hw/workflow 使用）。
"""
import os
import re
import sys
import json
import glob
import time
import shutil
import ctypes
import threading
import subprocess

NO_WIN = 0x08000000 if os.name == 'nt' else 0
MB50 = 50 * 1024 * 1024
BIG_MODEL_BYTES = 800 * 1024 * 1024

_LOCK = threading.RLock()
_CACHE = {}            # key -> (expire_ts, value)
_PY_VER_CACHE = {}     # exe -> (ts, cp_tag)
_PY_IMPORT_CACHE = {}  # (exe, pkgs) -> (ts, ok)

try:
    import paths as _paths
except Exception:
    _paths = None


# ---------------------------------------------------------------------------
# 基础工具与缓存
# ---------------------------------------------------------------------------
def _cache_get(key):
    with _LOCK:
        ent = _CACHE.get(key)
        if ent and time.time() < ent[0]:
            return True, ent[1]
    return False, None


def _cache_set(key, val, ttl):
    try:
        with _LOCK:
            _CACHE[key] = (time.time() + float(ttl), val)
    except Exception:
        pass
    return val


def _source_dir():
    try:
        if _paths is not None and getattr(_paths, 'SOURCE_DIR', ''):
            return str(_paths.SOURCE_DIR)
    except Exception:
        pass
    return os.path.dirname(os.path.abspath(__file__))


def _resource_dir():
    try:
        if _paths is not None and getattr(_paths, 'RESOURCE_DIR', ''):
            return str(_paths.RESOURCE_DIR)
    except Exception:
        pass
    return os.path.dirname(os.path.abspath(__file__))


def _is_frozen():
    try:
        if getattr(sys, 'frozen', False):
            return True
        return bool(_paths is not None and getattr(_paths, 'IS_FROZEN', False))
    except Exception:
        return bool(getattr(sys, 'frozen', False))


def _asr_data_dir():
    try:
        if _paths is not None:
            return str(_paths.dir('asr'))
    except Exception:
        pass
    return _source_dir()


def _clean_env():
    env = dict(os.environ)
    for k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE'):
        env.pop(k, None)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    return env


def _drive_ok(p):
    try:
        ap = os.path.abspath(str(p))
        drv = os.path.splitdrive(ap)[0]
        if drv:
            if drv.startswith('\\\\'):
                return os.path.exists(drv)
            return os.path.exists(drv.rstrip('\\/') + os.sep)
        return True
    except Exception:
        return False


def _norm_pythonw(py):
    try:
        p = str(py or '').strip()
        if not p:
            return p
        if p.lower().endswith('pythonw.exe'):
            cand = os.path.join(os.path.dirname(p), 'python.exe')
            if os.path.isfile(cand):
                return cand
        return p
    except Exception:
        return py


def _sim_no_gpu():
    try:
        return (os.environ.get('BM_SIM_NO_GPU') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    except Exception:
        return False


# ---------------------------------------------------------------------------
# GPU / CPU / 内存探测
# ---------------------------------------------------------------------------
def _win32_display_names():
    """毫秒级 Win32 EnumDisplayDevicesW 枚举显示适配器名称（无 PowerShell 开销）。"""
    out = []
    try:
        from ctypes import wintypes

        class DISPLAY_DEVICEW(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('DeviceName', wintypes.WCHAR * 32),
                        ('DeviceString', wintypes.WCHAR * 128), ('StateFlags', wintypes.DWORD),
                        ('DeviceID', wintypes.WCHAR * 128), ('DeviceKey', wintypes.WCHAR * 128)]

        u32 = ctypes.windll.user32
        u32.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
        u32.EnumDisplayDevicesW.restype = wintypes.BOOL
        idx = 0
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        while u32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
            nm = (dd.DeviceString or '').strip()
            flags = int(dd.StateFlags)
            if nm and not (flags & 0x8) and nm not in out:
                out.append(nm)
            idx += 1
            dd = DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(dd)
    except Exception:
        pass
    return out


def _nvidia_smi_path():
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


def _nvidia_smi_ok():
    try:
        exe = _nvidia_smi_path()
        if not exe:
            return False
        r = subprocess.run([exe, '--query-gpu=name', '--format=csv,noheader'],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3, creationflags=NO_WIN)
        return r.returncode == 0 and bool((r.stdout or b'').strip())
    except Exception:
        return False


def _gpu_base_info():
    """返回 {'has_nvidia': bool, 'gpu_names': [...], 'cpu_cores': int, 'ram_gb': float}，缓存 60 秒。"""
    sim = _sim_no_gpu()
    key = ('hw_base', bool(sim))
    hit, val = _cache_get(key)
    if hit:
        return dict(val)
    names = []
    has_nv = False
    cpu_c = 0
    ram = 0.0
    try:
        import hw_detect
        info = hw_detect.get_info(force=False) or {}
        gpus = info.get('gpus') or []
        for g in gpus:
            nm = str((g or {}).get('name') or '').strip()
            if nm and nm not in names:
                names.append(nm)
        has_nv = bool(info.get('has_nvidia')) or any(
            ('nvidia' in n.lower() or 'geforce' in n.lower() or 'quadro' in n.lower()) for n in names)
        cpu_c = int(info.get('cpu_cores') or info.get('cpu_threads') or 0)
        ram = float(info.get('ram_gb') or 0.0)
    except Exception:
        pass
    if not names:
        names = _win32_display_names()
    if not has_nv:
        has_nv = any(('nvidia' in n.lower() or 'geforce' in n.lower() or 'quadro' in n.lower()) for n in names)
    if not has_nv:
        has_nv = _nvidia_smi_ok()
    if not ram:
        try:
            class MEMST(ctypes.Structure):
                _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                            ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                            ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                            ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                            ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            ms = MEMST()
            ms.dwLength = ctypes.sizeof(ms)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            ram = round(ms.ullTotalPhys / (1024 ** 3), 1)
        except Exception:
            ram = 16.0
    info = {
        'has_nvidia': bool(has_nv and not sim),
        'gpu_names': names if not sim else [],
        'cpu_cores': int(cpu_c or max(2, (os.cpu_count() or 8) // 2)),
        'ram_gb': float(ram or 16.0),
    }
    return dict(_cache_set(key, info, 60))


def has_nvidia():
    """是否存在 NVIDIA 显卡（BM_SIM_NO_GPU=1 时强制 False）。"""
    try:
        if _sim_no_gpu():
            return False
        return bool(_gpu_base_info().get('has_nvidia'))
    except Exception:
        return False


def _query_cuda_count_via_subprocess():
    """在非主进程内调用 ctranslate2.get_cuda_device_count()，避免主服务常驻 CUDA 上下文占显存。"""
    py, pkgs = None, None
    try:
        py, pkgs = select_asr_python()
    except Exception:
        py, pkgs = None, None
    if not py or _is_frozen() and os.path.normcase(py) == os.path.normcase(sys.executable):
        return None
    if not pkgs:
        try:
            import asr_setup
            cand = asr_setup.pkgs_dir()
            if os.path.isdir(os.path.join(cand, 'ctranslate2')):
                pkgs = cand
        except Exception:
            pass
    code = ('import sys, os\n'
            'p = %r\n'
            'if p:\n'
            '    sys.path.insert(0, p)\n'
            '    for d in (p, os.path.join(p, "ctranslate2"), os.path.join(p, "av")):\n'
            '        if os.path.isdir(d):\n'
            '            try: os.add_dll_directory(d)\n'
            '            except Exception: pass\n'
            'import ctranslate2\n'
            'print("CUDA_CNT=", ctranslate2.get_cuda_device_count())\n') % (pkgs or '')
    try:
        r = subprocess.run([py, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=10, env=_clean_env(), creationflags=NO_WIN)
        if r.returncode == 0:
            m = re.search(rb'CUDA_CNT=\s*(\d+)', r.stdout or b'')
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None


def has_cuda():
    """当前是否有可用 CUDA 加速（无 N 卡 / 模拟无卡 / 驱动异常均返回 False）。"""
    try:
        sim = _sim_no_gpu()
        dev_env = (os.environ.get('BM_ASR_DEVICE') or '').strip().lower()
        if sim or dev_env in ('cpu', 'none', 'off', 'disable'):
            return False
        key = ('cuda', bool(sim), dev_env)
        hit, val = _cache_get(key)
        if hit:
            return bool(val)
        ok = False
        if has_nvidia():
            cnt = _query_cuda_count_via_subprocess()
            if cnt is not None:
                ok = (int(cnt) > 0)
            else:
                # 运行库尚未下载或外置解释器不可用时，以 NVIDIA 驱动 nvidia-smi 可用作为硬件能力兜底；
                # 真正推理若缺 cublas/cudnn，asr_anchor 内部还会完整回退 CPU。
                ok = _nvidia_smi_ok()
        return bool(_cache_set(key, bool(ok), 60))
    except Exception:
        return False


def gpu_summary():
    """返回显卡名称摘要字符串（供日志与前端展示）。"""
    try:
        info = _gpu_base_info()
        names = info.get('gpu_names') or []
        # 优先展示 NVIDIA 独显名称
        for n in names:
            nl = n.lower()
            if 'nvidia' in nl or 'geforce' in nl or 'quadro' in nl:
                return n
        if names:
            return names[0]
        if not info.get('has_nvidia'):
            return '无独立显卡（CPU/核显环境）'
        return 'NVIDIA GPU'
    except Exception:
        return '未知显卡'


def effective_cpu_count():
    """逻辑 CPU 数（支持 BM_SIM_CPU_CORES 模拟低核机器）。"""
    try:
        raw = (os.environ.get('BM_SIM_CPU_CORES') or '').strip()
        if raw:
            n = int(raw)
            if n > 0:
                return max(1, min(128, n))
        return int(os.cpu_count() or 4)
    except Exception:
        return 4


def ram_gb():
    try:
        return round(float(_gpu_base_info().get('ram_gb') or 16.0), 1)
    except Exception:
        return 16.0


# ---------------------------------------------------------------------------
# ASR 运行库与模型路径解析
# ---------------------------------------------------------------------------
def _pkgs_dir_has_runtime(d):
    try:
        return bool(d and os.path.isdir(os.path.join(d, 'faster_whisper'))
                    and os.path.isdir(os.path.join(d, 'ctranslate2')))
    except Exception:
        return False


def asr_runtime_ready():
    """本机 ASR 运行库（faster-whisper / ctranslate2）是否已部署。就绪缓存 30s，未就绪缓存 10s。"""
    try:
        env_pk = (os.environ.get('BM_ASR_PKGS_DIR') or '').strip()
        try:
            asr_d = _paths.dir('asr') if _paths is not None else ''
        except Exception:
            asr_d = ''
        key = ('asr_rt_ready', asr_d, env_pk, _source_dir(), _is_frozen())
        hit, val = _cache_get(key)
        if hit:
            return bool(val)
        ready = False
        try:
            import asr_setup
            pk = asr_setup.pkgs_dir()
            if asr_setup.external_pkgs_ready() or _pkgs_dir_has_runtime(pk):
                ready = True
            elif not _is_frozen() and asr_setup.legacy_runtime_python():
                ready = True
        except Exception:
            pass
        if not ready and env_pk and _pkgs_dir_has_runtime(env_pk):
            ready = True
        if not ready:
            # 源码开发目录下已有的 runtime_pkgs（跨数据目录隔离测试时也能识别）
            sd_pk = os.path.join(_source_dir(), 'runtime_pkgs')
            if not _is_frozen() and _pkgs_dir_has_runtime(sd_pk):
                ready = True
        return bool(_cache_set(key, bool(ready), 30 if ready else 10))
    except Exception:
        return False


def _model_bin_size(d):
    try:
        return os.path.getsize(os.path.join(d, 'model.bin'))
    except Exception:
        return 0


def _valid_model_dir(d):
    try:
        if not d or not isinstance(d, str):
            return False
        d = d.strip()
        if not d or not _drive_ok(d):
            return False
        if not os.path.isdir(d):
            return False
        return _model_bin_size(d) > MB50
    except Exception:
        return False


def _active_json_candidates():
    out = []
    try:
        if _paths is not None:
            out.append(os.path.join(_paths.dir('asr'), 'active_model.json'))
    except Exception:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    out.append(os.path.join(here, 'asr_models', 'active_model.json'))
    try:
        if _paths is not None:
            out.append(os.path.join(_paths.SOURCE_DIR, 'asr_models', 'active_model.json'))
    except Exception:
        pass
    uniq, seen = [], set()
    for p in out:
        if not p:
            continue
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen:
            seen.add(k)
            uniq.append(os.path.abspath(p))
    return uniq


def _classify_model_id(d, mid=''):
    s = (mid or '').strip().lower()
    mapping = {
        'whisper-small': 'small', 'faster-whisper-small': 'small',
        'whisper-turbo': 'turbo', 'whisper-large-v3-turbo': 'turbo', 'large-v3-turbo': 'turbo',
        'whisper-medium': 'medium', 'faster-whisper-medium': 'medium',
    }
    if s in mapping:
        s = mapping[s]
    if s in ('small', 'turbo', 'medium'):
        return s
    nd = (d or '').replace('\\', '/').lower()
    if 'turbo' in nd:
        return 'turbo'
    if 'medium' in nd:
        return 'medium'
    if 'small' in nd:
        return 'small'
    sz = _model_bin_size(d)
    return 'turbo' if sz > BIG_MODEL_BYTES else ('small' if sz > 0 else '')


def _read_active_model_valid():
    """按约定顺序读取第一个 dir 校验通过的 active_model.json，返回 (raw_id, dir, json_path)。"""
    for jp in _active_json_candidates():
        try:
            if not os.path.isfile(jp):
                continue
            with open(jp, 'r', encoding='utf-8') as f:
                aj = json.load(f)
            if not isinstance(aj, dict):
                continue
            raw_d = str(aj.get('dir') or '').strip()
            raw_id = str(aj.get('id') or '').strip().lower()
            if not raw_d:
                continue
            cands = []
            if os.path.isabs(raw_d):
                cands.append(os.path.normpath(raw_d))
            else:
                # 相对路径：依次按 JSON 所在目录、SOURCE_DIR、项目根目录解析
                cands.append(os.path.normpath(os.path.join(os.path.dirname(jp), raw_d)))
                cands.append(os.path.normpath(os.path.join(_source_dir(), raw_d)))
                cands.append(os.path.normpath(os.path.join(os.path.dirname(os.path.dirname(jp)), raw_d)))
            for cd in cands:
                if _valid_model_dir(cd):
                    return raw_id, cd, jp
        except Exception:
            continue
    return '', None, ''


def _small_model_candidates():
    cands = []
    try:
        if _paths is not None:
            ad = _paths.dir('asr')
            cands.append(os.path.join(ad, 'models', 'faster-whisper-small'))
            mroot = os.path.join(ad, 'models')
            if os.path.isdir(mroot):
                for sub in sorted(os.listdir(mroot)):
                    if 'small' in sub.lower():
                        cands.append(os.path.join(mroot, sub))
    except Exception:
        pass
    try:
        import asr_setup
        cands.append(asr_setup.model_dir())
        eff = asr_setup.effective_model_dir()
        if eff and ('small' in os.path.basename(eff).lower() or 0 < _model_bin_size(eff) <= BIG_MODEL_BYTES):
            cands.append(eff)
        for ld in asr_setup._legacy_model_dirs():
            cands.append(ld)
    except Exception:
        pass
    for root in (_source_dir(), os.path.join(_source_dir(), 'asr_models'), _resource_dir()):
        cands.append(os.path.join(root, 'asr_models', 'faster-whisper-small'))
        cands.append(os.path.join(root, 'faster-whisper-small'))
        try:
            ar = os.path.join(root, 'asr_models')
            if os.path.isdir(ar):
                for sub in sorted(os.listdir(ar)):
                    if 'small' in sub.lower():
                        cands.append(os.path.join(ar, sub))
        except Exception:
            pass
    return cands


def _find_small_model_dir():
    seen = set()
    for d in _small_model_candidates():
        try:
            if not d:
                continue
            k = os.path.normcase(os.path.abspath(d))
            if k in seen:
                continue
            seen.add(k)
            if _valid_model_dir(d) and _classify_model_id(d, 'small') == 'small' and _model_bin_size(d) <= BIG_MODEL_BYTES:
                return os.path.abspath(d)
        except Exception:
            continue
    return None


def effective_asr_model_info(manual=False):
    """返回当前生效的 ASR 模型信息：
    {'dir', 'id', 'downgraded_for_cpu', 'reason', 'selected_id', 'selected_dir'}。
    manual=False（自动兜底/探测）且无 CUDA 时，若选中的是大模型（turbo/medium 或 >800MB）自动切 Small。
    """
    res = {'dir': None, 'id': '', 'downgraded_for_cpu': False, 'reason': '',
           'selected_id': '', 'selected_dir': ''}
    try:
        cur_raw_id, cur_d, _jp = _read_active_model_valid()
        cur_id = _classify_model_id(cur_d, cur_raw_id) if cur_d else (cur_raw_id or '')
        res['selected_id'] = cur_id
        res['selected_dir'] = cur_d or ''

        # 显式环境变量 BM_ASR_MODEL_DIR 优先（仍需通过 model.bin 严格校验）
        env_d = (os.environ.get('BM_ASR_MODEL_DIR') or '').strip()
        if env_d and not _valid_model_dir(env_d):
            env_d = ''
        use_d = env_d or cur_d
        use_id = _classify_model_id(use_d, '' if env_d else cur_raw_id) if use_d else ''

        if use_d:
            sz = _model_bin_size(use_d)
            is_big = use_id in ('turbo', 'medium') or sz > BIG_MODEL_BYTES
            res.update({'dir': use_d, 'id': use_id or 'small'})
            if is_big and not manual and not has_cuda():
                sd = _find_small_model_dir()
                if sd:
                    res.update({
                        'dir': sd, 'id': 'small', 'downgraded_for_cpu': True,
                        'reason': '当前无独显（CUDA 不可用），CPU 模式自动使用轻量 Small 模型保证速度',
                    })
                else:
                    res['reason'] = '当前无独显（CUDA 不可用），未找到轻量 Small 模型，沿用现有模型并以 CPU int8 识别'
            elif not has_cuda():
                res['reason'] = '当前使用 CPU int8 模式进行本地识别'
            return res

        # active_model.json 全部无效或不存在：回退 asr_setup.effective_model_dir()
        try:
            import asr_setup
            ed = asr_setup.effective_model_dir()
        except Exception:
            ed = ''
        if ed and _valid_model_dir(ed):
            eid = _classify_model_id(ed)
            res.update({'dir': os.path.abspath(ed), 'id': eid or 'small', 'downgraded_for_cpu': False})
            if not res['selected_id']:
                res['selected_id'] = res['id']
            if res['selected_id'] and not res['selected_dir']:
                res['selected_dir'] = res['dir']
            res['reason'] = '已使用本地默认可用模型'
            return res
        res['reason'] = '本地识别模型尚未安装'
        return res
    except Exception as e:
        try:
            res['reason'] = '模型路径解析异常：%r' % e
        except Exception:
            pass
        return res


def resolve_asr_model_dir(manual=False):
    """返回当前应使用的模型目录（含 model.bin），未安装模型时返回 None。"""
    try:
        info = effective_asr_model_info(manual=bool(manual)) or {}
        d = info.get('dir')
        return d if (d and _valid_model_dir(d)) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Python 解释器 ABI 匹配与外置运行库联动
# ---------------------------------------------------------------------------
def _ct_ext_tags(d):
    tags = set()
    try:
        cdir = os.path.join(d, 'ctranslate2')
        for fn in os.listdir(cdir):
            m = re.search(r'\.(cp\d+)-[^.]+\.pyd$', fn)
            if m:
                tags.add(m.group(1))
    except Exception:
        pass
    return tags


def _numpy_ext_tags(d):
    tags = set()
    try:
        nd = os.path.join(d, 'numpy')
        if not os.path.isdir(nd):
            return tags
        scan_dirs = [nd]
        for sub in ('core', '_core'):
            sd = os.path.join(nd, sub)
            if os.path.isdir(sd):
                scan_dirs.append(sd)
        for sd in scan_dirs:
            for fn in os.listdir(sd):
                m = re.search(r'\.(cp\d+)-[^.]+\.pyd$', fn)
                if m:
                    tags.add(m.group(1))
        # 若扫描到 pyd 但无 cp 标签（如 numpy 1.26 的 cp311 命名在部分版本是 .cp311-...，上面已覆盖），保留空由 ct 决定
    except Exception:
        pass
    return tags


def _allowed_tags_for_pkgs(d):
    ct = _ct_ext_tags(d)
    np_t = _numpy_ext_tags(d)
    if ct and np_t:
        inter = ct & np_t
        return inter or ct
    return ct or np_t


def _candidate_interpreters():
    out = []
    if not _is_frozen() and sys.executable:
        out.append(_norm_pythonw(sys.executable))
    for p in (
        os.environ.get('BM_ASR_PY'),
    ):
        if p:
            out.append(p)
    home = os.path.expanduser('~')
    for pat in (
        os.path.join(home, '.pyenv', 'pyenv-win', 'versions', '*', 'python.exe'),
        os.path.join(os.environ.get('LOCALAPPDATA') or os.path.join(home, 'AppData', 'Local'),
                     'Programs', 'Python', 'Python3*', 'python.exe'),
    ):
        try:
            for p in sorted(glob.glob(pat), reverse=True):
                out.append(p)
        except Exception:
            pass
    for name in ('python', 'python3'):
        try:
            w = shutil.which(name)
            if w:
                out.append(_norm_pythonw(w))
        except Exception:
            pass
    uniq, seen = [], set()
    for p in out:
        try:
            if not p or not os.path.isfile(p):
                continue
            if _is_frozen() and os.path.normcase(p) == os.path.normcase(sys.executable):
                continue  # EXE 不能当通用 python -c 解释器用
            k = os.path.normcase(os.path.abspath(p))
            if k not in seen:
                seen.add(k)
                uniq.append(os.path.abspath(p))
        except Exception:
            continue
    return uniq


def _exe_cp_tag(exe):
    now = time.time()
    ent = _PY_VER_CACHE.get(exe)
    if ent and now - ent[0] < 300:
        return ent[1]
    tag = ''
    # 当前解释器可直接读 sys.version_info，无需起子进程
    try:
        if not _is_frozen() and os.path.normcase(exe) == os.path.normcase(os.path.abspath(_norm_pythonw(sys.executable))):
            tag = 'cp%d%d' % sys.version_info[:2]
    except Exception:
        pass
    if not tag:
        try:
            r = subprocess.run([exe, '--version'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=4, env=_clean_env(), creationflags=NO_WIN)
            txt = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
            m = re.search(r'Python\s+(\d+)\.(\d+)', txt)
            if m and r.returncode == 0:
                tag = 'cp%s%s' % (m.group(1), m.group(2))
        except Exception:
            tag = ''
    _PY_VER_CACHE[exe] = (now, tag)
    return tag


def _verify_py_with_pkgs(exe, pkgs):
    now = time.time()
    ck = (exe, pkgs)
    ent = _PY_IMPORT_CACHE.get(ck)
    if ent and now - ent[0] < 300:
        return bool(ent[1])
    code = (
        'import os, sys\n'
        'p = %r\n'
        'sys.path.insert(0, p)\n'
        'for d in (p, os.path.join(p, "ctranslate2"), os.path.join(p, "av")):\n'
        '    if os.path.isdir(d):\n'
        '        try: os.add_dll_directory(d)\n'
        '        except Exception: pass\n'
        'import ctranslate2, faster_whisper, numpy\n'
        'v = tuple(int(x) for x in ctranslate2.__version__.split(".")[:2])\n'
        'assert v >= (4, 0), ctranslate2.__version__\n'
        'print("BM_ASR_PY_OK")\n'
    ) % pkgs
    ok = False
    try:
        r = subprocess.run([exe, '-c', code], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=35, env=_clean_env(), creationflags=NO_WIN)
        ok = (r.returncode == 0 and b'BM_ASR_PY_OK' in (r.stdout or b''))
    except Exception:
        ok = False
    _PY_IMPORT_CACHE[ck] = (now, ok)
    return ok


def _asr_pkgs_candidates():
    out = []
    env_p = (os.environ.get('BM_ASR_PKGS_DIR') or '').strip()
    if env_p:
        out.append(env_p)
    try:
        import asr_setup
        out.append(asr_setup.pkgs_dir())
    except Exception:
        pass
    sd = _source_dir()
    out.append(os.path.join(sd, 'runtime_pkgs'))
    out.append(os.path.join(sd, '_asrpkgs'))
    uniq, seen = [], set()
    for d in out:
        try:
            if not d:
                continue
            k = os.path.normcase(os.path.abspath(d))
            if k not in seen:
                seen.add(k)
                uniq.append(os.path.abspath(d))
        except Exception:
            continue
    return uniq


def select_asr_python():
    """返回 (python_exe, pkgs_dir_or_None)：挑选与 faster-whisper 二进制 pyd ABI(cp311/cp313) 匹配的解释器。"""
    try:
        cands_pk = _asr_pkgs_candidates()
        sig = tuple((p, _safe_mtime(p)) for p in cands_pk)
        key = ('sel_asr_py', sig, os.environ.get('BM_ASR_PY') or '', sys.executable, _is_frozen())
        hit, val = _cache_get(key)
        if hit:
            return tuple(val)

        interpreters = None
        for pk in cands_pk:
            if not _pkgs_dir_has_runtime(pk):
                continue
            tags = _allowed_tags_for_pkgs(pk)
            if not tags:
                continue
            if interpreters is None:
                interpreters = _candidate_interpreters()
            # 当前解释器若 ABI 匹配优先用，减少子进程版本探测开销
            ordered = list(interpreters)
            cur_tag = 'cp%d%d' % sys.version_info[:2]
            if not _is_frozen() and cur_tag in tags:
                cur_py = _norm_pythonw(sys.executable)
                ordered = [cur_py] + [p for p in ordered if os.path.normcase(p) != os.path.normcase(cur_py)]
            for exe in ordered:
                if _exe_cp_tag(exe) in tags and _verify_py_with_pkgs(exe, pk):
                    return tuple(_cache_set(key, (exe, pk), 300))

        # 回退 1：asr_setup 旧的 legacy_runtime_python（已验证过能 import faster-whisper）
        try:
            import asr_setup
            lp = asr_setup.legacy_runtime_python()
            if lp and os.path.isfile(lp):
                return tuple(_cache_set(key, (lp, None), 300))
        except Exception:
            pass

        # 回退 2：当前 Python（非 frozen 时让子进程 asr_worker.setup_runtime_paths 自行兜底）
        if not _is_frozen():
            py = _norm_pythonw(sys.executable or 'python')
            return tuple(_cache_set(key, (py, None), 60))
        return ('', None)
    except Exception:
        try:
            if not _is_frozen():
                return _norm_pythonw(sys.executable or 'python'), None
        except Exception:
            pass
        return '', None


def _safe_mtime(p):
    try:
        return os.path.getmtime(p)
    except Exception:
        return 0.0


def asr_subprocess_env():
    """构造 ASR 子进程环境变量：干净 PYTHONPATH、UTF-8、正确 BM_DATA_ROOT 与匹配 ABI 的 BM_ASR_PKGS_DIR。"""
    env = _clean_env()
    try:
        if _paths is not None:
            env['BM_DATA_ROOT'] = _paths.root_dir()
            env['BM_ASR_DIR'] = _paths.dir('asr')
            env['BM_LYRICS_DIR'] = _paths.dir('lyrics')
        py, pk = select_asr_python()
        if pk:
            env['BM_ASR_PKGS_DIR'] = pk
    except Exception:
        pass
    return env


def build_asr_anchor_cmd(out, src, max_sec, is_local, full, lang=''):
    """构造 asr_anchor 子进程命令：
    - EXE（frozen）：[sys.executable, '--bm-asr-anchor', out, src, max_sec, is_local, 'full'|'std', lang]
    - 源码：[匹配 ABI 的 python.exe, 真实磁盘上的 asr_anchor.py, ...]
    """
    if max_sec is None or max_sec == '':
        ms = '0'
    else:
        try:
            mf = float(max_sec)
            ms = str(int(mf)) if mf.is_integer() else str(mf)
        except Exception:
            ms = str(max_sec)
    tail = [str(out), str(src), ms, '1' if is_local else '0', 'full' if full else 'std', str(lang or '')]
    if _is_frozen():
        return [sys.executable, '--bm-asr-anchor'] + tail
    script = ''
    for sp in (
        os.path.join(_source_dir(), 'asr_anchor.py'),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'asr_anchor.py'),
    ):
        if os.path.isfile(sp):
            script = sp
            break
    if not script:
        script = os.path.join(_source_dir(), 'asr_anchor.py')
    py, _pk = select_asr_python()
    if not py:
        py = _norm_pythonw(sys.executable or 'python')
    return [py, script] + tail


# ---------------------------------------------------------------------------
# 汇总给前端的硬件与工作流降级状态
# ---------------------------------------------------------------------------
def workflow_summary():
    """供 GET /api/hw/workflow 返回完整硬件与自动降级状态，永不抛异常。"""
    out = {
        'ok': True, 'gpu_name': '', 'has_nvidia': False, 'has_cuda': False,
        'cpu_cores': 4, 'ram_gb': 16.0, 'asr_runtime_ready': False,
        'asr_model_current_id': '', 'asr_model_effective_id': '',
        'asr_downgraded_for_cpu': False, 'ai_sep_ready': False, 'ai_sep_note': '',
    }
    try:
        out['gpu_name'] = gpu_summary()
        out['has_nvidia'] = bool(has_nvidia())
        out['has_cuda'] = bool(has_cuda())
        out['cpu_cores'] = int(effective_cpu_count())
        out['ram_gb'] = float(ram_gb())
        out['asr_runtime_ready'] = bool(asr_runtime_ready())
    except Exception:
        pass
    try:
        info = effective_asr_model_info(manual=False) or {}
        cur_info = effective_asr_model_info(manual=True) or {}
        out['asr_model_current_id'] = str(info.get('selected_id') or cur_info.get('id') or '')
        out['asr_model_effective_id'] = str(info.get('id') or '')
        out['asr_downgraded_for_cpu'] = bool(info.get('downgraded_for_cpu'))
        out['asr_model_effective_dir'] = info.get('dir') or ''
        out['asr_note'] = info.get('reason') or ''
    except Exception:
        pass
    try:
        ai_sep_ready = False
        note = ''
        try:
            import ai_packs
        except Exception:
            ai_packs = None
        if ai_packs is not None:
            gr = getattr(ai_packs, 'get_sep_runtime', None)
            if callable(gr):
                try:
                    rt = gr() or {}
                    if isinstance(rt, dict):
                        ai_sep_ready = bool(rt.get('ready'))
                        mode = rt.get('mode') or ''
                        dev = rt.get('device') or ''
                        if ai_sep_ready:
                            note = 'AI 人声分离已就绪（%s / %s）' % (mode or 'runtime', dev or 'auto')
                        else:
                            note = str(rt.get('error') or 'AI 人声分离尚未安装')
                except Exception as e:
                    note = 'AI 分离运行时检测异常：%s' % str(e)[:60]
            if not ai_sep_ready:
                try:
                    if ai_packs.sep_backend_ready() and ai_packs.get_active_sep():
                        ai_sep_ready = True
                        note = note or '本机分离环境已就绪'
                except Exception:
                    pass
        if not ai_sep_ready:
            note = note or 'AI 人声分离未部署，K 歌将自动回退 B 站原版伴奏或本地算法消音'
        out['ai_sep_ready'] = bool(ai_sep_ready)
        out['ai_sep_note'] = str(note or '')[:160]
    except Exception as e:
        out['ai_sep_ready'] = False
        out['ai_sep_note'] = 'AI 分离状态不可用：%s' % str(e)[:60]
    return out
