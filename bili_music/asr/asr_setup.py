#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机离线识别（faster-whisper）可选组件的按需下载与隔离部署。

设计要点：
- 不强制打进 EXE：客户用到本地字幕功能时，再从网络源下载模型与 Python 运行依赖。
- 不污染系统 Python：运行依赖统一 pip --target 装进独立目录 runtime_pkgs，用官方 pip wheel 解压做引导器
  （绕开部分机器上已损坏的 pip 安装），模型放外置 models/faster-whisper-small 目录。
- 纯标准库实现，模块级不 import app，避免与主服务循环依赖。
"""
import os
import re
import sys
import json
import time
import shutil
import zipfile
import threading
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import paths

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

MODEL_NAME = 'faster-whisper-small'
MODEL_FILES = [
    ('config.json', 1000, 2370),
    ('vocabulary.txt', 100000, 459861),
    ('tokenizer.json', 500000, 2203239),
    ('model.bin', 400 * 1024 * 1024, 483546902),
]
MODEL_BASES = [
    'https://hf-mirror.com/Systran/faster-whisper-small/resolve/main/',
    'https://huggingface.co/Systran/faster-whisper-small/resolve/main/',
]
PIP_INDEXES = [
    'https://mirrors.aliyun.com/pypi/simple/',
    'https://pypi.org/simple',
]
PYPI_SIMPLE_PIP = [
    'https://mirrors.aliyun.com/pypi/simple/pip/',
    'https://pypi.org/simple/pip/',
]

PARALLEL_MIN_BYTES = 32 * 1024 * 1024
PARALLEL_CHUNKS = 8

_LOCK = threading.RLock()
_STATE = {
    'state': 'idle',        # idle | downloading | done | error
    'stage': '',
    'detail': '',
    'percent': 0,
    'done_bytes': 0,
    'total_bytes': 0,
    'error': '',
}
_WORKER_PY_CACHE = {'ts': 0.0, 'py': None, 'ok': False}


def model_dir():
    return os.path.join(paths.dir('asr'), 'models', MODEL_NAME)


def pkgs_dir():
    return os.path.join(paths.dir('asr'), 'runtime_pkgs')


def pip_bootstrap_dir():
    return os.path.join(paths.dir('asr'), 'pip_bootstrap')


def _legacy_model_dirs():
    return [
        paths.resource_path(os.path.join('asr_models', MODEL_NAME)),
        os.path.join(paths.SOURCE_DIR, 'asr_models', MODEL_NAME),
    ]


def _dir_has_model(d):
    if not d or not os.path.isdir(d):
        return False
    for name, min_sz, _exp in MODEL_FILES:
        p = os.path.join(d, name)
        try:
            if os.path.getsize(p) < min_sz:
                return False
        except Exception:
            return False
    return True


def is_model_ready():
    if _dir_has_model(model_dir()):
        return True
    return any(_dir_has_model(d) for d in _legacy_model_dirs())


def effective_model_dir():
    if _dir_has_model(model_dir()):
        return model_dir()
    for d in _legacy_model_dirs():
        if _dir_has_model(d):
            return d
    return model_dir()


def _marker_path():
    return os.path.join(pkgs_dir(), '_bm_runtime_ok.json')


def external_pkgs_ready():
    if not os.path.isfile(_marker_path()):
        return False
    p = pkgs_dir()
    return (os.path.isfile(os.path.join(p, 'faster_whisper', '__init__.py'))
            and os.path.isdir(os.path.join(p, 'ctranslate2')))


def _py311_candidate():
    for p in (
        os.environ.get('BM_ASR_PY'),
        os.path.join(os.path.expanduser('~'), '.pyenv', 'pyenv-win', 'versions', '3.11.9', 'python.exe'),
    ):
        if p and os.path.isfile(p):
            return p
    return None


def legacy_runtime_python():
    """非打包环境下，仅当旧 Python 3.11 环境实际能正常 import faster-whisper（ctranslate2>=4）时复用。"""
    if getattr(sys, 'frozen', False) or paths.IS_FROZEN:
        return None
    now = time.time()
    c = _WORKER_PY_CACHE
    if now - c['ts'] < 300:
        return c['py'] if c['ok'] else None
    py = _py311_candidate()
    ok = False
    if py:
        code = ('import sys, ctranslate2\n'
                'v = tuple(int(x) for x in ctranslate2.__version__.split(".")[:2])\n'
                'assert v >= (4, 0), ctranslate2.__version__\n'
                'import faster_whisper\n')
        env = dict(os.environ)
        for k in ('PYTHONPATH', 'PYTHONHOME'):
            env.pop(k, None)
        try:
            r = subprocess.run([py, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=25, env=env, creationflags=NO_WIN)
            ok = (r.returncode == 0)
        except Exception:
            ok = False
    c.update({'ts': now, 'py': py if ok else None, 'ok': ok})
    return c['py'] if ok else None


def is_runtime_ready():
    return external_pkgs_ready() or bool(legacy_runtime_python())


def is_ready():
    return is_model_ready() and is_runtime_ready()


def status():
    model_mb = round(os.path.getsize(os.path.join(model_dir(), 'model.bin')) / 1048576.0, 1) \
        if os.path.isfile(os.path.join(model_dir(), 'model.bin')) else 461.2
    st = dict(_STATE)
    st.update({
        'ok': True,
        'model_ready': is_model_ready(),
        'runtime_ready': is_runtime_ready(),
        'ready': is_ready(),
        'model_dir': effective_model_dir(),
        'target_model_dir': model_dir(),
        'pkgs_dir': pkgs_dir(),
        'model_mb': model_mb,
    })
    return st


def _set_state(**kw):
    with _LOCK:
        _STATE.update(kw)


def _fetch(url, timeout=30, headers=None):
    hdrs = {'User-Agent': UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    return urllib.request.urlopen(req, timeout=timeout)


def _download_small(urls, dest, on_bytes=None):
    """小文件下载：依次尝试候选 URL，写 .part 完成后原子改名。返回文件字节数。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    last = ''
    for url in urls:
        part = dest + '.part'
        try:
            if os.path.exists(part):
                os.remove(part)
            with _fetch(url, timeout=40) as r, open(part, 'wb') as f:
                while True:
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
                    if on_bytes:
                        on_bytes(len(b))
            os.replace(part, dest)
            return os.path.getsize(dest)
        except Exception as e:
            last = repr(e)[:100]
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
    raise RuntimeError('下载失败：' + (last or dest))


