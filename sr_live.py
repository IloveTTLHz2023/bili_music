# -*- coding: utf-8 -*-
"""AI 超清模型下载与片段超清渲染（Real-ESRGAN ONNX + onnxruntime-directml 子进程隔离推理）。

供 app.py 路由调用的公开接口：
  status()                                   -> dict，运行环境/模型安装状态/下载进度/渲染进度汇总
  start_install(model_id='anime6b')          -> dict，后台线程下载模型（必要时安装推理运行库）
  start_render(key_or_item, seconds=8, model_id='anime6b', **kw) -> dict，后台渲染超清片段 MP4
  get_render_progress()                      -> dict，当前渲染进度快照
  cancel_render()                            -> dict，请求取消当前渲染
  serve_output(handler, key_or_id=None, head_only=False) -> bool，直接向 handler 写 Range 视频响应

存储位置全部走 paths 持久可写目录（绝不放 __file__ / sys._MEIPASS）：
  模型：os.path.join(paths.root_dir(), 'sr_models')
  输出：os.path.join(paths.root_dir(), 'sr_models', 'outputs')
  任务临时目录：os.path.join(paths.root_dir(), 'sr_models', '_jobs')
  新装运行库：os.path.join(paths.root_dir(), 'sr_pkgs')
"""
import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import paths

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
DEFAULT_MODEL_ID = 'anime6b'

# ModelScope 实测可直链高速下载的两个 ONNX 模型（大小 + SHA256 校验）
MODELS = {
    'anime6b': {
        'id': 'anime6b',
        'name': 'Real-ESRGAN Anime 6B',
        'label': '动漫 / 线条增强（17.1 MB，快）',
        'desc': 'RealESRGAN_x4plus_anime_6B，6 层 RRDB，动漫番剧、MMD、二次元 MV 线条最干净，推理最快',
        'filename': 'RealESRGAN_x4plus_anime_6B.onnx',
        'url': 'https://www.modelscope.cn/models/starwhisper9/Real-ESRGAN-onnx/resolve/master/RealESRGAN_x4plus_anime_6B.onnx',
        'urls': [
            'https://www.modelscope.cn/models/starwhisper9/Real-ESRGAN-onnx/resolve/master/RealESRGAN_x4plus_anime_6B.onnx',
            'https://modelscope.cn/models/starwhisper9/Real-ESRGAN-onnx/resolve/master/RealESRGAN_x4plus_anime_6B.onnx',
        ],
        'size': 17914076,
        'sha256': 'e7117053e85347cbf26473b2acc69675b4e2a5f903931cf9ddecc9e700177ce6',
        'scale': 4,
    },
    'x4plus': {
        'id': 'x4plus',
        'name': 'Real-ESRGAN x4plus',
        'label': '通用写实增强（63.9 MB，强）',
        'desc': 'RealESRGAN_x4plus，23 层 RRDB 通用大模型，真人实拍 MV、演唱会与三次元画面细节更强',
        'filename': 'RealESRGAN_x4plus.onnx',
        'url': 'https://www.modelscope.cn/models/starwhisper9/Real-ESRGAN-onnx/resolve/master/RealESRGAN_x4plus.onnx',
        'urls': [
            'https://www.modelscope.cn/models/starwhisper9/Real-ESRGAN-onnx/resolve/master/RealESRGAN_x4plus.onnx',
            'https://modelscope.cn/models/starwhisper9/Real-ESRGAN-onnx/resolve/master/RealESRGAN_x4plus.onnx',
        ],
        'size': 66953481,
        'sha256': '17fc3b2b10db4e5bf33d9524ae4b0061647336b64521d2db7f9f75b7d0ef148d',
        'scale': 4,
    },
}

_MODEL_ALIASES = {
    'anime': 'anime6b', 'anime_6b': 'anime6b', 'anime6b': 'anime6b', 'real_esrgan_anime': 'anime6b',
    'realesrgan_x4plus_anime_6b': 'anime6b', 'default': 'anime6b', '': 'anime6b',
    'x4plus': 'x4plus', 'real': 'x4plus', 'general': 'x4plus', 'realesrgan_x4plus': 'x4plus',
}

_LOCK = threading.RLock()
_INSTALL = {
    'running': False, 'model_id': '', 'pct': 0, 'stage': '', 'done': False,
    'error': '', 'downloaded': 0, 'total': 0, 'ts': 0,
}
_RENDER = {
    'running': False, 'id': '', 'model_id': '', 'key': '', 'title': '', 'stage': '',
    'pct': 0, 'done': False, 'task_ok': False, 'cancelled': False, 'cancel_requested': False,
    'error': '', 'frames': 0, 'expected_frames': 0, 'fps_infer': 0, 'eta_sec': 0,
    'out_width': 0, 'out_height': 0, 'src_width': 0, 'src_height': 0,
    'provider': '', 'output_url': '', 'output_path': '', 'file_size': 0, 'ts': 0,
}
_ENV_CACHE = {'best': None, 'ts': 0, 'neg_ts': 0, 'pairs': {}}
_HASH_CACHE = {}       # path -> (size, mtime, ok)
_RENDER_INTERNAL = {'proc': None, 'cancel_path': '', 'log_path': '', 'job_json': '', 'job_dir': ''}

atexit.register(lambda: _kill_tree(_RENDER_INTERNAL.get('proc')) if _RENDER_INTERNAL.get('proc') and _RENDER_INTERNAL['proc'].poll() is None else None)


def _models_dir():
    d = os.path.join(paths.root_dir(), 'sr_models')
    return d


def _output_dir():
    return os.path.join(_models_dir(), 'outputs')


def _jobs_dir():
    return os.path.join(_models_dir(), '_jobs')


def _norm_model_id(model_id):
    mid = str(model_id or '').strip()
    key = mid.lower()
    if key in _MODEL_ALIASES:
        return _MODEL_ALIASES[key]
    return mid if mid in MODELS else ''


def _model_path(model_id):
    return os.path.join(_models_dir(), MODELS[model_id]['filename'])


def _model_installed(model_id):
    info = MODELS.get(model_id)
    if not info:
        return False
    p = _model_path(model_id)
    try:
        st = os.stat(p)
        if st.st_size != int(info['size']):
            return False
        ck = (st.st_size, int(st.st_mtime))
        with _LOCK:
            c = _HASH_CACHE.get(p)
            if c and c[:2] == ck:
                return bool(c[2])
        h = hashlib.sha256()
        with open(p, 'rb') as f:
            for ch in iter(lambda: f.read(1024 * 1024), b''):
                h.update(ch)
        ok = (h.hexdigest().lower() == str(info['sha256']).lower())
        with _LOCK:
            _HASH_CACHE[p] = (st.st_size, int(st.st_mtime), ok)
        return ok
    except Exception:
        return False


