# -*- coding: utf-8 -*-
"""1080P → 4K(3840×2160) 超分与硬件跑分测试（后端 ffmpeg 实测 + 4K 画质对比图）。

只实测、不硬编结果；当前 ffmpeg 构建或驱动不支持的滤镜安全跳过并在表格中如实说明，
保证在任何配置和驱动的 Windows 电脑上都不会因为测试而报错崩溃。
"""
import atexit
import glob
import os
import subprocess
import threading
import time

import paths
import hw_detect

_LOCK = threading.RLock()
_JOB = {'running': False, 'pct': 0, 'stage': '', 'done': False, 'error': '', 'items': [], 'gpu_info': None, 'ts': 0}
_JPG = {'bytes': b'', 'ts': 0}
_FILTERS_CACHE = {'ts': 0, 'set': set()}

CREATE_NO_WINDOW = 0x08000000


def _ff():
    return hw_detect._ffmpeg_path()


def _available_filters(ff):
    if time.time() - _FILTERS_CACHE['ts'] < 600 and _FILTERS_CACHE['set']:
        return _FILTERS_CACHE['set']
    try:
        r = subprocess.run([ff, '-hide_banner', '-filters'], capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW)
        txt = r.stdout.decode('utf-8', 'replace')
        s = set()
        for ln in txt.splitlines():
            parts = ln.split()
            if len(parts) >= 2 and parts[0].startswith('.'):
                s.add(parts[1])
        _FILTERS_CACHE.update(ts=time.time(), set=s)
        return s
    except Exception:
        return set()


_VID_PATH = os.path.join(os.environ.get('TEMP', '.'), 'bm_sr_bench_1080p_src.mp4')


def _cleanup_temp_video():
    try:
        if os.path.isfile(_VID_PATH):
            os.remove(_VID_PATH)
    except Exception:
        pass


atexit.register(_cleanup_temp_video)