# ----------------------------------------------------------------------------
# 大模型文件多线程分片下载（突破单连接 ~0.5MB/s 限速）
# ----------------------------------------------------------------------------
def _probe_range(url):
    try:
        with _fetch(url, timeout=25, headers={'Range': 'bytes=0-0'}) as r:
            cr = r.headers.get('Content-Range') or ''
            m = re.search(r'bytes\s+\d+-\d+/(\d+)', cr)
            if m and r.status in (200, 206):
                return url, int(m.group(1))
    except Exception:
        return None, 0
    return None, 0


def _fetch_range_to_file(base_url, start, end, part_path, on_bytes, expected):
    """下载 [start, end] 字节区间到 part_path（失败换镜像重试，每片最多 4 次）。"""
    last = ''
    for attempt in range(4):
        url = base_url
        written = 0
        try:
            # 若之前已有部分进度则从断点续写
            if os.path.isfile(part_path):
                written = os.path.getsize(part_path)
                if written > expected:
                    os.remove(part_path)
                    written = 0
            req_headers = {'Range': 'bytes=%d-%d' % (start + written, end)} if written else {'Range': 'bytes=%d-%d' % (start, end)}
            mode = 'ab' if written else 'wb'
            with _fetch(url, timeout=45, headers=req_headers) as r, open(part_path, mode) as f:
                if r.status != 206 and not written:
                    raise RuntimeError('服务器不支持分片 Range（HTTP %s）' % r.status)
                while True:
                    b = r.read(512 * 1024)
                    if not b:
                        break
                    f.write(b)
                    written += len(b)
                    on_bytes(len(b))
            if written == expected:
                return
            last = '分片大小不符 %d != %d' % (written, expected)
        except Exception as e:
            last = repr(e)[:100]
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError('分片下载失败：' + last)