def _py_candidates():
    out = []

    def add(p):
        if p and isinstance(p, str):
            p = os.path.normpath(p)
            if os.path.isfile(p) and p.lower() not in [x.lower() for x in out]:
                out.append(p)

    for base in (paths.root_dir(), paths.SOURCE_DIR, paths.PROGRAM_DIR):
        add(os.path.join(base, 'sep_env', 'Scripts', 'python.exe'))
    if not paths.IS_FROZEN:
        exe = sys_executable()
        if exe:
            if os.path.basename(exe).lower() == 'pythonw.exe':
                add(os.path.join(os.path.dirname(exe), 'python.exe'))
            add(exe)
    return out


def sys_executable():
    import sys
    return sys.executable


def _pkgs_candidates():
    out = []

    def add(d):
        if d:
            d = os.path.normpath(d)
            if os.path.isdir(d) and d.lower() not in [x.lower() for x in out]:
                out.append(d)

    add(os.path.join(paths.root_dir(), 'sr_pkgs'))
    add(os.path.join(paths.PROGRAM_DIR, 'sr_pkgs'))
    add(os.path.join(paths.dir('media_cache'), 'sr_pkgs'))
    return out


def _clean_child_env(extra=None):
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env['PYTHONNOUSERSITE'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    if extra:
        env.update(extra)
    return env


def _probe_pair(py_exe, pkgs_dir):
    ck = (py_exe.lower(), pkgs_dir.lower())
    with _LOCK:
        c = _ENV_CACHE['pairs'].get(ck)
        if c and time.time() - c.get('ts', 0) < 300:
            return c['res']
    code = (
        "import sys, json\n"
        "sys.path.insert(0, %r)\n"
        "try:\n"
        " import numpy, onnxruntime as ort\n"
        " print('BM_ORT_JSON=' + json.dumps({'ok': True, 'ort': ort.__version__, 'providers': ort.get_available_providers(), 'numpy': numpy.__version__}))\n"
        "except Exception as e:\n"
        " print('BM_ORT_JSON=' + json.dumps({'ok': False, 'error': str(e)[:200]}))\n"
    ) % pkgs_dir
    res = {'ready': False, 'python': py_exe, 'pkgs_dir': pkgs_dir, 'providers': [], 'error': ''}
    try:
        r = subprocess.run([py_exe, '-c', code], capture_output=True, timeout=25,
                           creationflags=NO_WIN, env=_clean_child_env())
        out = (r.stdout or b'').decode('utf-8', 'replace')
        j = None
        for ln in out.splitlines():
            if 'BM_ORT_JSON=' in ln:
                try:
                    j = json.loads(ln.split('BM_ORT_JSON=', 1)[1].strip())
                except Exception:
                    pass
        if j and j.get('ok'):
            provs = j.get('providers') or []
            res.update({'ready': True, 'providers': provs, 'ort': j.get('ort', ''), 'numpy': j.get('numpy', '')})
        else:
            err = (j or {}).get('error') or (r.stderr or b'').decode('utf-8', 'replace').strip()
            res['error'] = str(err or 'onnxruntime 导入失败')[-220:]
    except Exception as e:
        res['error'] = str(e)[:200]
    with _LOCK:
        _ENV_CACHE['pairs'][ck] = {'ts': time.time(), 'res': res}
    return res


def _find_runtime(force_refresh=False):
    now = time.time()
    with _LOCK:
        if not force_refresh:
            if _ENV_CACHE['best'] and now - _ENV_CACHE['ts'] < 600:
                return _ENV_CACHE['best']
            if _ENV_CACHE['neg_ts'] and now - _ENV_CACHE['neg_ts'] < 15:
                return _ENV_CACHE['best'] or {'ready': False, 'python': '', 'pkgs_dir': '', 'providers': [], 'error': '未找到可用的 onnxruntime 推理环境'}
    best = None
    last_err = ''
    pys = _py_candidates()
    pkgs_list = _pkgs_candidates()
    for pk in pkgs_list:
        for py in pys:
            r = _probe_pair(py, pk)
            if r.get('ready'):
                best = r
                break
            last_err = r.get('error') or last_err
        if best:
            break
    if not best:
        best = {'ready': False, 'python': pys[0] if pys else '', 'pkgs_dir': os.path.join(paths.root_dir(), 'sr_pkgs'),
                'providers': [], 'error': last_err or '未安装 onnxruntime-directml 运行环境'}
    with _LOCK:
        _ENV_CACHE['best'] = best
        _ENV_CACHE['ts'] = time.time() if best.get('ready') else 0
        _ENV_CACHE['neg_ts'] = 0 if best.get('ready') else time.time()
    return best


def _ffmpeg():
    cands = []
    try:
        import hw_detect
        cands.append(hw_detect._ffmpeg_path())
    except Exception:
        pass
    cands.extend([
        paths.resource_path('ffmpeg.exe'),
        os.path.join(os.path.dirname(os.path.abspath(paths.PROGRAM_DIR)), 'tools', 'ffmpeg.exe'),
        os.path.join(paths.PROGRAM_DIR, 'ffmpeg.exe'),
        os.path.join(paths.SOURCE_DIR, 'ffmpeg.exe'),
        shutil.which('ffmpeg') or '',
    ])
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ''


def _ffprobe(ff):
    if not ff:
        return ''
    d = os.path.dirname(ff)
    for name in ('ffprobe.exe', 'ffprobe-win32-x64.exe'):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    w = shutil.which('ffprobe')
    return w or ''


def _kill_tree(proc):
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=8, creationflags=NO_WIN)
            return
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _download_model_file(mid, dest, model_share_pct):
    info = MODELS[mid]
    part = dest + '.part'
    last_err = ''
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    for url in info['urls']:
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                'Referer': 'https://www.modelscope.cn/',
            })
            with urllib.request.urlopen(req, timeout=35) as resp, open(part, 'wb') as f:
                total = int(resp.headers.get('Content-Length') or info['size'] or 0)
                h = hashlib.sha256()
                got = 0
                last_ui = 0.0
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    now = time.time()
                    if now - last_ui >= 0.2 or got >= total:
                        last_ui = now
                        ratio = (got / float(total)) if total > 0 else 0.5
                        pct = int(max(0, min(100, ratio * model_share_pct)))
                        mb_s = (got / 1048576.0) / max(0.1, now - t0)
                        with _LOCK:
                            _INSTALL.update({
                                'downloaded': got, 'total': total or info['size'], 'pct': pct,
                                'stage': '正在从 ModelScope 下载 %s（%.1f MB/s）' % (info['name'], mb_s),
                                'ts': now,
                            })
            if got != int(info['size']):
                raise RuntimeError('下载大小不一致（%d / %d）' % (got, int(info['size'])))
            if h.hexdigest().lower() != str(info['sha256']).lower():
                raise RuntimeError('模型文件 SHA256 校验未通过')
            os.replace(part, dest)
            with _LOCK:
                _HASH_CACHE.pop(dest, None)
            return True
        except Exception as e:
            last_err = str(e)[:180]
            try:
                if os.path.isfile(part):
                    os.remove(part)
            except Exception:
                pass
    raise RuntimeError('模型下载失败：' + (last_err or '网络连接失败'))