def ensure_test_video():
    """生成 6 秒 1080p 测试视频（含细密边缘/文字/纹理，专用于在 4K 屏上检验超分锐度）"""
    if os.path.isfile(_VID_PATH) and os.path.getsize(_VID_PATH) > 500000:
        return _VID_PATH
    ff = _ff()
    if not ff:
        return ''
    try:
        subprocess.run([ff, '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=30',
                        '-t', '6', '-c:v', 'libx264', '-preset', 'slow', '-crf', '16', '-pix_fmt', 'yuv420p',
                        '-movflags', '+faststart', _VID_PATH],
                       capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        if os.path.isfile(_VID_PATH):
            return _VID_PATH
    except Exception:
        pass
    return ''


def get_test_video_path():
    return ensure_test_video()


def detect_nvidia_dlss_stack():
    """如实扫描本机 NVIDIA 驱动版本、DLSS / NGX / RTX VSR / DLISR 组件存在情况与版本"""
    info = {'driver_version': '', 'compute_cap': '', 'dlls': [], 'has_dlss_sr_model': False,
            'has_vsr_component': False, 'has_dlisr': False, 'nvidia_app_path': ''}
    smi = r'C:\Windows\System32\nvidia-smi.exe'
    if not os.path.isfile(smi):
        import shutil
        smi = shutil.which('nvidia-smi') or ''
    if smi:
        try:
            r = subprocess.run([smi, '--query-gpu=name,driver_version,compute_cap', '--format=csv,noheader'],
                               capture_output=True, text=True, timeout=6)
            if r.returncode == 0 and r.stdout.strip():
                parts = [x.strip() for x in r.stdout.strip().splitlines()[0].split(',')]
                if len(parts) >= 3:
                    info['gpu_name'], info['driver_version'], info['compute_cap'] = parts[0], parts[1], parts[2]
        except Exception:
            pass
    cands = []
    drv = r'C:\Windows\System32\DriverStore\FileRepository'
    for pat in ('nv_disp*/nvngx*.dll', 'nv_disp*/_nvngx*.dll', 'nv_disp*/nvsvsr.dll', 'nv_disp*/nvvitvsr.dll'):
        cands.extend(glob.glob(os.path.join(drv, pat)))
    cands.extend(glob.glob(r'C:\Program Files\NVIDIA Corporation\NVIDIA app\**\*dlisr*.dll', recursive=True))
    # 检查是否有游戏目录自带的 DLSS 超分本体模型 nvngx_dlss.dll（NVIDIA 目录与常见盘根目录一级 Steam 库浅层）
    for base in (r'C:\Program Files\NVIDIA Corporation', r'C:\Program Files (x86)\NVIDIA Corporation'):
        for b, dirs, files in os.walk(base):
            if b[len(base):].count(os.sep) > 5:
                dirs[:] = []
                continue
            for fn in files:
                if fn.lower() == 'nvngx_dlss.dll':
                    cands.append(os.path.join(b, fn))
    seen = set()
    out = []
    for p in cands:
        if p.lower() in seen or not os.path.isfile(p):
            continue
        seen.add(p.lower())
        fn = os.path.basename(p).lower()
        ver = ''
        try:
            import ctypes
            from ctypes import wintypes
            size = wintypes.DWORD()
            ver_dll = ctypes.windll.version.GetFileVersionInfoSizeW(p, ctypes.byref(size))
            if ver_dll and size.value:
                buf = ctypes.create_string_buffer(size.value)
                ctypes.windll.version.GetFileVersionInfoW(p, 0, size.value, buf)
                u = ctypes.c_void_p(); ln = wintypes.UINT()
                for k, fmt in (('\\', u'\\'), (r'\StringFileInfo\040904b0\ProductVersion', 'x'), (r'\StringFileInfo\080404b0\ProductVersion', 'y')):
                    if fmt in ('x', 'y'):
                        if ctypes.windll.version.VerQueryValueW(buf, k, ctypes.byref(u), ctypes.byref(ln)) and ln.value:
                            ver = ctypes.wstring_at(u.value, ln.value).strip('\x00')
                            if ver: break
        except Exception:
            pass
        if fn == 'nvngx_dlss.dll':
            info['has_dlss_sr_model'] = True
        if fn in ('nvsvsr.dll', 'nvvitvsr.dll'):
            info['has_vsr_component'] = True
        if 'dlisr' in fn:
            info['has_dlisr'] = True
        out.append({'name': os.path.basename(p), 'path': p, 'ver': ver, 'mb': round(os.path.getsize(p) / 1048576.0, 1)})
    info['dlls'] = out
    nvapp = r'C:\Program Files\NVIDIA Corporation\NVIDIA app\CEF\NVIDIA app.exe'
    if os.path.isfile(nvapp):
        info['nvidia_app_path'] = nvapp
    else:
        alt = r'C:\Program Files\NVIDIA Corporation\NVIDIA app\NVIDIA app.exe'
        if os.path.isfile(alt):
            info['nvidia_app_path'] = alt
    return info


def open_nvidia_app():
    nv = (detect_nvidia_dlss_stack() or {}).get('nvidia_app_path') or ''
    try:
        if nv and os.path.isfile(nv):
            os.startfile(nv)
            return {'ok': True, 'opened': 'nvidia_app'}
        # 回退打开经典控制面板
        subprocess.Popen(['control.exe', '/name', 'NVIDIA.NVIDIA Control Panel'], creationflags=CREATE_NO_WINDOW)
        return {'ok': True, 'opened': 'control_panel'}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:120]}


def find_sr_tools():
    """只在本机常见位置查找已安装的第三方窗口超分工具（Magpie / Lossless Scaling 小黄鸭），绝不下载"""
    res = {'magpie': '', 'lossless': ''}
    la = os.environ.get('LOCALAPPDATA', '')
    for p in [r'C:\Program Files\Magpie\Magpie.exe', r'C:\Program Files (x86)\Magpie\Magpie.exe',
              os.path.join(la, 'Programs', 'Magpie', 'Magpie.exe'), os.path.join(la, 'Magpie', 'Magpie.exe')]:
        if p and os.path.isfile(p):
            res['magpie'] = p; break
    steam_roots = [r'C:\Program Files (x86)\Steam', r'C:\Program Files\Steam', r'D:\Steam', r'D:\SteamLibrary',
                   r'E:\Steam', r'E:\SteamLibrary', r'D:\Games\Steam']
    # 读 Steam libraryfolders.vdf 找出所有游戏库目录
    try:
        import re
        for sr in list(steam_roots):
            vf = os.path.join(sr, 'steamapps', 'libraryfolders.vdf')
            if os.path.isfile(vf):
                with open(vf, 'r', encoding='utf-8', errors='ignore') as f:
                    txt = f.read()
                for m in re.findall(r'"path"\s+"([^"]+)"', txt):
                    steam_roots.append(m.replace('\\\\', '\\'))
    except Exception:
        pass
    for sr in steam_roots:
        p = os.path.join(sr, 'steamapps', 'common', 'Lossless Scaling', 'LosslessScaling.exe')
        if os.path.isfile(p):
            res['lossless'] = p; break
    return res


