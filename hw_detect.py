# -*- coding: utf-8 -*-
"""硬件与编解码自适应探测（仅依赖标准库 + 程序自带 ffmpeg）。

探测 CPU 核心/线程、独显/核显/虚拟显示器、内存容量，并实测 ffmpeg 的 d3d11va/dxva2/cuda 硬解码
在当前驱动上是否真的能跑通（跑不通自动回落软件解码），据此给出特效档位与解码方式推荐。
结果按硬件签名缓存到 config/hw_cache.json，硬件或驱动不变时启动秒读。
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time

import paths

_LOCK = threading.RLock()
_MEM_CACHE = {'key': '', 'info': None}

CREATE_NO_WINDOW = 0x08000000


def _ffmpeg_path():
    for p in (
        paths.resource_path('ffmpeg.exe'),
        os.path.join(os.path.dirname(os.path.abspath(paths.SOURCE_DIR)), 'tools', 'ffmpeg.exe'),
    ):
        if p and os.path.isfile(p):
            return p
    return shutil.which('ffmpeg') or ''


def _ps_exe():
    win = os.environ.get('SystemRoot') or r'C:\Windows'
    p = os.path.join(win, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    return p if os.path.isfile(p) else 'powershell.exe'


def _ps_cim_json(script):
    script = '$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; ' + script
    enc = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    try:
        r = subprocess.run([_ps_exe(), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', enc],
                           capture_output=True, encoding='utf-8', errors='replace', timeout=12, creationflags=CREATE_NO_WINDOW)
        txt = (r.stdout or '').strip()
        if not txt:
            return []
        v = json.loads(txt)
        return v if isinstance(v, list) else [v]
    except Exception:
        return []


def _is_virtual_gpu(name):
    n = (name or '').lower()
    return any(k in n for k in ('orayidd', 'iddsample', 'idd driver', 'usbmmidd', 'virtual display',
                               'vmware svga', 'basic render', 'citrix', 'parsec virtual'))


def _classify_gpu(name):
    n = (name or '').lower()
    if _is_virtual_gpu(name) or 'basic display adapter' in n:
        return 'virtual'
    if 'nvidia' in n or 'geforce' in n or 'rtx' in n or 'gtx' in n or 'quadro' in n:
        return 'dgpu_nvidia'
    if 'radeon rx' in n or 'radeon pro' in n or ('rx ' in n and 'amd' in n):
        return 'dgpu_amd'
    if 'radeon' in n and 'graphics' in n:
        return 'igpu_amd'
    if 'intel' in n and ('uhd' in n or 'iris' in n or 'arc' in n or 'hd graphics' in n):
        return 'igpu_intel'
    return 'other'


def _win32_display_gpus():
    """纯 Win32 EnumDisplayDevicesW 枚举显卡，毫秒级、零依赖、永不因 PATH/执行策略失败"""
    import ctypes
    from ctypes import wintypes

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('DeviceName', wintypes.WCHAR * 32),
                    ('DeviceString', wintypes.WCHAR * 128), ('StateFlags', wintypes.DWORD),
                    ('DeviceID', wintypes.WCHAR * 128), ('DeviceKey', wintypes.WCHAR * 128)]

    u32 = ctypes.windll.user32
    u32.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
    u32.EnumDisplayDevicesW.restype = wintypes.BOOL
    out = []
    dd = DISPLAY_DEVICEW()
    dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
    idx = 0
    while u32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
        name = (dd.DeviceString or '').strip()
        flags = int(dd.StateFlags)
        if name and not (flags & 0x8):  # 排除镜像驱动 mirror driver
            out.append((name, bool(flags & 1)))  # (名称, 是否活动显示适配器)
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        idx += 1
    # 活动适配器排前面
    out.sort(key=lambda x: (not x[1], x[0]))
    return [n for n, active in out]


def _probe_raw_hw():
    rows = _ps_cim_json(
        "$cpu = Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed; "
        "$gpu = Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,AdapterRAM; "
        "$cs = Get-CimInstance Win32_ComputerSystem | Select-Object TotalPhysicalMemory; "
        "ConvertTo-Json -InputObject @{cpu=$cpu;gpu=$gpu;cs=$cs} -Compress -Depth 4")
    raw = rows[0] if rows else {}
    cpu_list = raw.get('cpu') if isinstance(raw.get('cpu'), list) else ([raw.get('cpu')] if raw.get('cpu') else [])
    c0 = cpu_list[0] if cpu_list else {}
    gpu_list = raw.get('gpu') if isinstance(raw.get('gpu'), list) else ([raw.get('gpu')] if raw.get('gpu') else [])
    ram_gb = round(float((raw.get('cs') or {}).get('TotalPhysicalMemory') or 0) / (1024 ** 3), 1)

    # Win32 兜底：PowerShell 失败时直接从 Win32 拿核心线程、内存与显卡名
    import ctypes
    from ctypes import wintypes
    try:
        sys_info = wintypes.BYTE * 64
    except Exception:
        sys_info = None
    cores = int(c0.get('NumberOfCores') or 0) or max(2, (os.cpu_count() or 8) // 2)
    threads = int(c0.get('NumberOfLogicalProcessors') or 0) or (os.cpu_count() or 8)
    if not ram_gb:
        try:
            class MEMST(ctypes.Structure):
                _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD), ('ullTotalPhys', ctypes.c_ulonglong),
                            ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                            ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            ms = MEMST(); ms.dwLength = ctypes.sizeof(MEMST)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            ram_gb = round(ms.ullTotalPhys / (1024 ** 3), 1)
        except Exception:
            ram_gb = 16.0

    gpus = []
    seen_gpu = set()
    for g in gpu_list:
        nm = str(g.get('Name') or '').strip()
        if nm and nm.lower() not in seen_gpu:
            seen_gpu.add(nm.lower())
            gpus.append({'name': nm, 'kind': _classify_gpu(nm), 'driver': str(g.get('DriverVersion') or '')})
    for nm in _win32_display_gpus():
        # Win32 DeviceString 常带 ®/™ 后缀，做宽松去重
        key = nm.replace('®', '').replace('™', '').strip().lower()
        if key and not any(key in s.replace('®', '').replace('™', '') or s in key for s in seen_gpu):
            seen_gpu.add(key)
            gpus.append({'name': nm, 'kind': _classify_gpu(nm), 'driver': ''})

    return {
        'cpu_name': str(c0.get('Name') or '').strip() or os.environ.get('PROCESSOR_IDENTIFIER', '未知处理器'),
        'cpu_cores': cores, 'cpu_threads': threads, 'ram_gb': ram_gb, 'gpus': gpus,
    }


def _probe_ffmpeg_hwaccel():
    ff = _ffmpeg_path()
    out = {'ffmpeg_available': bool(ff), 'ffmpeg_hwaccels': [], 'hw_decode_ok': [], 'tested_hw': []}
    if not ff:
        out['decode_prefer'] = 'software'
        out['decode_backend'] = 'software'
        return out
    try:
        r = subprocess.run([ff, '-hide_banner', '-hwaccels'], capture_output=True, text=True, timeout=8,
                           creationflags=CREATE_NO_WINDOW)
        lines = (r.stdout or '').strip().splitlines()
        out['ffmpeg_hwaccels'] = [x.strip() for x in lines[1:] if x.strip() and not x.startswith('Hardware')]
    except Exception:
        pass

    # 生成 0.4 秒 160x120 微型测试视频，实测各硬解码器在驱动上能否真实跑通
    tiny = os.path.join(tempfile.gettempdir(), 'bm_hw_probe_%d.mp4' % os.getpid())
    try:
        subprocess.run([ff, '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x120:rate=10',
                        '-t', '0.4', '-c:v', 'libx264', '-preset', 'ultrafast', tiny],
                       capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW)
        if os.path.isfile(tiny):
            for hw in ('d3d11va', 'cuda', 'dxva2', 'qsv'):
                if hw not in out['ffmpeg_hwaccels']:
                    continue
                out['tested_hw'].append(hw)
                try:
                    rr = subprocess.run([ff, '-v', 'error', '-hwaccel', hw, '-i', tiny, '-f', 'null', '-'],
                                        capture_output=True, text=True, timeout=8, creationflags=CREATE_NO_WINDOW)
                    if rr.returncode == 0:
                        out['hw_decode_ok'].append(hw)
                except Exception:
                    pass
    finally:
        try:
            if os.path.isfile(tiny):
                os.remove(tiny)
        except Exception:
            pass
    return out


def _cache_path():
    return os.path.join(paths.dir('config'), 'hw_cache.json')


def get_info(force=False):
    with _LOCK:
        hw = _probe_raw_hw()
        gpu_names = '|'.join(sorted(g['name'] + ':' + g['driver'] for g in hw['gpus']))
        sig = '%s|%s|%s|%s' % (hw['cpu_name'], hw['cpu_threads'], gpu_names, hw['ram_gb'])
        if not force and _MEM_CACHE['key'] == sig and _MEM_CACHE['info']:
            return dict(_MEM_CACHE['info'])
        if not force:
            try:
                with open(_cache_path(), 'r', encoding='utf-8') as f:
                    cached = json.load(f)
                if cached.get('sig') == sig and isinstance(cached.get('info'), dict):
                    info = dict(cached['info'])
                    _MEM_CACHE.update(key=sig, info=info)
                    return info
            except Exception:
                pass

        ff_probe = _probe_ffmpeg_hwaccel()
        kinds = {g['kind'] for g in hw['gpus']}
        has_dgpu = any(k.startswith('dgpu_') for k in kinds)
        has_igpu = any(k.startswith('igpu_') for k in kinds)
        has_nvidia = 'dgpu_nvidia' in kinds
        has_basic_display = any('basic display adapter' in g['name'].lower() for g in hw['gpus'])

        hw_ok = ff_probe['hw_decode_ok']
        # 解码优先级：d3d11va 是 Windows 通用显卡驱动通道（N/A/I 三家通用），其次 cuda/dxva2
        decode_backend = 'software'
        for cand in ('d3d11va', 'cuda', 'dxva2'):
            if cand in hw_ok:
                decode_backend = cand
                break
        decode_prefer = 'hardware' if decode_backend != 'software' and not has_basic_display else 'software'
        if decode_prefer == 'software':
            decode_backend = 'software'

        # 特效档推荐：有真独显 → high；仅核显但 8 线程以上 → balanced；弱机/虚拟机/未装独显驱动 → eco
        if has_dgpu and hw['cpu_threads'] >= 12:
            fx_rec = 'high'
        elif has_dgpu or (has_igpu and hw['cpu_threads'] >= 8):
            fx_rec = 'balanced'
        else:
            fx_rec = 'eco'

        # AI 字幕线程默认智能省电：4~6 线程以下弱机只给 2 线程，高性能机默认也只给 4 线程避免后台抢前台
        asr_threads_auto = min(4, max(2, (hw['cpu_cores'] or 4) // 4))

        info = dict(hw)
        info.update(ff_probe)
        info.update({
            'has_dgpu': has_dgpu, 'has_igpu': has_igpu, 'has_nvidia': has_nvidia,
            'decode_prefer': decode_prefer, 'decode_backend': decode_backend,
            'fx_recommend': fx_rec, 'asr_threads_auto': asr_threads_auto,
            'browser_hw_note': '浏览器画面视频解码由系统 Edge/ANGLE 自动调度显卡硬解，驱动不支持时浏览器原生回退软解',
        })
        try:
            with open(_cache_path(), 'w', encoding='utf-8') as f:
                json.dump({'sig': sig, 'ts': time.time(), 'info': info}, f, ensure_ascii=False)
        except Exception:
            pass
        _MEM_CACHE.update(key=sig, info=info)
        return dict(info)


def effective_perf(force_hw=False):
    """返回合并了用户偏好与硬件能力的最终生效配置"""
    info = get_info(force=force_hw)
    cfg = paths.get_perf_cfg()

    fx_mode = cfg.get('fx_mode') or 'auto'
    fx_tier = info.get('fx_recommend') or 'balanced'
    if fx_mode in ('eco', 'balanced', 'high'):
        fx_tier = fx_mode

    dec_mode = cfg.get('decode_mode') or 'auto'
    hw_ok = info.get('hw_decode_ok') or []
    if dec_mode == 'sw':
        decode_backend, decode_mode_eff = 'software', 'software'
    elif dec_mode == 'hw':
        # 用户选硬件解码时仍检查实测结果，避免不支持的驱动上直接报错打不开
        backend = info.get('decode_backend') if info.get('decode_backend') != 'software' else (hw_ok[0] if hw_ok else '')
        decode_backend = backend or 'software'
        decode_mode_eff = 'hardware' if decode_backend != 'software' else 'software'
    else:
        decode_backend = info.get('decode_backend') if info.get('decode_prefer') != 'software' else 'software'
        decode_mode_eff = 'hardware' if decode_backend != 'software' else 'software'

    # 后台 AI 字幕负载档位
    asr_mode = cfg.get('asr_mode') or 'auto'
    max_threads = max(2, min(16, int(info.get('cpu_threads') or 8) // 4))
    if asr_mode == 'fast':
        asr_threads = max_threads
        asr_low_priority = False
    elif asr_mode == 'balanced':
        asr_threads = min(max_threads, max(4, info.get('asr_threads_auto') or 4))
        asr_low_priority = True
    else:
        asr_threads = int(info.get('asr_threads_auto') or 4)
        asr_low_priority = True
    # 显式数值覆盖优先
    if cfg.get('asr_threads_override'):
        try:
            asr_threads = max(1, min(int(info.get('cpu_threads') or 8), int(cfg['asr_threads_override'])))
        except Exception:
            pass

    try:
        max_minutes = float(cfg.get('asr_max_minutes') or 15)
    except Exception:
        max_minutes = 15.0
    max_minutes = max(1.0, min(120.0, max_minutes))

    return {
        'fx_mode': fx_mode, 'fx_tier': fx_tier,
        'decode_mode': dec_mode, 'decode_backend': decode_backend, 'decode_effective': decode_mode_eff,
        'asr_mode': asr_mode, 'asr_threads': asr_threads, 'asr_low_priority': asr_low_priority,
        'asr_max_minutes': max_minutes, 'asr_max_seconds': int(max_minutes * 60),
        'hw': info,
    }