def _install_runtime_via_pip():
    target = os.path.join(paths.root_dir(), 'sr_pkgs')
    os.makedirs(target, exist_ok=True)
    pys = _py_candidates()
    pip_py = ''
    for py in pys:
        try:
            r = subprocess.run([py, '-m', 'pip', '--version'], capture_output=True, timeout=20,
                               creationflags=NO_WIN, env=_clean_child_env())
            if r.returncode == 0:
                pip_py = py
                break
        except Exception:
            continue
    if not pip_py:
        raise RuntimeError('未找到带 pip 的 Python 环境来安装 onnxruntime-directml')
    mirrors = ['https://mirrors.aliyun.com/pypi/simple/', 'https://mirrors.ustc.edu.cn/pypi/simple/']
    last_err = ''
    for mirror in mirrors:
        with _LOCK:
            _INSTALL.update({'stage': '正在安装推理运行库 onnxruntime-directml…', 'pct': 82, 'ts': time.time()})
        cmd = [pip_py, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '--no-warn-script-location',
               '--upgrade', '--target', target, '-i', mirror, '--trusted-host', urllib.parse.urlsplit(mirror).hostname or '',
               'onnxruntime-directml', 'numpy<3']
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=900, creationflags=NO_WIN, env=_clean_child_env())
            if r.returncode == 0:
                with _LOCK:
                    _ENV_CACHE['pairs'].clear()
                    _ENV_CACHE['neg_ts'] = 0
                rt = _find_runtime(force_refresh=True)
                if rt.get('ready'):
                    return True
                last_err = '运行库安装后仍无法导入：' + str(rt.get('error') or '')[:120]
            else:
                last_err = (r.stderr or b'').decode('utf-8', 'replace')[-200:]
        except Exception as e:
            last_err = str(e)[:180]
    raise RuntimeError('推理运行库安装失败：' + (last_err or 'pip 安装失败'))


def _install_thread(mid, force):
    try:
        env_ready = bool(_find_runtime().get('ready'))
        need_model = force or not _model_installed(mid)
        model_share = 100 if env_ready else 80
        if need_model:
            _download_model_file(mid, _model_path(mid), model_share)
        if not env_ready:
            _install_runtime_via_pip()
        with _LOCK:
            _INSTALL.update({
                'running': False, 'done': True, 'error': '', 'pct': 100,
                'downloaded': MODELS[mid]['size'], 'total': MODELS[mid]['size'],
                'stage': '安装完成', 'ts': time.time(),
            })
    except Exception as e:
        with _LOCK:
            _INSTALL.update({'running': False, 'done': True, 'error': str(e)[:240], 'stage': '安装失败', 'ts': time.time()})


def start_install(model_id=DEFAULT_MODEL_ID, force=False):
    """后台线程下载模型（ModelScope 直链 + 大小/SHA256 校验）；若推理环境缺失则自动 pip 安装 onnxruntime-directml 到 paths.root_dir()/sr_pkgs。
    返回 {'ok': True, 'running': ...} 或 {'ok': False, 'error': ...}；已就绪时返回 {'ok': True, 'already': True, 'running': False}。"""
    mid = _norm_model_id(model_id)
    if not mid:
        return {'ok': False, 'error': '未知的超清模型：%s' % str(model_id or '')}
    force = bool(force)
    with _LOCK:
        if _INSTALL['running']:
            if _INSTALL.get('model_id') == mid:
                return {'ok': True, 'running': True, 'already_running': True, 'model_id': mid, 'install': dict(_INSTALL)}
            return {'ok': False, 'running': True, 'error': '另一个模型正在安装中，请稍候', 'install': dict(_INSTALL)}
    model_ok = _model_installed(mid)
    env_ok = bool(_find_runtime().get('ready'))
    if model_ok and env_ok and not force:
        return {'ok': True, 'running': False, 'already': True, 'model_id': mid,
                'installed': True, 'env_ready': True, 'message': '模型与推理环境均已就绪'}
    with _LOCK:
        _INSTALL.update({
            'running': True, 'model_id': mid, 'pct': 0, 'stage': '准备下载模型…', 'done': False,
            'error': '', 'downloaded': 0, 'total': MODELS[mid]['size'], 'ts': time.time(),
        })
    threading.Thread(target=_install_thread, args=(mid, force), daemon=True, name='bm-sr-install').start()
    return {'ok': True, 'running': True, 'model_id': mid, 'install': dict(_INSTALL)}


def get_render_progress():
    """返回渲染进度快照：ok 恒为 True（查询成功）；task_ok/done/cancelled/error 描述渲染任务本身。"""
    with _LOCK:
        d = dict(_RENDER)
    d['ok'] = True
    d['task_ok'] = bool(d.get('done') and not d.get('cancelled') and not d.get('error'))
    return d