def launch_sr_tool(key):
    tools = find_sr_tools()
    p = tools.get(key) or ''
    if not p or not os.path.isfile(p):
        return {'ok': False, 'error': '未在常见安装位置找到该工具'}
    try:
        subprocess.Popen([p], cwd=os.path.dirname(p))
        return {'ok': True}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:120]}


def _set_job(**kw):
    with _LOCK:
        _JOB.update(kw)


def get_status():
    with _LOCK:
        d = dict(_JOB)
        d['items'] = [dict(x) for x in _JOB['items']]
        return d


def get_compare_jpg():
    with _LOCK:
        return _JPG['bytes']


def _run_ffmpeg_timed(ff, args, timeout=45):
    t0 = time.perf_counter()
    p = subprocess.Popen([ff, '-hide_banner', '-v', 'error'] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=CREATE_NO_WINDOW)
    try:
        out, err = p.communicate(timeout=timeout)
        dt = time.perf_counter() - t0
        return p.returncode, dt, err.decode('utf-8', 'replace')[-220:]
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except Exception:
            pass
        return -999, timeout, '测试超时已终止'


def _start_ff_bin_args(src_fmt='testsrc2=size=1920x1080:rate=30'):
    return ['-f', 'lavfi', '-i', src_fmt]


def _bench_case(case_id, title, hw_label, algo_label, desc, ff, filters, frames, vf=None, raw_args=None):
    if raw_args is None:
        args = _start_ff_bin_args() + ['-frames:v', str(frames)]
        if vf:
            args += ['-vf', vf]
        args += ['-f', 'null', '-']
    else:
        args = raw_args
    rc, dt, err = _run_ffmpeg_timed(ff, args)
    fps = round(frames / dt, 1) if dt > 0 and rc == 0 else 0.0
    ms = round(dt * 1000.0 / frames, 2) if dt > 0 and rc == 0 else 0.0
    ok = (rc == 0)
    out = {
        'id': case_id, 'title': title, 'hw_label': hw_label, 'algo_label': algo_label, 'desc': desc,
        'ok': ok, 'frames': frames, 'fps': fps, 'ms': ms, 'realtime60': bool(ok and fps >= 60),
        'note': '' if ok else ('当前驱动/构建不支持此超分路径（已安全跳过）：' + (err or '')[:90]),
    }
    return out


def start_bench(opts=None):
    with _LOCK:
        if _JOB.get('running'):
            return {'ok': True, 'running': True}
        _JOB.clear()
        _JOB.update({'running': True, 'pct': 0, 'stage': '正在准备 4K 超分测试环境…', 'done': False,
                     'error': '', 'items': [], 'gpu_info': None, 'ts': time.time()})
    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return {'ok': True, 'started': True}