def download_model_file(name, min_sz, expect_sz, dest, progress_cb):
    """下载单个模型文件到 dest（已完整存在则跳过）。"""
    if os.path.isfile(dest) and os.path.getsize(dest) >= min_sz:
        if progress_cb:
            progress_cb(os.path.getsize(dest), os.path.getsize(dest))
        return

    # 找到支持分片的镜像与精确大小
    chosen_url, total = None, 0
    for base in MODEL_BASES:
        u, sz = _probe_range(base + name)
        if u:
            chosen_url, total = u, sz
            break
    if not chosen_url:
        # 不支持 Range 探测的镜像退化为普通流式下载
        urls = [b + name for b in MODEL_BASES]
        done = [0]

        def _on(n):
            done[0] += n
            if progress_cb:
                progress_cb(done[0], 0)

        return _download_small(urls, dest, _on)

    if total < PARALLEL_MIN_BYTES:
        part = dest + '.part'
        done = [0]
        last = ''
        for base in MODEL_BASES:
            try:
                if os.path.exists(part):
                    os.remove(part)
                with _fetch(base + name, timeout=40) as r, open(part, 'wb') as f:
                    while True:
                        b = r.read(256 * 1024)
                        if not b:
                            break
                        f.write(b)
                        done[0] += len(b)
                        if progress_cb:
                            progress_cb(done[0], total)
                if os.path.getsize(part) == total:
                    os.replace(part, dest)
                    return
            except Exception as e:
                last = repr(e)[:100]
        raise RuntimeError('模型小文件下载失败：' + last)

    # 大文件分片并行下载
    n_chunks = PARALLEL_CHUNKS
    per = total // n_chunks
    ranges = []
    for i in range(n_chunks):
        s = i * per
        e = total - 1 if i == n_chunks - 1 else (s + per - 1)
        ranges.append((s, e, e - s + 1))

    # 记录已存在的有效分片文件大小作为初始进度（支持崩溃后重进继续下）
    initial_done = 0
    for i, (s, e, exp) in enumerate(ranges):
        pp = dest + '.part%d' % i
        if os.path.isfile(pp):
            sz = os.path.getsize(pp)
            if 0 <= sz <= exp:
                initial_done += sz
    state_bytes = [initial_done]
    lock = threading.Lock()
    if progress_cb:
        progress_cb(initial_done, total)

    def on_chunk_bytes(n):
        with lock:
            state_bytes[0] += n
            cur = state_bytes[0]
        if progress_cb:
            progress_cb(cur, total)

    base_for_file = chosen_url
    with ThreadPoolExecutor(max_workers=n_chunks) as ex:
        futs = []
        for i, (s, e, exp) in enumerate(ranges):
            pp = dest + '.part%d' % i
            futs.append(ex.submit(_fetch_range_to_file, base_for_file, s, e, pp, on_chunk_bytes, exp))
        for f in futs:
            f.result()

    tmp_full = dest + '.part'
    with open(tmp_full, 'wb') as out:
        for i in range(n_chunks):
            pp = dest + '.part%d' % i
            with open(pp, 'rb') as inf:
                shutil.copyfileobj(inf, out, 1024 * 1024)
    if os.path.getsize(tmp_full) != total:
        raise RuntimeError('合并后的模型文件大小不正确')
    os.replace(tmp_full, dest)
    for i in range(n_chunks):
        pp = dest + '.part%d' % i
        try:
            os.remove(pp)
        except Exception:
            pass


# ----------------------------------------------------------------------------
# 运行库安装（pip wheel 自解压引导 + --target 隔离目录）
# ----------------------------------------------------------------------------
def _ver_tuple(s):
    out = []
    for x in re.split(r'[.\-]', str(s or '')):
        out.append(int(x) if x.isdigit() else 0)
    return tuple(out[:4])


