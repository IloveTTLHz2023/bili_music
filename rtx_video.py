# -*- coding: utf-8 -*-
"""NVIDIA 官方 RTX 视频增强（RTX 视频超分辨率 + RTX 视频 HDR / TrueHDR）读取与开启。

安全设计：
- status() 只用标准库 winreg 只读驱动自动同步的注册表值，秒回、不加载 DLL、不触发任何后台线程。
- enable_all() 通过一次性短寿命子进程调用 NVIDIA App 自带 NvCpl.dll 官方 NvCplApi 接口写入
  VSR=Auto(0x315=5) 与 TrueHDR 开关（0x316 结构体 dwords[1]=1），子进程写完用 os._exit(0) 退出，
  由系统回收 NvCplApiInit 常驻线程，绝不污染播放器主服务进程。
"""
import ctypes
import json
import os
import struct
import subprocess
import sys
import winreg

DISPLAY_CLASS = r'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
NVCPL_DLL = r'C:\Program Files\NVIDIA Corporation\NVIDIA App\NvCpl\NvCpl.dll'
SR_QUALITY_NAMES = {0: '关闭', 1: '1（低）', 2: '2（中）', 3: '3（高）', 4: '4（最高质量）', 5: 'Auto 自动'}


def _find_adapter_key():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DISPLAY_CLASS, 0, winreg.KEY_READ) as root:
            subkeys = []
            i = 0
            while True:
                try:
                    subkeys.append(winreg.EnumKey(root, i))
                    i += 1
                except OSError:
                    break
    except Exception:
        return None
    cands = []
    for sk in subkeys:
        if not (len(sk) == 4 and sk.isdigit()):
            continue
        path = DISPLAY_CLASS + '\\' + sk
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as k:
                mdev = ''
                desc = ''
                sr = None
                try: mdev = winreg.QueryValueEx(k, 'MatchingDeviceId')[0]
                except Exception: pass
                try: desc = winreg.QueryValueEx(k, 'DriverDesc')[0]
                except Exception: pass
                try: sr = winreg.QueryValueEx(k, '_User_Global_VAL_SuperResolution')[0]
                except Exception: pass
                if 'ven_10de' in (mdev or '').lower() and sr is not None:
                    cands.append((sk, desc, sr))
        except Exception:
            continue
    return cands[0] if cands else None


def status():
    ak = _find_adapter_key()
    if not ak:
        return {'ok': True, 'nvidia_present': False, 'supported': False}
    sk, desc, sr = ak
    vals = {}
    path = DISPLAY_CLASS + '\\' + sk
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as k:
            for n in ('_User_Global_VAL_SuperResolution', '_User_Global_VAL_SuperResolution_Auto',
                      '_User_Global_VAL_TrueHDR'):
                try:
                    vals[n] = int(winreg.QueryValueEx(k, n)[0])
                except Exception:
                    vals[n] = None
            for n in ('_User_SUB0_DFP1_VAL_TrueHDR_P', '_User_SUB0_DFP1_VAL_TrueHDR_M',
                      '_User_SUB0_DFP1_VAL_TrueHDR_S', '_User_SUB0_DFP1_VAL_TrueHDR_C'):
                try:
                    vals[n] = int(winreg.QueryValueEx(k, n)[0])
                except Exception:
                    vals[n] = None
    except Exception as e:
        return {'ok': False, 'error': str(e)[:120], 'nvidia_present': True}

    sr_q = vals.get('_User_Global_VAL_SuperResolution')
    th = vals.get('_User_Global_VAL_TrueHDR')
    return {
        'ok': True, 'nvidia_present': True, 'supported': True,
        'adapter_key': sk, 'driver_desc': desc,
        'sr_quality': sr_q,
        'sr_enabled': sr_q is not None and sr_q > 0,
        'sr_quality_label': SR_QUALITY_NAMES.get(sr_q, str(sr_q)),
        'sr_gpu_priority': vals.get('_User_Global_VAL_SuperResolution_Auto'),
        'truehdr_enabled': th is not None and th > 0,
        'th_peak': vals.get('_User_SUB0_DFP1_VAL_TrueHDR_P'),
        'th_mid': vals.get('_User_SUB0_DFP1_VAL_TrueHDR_M'),
        'th_sat': vals.get('_User_SUB0_DFP1_VAL_TrueHDR_S'),
        'th_contrast': vals.get('_User_SUB0_DFP1_VAL_TrueHDR_C'),
    }