# 子进程工作脚本：写入 paths 可写目录执行，主服务进程绝不 import onnxruntime/numpy（兼容 Py3.13 / 打包 EXE）
_WORKER_CODE = r'''# -*- coding: utf-8 -*-
import json, os, re, subprocess, sys, time

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
cfg = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
sys.path.insert(0, cfg['pkgs_dir'])

state = {
    'running': True, 'done': False, 'ok': False, 'cancelled': False, 'error': '',
    'pct': 1, 'stage': '初始化超清引擎…', 'frames': 0, 'expected_frames': 0,
    'out_width': 0, 'out_height': 0, 'src_width': 0, 'src_height': 0,
    'provider': '', 'fps_infer': 0, 'eta_sec': 0, 'ref_saved': False, 'ts': time.time(),
}

def write_status(extra=None):
    if extra:
        state.update(extra)
    state['ts'] = time.time()
    tmp = cfg['status_path'] + '.tmp.%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False)
    for i in range(8):
        try:
            os.replace(tmp, cfg['status_path'])
            return
        except Exception:
            time.sleep(0.04)

def cancelled():
    return os.path.exists(cfg['cancel_path'])

def clean_msg(s):
    s = str(s or '')
    s = re.sub(r'https?://[^\s\'"<>]+', lambda m: m.group(0).split('?')[0][:60] + '…', s)
    return s.strip()[-360:]

def net_args(url):
    if not (url.startswith('http://') or url.startswith('https://')):
        return []
    args = ['-reconnect', '1', '-reconnect_on_network_error', '1', '-reconnect_delay_max', '3', '-rw_timeout', '20000000']
    hdrs = cfg.get('headers') or {}
    htxt = ''.join('%s: %s\r\n' % (k, v) for k, v in hdrs.items() if v)
    if htxt:
        args += ['-headers', htxt]
    return args

def read_exact(stream, n):
    buf = bytearray()
    while len(buf) < n:
        ch = stream.read(n - len(buf))
        if not ch:
            return bytes(buf) if buf else None
        buf.extend(ch)
    return bytes(buf)

def probe_source(urls):
    ffprobe = cfg.get('ffprobe') or ''
    for u in urls:
        if cfg.get('src_w') and cfg.get('src_h'):
            return int(cfg['src_w']), int(cfg['src_h']), float(cfg.get('src_fps') or 0)
        if ffprobe:
            try:
                cmd = [ffprobe, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height,r_frame_rate', '-of', 'json'] + net_args(u) + [u]
                r = subprocess.run(cmd, capture_output=True, timeout=30, creationflags=NO_WIN)
                j = json.loads((r.stdout or b'{}').decode('utf-8', 'replace'))
                st = ((j.get('streams') or [None])[0]) or {}
                w, h = int(st.get('width') or 0), int(st.get('height') or 0)
                if w > 0 and h > 0:
                    fr = str(st.get('r_frame_rate') or '0/1').split('/')
                    fps = float(fr[0]) / max(1.0, float(fr[1])) if fr and fr[0] else 0.0
                    return w, h, fps
            except Exception:
                pass
        try:
            cmd = [cfg['ffmpeg'], '-hide_banner', '-nostdin'] + net_args(u) + ['-i', u, '-frames:v', '1', '-f', 'null', '-']
            r = subprocess.run(cmd, capture_output=True, timeout=35, creationflags=NO_WIN)
            txt = (r.stderr or b'').decode('utf-8', 'replace')
            m = re.search(r'(\d{2,5})x(\d{2,5})', txt)
            if m:
                return int(m.group(1)), int(m.group(2)), 0.0
        except Exception:
            pass
    raise RuntimeError('无法读取源视频画面尺寸（源地址不可达或格式不支持）')

class CancelledErr(Exception):
    pass

def tiled_infer(sess, inp_name, x, tile=192, pad=16):
    import numpy as np
    _, _, H, W = x.shape
    out = np.zeros((1, 3, H * 4, W * 4), dtype=np.float32)
    for y in range(0, H, tile):
        if cancelled():
            raise CancelledErr()
        for xx in range(0, W, tile):
            y0 = max(0, y - pad); x0 = max(0, xx - pad)
            y1 = min(H, y + tile + pad); x1 = min(W, xx + tile + pad)
            sub = np.ascontiguousarray(x[:, :, y0:y1, x0:x1])
            o = sess.run(None, {inp_name: sub})[0]
            oy0 = (y - y0) * 4; ox0 = (xx - x0) * 4
            ch = min(tile, H - y) * 4; cw = min(tile, W - xx) * 4
            out[:, :, y * 4:y * 4 + ch, xx * 4:xx * 4 + cw] = o[:, :, oy0:oy0 + ch, ox0:ox0 + cw]
    return out

def main():
    import numpy as np
    import onnxruntime as ort
    write_status({'stage': '读取源视频信息…', 'pct': 2})
    vurls = cfg.get('video_urls') or []
    aurls = cfg.get('audio_urls') or []
    if not vurls:
        raise RuntimeError('没有可用的视频源地址')
    src_w, src_h, src_fps = probe_source(vurls)
    out_h = int(round(float(cfg.get('out_height') or 1080) / 16.0)) * 16
    out_h = max(352, min(2160, out_h))
    out_w = int(round((out_h * src_w / float(src_h)) / 16.0)) * 16
    if out_w > 3840:
        out_w = 3840
        out_h = max(352, int(round((out_w * src_h / float(src_w)) / 16.0)) * 16)
    out_w = max(32, (out_w // 16) * 16)
    out_h = max(32, (out_h // 16) * 16)
    in_w, in_h = out_w // 4, out_h // 4
    fps = float(cfg.get('fps') or 0)
    if fps <= 0:
        fps = min(24.0, src_fps) if src_fps and src_fps > 1 else 24.0
    fps = max(1.0, min(30.0, fps))
    seconds = max(0.5, min(60.0, float(cfg.get('seconds') or 8)))
    start = max(0.0, float(cfg.get('start') or 0))
    expected = max(1, int(round(seconds * fps)))
    write_status({'src_width': src_w, 'src_height': src_h, 'out_width': out_w, 'out_height': out_h,
                  'expected_frames': expected, 'stage': '加载 ONNX 超清模型…', 'pct': 4})

    so = ort.SessionOptions()
    so.intra_op_num_threads = 4
    so.log_severity_level = 3
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    avail = ort.get_available_providers()
    want_dml = cfg.get('use_dml', True) and ('DmlExecutionProvider' in avail)
    provs = [('DmlExecutionProvider', {'device_id': int(cfg.get('device_id') or 0)}), 'CPUExecutionProvider'] if want_dml else ['CPUExecutionProvider']
    sess = ort.InferenceSession(cfg['model_path'], so, providers=provs)
    active_prov = sess.get_providers()[0]
    inp_name = sess.get_inputs()[0].name
    is_gpu = active_prov.startswith('Dml')

    ff = cfg['ffmpeg']
    frame_bytes = in_w * in_h * 3
    tmp_video = cfg['tmp_video_path']
    enc_err_path = cfg['enc_err_path']
    last_err = ''

    for u in vurls[:3]:
        if cancelled():
            raise CancelledErr()
        dec = None
        enc = None
        try:
            vf = 'fps=%.6g,scale=%d:%d:flags=lanczos,setsar=1,format=rgb24' % (fps, in_w, in_h)
            dcmd = [ff, '-hide_banner', '-loglevel', 'error', '-nostdin'] + net_args(u)
            if start > 0:
                dcmd += ['-ss', '%.3f' % start]
            dcmd += ['-i', u, '-t', '%.3f' % seconds, '-an', '-sn', '-vf', vf,
                     '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
            ec_cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
                      '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (out_w, out_h), '-r', '%.6g' % fps,
                      '-i', 'pipe:0', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '17',
                      '-pix_fmt', 'yuv420p', tmp_video]
            dec_err_f = open(cfg['dec_err_path'], 'wb')
            enc_err_f = open(enc_err_path, 'wb')
            dec = subprocess.Popen(dcmd, stdout=subprocess.PIPE, stderr=dec_err_f, bufsize=frame_bytes * 2, creationflags=NO_WIN)
            enc = subprocess.Popen(ec_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=enc_err_f, creationflags=NO_WIN)
            write_status({'running': True, 'provider': active_prov, 'stage': 'AI 超清推理中（%s）' % ('DirectML 显卡' if is_gpu else 'CPU'),
                          'pct': 5, 'frames': 0})
            frames = 0
            t0 = time.time()
            while frames < expected:
                if cancelled():
                    raise CancelledErr()
                buf = read_exact(dec.stdout, frame_bytes)
                if buf is None or len(buf) < frame_bytes:
                    break
                x = np.frombuffer(buf, dtype=np.uint8).reshape(1, in_h, in_w, 3).transpose(0, 3, 1, 2)
                x = np.ascontiguousarray(x, dtype=np.float32) * (1.0 / 255.0)
                if is_gpu:
                    y = sess.run(None, {inp_name: x})[0][0]
                else:
                    y = tiled_infer(sess, inp_name, x)[0]
                y = np.clip(y.transpose(1, 2, 0), 0.0, 1.0)
                ob = np.ascontiguousarray(y * 255.0 + 0.5).astype(np.uint8).tobytes()
                enc.stdin.write(ob)
                if cfg.get('ref_frame_index') is not None and not state.get('ref_saved') and frames == int(cfg['ref_frame_index']):
                    with open(cfg['ref_in_rgb'], 'wb') as rf:
                        rf.write(buf)
                    with open(cfg['ref_out_rgb'], 'wb') as rf:
                        rf.write(ob)
                    state['ref_saved'] = True
                frames += 1
                if frames == 1 or frames % 2 == 0 or frames == expected:
                    dt = max(0.01, time.time() - t0)
                    rate = frames / dt
                    eta = (expected - frames) / max(0.05, rate)
                    pct = int(min(97, 5 + 92.0 * frames / max(1, expected)))
                    write_status({'frames': frames, 'pct': pct, 'fps_infer': round(rate, 2), 'eta_sec': round(max(0.0, eta), 1)})
            try:
                dec.stdout.close()
            except Exception:
                pass
            if dec.poll() is None:
                dec.terminate()
            try:
                dec.wait(timeout=6)
            except Exception:
                dec.kill()
            dec_err_f.close()
            enc.stdin.close()
            enc_rc = enc.wait(timeout=90)
            enc_err_f.close()
            if frames < 1:
                raise RuntimeError('未能从视频源解码出画面帧')
            if enc_rc != 0 or not os.path.isfile(tmp_video) or os.path.getsize(tmp_video) < 1000:
                err_txt = ''
                try:
                    err_txt = open(enc_err_path, 'rb').read()[-2000:].decode('utf-8', 'replace')
                except Exception:
                    pass
                raise RuntimeError('H.264 视频编码失败：' + clean_msg(err_txt))
            break
        except CancelledErr:
            try:
                if dec and dec.poll() is None:
                    dec.kill()
            except Exception:
                pass
            try:
                if enc and enc.poll() is None:
                    enc.kill()
            except Exception:
                pass
            raise
        except Exception as e:
            last_err = str(e)
            try:
                if dec and dec.poll() is None:
                    dec.kill()
            except Exception:
                pass
            try:
                if enc and enc.poll() is None:
                    enc.kill()
            except Exception:
                pass
            continue

    if not os.path.isfile(tmp_video) or os.path.getsize(tmp_video) < 1000:
        raise RuntimeError('视频解码/超清渲染失败：' + clean_msg(last_err or '所有视频源均不可用'))

    final_src = tmp_video
    mux_tmp = cfg['mux_path']
    if aurls and not cancelled():
        write_status({'stage': '封装原始音轨…', 'pct': 98})
        for au in aurls[:2]:
            try:
                mcmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', tmp_video]
                mcmd += net_args(au)
                if start > 0:
                    mcmd += ['-ss', '%.3f' % start]
                mcmd += ['-i', au, '-map', '0:v:0', '-map', '1:a:0?',
                         '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-t', '%.3f' % seconds,
                         '-movflags', '+faststart', mux_tmp]
                r = subprocess.run(mcmd, capture_output=True, timeout=90, creationflags=NO_WIN)
                if r.returncode == 0 and os.path.isfile(mux_tmp) and os.path.getsize(mux_tmp) > os.path.getsize(tmp_video) * 0.5:
                    final_src = mux_tmp
                    break
            except Exception:
                pass
    if cancelled():
        raise CancelledErr()
    os.replace(final_src, cfg['output_path'])
    if os.path.isfile(mux_tmp):
        try:
            os.remove(mux_tmp)
        except Exception:
            pass
    fsize = os.path.getsize(cfg['output_path'])
    write_status({
        'running': False, 'done': True, 'ok': True, 'cancelled': False, 'pct': 100, 'stage': '超清渲染完成',
        'error': '', 'output_path': cfg['output_path'],
        'output_url': '/api/sr_live/output/' + cfg['output_name'], 'file_size': fsize,
    })

try:
    main()
except CancelledErr:
    write_status({'running': False, 'done': True, 'ok': False, 'cancelled': True, 'error': '', 'stage': '已取消'})
    sys.exit(3)
except Exception as e:
    write_status({'running': False, 'done': True, 'ok': False, 'cancelled': False, 'error': clean_msg(e), 'stage': '渲染失败'})
    sys.exit(1)
'''