def _worker():
    try:
        ff = _ff()
        if not ff:
            _set_job(running=False, error='未找到 ffmpeg，无法运行超分测试')
            return
        filters = _available_filters(ff)
        try:
            hw = hw_detect.get_info(force=False)
        except Exception:
            hw = {}
        has_nvidia = bool(hw.get('has_nvidia'))
        nv_stack = detect_nvidia_dlss_stack()
        _set_job(pct=4, nv_stack=nv_stack, stage='正在实测 CPU / GPU 各路 1080P→4K 超分方案…')

        total_steps = 6
        items = []

        # 1. CPU 普通双线性拉伸基线
        items.append(_bench_case(
            'cpu_bilinear', '普通像素拉伸（双线性基线）', 'CPU 处理器', 'Bilinear 双线性插值',
            '只把像素拉大，不增加细节（参照组）', ff, filters, 120,
            vf='scale=3840:2160:flags=bilinear'))
        _set_job(items=[dict(x) for x in items], pct=int(4 + 60 * 1 / total_steps), stage='已完成 1/%d 项后端超分测试' % total_steps)

        # 2. CPU Lanczos 高阶超分
        items.append(_bench_case(
            'cpu_lanczos', 'Lanczos 高阶超分', 'CPU 处理器', 'Lanczos-3 加窗 sinc 采样',
            '边缘过渡比普通拉伸细腻，不带额外锐化', ff, filters, 90,
            vf='scale=3840:2160:flags=lanczos+accurate_rnd'))
        _set_job(items=[dict(x) for x in items], pct=int(4 + 60 * 2 / total_steps), stage='已完成 2/%d 项后端超分测试' % total_steps)

        # 3. CPU FSR/CAS 风格空间超分锐化
        if 'cas' in filters:
            vf3 = 'scale=3840:2160:flags=lanczos+accurate_rnd,cas=0.6'
            algo3 = 'Lanczos 放大 + CAS 自适应锐化（FSR 同思路）'
        else:
            vf3 = 'scale=3840:2160:flags=lanczos+accurate_rnd,unsharp=5:5:0.85:5:5:0.0'
            algo3 = 'Lanczos 放大 + Unsharp 锐化'
        items.append(_bench_case(
            'cpu_fsr_cas', 'FSR/CAS 风格锐化超分', 'CPU 处理器', algo3,
            '模拟 FSR 空间超分思路：先高阶放大再提升边缘微对比度（对比基线看右图）', ff, filters, 45,
            vf=vf3))
        _set_job(items=[dict(x) for x in items], pct=int(4 + 60 * 3 / total_steps), stage='已完成 3/%d 项后端超分测试' % total_steps)

        # 4. NVIDIA 独显 CUDA 超分（显存内直接计算）
        if has_nvidia and 'scale_cuda' in filters:
            vf4 = 'format=nv12,hwupload_cuda,scale_cuda=3840:2160:interp_algo=lanczos,hwdownload,format=nv12'
            items.append(_bench_case(
                'nv_cuda_lanczos', 'NVIDIA CUDA 算法超分（非 DLSS）', 'NVIDIA 独立显卡（' + ' / '.join(g['name'] for g in hw.get('gpus', []) if g.get('kind') == 'dgpu_nvidia')[:40] + '）',
                'CUDA 核函数 Lanczos（非 Tensor Core 神经网络）', '这是普通 CUDA 插值算法，不走 DLSS 模型；含显存回读开销，供对比参照', ff, filters, 120,
                vf=vf4))
        elif not has_nvidia:
            items.append({'id': 'nv_cuda_lanczos', 'title': 'NVIDIA CUDA 超分（显存计算）', 'hw_label': 'NVIDIA 独立显卡',
                          'algo_label': 'CUDA Lanczos', 'desc': '需要 NVIDIA 独立显卡', 'ok': False, 'fps': 0, 'ms': 0,
                          'realtime60': False, 'note': '当前电脑没有 NVIDIA 独立显卡，此项仅作展示跳过'})
        else:
            items.append({'id': 'nv_cuda_lanczos', 'title': 'NVIDIA CUDA 超分（显存计算）', 'hw_label': 'NVIDIA 独立显卡',
                          'algo_label': 'scale_cuda', 'desc': '需要支持 CUDA 滤镜的 ffmpeg 构建', 'ok': False, 'fps': 0, 'ms': 0,
                          'realtime60': False, 'note': '当前内置 ffmpeg 不含 scale_cuda 滤镜，已安全跳过'})
        _set_job(items=[dict(x) for x in items], pct=int(4 + 60 * 4 / total_steps), stage='已完成 4/%d 项后端超分测试' % total_steps)

        # 4b. NVIDIA 全链路 GPU 超分编码（CUDA 硬解 1080P → scale_cuda 4K → NVENC 4K 编码，全程显存内）
        vid = ensure_test_video()
        if has_nvidia and vid and 'scale_cuda' in filters:
            enc_args = (['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-i', vid, '-t', '4',
                         '-vf', 'scale_cuda=3840:2160:interp_algo=lanczos',
                         '-c:v', 'h264_nvenc', '-preset', 'p4', '-b:v', '35M', '-f', 'null', '-'])
            rch, dtch, errch = _run_ffmpeg_timed(ff, enc_args, timeout=45)
            fps4b = round((30 * 4) / dtch, 1) if dtch > 0 and rch == 0 else 0.0
            items.append({
                'id': 'nv_full_gpu_pipeline', 'title': 'NVIDIA 全链路 GPU 超分+编码（硬解→CUDA超分→NVENC）',
                'hw_label': 'NVIDIA 独显 NVDEC + CUDA + NVENC 协同（不出显存）',
                'algo_label': 'CUDA 硬解 → scale_cuda 4K Lanczos → NVENC H.264 4K 编码',
                'desc': '模拟 GPU 视频超分管线的完整吞吐（含实时 4K 编码输出）',
                'ok': rch == 0, 'fps': fps4b, 'ms': round(dtch * 1000 / 120.0, 2) if rch == 0 and dtch else 0,
                'realtime60': bool(rch == 0 and fps4b >= 60),
                'note': '' if rch == 0 else ('当前驱动未跑通全链路（已安全跳过）：' + (errch or '')[:90]),
            })
        # 4c. 纯 CUDA 硬解 + 超分到 4K 不编码（更贴近播放器实时播放链路）
        if has_nvidia and vid and 'scale_cuda' in filters:
            dec_args = (['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-i', vid, '-t', '4',
                         '-vf', 'scale_cuda=3840:2160:interp_algo=lanczos', '-f', 'null', '-'])
            rcd, dtd, errd = _run_ffmpeg_timed(ff, dec_args, timeout=45)
            fps4c = round((30 * 4) / dtd, 1) if dtd > 0 and rcd == 0 else 0.0
            items.append({
                'id': 'nv_decode_sr_play', 'title': 'NVIDIA 超分实时播放链路（硬解 1080P→CUDA 4K 超分）',
                'hw_label': 'NVIDIA 独显 NVDEC + CUDA（无编码开销，最接近实时播放）',
                'algo_label': 'CUDA 硬件解码 → scale_cuda 4K',
                'desc': '衡量 1080p 视频实时超分到 4K 纯画面处理能跑到多少 FPS（注：仍为 CUDA 算法非 DLSS 网络）',
                'ok': rcd == 0, 'fps': fps4c, 'ms': round(dtd * 1000 / 120.0, 2) if rcd == 0 and dtd else 0,
                'realtime60': bool(rcd == 0 and fps4c >= 60),
                'note': '' if rcd == 0 else ('当前驱动未跑通（已安全跳过）：' + (errd or '')[:90]),
            })
        # 5. 核显/独显通用 D3D11 硬件缩放单元
        if 'scale_d3d11' in filters:
            items.append(_bench_case(
                'gpu_d3d11_scale', '核显/独显 D3D11 硬件缩放', '显卡驱动硬件缩放引擎（AMD/Intel 核显/NVIDIA 通用）',
                'Direct3D11 VideoProcessor / Shader 缩放', '直接用显卡驱动的硬件缩放通道放大到 4K', ff, filters, 120,
                vf='format=nv12,hwupload,scale_d3d11=width=3840:height=2160:format=nv12,hwdownload,format=nv12'))
        else:
            items.append({'id': 'gpu_d3d11_scale', 'title': '核显/独显 D3D11 硬件缩放', 'hw_label': '核显/独显通用（AMD/Intel/NVIDIA）',
                          'algo_label': 'D3D11 硬件缩放', 'desc': '系统浏览器和显卡驱动内部默认使用的硬件缩放通道',
                          'ok': False, 'fps': 0, 'ms': 0, 'realtime60': False,
                          'note': '当前内置 ffmpeg 不含 scale_d3d11 滤镜；此通道在你的浏览器里已默认走显卡硬件加速（可看下方网页 4K GPU 超分测试）'})
        _set_job(items=[dict(x) for x in items], pct=66, stage='正在渲染 3840×2160 真 4K 画质左右对比图…')

        # 生成 4K 左右对比图（左半普通双线性拉伸，右半 Lanczos+CAS 超分，同位置中央区域裁剪拼接）
        jpg_bytes = b''
        if 'hstack' in filters:
            cas_part = 'cas=0.65' if 'cas' in filters else 'unsharp=5:5:0.85:5:5:0.0'
            fc = ('[0:v]scale=3840:2160:flags=bilinear,crop=1920:1080:960:540[l];'
                  '[0:v]scale=3840:2160:flags=lanczos+accurate_rnd,' + cas_part + ',crop=1920:1080:960:540[r];'
                  '[l][r]hstack=inputs=2,drawbox=x=1916:y=0:w=4:h=2160:color=white@0.85:t=fill[out]')
            try:
                p = subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                                    '-i', 'testsrc2=size=1920x1080:rate=30', '-filter_complex', fc,
                                    '-map', '[out]', '-frames:v', '1', '-q:v', '2', '-f', 'mjpeg', 'pipe:1'],
                                   capture_output=True, timeout=40, creationflags=CREATE_NO_WINDOW)
                if p.returncode == 0 and len(p.stdout) > 10000:
                    jpg_bytes = p.stdout
            except Exception:
                pass
        if jpg_bytes:
            with _LOCK:
                _JPG.update(bytes=jpg_bytes, ts=time.time())

        _set_job(items=items, running=False, done=True, pct=100, nv_stack=nv_stack,
                 stage='后端超分测试完成（接下来自动进行本机浏览器 4K GPU 超分跑分）',
                 gpu_info={'nvidia': has_nvidia, 'gpu_names': [g['name'] for g in hw.get('gpus', [])],
                           'has_compare_image': bool(jpg_bytes), 'test_video_url': '/api/sr_bench/video.mp4' if vid else ''})
    except Exception as e:
        import traceback
        traceback.print_exc()
        _set_job(running=False, done=False, error=str(e)[:180])