def ensure_pip_bootstrap(on_stage=None):
    bdir = pip_bootstrap_dir()
    init_py = os.path.join(bdir, 'pip', '__init__.py')
    # 校验引导器是最新版 pip 且能正常导入（避免旧版 six 与 Python 3.13 冲突）
    check_code = "import sys; sys.path.insert(0, %r); import pip; assert tuple(int(x) for x in pip.__version__.split('.')[:2]) >= (24, 0); from pip._internal.cli.main import main; print(pip.__version__)" % bdir
    if os.path.isfile(init_py):
        try:
            r = subprocess.run([sys.executable, '-c', check_code], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=20, creationflags=NO_WIN)
            if r.returncode == 0:
                return bdir
        except Exception:
            pass
    shutil.rmtree(bdir, ignore_errors=True)
    if on_stage:
        on_stage('正在准备离线安装器 pip…')
    whl_path = os.path.join(paths.dir('asr'), 'pip_bootstrap.whl')
    # 先通过官方 PyPI JSON 拿最新版本号（权威、不依赖 HTML 链接排序）
    latest_ver = ''
    official_whl = ''
    try:
        with _fetch('https://pypi.org/pypi/pip/json', timeout=20) as r:
            j = json.loads(r.read().decode('utf-8'))
        latest_ver = str(j.get('info', {}).get('version') or '')
        for f in j.get('urls') or []:
            if str(f.get('filename', '')).endswith('py3-none-any.whl'):
                official_whl = f.get('url') or ''
                break
    except Exception:
        pass
    wheel_urls = []
    for idx_url in PYPI_SIMPLE_PIP:
        try:
            with _fetch(idx_url, timeout=20) as r:
                html = r.read().decode('utf-8', 'replace')
            found = re.findall(r'href=["\']([^"\']+py3-none-any\.whl)[^"\']*["\']', html)
            if not found:
                continue
            if latest_ver:
                exact = [f for f in found if ('pip-%s-' % latest_ver) in os.path.basename(f.split('?')[0])]
                if exact:
                    wheel_urls.append(urllib.parse.urljoin(idx_url, exact[-1]))
            # 兜底：按文件名版本号挑最高的稳定版
            def _vk(href):
                m = re.search(r'pip-([0-9]+(?:\.[0-9]+)*)-py3-none-any\.whl', href)
                return _ver_tuple(m.group(1)) if m else (0,)
            wheel_urls.append(urllib.parse.urljoin(idx_url, sorted(found, key=_vk)[-1]))
        except Exception:
            continue
    if official_whl:
        wheel_urls.append(official_whl)
    # 去重保序
    seen_u, uniq_urls = set(), []
    for u in wheel_urls:
        if u not in seen_u:
            seen_u.add(u)
            uniq_urls.append(u)
    if not uniq_urls:
        raise RuntimeError('获取 pip 安装器地址失败（网络不可达或镜像异常）')
    part = whl_path + '.part'
    last = ''
    for u in uniq_urls[:4]:
        try:
            if os.path.exists(part):
                os.remove(part)
            with _fetch(u, timeout=90) as r, open(part, 'wb') as f:
                while True:
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
            os.replace(part, whl_path)
            break
        except Exception as e:
            last = repr(e)[:100]
    else:
        raise RuntimeError('pip 安装器下载失败：' + last)
    os.makedirs(bdir, exist_ok=True)
    with zipfile.ZipFile(whl_path) as zf:
        zf.extractall(bdir)
    try:
        os.remove(whl_path)
    except Exception:
        pass
    if not os.path.isfile(init_py):
        raise RuntimeError('pip 引导器解压不完整')
    r = subprocess.run([sys.executable, '-c', check_code], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=20, creationflags=NO_WIN)
    if r.returncode != 0:
        raise RuntimeError('pip 引导器自检失败：' + r.stderr.decode('utf-8', 'replace')[-160:])
    return bdir


def _pip_cmd(bdir, pip_args):
    code = ('import sys\n'
            'sys.path.insert(0, %r)\n'
            'from pip._internal.cli.main import main\n'
            'sys.argv = ["pip"] + sys.argv[1:]\n'
            'sys.exit(main())\n') % bdir
    if getattr(sys, 'frozen', False) or paths.IS_FROZEN:
        return [sys.executable, '--bm-asr-pip', bdir] + pip_args
    return [sys.executable, '-X', 'utf8', '-c', code] + pip_args


def _run_pip_once(bdir, index_url, pkgs):
    cmd = _pip_cmd(bdir, [
        'install', '--disable-pip-version-check', '--no-warn-script-location',
        '--no-cache-dir', '--retries', '12', '--timeout', '120',
        '--upgrade', '--only-binary=:all:',
        '--target', pkgs, '-i', index_url, 'faster-whisper',
    ])
    env = dict(os.environ)
    for k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'):
        env.pop(k, None)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['PIP_ROOT_USER_ACTION'] = 'ignore'
    tail = []
    collected = [0]
    p = subprocess.Popen(cmd, cwd=paths.dir('asr'), env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         creationflags=NO_WIN)
    try:
        for raw in iter(p.stdout.readline, b''):
            s = raw.decode('utf-8', 'replace').strip()
            if not s:
                continue
            tail.append(s)
            if len(tail) > 30:
                tail.pop(0)
            low = s.lower()
            if low.startswith('collecting ') or low.startswith('downloading ') or low.startswith('installing collected'):
                collected[0] += 1
            if _STATE['state'] == 'downloading':
                short = s[:110]
                pct = min(52, max(_STATE['percent'], 4 + collected[0] * 2))
                _set_state(detail=short, percent=pct)
        p.stdout.close()
        rc = p.wait(timeout=30)
    finally:
        if p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass
    return rc, tail