def _ensure_worker_script():
    d = _models_dir()
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, '_sr_worker.py')
    data = _WORKER_CODE.encode('utf-8')
    need = True
    try:
        if os.path.isfile(p) and os.path.getsize(p) == len(data):
            with open(p, 'rb') as f:
                need = (f.read() != data)
    except Exception:
        need = True
    if need:
        tmp = p + '.tmp.%d' % os.getpid()
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, p)
    return p


def _read_json_file(p):
    try:
        with open(p, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _monitor_render(rid, proc, job):
    cancel_path = job['cancel_path']
    last_sig = None
    cancel_at = None
    killed_once = False
    while True:
        time.sleep(0.25)
        with _LOCK:
            cur_id = _RENDER.get('id')
            cur_cancel = bool(_RENDER.get('cancel_requested'))
        if cur_id != rid:
            if proc.poll() is None:
                _kill_tree(proc)
            return

        st = _read_json_file(job['status_path'])
        if st and isinstance(st, dict):
            sig = (st.get('pct'), st.get('frames'), st.get('done'), st.get('ts'))
            if sig != last_sig:
                last_sig = sig
                with _LOCK:
                    if _RENDER.get('id') == rid:
                        for k in ('stage', 'pct', 'frames', 'expected_frames', 'fps_infer', 'eta_sec',
                                  'out_width', 'out_height', 'src_width', 'src_height', 'provider',
                                  'output_url', 'output_path', 'file_size', 'ref_saved'):
                            if k in st:
                                _RENDER[k] = st[k]
                        _RENDER['ts'] = time.time()

        if (cur_cancel or os.path.exists(cancel_path)) and cancel_at is None:
            cancel_at = time.time()
            try:
                open(cancel_path, 'w').write('1')
            except Exception:
                pass

        rc = proc.poll()
        if rc is not None:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
            break
        if cancel_at is not None and not killed_once and time.time() - cancel_at > 2.5:
            _kill_tree(proc)
            killed_once = True  # 只强杀一次，继续等回收

    st = _read_json_file(job['status_path']) or {}
    was_cancel = False
    with _LOCK:
        was_cancel = bool(_RENDER.get('cancel_requested')) or bool(st.get('cancelled'))
    ok = bool(st.get('ok')) and os.path.isfile(job['output_path']) and os.path.getsize(job['output_path']) > 0
    if was_cancel and not ok:
        try:
            if os.path.isfile(job['output_path']):
                os.remove(job['output_path'])
        except Exception:
            pass
        err = ''
    elif ok:
        err = ''
    else:
        err = str(st.get('error') or ('超清子进程异常退出（代码 %s）' % proc.returncode))[:240]
        try:
            if os.path.isfile(job['output_path']):
                os.remove(job['output_path'])
        except Exception:
            pass

    out_url = st.get('output_url') or ('/api/sr_live/output/' + job['output_name'])
    with _LOCK:
        if _RENDER.get('id') == rid:
            _RENDER.update({
                'running': False, 'done': True, 'cancelled': bool(was_cancel and not ok),
                'task_ok': bool(ok), 'error': err, 'pct': 100 if ok else _RENDER.get('pct', 0),
                'stage': '超清渲染完成' if ok else ('已取消' if was_cancel and not ok else '渲染失败'),
                'ts': time.time(),
            })
            if ok:
                _RENDER['output_url'] = out_url
                _RENDER['output_path'] = job['output_path']
                try:
                    _RENDER['file_size'] = os.path.getsize(job['output_path'])
                except Exception:
                    pass

    # 清理含 Cookie 的 job json 和临时分段文件，避免鉴权信息落盘残留
    for p in (job.get('job_json'), job.get('tmp_video'), job.get('mux_path')):
        try:
            if p and os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass
    if ok:
        for p in (job.get('log_path'), job.get('enc_err_path'), job.get('dec_err_path'), cancel_path):
            try:
                if p and os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass
    _RENDER_INTERNAL.update({'proc': None})
    _prune_outputs()


def _prune_outputs(keep=20):
    try:
        d = _output_dir()
        files = [os.path.join(d, fn) for fn in os.listdir(d) if fn.endswith('.mp4') and not fn.endswith('.part.mp4')]
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for p in files[keep:]:
            try:
                os.remove(p)
            except Exception:
                pass
    except Exception:
        pass


def _safe_load_library_item(key):
    try:
        lib_path = os.path.join(paths.dir('library'), 'library.json')
        with open(lib_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        for it in data.get('items') or []:
            if it.get('key') == key or (it.get('bvid') == key and key):
                return it
    except Exception:
        pass
    return None


def _extract_bvid(s):
    m = re.search(r'BV[0-9A-Za-z]{10}', str(s or ''))
    return m.group(0) if m else ''


def _resolve_source(key_or_item, qn=0, url=''):
    """返回 (item_dict_or_none, src_key, title, video_urls, audio_urls, headers, src_meta, local_path)"""
    item = dict(key_or_item) if isinstance(key_or_item, dict) else None
    s = '' if (isinstance(key_or_item, dict) or key_or_item is None) else str(key_or_item).strip()
    src_key = str((item or {}).get('key') or '') if item else s
    title = str((item or {}).get('title') or '') if item else ''
    video_urls, audio_urls = [], []
    local_path = ''
    src_meta = {}
    last_fetch_err = ''

    if url and (os.path.isfile(url) or url.startswith('http://') or url.startswith('https://')):
        video_urls = [url]
    elif s and os.path.isfile(s):
        local_path = os.path.abspath(s)
        video_urls = [local_path]
        src_key = src_key or os.path.basename(local_path)

    app_mod = None
    if not video_urls:
        try:
            import app as app_mod
        except Exception:
            app_mod = None
        bvid = (item or {}).get('bvid') or _extract_bvid(s)
        if not item and app_mod is not None and s:
            try:
                item = app_mod.find_item(s)
            except Exception:
                item = None
        if not item and s:
            item = _safe_load_library_item(s)
        if not item and bvid and app_mod is not None:
            try:
                item = app_mod.item_from_bvid(bvid)
            except Exception:
                item = None
        if item:
            src_key = src_key or str(item.get('key') or item.get('bvid') or '')
            title = title or str(item.get('title') or '')
        else:
            try:
                if app_mod is not None and s and _extract_bvid(s):
                    item = app_mod.item_from_bvid(s)
            except Exception:
                pass
        if item and isinstance(item, dict) and app_mod is not None and getattr(item, 'get', None):
            it_copy = dict(item)
            if not it_copy.get('cid') and it_copy.get('bvid'):
                try:
                    fresh = app_mod.item_from_bvid(it_copy['bvid'])
                    if fresh and fresh.get('cid'):
                        it_copy = dict(fresh)
                except Exception:
                    pass
            if it_copy.get('cid'):
                try:
                    vu = app_mod.fetch_video(it_copy, qn=(int(qn) if qn else None))
                    video_urls = list(vu.get('urls') or [])
                    src_meta = {'src_w': int(vu.get('width') or 0), 'src_h': int(vu.get('height') or 0), 'src_fps': 0.0}
                    fr = str(vu.get('fps') or '')
                    if '/' in fr:
                        a, b = fr.split('/', 1)
                        src_meta['src_fps'] = float(a) / max(1.0, float(b))
                    elif fr:
                        src_meta['src_fps'] = float(fr or 0)
                except Exception as e:
                    last_fetch_err = str(e)[:120]
                    video_urls = []
                try:
                    if it_copy.get('bvid'):
                        pu = app_mod.fetch_playurl(it_copy)
                        audio_urls = list(pu.get('urls') or [])[:2]
                except Exception:
                    audio_urls = []

    if not video_urls and src_key and not local_path:
        # 回退走本机正在运行的 8766 视频流接口（由主后端处理 Referer/Cookie/Range）
        port = int(paths.get_server_cfg().get('port') or 8766)
        try:
            if app_mod is not None and getattr(app_mod, '_RUN_PORT', None):
                port = int(app_mod._RUN_PORT)
        except Exception:
            pass
        try:
            with open(os.path.join(paths.dir('config'), 'port.txt'), 'r', encoding='utf-8') as f:
                pv = int((f.read() or '').strip())
                if 0 < pv < 65536:
                    port = pv
        except Exception:
            pass
        vurl = 'http://127.0.0.1:%d/api/video/%s' % (port, urllib.parse.quote(src_key))
        if qn:
            vurl += '?qn=%d' % int(qn)
        video_urls = [vurl]

    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36',
               'Referer': 'https://www.bilibili.com/', 'Origin': 'https://www.bilibili.com'}
    if app_mod is not None and video_urls and not video_urls[0].startswith('http://127.0.0.1:'):
        try:
            ck = app_mod.full_cookie()
            if ck:
                headers['Cookie'] = ck
        except Exception:
            pass
    return item, (src_key or 'clip'), (title or src_key or '当前片段'), video_urls, audio_urls, headers, src_meta


def start_render(key_or_item, seconds=8, model_id=DEFAULT_MODEL_ID, start=0, out_height=1080, fps=0, qn=0, url='', **extra):
    """后台渲染一段超清 MP4。
    key_or_item：曲库 key / BV号 / item dict / 本地视频路径 / 直接 URL；model_id：'anime6b' 或 'x4plus'。
    seconds：0.5~60（默认 8）；start：起始秒；out_height：目标输出高度（默认 1080，352~2160，宽按源比例取 16 倍数且≤3840）；
    fps：输出帧率（默认 min(源帧率, 24)）；qn：片源清晰度请求值（默认 0 自动最高可用）。
    返回 {'ok': True, 'id': rid, 'running': True, ...}；模型/环境未部署或参数错误优雅返回 {'ok': False, 'code': ..., 'error': ...}。"""
    try:
        mid = _norm_model_id(model_id)
        if not mid:
            return {'ok': False, 'error': '未知的超清模型：%s' % str(model_id or '')}
        sec = float(seconds if seconds is not None else 8)
        if sec <= 0 or sec > 60:
            return {'ok': False, 'error': '渲染时长需在 0.5～60 秒之间'}
        sec = max(0.5, sec)
        start_f = max(0.0, float(start or 0))
        out_h = int(out_height or 1080)
        out_h = max(352, min(2160, out_h))

        with _LOCK:
            if _RENDER.get('running'):
                return {'ok': False, 'running': True, 'code': 'render_running',
                        'error': '已有片段正在超清渲染中，请等待完成或先取消', 'progress': dict(_RENDER)}

        if not _model_installed(mid):
            return {'ok': False, 'code': 'model_not_installed', 'model_id': mid,
                    'error': '「%s」模型尚未下载，请先点击「下载模型」' % MODELS[mid]['name']}
        env = _find_runtime()
        if not env.get('ready'):
            return {'ok': False, 'code': 'env_not_ready', 'model_id': mid,
                    'error': 'AI 推理环境未就绪（需要 onnxruntime-directml 运行库），请先完成安装：%s' % str(env.get('error') or '')[:80]}
        ff = _ffmpeg()
        if not ff:
            return {'ok': False, 'code': 'ffmpeg_missing', 'error': '未找到 ffmpeg，无法解码/编码超清片段'}

        item, src_key, title, video_urls, audio_urls, headers, src_meta = _resolve_source(key_or_item, qn=qn, url=url)
        if not video_urls:
            return {'ok': False, 'code': 'no_video_url', 'error': '未能获取该曲目的视频流地址，请确认曲目可播放'}

        rid = 'sr_' + time.strftime('%Y%m%d_%H%M%S') + '_' + os.urandom(3).hex()
        jd = os.path.join(_jobs_dir(), rid)
        od = _output_dir()
        os.makedirs(jd, exist_ok=True)
        os.makedirs(od, exist_ok=True)
        out_name = rid + '.mp4'
        output_path = os.path.join(od, out_name)
        worker_py = _ensure_worker_script()
        job_json = os.path.join(jd, 'job.json')
        log_path = os.path.join(jd, 'worker.log')
        job = {
            'pkgs_dir': env['pkgs_dir'], 'model_path': _model_path(mid), 'model_id': mid,
            'ffmpeg': ff, 'ffprobe': _ffprobe(ff), 'video_urls': video_urls, 'audio_urls': audio_urls,
            'headers': headers, 'start': start_f, 'seconds': sec, 'out_height': out_h, 'fps': float(fps or 0),
            'status_path': os.path.join(jd, 'status.json'),
            'cancel_path': os.path.join(jd, 'cancel.flag'),
            'tmp_video_path': os.path.join(jd, 'video_only.mp4'),
            'mux_path': os.path.join(jd, 'mux.mp4'),
            'enc_err_path': os.path.join(jd, 'enc_err.log'),
            'dec_err_path': os.path.join(jd, 'dec_err.log'),
            'output_path': output_path, 'output_name': out_name,
        }
        for k in ('src_w', 'src_h', 'src_fps'):
            if src_meta.get(k):
                job[k] = src_meta[k]
        if extra.get('ref_frame_index') is not None:
            try:
                job['ref_frame_index'] = max(0, int(extra['ref_frame_index']))
            except Exception:
                pass
            job['ref_in_rgb'] = os.path.join(jd, 'ref_in.rgb')
            job['ref_out_rgb'] = os.path.join(jd, 'ref_out.rgb')
        with open(job_json, 'w', encoding='utf-8') as f:
            json.dump(job, f, ensure_ascii=False)
        job['job_json'] = job_json

        log_f = open(log_path, 'wb')
        try:
            proc = subprocess.Popen([env['python'], worker_py, job_json],
                                    stdin=subprocess.DEVNULL, stdout=log_f, stderr=subprocess.STDOUT,
                                    cwd=jd, env=_clean_child_env(), creationflags=NO_WIN)
        finally:
            log_f.close()
        job['log_path'] = log_path

        with _LOCK:
            _RENDER.update({
                'running': True, 'id': rid, 'model_id': mid, 'key': src_key, 'title': title,
                'stage': '启动 AI 超清引擎…', 'pct': 0, 'done': False, 'task_ok': False,
                'cancelled': False, 'cancel_requested': False, 'error': '', 'frames': 0,
                'expected_frames': 0, 'fps_infer': 0, 'eta_sec': 0,
                'out_width': 0, 'out_height': out_h, 'src_width': 0, 'src_height': 0,
                'provider': '', 'output_url': '', 'output_path': output_path, 'file_size': 0, 'ts': time.time(),
            })
        _RENDER_INTERNAL.update({'proc': proc, 'cancel_path': job['cancel_path'], 'log_path': log_path, 'job_json': job_json, 'job_dir': jd})
        threading.Thread(target=_monitor_render, args=(rid, proc, job), daemon=True, name='bm-sr-render-mon').start()
        return {'ok': True, 'running': True, 'id': rid, 'render_id': rid, 'model_id': mid,
                'seconds': sec, 'out_height': out_h, 'progress': get_render_progress()}
    except Exception as e:
        return {'ok': False, 'error': '启动超清渲染失败：%s' % str(e)[:180]}


def cancel_render():
    try:
        with _LOCK:
            running = bool(_RENDER.get('running'))
            rid = _RENDER.get('id')
            if running:
                _RENDER['cancel_requested'] = True
                _RENDER['stage'] = '正在取消超清渲染…'
        if not running:
            return {'ok': True, 'cancelled': False, 'running': False, 'message': '当前没有正在进行的超清渲染'}
        cp = os.path.join(_jobs_dir(), rid, 'cancel.flag')
        try:
            os.makedirs(os.path.dirname(cp), exist_ok=True)
            with open(cp, 'w') as f:
                f.write('1')
        except Exception:
            pass
        return {'ok': True, 'cancelled': True, 'running': True, 'id': rid}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:120]}