def _worker_run():
    """在独立子进程内执行（只跑纯 ctypes 调用，不 import 主服务模块，不启动服务器）"""
    result = {'ok': False}
    try:
        if not os.path.isfile(NVCPL_DLL):
            result['error'] = '未找到 NVIDIA App 的 NvCpl.dll'
        else:
            k32 = ctypes.windll.kernel32
            k32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32]
            k32.LoadLibraryExW.restype = ctypes.c_void_p
            k32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            k32.GetProcAddress.restype = ctypes.c_void_p
            h = k32.LoadLibraryExW(NVCPL_DLL, None, 0x1100)  # LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | DEFAULT_DIRS
            CPL = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p)
            init = CPL(k32.GetProcAddress(h, b'NvCplApiInit'))
            get = CPL(k32.GetProcAddress(h, b'NvCplApiGetSetting'))
            st = CPL(k32.GetProcAddress(h, b'NvCplApiSetSetting'))
            result['init_rc'] = init(0, None, 0, None)

            # 1) VSR 超分设为 Auto=5（开启）
            target = ctypes.create_string_buffer(128)
            d_sr = ctypes.create_string_buffer(128)
            struct.pack_into('<I', d_sr, 0, 5)
            result['sr_write_rc'] = st(1, target, 0x315, d_sr)

            # 2) TrueHDR 开关：读 0x316 结构体（保留 P/M/S/C），置第 2 槽（dwords[1]）为 1
            d_th = ctypes.create_string_buffer(128)
            target2 = ctypes.create_string_buffer(128)
            rc_th_read = get(1, target2, 0x316, d_th)
            dwords = list(struct.unpack('<8I', d_th.raw[:32])) if rc_th_read == 0 else [1, 1, 0, 0, 650, 50, 100, 100]
            if dwords[4] == 0: dwords[4] = 650
            if dwords[5] == 0: dwords[5] = 50
            if dwords[6] == 0: dwords[6] = 100
            if dwords[7] == 0: dwords[7] = 100
            dwords[1] = 1
            d_wr = struct.pack('<8I', *dwords) + b'\x00' * (128 - 32)
            target3 = ctypes.create_string_buffer(128)
            result['th_write_rc'] = st(1, target3, 0x316, d_wr)
            result['ok'] = (result.get('sr_write_rc') == 0 and result.get('th_write_rc') == 0)
    except Exception as e:
        result['error'] = str(e)[:120]
    print('RTX_CTL_JSON:' + json.dumps(result), flush=True)
    os._exit(0)


def enable_all():
    try:
        if getattr(sys, 'frozen', False):
            cmd = [sys.executable, '--rtx-vsr-ctl']
        else:
            here = os.path.dirname(os.path.abspath(__file__))
            code = 'import sys; sys.path.insert(0, %r); import rtx_video; rtx_video._worker_run()' % here
            cmd = [sys.executable, '-c', code]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=25,
                           creationflags=0x08000000)
        line = next((l for l in r.stdout.splitlines() if l.startswith('RTX_CTL_JSON:')), '')
        res = json.loads(line.split(':', 1)[1]) if line else {'ok': False, 'error': '子进程未返回结果 rc=%s' % r.returncode}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:120]}
    import time
    time.sleep(0.4)
    st_now = status()
    res['status'] = st_now
    res['verified'] = bool(st_now.get('sr_enabled') and st_now.get('truehdr_enabled'))
    return res