def _verify_pkgs_import():
    pkgs = pkgs_dir()
    code = ('import os, sys\n'
            'p = %r\n'
            'sys.path.insert(0, p)\n'
            'for d in (p, os.path.join(p, "ctranslate2"), os.path.join(p, "av")):\n'
            '    if os.path.isdir(d):\n'
            '        try: os.add_dll_directory(d)\n'
            '        except Exception: pass\n'
            'import ctranslate2, faster_whisper, av\n'
            'v = tuple(int(x) for x in ctranslate2.__version__.split(".")[:2])\n'
            'assert v >= (4, 0), ctranslate2.__version__\n'
            'print("OK", faster_whisper.__version__)\n') % pkgs
    env = dict(os.environ)
    for k in ('PYTHONPATH', 'PYTHONHOME'):
        env.pop(k, None)
    env['PYTHONUTF8'] = '1'
    r = subprocess.run([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=60, env=env, creationflags=NO_WIN)
    if r.returncode != 0:
        err = r.stderr.decode('utf-8', 'replace')[-300:]
        raise RuntimeError('运行库自检未通过：' + err.strip())
    with open(_marker_path(), 'w', encoding='utf-8') as f:
        json.dump({'ts': time.time(), 'py': sys.version.split()[0]}, f)


def install_runtime_if_needed():
    if external_pkgs_ready():
        return
    _set_state(stage='runtime', detail='正在准备 pip 安装器…', percent=2)
    bdir = ensure_pip_bootstrap()
    pkgs = pkgs_dir()
    os.makedirs(pkgs, exist_ok=True)
    _set_state(stage='runtime', detail='正在安装 faster-whisper 运行依赖（独立目录，不影响系统 Python）…')
    last_tail = ''
    for idx_url in PIP_INDEXES:
        rc, tail = _run_pip_once(bdir, idx_url, pkgs)
        if rc == 0:
            try:
                _verify_pkgs_import()
                return
            except Exception as e:
                last_tail = str(e)
                break
        last_tail = ' / '.join(tail[-3:])[:200]
    raise RuntimeError('本机识别运行库安装失败：' + (last_tail or '未知错误'))


def install_model_if_needed(force=False):
    if not force and is_model_ready():
        return
    mdir = model_dir()
    os.makedirs(mdir, exist_ok=True)
    total_model = sum(exp for _n, _m, exp in MODEL_FILES)
    _STATE['_done_base'] = 0
    for name, min_sz, exp in MODEL_FILES:
        dest = os.path.join(mdir, name)
        need = os.path.getsize(dest) < min_sz if os.path.isfile(dest) else True
        if not need:
            with _LOCK:
                _STATE['_done_base'] += os.path.getsize(dest)
            continue
        _set_state(stage='model', detail='正在下载模型文件 ' + name, file=name)
        base = _STATE.get('_done_base') or 0
        cur_done = [0]

        def _cb(cur, tot):
            _set_state(done_bytes=min(total_model, base + cur), total_bytes=total_model,
                       percent=55 + int(min(1.0, (base + cur) / float(total_model)) * 44))

        download_model_file(name, min_sz, exp, dest, _cb)
        with _LOCK:
            _STATE['_done_base'] = base + os.path.getsize(dest)
    if not _dir_has_model(mdir):
        raise RuntimeError('模型文件下载不完整')


def _run_download(force=False):
    try:
        _set_state(state='downloading', stage='runtime', percent=0, error='', detail='开始部署本机离线识别组件…')
        install_runtime_if_needed()
        _set_state(percent=55 if not is_model_ready() else 95, detail='运行库就绪' if not is_model_ready() else '运行库与模型均已就绪')
        if force or not is_model_ready():
            install_model_if_needed(force=force)
        if not is_ready():
            raise RuntimeError('组件部署后自检未就绪')
        _set_state(state='done', stage='done', percent=100, done_bytes=_STATE.get('total_bytes') or 0,
                   detail='本机离线识别组件已就绪', error='')
    except Exception as e:
        _set_state(state='error', error=str(e)[:240], detail='部署失败：' + str(e)[:160])
    finally:
        _STATE.pop('_done_base', None)


def start_download(force=False):
    with _LOCK:
        if _STATE.get('state') == 'downloading':
            return status()
        _STATE['state'] = 'idle'
    t = threading.Thread(target=_run_download, args=(bool(force),), daemon=True, name='asr-setup')
    t.start()
    return status()