def status():
    try:
        env = _find_runtime()
        models = []
        for mid, info in MODELS.items():
            models.append({
                'id': mid, 'model_id': mid, 'name': info['name'], 'label': info['label'], 'desc': info['desc'],
                'size': info['size'], 'size_mb': round(info['size'] / 1048576.0, 2), 'scale': info['scale'],
                'installed': _model_installed(mid), 'url': info['url'], 'filename': info['filename'],
            })
        with _LOCK:
            inst = dict(_INSTALL)
        if inst.get('running'):
            inst['progress'] = inst.get('pct', 0)
        def_mid = DEFAULT_MODEL_ID
        m_installed = _model_installed(def_mid)
        env_ready = bool(env.get('ready'))
        ready = bool(m_installed and env_ready)
        hint = ''
        if not env_ready:
            hint = 'AI 推理环境未就绪（点击「下载模型」会自动补齐 onnxruntime-directml 运行库）'
        elif not m_installed:
            hint = '所选模型尚未下载，下载后即可渲染超清片段'
        render = get_render_progress()
        return {
            'ok': True,
            'api_version': 1,
            'ready': ready,
            'env_ready': env_ready,
            'model_installed': m_installed,
            'default_model': def_mid,
            'model_id': def_mid,
            'models': models,
            'model_dir': _models_dir(),
            'output_dir': _output_dir(),
            'env': {
                'ready': env_ready, 'providers': env.get('providers') or [],
                'runtime': 'onnxruntime-directml', 'ort': env.get('ort', ''),
                'error': '' if env_ready else str(env.get('error') or '')[:120],
            },
            'install': inst,
            'installing': bool(inst.get('running')),
            'render': render,
            'progress': render,
            'hint': hint,
            'ts': time.time(),
        }
    except Exception as e:
        return {'ok': False, 'error': str(e)[:180], 'ready': False, 'env_ready': False, 'models': []}


def _send_json(handler, code, obj):
    try:
        import app as app_mod
        if hasattr(app_mod, 'send_json'):
            app_mod.send_json(handler, code, obj)
            return
    except Exception:
        pass
    body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    try:
        handler.send_response(code)
        handler.send_header('Content-Type', 'application/json; charset=utf-8')
        handler.send_header('Content-Length', str(len(body)))
        handler.send_header('Cache-Control', 'no-store')
        handler.end_headers()
        if getattr(handler, 'command', '') != 'HEAD':
            handler.wfile.write(body)
    except Exception:
        pass


def _resolve_output_file(key_or_id=None):
    od = os.path.realpath(_output_dir())
    raw = str(key_or_id or '').strip()
    if raw and '/api/sr_live/output/' in raw:
        raw = raw.split('/api/sr_live/output/', 1)[1]
    raw = urllib.parse.unquote(raw).split('?')[0].strip('/')
    if raw in ('', 'latest', 'output', 'output.mp4'):
        try:
            with _LOCK:
                p = _RENDER.get('output_path') or ''
            if p and os.path.isfile(p):
                return p
            files = [os.path.join(_output_dir(), fn) for fn in os.listdir(_output_dir())
                     if fn.endswith('.mp4') and not fn.endswith('.part.mp4') and os.path.isfile(os.path.join(_output_dir(), fn))]
            if files:
                files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
                return files[0]
        except Exception:
            pass
        return ''
    name = os.path.basename(raw)
    if name != raw or name in ('.', '..') or '..' in name:
        return ''
    if not name.endswith('.mp4'):
        name = name + '.mp4'
    p = os.path.realpath(os.path.join(od, name))
    try:
        if os.path.commonpath([od, p]) != od:
            return ''
    except Exception:
        return ''
    return p if os.path.isfile(p) else ''


def serve_output(handler, key_or_id=None, head_only=False):
    """直接向 BaseHTTPRequestHandler 风格的 handler 发送 MP4（支持 Range/HEAD/206/416）。

    app.py 接法：
      GET:  sr_live.serve_output(self, id_or_none, head_only=False); return
      HEAD: sr_live.serve_output(self, id_or_none, head_only=True);  return
    返回值：成功开始发送视频返回 True；已写 404/416 错误响应返回 False（两种情况路由层都直接 return，不要重复写响应）。
    """
    path = _resolve_output_file(key_or_id)
    if not path or not os.path.isfile(path):
        _send_json(handler, 404, {'ok': False, 'error': '还没有生成好的超清视频（或该渲染任务尚未完成）'})
        return False
    try:
        size = os.path.getsize(path)
    except Exception:
        _send_json(handler, 404, {'ok': False, 'error': '超清视频文件不可读'})
        return False
    if size <= 0:
        _send_json(handler, 404, {'ok': False, 'error': '超清视频文件为空'})
        return False
    start, end = 0, size - 1
    status_code = 200
    rng = handler.headers.get('Range') if getattr(handler, 'headers', None) else None
    if rng:
        m = re.match(r'bytes=(\d*)-(\d*)', rng.strip())
        if m:
            a, b = m.group(1), m.group(2)
            if a == '' and b != '':
                n = int(b)
                start = max(0, size - n) if n > 0 else size
            elif a != '':
                start = int(a)
                if b:
                    end = min(size - 1, int(b))
            if start >= size or start > end:
                try:
                    handler.send_response(416)
                    handler.send_header('Content-Range', 'bytes */%d' % size)
                    handler.send_header('Content-Length', '0')
                    handler.send_header('Accept-Ranges', 'bytes')
                    handler.end_headers()
                except Exception:
                    pass
                return False
            status_code = 206
    length = end - start + 1
    is_head = bool(head_only or getattr(handler, 'command', '') == 'HEAD')
    try:
        handler.send_response(status_code)
        handler.send_header('Content-Type', 'video/mp4')
        handler.send_header('Accept-Ranges', 'bytes')
        handler.send_header('Content-Length', str(length))
        if status_code == 206:
            handler.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
        handler.send_header('Cache-Control', 'no-store')
        handler.end_headers()
        if is_head:
            return True
        with open(path, 'rb') as f:
            f.seek(start)
            remain = length
            while remain > 0:
                chunk = f.read(min(262144, remain))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remain -= len(chunk)
    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
        pass
    except Exception:
        pass
    return True
