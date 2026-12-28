#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 一键安装中心：歌词识别大模型（Large-v3-Turbo / Medium / 内置 Small）与 AI 人声分离（MDX-Net / BS-RoFormer）。

公开接口（app.py 路由调用）：
  list_packs() -> dict
  start_install(pack_id: str) -> dict
  use_pack(pack_id: str) -> dict
  get_install_tasks() -> list
  get_active_asr_model_dir() -> str
  get_active_asr_model_id() -> str
  get_active_sep() -> dict | None
  sep_python_path() -> str | None
  sep_backend_ready(force: bool = False) -> bool
  get_sep_runtime(force: bool = False) -> dict

设计说明：
- 不污染系统 Python：ASR 仅下载模型权重（复用已有 runtime_pkgs 的 faster-whisper）。
- 人声分离运行时优先复用本机已装好的独立虚拟环境 sep_env（mode='venv', pythonpath=[]）；
  在未部署环境的电脑（含 PyInstaller EXE，无系统 Python / 无 ensurepip）自动下载官方便携 Python 3.11.9 embed zip，
  用官方 pip wheel 直接解压引导（无需 ensurepip），再以 pip --target 隔离安装到 python311_embed/pkgs：
    * 有 N 卡且 CUDA 可用：torch CUDA 版（cu121）+ 默认 CPU onnxruntime（可选 BM_SEP_ONNX_GPU=1 装 ORT-GPU）；
    * 无 N 卡（含 BM_SIM_NO_GPU=1 模拟）：CPU 版 torch（--no-deps + 显式纯 Python 依赖，绝不拉 nvidia-* 几 GB CUDA 包），
      AMD/Intel 独显选 onnxruntime-directml（audio-separator[dml]），纯 CPU 选 onnxruntime（audio-separator[cpu]）。
- 所有可写文件（模型、sep_env、便携 Python、bm_sep_runner.py、active_model.json）均落在持久可写目录，
  EXE 模式绝不写入 sys._MEIPASS 临时解压目录。
- active_model.json 同时双写到 paths.dir('asr')/active_model.json 与 asr_models/active_model.json，
  读取时多位置依次校验 model.bin、盘符与目录，跨电脑旧盘符/旧路径失效时自动按相对路径、目录名与本机标准位置自愈回退。
- hw_policy 仅作 try/except 软依赖，缺失或异常时使用本模块自带硬件探测回退，不影响本模块 import 与基本功能。
- 模型权重统一放 paths.dir('karaoke')/models/，下载即校验官方 SHA-256，并预置 download_checks/model_data JSON，
  保证 audio-separator 运行时 100% 离线加载、不再回连 GitHub raw。
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

import paths

HERE = os.path.dirname(os.path.abspath(__file__))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def _is_frozen():
    try:
        return bool(getattr(sys, 'frozen', False) or getattr(paths, 'IS_FROZEN', False))
    except Exception:
        return bool(getattr(sys, 'frozen', False))


def _in_meipass(p):
    try:
        mp = getattr(sys, '_MEIPASS', None) or ''
        if mp and os.path.normcase(os.path.abspath(str(p))).startswith(os.path.normcase(os.path.abspath(str(mp)))):
            return True
        return 'meipass' in os.path.normcase(os.path.abspath(str(p))).lower() and _is_frozen()
    except Exception:
        return False


def _persistent_base_dir():
    """可写且跨重启持久的基础目录；EXE 下绝不使用 __file__ 所在的 _MEIPASS 目录。"""
    try:
        if not _is_frozen() and not _in_meipass(HERE):
            return HERE
    except Exception:
        pass
    for cand_fn in (lambda: paths.root_dir(), lambda: os.path.join(paths.PROGRAM_DIR, 'bili_music_data')):
        try:
            d = cand_fn()
            if d and not _in_meipass(d):
                return os.path.abspath(d)
        except Exception:
            continue
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'BiliMusic', 'bili_music_data')


RUNTIME_BASE = _persistent_base_dir()

ASR_MODELS_ROOT = os.path.join(RUNTIME_BASE, 'asr_models')
ACTIVE_ASR_JSON = os.path.join(ASR_MODELS_ROOT, 'active_model.json')
TURBO_DIR = os.path.join(ASR_MODELS_ROOT, 'faster-whisper-large-v3-turbo')
MEDIUM_DIR = os.path.join(ASR_MODELS_ROOT, 'faster-whisper-medium')

KDIR = paths.dir('karaoke')
SEP_MODEL_DIR = os.path.join(KDIR, 'models')
SEP_ACTIVE_JSON = os.path.join(SEP_MODEL_DIR, 'sep_active.json')
SEP_VENV_DIR = os.path.join(RUNTIME_BASE, 'sep_env')
SEP_VENV_PY = os.path.join(SEP_VENV_DIR, 'Scripts', 'python.exe')
SEP_OK_MARKER = os.path.join(SEP_VENV_DIR, '.bm_sep_ok.json')

# 便携 Python 3.11.9 embed + pip --target 隔离目录（全部在持久可写 RUNTIME_BASE 下）
PORTABLE_PY_DIR = os.path.join(RUNTIME_BASE, 'python311_embed')
PORTABLE_PY_EXE = os.path.join(PORTABLE_PY_DIR, 'python.exe')
SEP_PKGS_DIR = os.path.join(PORTABLE_PY_DIR, 'pkgs')
SEP_PORTABLE_MARKER = os.path.join(PORTABLE_PY_DIR, '.bm_sep_ok.json')
PIP_BOOT_DIR = os.path.join(PORTABLE_PY_DIR, '_pip_boot')
SEP_RUNNER_FILENAME = 'bm_sep_runner.py'

EMBED_PY_VERSION = '3.11.9'
EMBED_ZIP_SPEC = (
    'python-3.11.9-embed-amd64.zip', 11249023, '',
    [
        'https://registry.npmmirror.com/-/binary/python/3.11.9/python-3.11.9-embed-amd64.zip',
        'https://cdn.npmmirror.com/binaries/python/3.11.9/python-3.11.9-embed-amd64.zip',
        'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip',
    ],
)
PYPI_SIMPLE_PIP = [
    'https://mirrors.aliyun.com/pypi/simple/pip/',
    'https://pypi.org/simple/pip/',
]
PYTORCH_CPU_INDEX = 'https://download.pytorch.org/whl/cpu'
PYTORCH_CU121_INDEX = 'https://download.pytorch.org/whl/cu121'

MDX_FILENAME = 'UVR-MDX-NET-Inst_HQ_3.onnx'
ROFORMER_FILENAME = 'model_bs_roformer_ep_317_sdr_12.9755.ckpt'
ROFORMER_YAML = 'model_bs_roformer_ep_317_sdr_12.9755.yaml'

PARALLEL_MIN_BYTES = 32 * 1024 * 1024
PARALLEL_CHUNKS = 12

PIP_INDEXES = [
    'https://mirrors.aliyun.com/pypi/simple/',
    'https://pypi.org/simple',
]

_LOCK = threading.RLock()
_PACK_STATUS = {}
_THREADS = {}
_BASE_PY_CACHE = {'ts': 0.0, 'py': None, 'checked': False}
_SEP_ENV_CACHE = {'ts': 0.0, 'ok': False, 'last_probe': 0.0, 'p_ts': 0.0, 'p_ok': False, 'p_last_probe': 0.0}
_GPU_CACHE = {'ts': 0.0, 'ok': False, 'name': '', 'sim': None}
_HW_CACHE = {'ts': 0.0, 'sim': None, 'info': None}
_ORT_DML_CACHE = {'ts': 0.0, 'key': '', 'ok': False}

# ------------------------- 模型文件清单 -------------------------

def _hf_turbo_urls(fn):
    return [
        'https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/' + fn,
        'https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/' + fn,
        'https://modelscope.cn/models/pengzhendong/faster-whisper-large-v3-turbo/resolve/master/' + fn,
    ]


def _hf_medium_urls(fn):
    return [
        'https://modelscope.cn/models/Systran/faster-whisper-medium/resolve/master/' + fn,
        'https://modelscope.cn/models/pengzhendong/faster-whisper-medium/resolve/master/' + fn,
        'https://hf-mirror.com/Systran/faster-whisper-medium/resolve/main/' + fn,
        'https://huggingface.co/Systran/faster-whisper-medium/resolve/main/' + fn,
    ]


# (文件名, 精确字节数(0表示未知), sha256 或 '', url 候选列表（按优先级）)
TURBO_FILES = [
    ('model.bin', 1617884929, 'e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da', [
        # ModelScope 镜像的 model.bin 与 mobiuslabsgmbh HF LFS sha256 完全一致（已核对），国内实测 70+ MB/s
        'https://modelscope.cn/models/pengzhendong/faster-whisper-large-v3-turbo/resolve/master/model.bin',
        'https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/model.bin',
        'https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/model.bin',
    ]),
    ('config.json', 2263, '', _hf_turbo_urls('config.json')),
    ('preprocessor_config.json', 340, '', _hf_turbo_urls('preprocessor_config.json')),
    ('tokenizer.json', 0, '', [
        'https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/tokenizer.json',
        'https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/tokenizer.json',
        'https://modelscope.cn/models/pengzhendong/faster-whisper-large-v3-turbo/resolve/master/tokenizer.json',
    ]),
    ('vocabulary.json', 1068114, '', [
        'https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/vocabulary.json',
        'https://modelscope.cn/models/pengzhendong/faster-whisper-large-v3-turbo/resolve/master/vocabulary.json',
        'https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/vocabulary.json',
    ]),
    ('vocabulary.txt', 459861, '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913', [
        'https://modelscope.cn/models/Systran/faster-whisper-medium/resolve/master/vocabulary.txt',
        'https://hf-mirror.com/Systran/faster-whisper-medium/resolve/main/vocabulary.txt',
    ]),
]

MEDIUM_FILES = [
    ('model.bin', 1527906378, '9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae', _hf_medium_urls('model.bin')),
    ('config.json', 2257, '3622a2ddc41ec0e0fd4e68c13c6830f03b90c38d89aaad184de02c8c642cf807', _hf_medium_urls('config.json')),
    ('tokenizer.json', 2203239, 'fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab', _hf_medium_urls('tokenizer.json')),
    ('vocabulary.txt', 459861, '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913', _hf_medium_urls('vocabulary.txt')),
]

GITHUB_MDX_MIRROR = 'https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/'
GITHUB_MDX_UPSTREAM = 'https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/'
GH_PROXY = 'https://gh-proxy.com/'


def _gh_urls(base_url):
    out = [base_url]
    # audio-separator 官方 model-configs release 镜像了绝大多数公开模型，优先走它（与上游同文件）
    fname = base_url.rsplit('/', 1)[-1]
    mirror = GITHUB_MDX_MIRROR + fname
    if mirror != base_url:
        out = [mirror, base_url]
    out.append(GH_PROXY + base_url)
    return out


SEP_COMMON_FILES = [
    ('download_checks.json', 0, '', [
        'https://cdn.jsdelivr.net/gh/TRvlvr/application_data@main/filelists/download_checks.json',
        'https://fastly.jsdelivr.net/gh/TRvlvr/application_data@main/filelists/download_checks.json',
        'https://raw.githubusercontent.com/TRvlvr/application_data/main/filelists/download_checks.json',
    ]),
    ('vr_model_data.json', 0, '', [
        'https://cdn.jsdelivr.net/gh/TRvlvr/application_data@main/vr_model_data/model_data_new.json',
        'https://fastly.jsdelivr.net/gh/TRvlvr/application_data@main/vr_model_data/model_data_new.json',
        'https://raw.githubusercontent.com/TRvlvr/application_data/main/vr_model_data/model_data_new.json',
    ]),
    ('mdx_model_data.json', 0, '', [
        'https://cdn.jsdelivr.net/gh/TRvlvr/application_data@main/mdx_model_data/model_data_new.json',
        'https://fastly.jsdelivr.net/gh/TRvlvr/application_data@main/mdx_model_data/model_data_new.json',
        'https://raw.githubusercontent.com/TRvlvr/application_data/main/mdx_model_data/model_data_new.json',
    ]),
]

# ModelScope 上的镜像文件 SHA-256 与 audio-separator 官方 model-checksums.json 完全一致（已核对），
# 国内下载实测 12~70 MB/s（GitHub release 直连在当前网络仅 0.04 MB/s，仅作备用兜底）。
MDX_MS_URLS = [
    'https://modelscope.cn/models/pengzhendong/uvr-mdx-net/resolve/master/' + MDX_FILENAME,
    'https://modelscope.cn/models/OhMyDearAI/audio-separator-models/resolve/master/mdx-net/' + MDX_FILENAME,
]
MDX_MODEL_FILES = [
    (MDX_FILENAME, 66759214, '317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc',
     MDX_MS_URLS + _gh_urls(GITHUB_MDX_UPSTREAM + MDX_FILENAME)),
]

ROFORMER_MS_CKPT_URLS = [
    'https://modelscope.cn/models/pengzhendong/uvr-mdx-net/resolve/master/' + ROFORMER_FILENAME,
    'https://modelscope.cn/models/OhMyDearAI/audio-separator-models/resolve/master/roformers/' + ROFORMER_FILENAME,
]
ROFORMER_MODEL_FILES = [
    (ROFORMER_YAML, 2273, '2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f', [
        'https://modelscope.cn/models/OhMyDearAI/audio-separator-models/resolve/master/roformers/' + ROFORMER_YAML,
        GITHUB_MDX_MIRROR + ROFORMER_YAML,
        GH_PROXY + GITHUB_MDX_MIRROR + ROFORMER_YAML,
    ]),
    (ROFORMER_FILENAME, 639331213, '5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa',
     ROFORMER_MS_CKPT_URLS + _gh_urls(GITHUB_MDX_MIRROR + ROFORMER_FILENAME)),
]

PACK_DEFS = [
    {
        'id': 'whisper-turbo',
        'title': 'Large-v3-Turbo 多语种识别',
        'kind': 'asr',
        'tier': '效果优先',
        'size_mb': 1549,
        'desc': 'Whisper Large-v3-Turbo（faster-whisper CT2 版，将 Large-v3 解码层从 32 层精简至 4 层、总参数约 8 亿）：专为日语/多语种歌曲优化，根治日语歌听成中文、错字漏字问题。GPU float16 下速度与 Small 接近、精度大幅领先；无独显电脑会自动走 CPU int8（较慢）。',
        'rec_reason': '效果优先：根治日语识别成中文，有独显时速度与 Small 相当、精度直逼 Large-v3',
        'badges': ['效果优先', '多语种识别', '日语神器'],
    },
    {
        'id': 'whisper-medium',
        'title': 'Medium 均衡识别模型',
        'kind': 'asr',
        'tier': '均衡备选',
        'size_mb': 1462,
        'desc': 'faster-whisper Medium（约 15 亿参数）：精度高于内置 Small，体积与 Turbo 相近但推理较慢。适合没有 NVIDIA 独显、又不想跑 1.6GB 以上大模型的 CPU 电脑作为精度升级档。',
        'rec_reason': '',
        'badges': ['多语种识别', 'CPU 精度档'],
    },
    {
        'id': 'whisper-small',
        'title': 'Small 内置标准模型',
        'kind': 'asr',
        'tier': '内置标准',
        'size_mb': 461,
        'desc': '软件自带的基础识别模型（CT2 Small int8）：体积小、加载快，CPU 即可流畅打轴。适合中文歌日常快速出字幕；听外语歌时建议切换到上方 Turbo。',
        'rec_reason': '',
        'badges': ['内置免装', 'CPU 友好'],
    },
    {
        'id': 'sep-mdx',
        'title': 'AI 人声分离 · 性价比极速包',
        'kind': 'sep',
        'tier': '性价比极速',
        'size_mb': 450,
        'desc': 'audio-separator + UVR-MDX-NET Inst_HQ_3（MDX-Net ONNX）：模型本体仅约 64MB，推理速度极快，几秒钟到十几秒就能分离出一整首歌。伴奏干净度已远超传统声道相消，无独显或追求秒出首选。（首次含独立运行环境安装）',
        'rec_reason': '',
        'badges': ['性价比极速', 'MDX-Net', '无显卡可跑'],
    },
    {
        'id': 'sep-roformer',
        'title': 'AI 人声分离 · 极致音质包',
        'kind': 'sep',
        'tier': '极致音质',
        'size_mb': 1080,
        'desc': 'audio-separator + BS-RoFormer（model_bs_roformer_ep_317_sdr_12.9755，UVR 经典高分人声模型）：分离干净度、齿音与混响保留全面碾压传统模型，接近官方原版伴奏水准。模型约 610MB，推荐有 NVIDIA 显卡用户使用（CUDA 自动加速）。（首次含独立运行环境安装）',
        'rec_reason': '极致音质：BS-RoFormer SDR 12.98，最接近官方原版伴奏，有 N 卡可 GPU 加速',
        'badges': ['极致音质', 'BS-RoFormer', 'GPU 加速'],
    },
]
PACK_MAP = {p['id']: p for p in PACK_DEFS}
INSTALLABLE_IDS = ('whisper-turbo', 'whisper-medium', 'sep-mdx', 'sep-roformer')


# ------------------------- 基础工具 -------------------------

def _ensure_status(pid):
    with _LOCK:
        st = _PACK_STATUS.get(pid)
        if st is None:
            st = {
                'state': 'idle', 'pct': 0, 'stage': '',
                'downloaded_mb': 0.0, 'total_mb': 0.0, 'speed_mbps': 0.0,
                'started': 0.0, 'finished': 0.0, 'error': '', 'file': '',
            }
            _PACK_STATUS[pid] = st
        return st


def _set_status(pid, **kw):
    with _LOCK:
        st = _ensure_status(pid)
        st.update(kw)


def _fetch(url, timeout=30, headers=None):
    hdrs = {'User-Agent': UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    return urllib.request.urlopen(req, timeout=timeout)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def _probe_range(url, expected_size=0):
    """探测 URL 是否支持 HTTP Range 以及真实总大小，返回 (ok, size)。"""
    try:
        with _fetch(url, timeout=15, headers={'Range': 'bytes=0-0'}) as r:
            if r.status == 206:
                cr = r.headers.get('Content-Range') or ''
                m = re.search(r'bytes\s+\d+-\d+/(\d+)', cr)
                if m:
                    sz = int(m.group(1))
                    if not expected_size or sz == expected_size:
                        return True, sz
            elif r.status == 200 and not expected_size:
                cl = r.headers.get('Content-Length')
                if cl and int(cl) > 0:
                    return False, int(cl)
    except Exception:
        pass
    return False, 0


def _fetch_range_chunk(chunk_urls, start, end, part_path, on_bytes, expected):
    last = ''
    n_urls = len(chunk_urls)
    rot = (0, 1, 0, 2, 1, 0, 3, 1)
    for attempt in range(10):
        url = chunk_urls[min(rot[attempt % len(rot)], n_urls - 1)]
        try:
            written = 0
            if os.path.isfile(part_path):
                written = os.path.getsize(part_path)
                if written > expected:
                    os.remove(part_path)
                    written = 0
            if written == expected:
                return
            pos = start + written
            headers = {'Range': 'bytes=%d-%d' % (pos, end)}
            mode = 'ab' if written else 'wb'
            with _fetch(url, timeout=40, headers=headers) as r:
                if r.status != 206:
                    raise RuntimeError('服务器未按分片返回(HTTP %s)' % r.status)
                cr = r.headers.get('Content-Range') or ''
                m = re.search(r'bytes\s+(\d+)-', cr)
                if m and int(m.group(1)) != pos:
                    raise RuntimeError('分片起点错位 %s != %d' % (m.group(1), pos))
                with open(part_path, mode) as f:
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
            # 大小不足说明中途断流，下次循环会按已写长度断点续传
        except Exception as e:
            last = repr(e)[:110]
        time.sleep(min(8.0, 1.0 + attempt * 0.8))
    raise RuntimeError('分片下载失败：' + (last or '网络错误'))


class _WinMutex:
    """跨进程命名互斥锁（Windows CreateMutexW），进程意外退出也会由系统释放，杜绝残留死锁。"""

    def __init__(self, name, timeout_ms=0):
        self.name = 'Local\\BiliMusic_' + hashlib.md5(name.encode('utf-8')).hexdigest()
        self.timeout_ms = timeout_ms
        self.h = None
        self.acquired = False

    def __enter__(self):
        if os.name != 'nt':
            self.acquired = True
            return self
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            self.h = k32.CreateMutexW(None, False, self.name)
            if self.h:
                rc = k32.WaitForSingleObject(ctypes.c_void_p(self.h), int(self.timeout_ms))
                self.acquired = (rc in (0, 0x80))
        except Exception:
            self.acquired = True
        return self

    def __exit__(self, *exc):
        try:
            if self.h and os.name == 'nt':
                import ctypes
                if self.acquired:
                    ctypes.windll.kernel32.ReleaseMutex(ctypes.c_void_p(self.h))
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self.h))
        except Exception:
            pass


def download_file(file_spec, dest, progress_cb=None):
    """跨进程互斥下载同一目标文件：后到者等待前者完成后直接复用已校验文件，绝不互相覆盖 .part。"""
    lk = _WinMutex('dl_file:' + os.path.normcase(os.path.abspath(dest)), timeout_ms=1800000)
    with lk:
        return _download_file_impl(file_spec, dest, progress_cb)


def _download_file_impl(file_spec, dest, progress_cb=None):
    """下载单个文件（自动多镜像回退、大文件 12 路分片断点续传、SHA-256 校验、原子替换）。

    progress_cb(done_bytes, total_bytes, speed_bytes_per_sec)
    """
    name, expected, sha256, urls = file_spec
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.isfile(dest) and os.path.getsize(dest) > 0:
        sz = os.path.getsize(dest)
        size_ok = (sz == expected) if expected else True
        if size_ok:
            if not sha256 or _sha256_file(dest) == sha256:
                if progress_cb:
                    progress_cb(sz, sz, 0)
                return sz
        try:
            os.remove(dest)
        except Exception:
            pass

    # 大文件先探测支持 Range 的源
    range_sources = []
    probed_size = expected
    if (expected == 0 or expected >= PARALLEL_MIN_BYTES):
        rest_urls = []
        for u in urls:
            if not range_sources:
                ok, sz = _probe_range(u, expected)
                if ok:
                    range_sources.append(u)
                    if not probed_size:
                        probed_size = sz
                else:
                    rest_urls.append(u)
            else:
                # 已找到首选 Range 源后，其余镜像作为断点重试备用源，不再逐个耗时探测
                rest_urls.append(u)
        range_sources.extend(rest_urls)
        if probed_size and expected == 0:
            range_sources = []

    t_start = time.time()
    if probed_size and probed_size >= PARALLEL_MIN_BYTES and range_sources:
        total = probed_size
        n = PARALLEL_CHUNKS
        per = total // n
        ranges = []
        for i in range(n):
            s = i * per
            e = total - 1 if i == n - 1 else (s + per - 1)
            ranges.append((s, e, e - s + 1))

        state_lock = threading.Lock()
        # 断点续传统计初始已存在分片字节，避免重复计入速度
        init_bytes = 0
        part_paths = []
        for i, (s, e, exp) in enumerate(ranges):
            pp = dest + '.part%d' % i
            part_paths.append(pp)
            if os.path.isfile(pp):
                sz = os.path.getsize(pp)
                if 0 <= sz <= exp:
                    init_bytes += sz
                else:
                    try:
                        os.remove(pp)
                    except Exception:
                        pass
        counters = {'done': init_bytes, 'win_bytes': 0, 'win_t': time.time(), 'speed': 0.0}

        def on_chunk(nbytes):
            with state_lock:
                counters['done'] += nbytes
                counters['win_bytes'] += nbytes
                now = time.time()
                dt = now - counters['win_t']
                if dt >= 1.0:
                    inst = counters['win_bytes'] / dt
                    counters['speed'] = inst if counters['speed'] <= 0 else (0.65 * counters['speed'] + 0.35 * inst)
                    counters['win_bytes'] = 0
                    counters['win_t'] = now
                if now - t_start > 0.5:
                    avg = max(1.0, (counters['done'] - init_bytes)) / max(0.1, now - t_start)
                    sp = counters['speed'] or avg
                else:
                    sp = counters['speed']
                cur = counters['done']
            if progress_cb:
                progress_cb(min(cur, total), total, sp)

        if progress_cb:
            progress_cb(init_bytes, total, 0)

        with ThreadPoolExecutor(max_workers=n) as ex:
            futs = [
                ex.submit(_fetch_range_chunk, range_sources, s, e, part_paths[i], on_chunk, exp)
                for i, (s, e, exp) in enumerate(ranges)
            ]
            for fut in futs:
                fut.result()

        tmp_full = dest + '.part'
        with open(tmp_full, 'wb') as out:
            for pp in part_paths:
                with open(pp, 'rb') as inf:
                    shutil.copyfileobj(inf, out, 1024 * 1024)
        if os.path.getsize(tmp_full) != total:
            raise RuntimeError('合并后文件大小不正确：%s' % name)
        if sha256:
            if _sha256_file(tmp_full) != sha256:
                for pp in part_paths:
                    try:
                        os.remove(pp)
                    except Exception:
                        pass
                try:
                    os.remove(tmp_full)
                except Exception:
                    pass
                raise RuntimeError('模型 SHA-256 校验不一致：%s（请重试安装）' % name)
        os.replace(tmp_full, dest)
        for pp in part_paths:
            try:
                os.remove(pp)
            except Exception:
                pass
        if progress_cb:
            progress_cb(total, total, 0)
        return total

    # 普通流式下载（小文件或不支持 Range 的源），多镜像依次回退
    last_err = ''
    for u in urls:
        part = dest + '.part'
        try:
            if os.path.exists(part):
                os.remove(part)
            got = 0
            st_t = time.time()
            last_t = st_t
            win_b = 0
            sp = 0.0
            with _fetch(u, timeout=45) as r, open(part, 'wb') as f:
                if r.status not in (200, 206):
                    raise RuntimeError('HTTP %s' % r.status)
                cl = r.headers.get('Content-Length')
                tot = expected or (int(cl) if cl and str(cl).isdigit() else 0)
                while True:
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
                    got += len(b)
                    win_b += len(b)
                    now = time.time()
                    if now - last_t >= 0.8:
                        inst = win_b / (now - last_t)
                        sp = inst if sp <= 0 else 0.6 * sp + 0.4 * inst
                        win_b = 0
                        last_t = now
                    if progress_cb:
                        progress_cb(got, tot, sp)
            real = os.path.getsize(part)
            if expected and real != expected:
                raise RuntimeError('文件大小不符 %d != %d' % (real, expected))
            if sha256 and _sha256_file(part) != sha256:
                raise RuntimeError('SHA-256 校验不一致')
            os.replace(part, dest)
            if progress_cb:
                progress_cb(real, real, 0)
            return real
        except Exception as e:
            last_err = repr(e)[:120]
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
    raise RuntimeError('下载 %s 失败：%s' % (name, last_err))


def _asr_data_dir():
    try:
        d = paths.dir('asr')
        if d:
            return os.path.abspath(d)
    except Exception:
        pass
    return RUNTIME_BASE


def _drive_ok(p):
    try:
        ap = os.path.abspath(str(p or ''))
        drv = os.path.splitdrive(ap)[0]
        if not drv:
            return True
        if drv.startswith('\\\\'):
            return os.path.exists(drv)
        return os.path.exists(drv.rstrip('\\/') + os.sep)
    except Exception:
        return False


def _dir_is_asr_model(d):
    try:
        if not d or not isinstance(d, str):
            return False
        d = d.strip()
        if not d or not _drive_ok(d) or not os.path.isdir(d):
            return False
        p = os.path.join(d, 'model.bin')
        return os.path.isfile(p) and os.path.getsize(p) > 400 * 1024 * 1024
    except Exception:
        return False


def _small_model_dir():
    try:
        import asr_setup
        d = asr_setup.effective_model_dir()
        if _dir_is_asr_model(d):
            return d
    except Exception:
        pass
    for d2 in (
        os.path.join(_asr_data_dir(), 'models', 'faster-whisper-small'),
        os.path.join(ASR_MODELS_ROOT, 'faster-whisper-small'),
    ):
        if _dir_is_asr_model(d2):
            return d2
    return ''


def _asr_dir_for(pack_id):
    if pack_id == 'whisper-turbo':
        return TURBO_DIR
    if pack_id == 'whisper-medium':
        return MEDIUM_DIR
    return _small_model_dir()


def _asr_installed(pack_id):
    d = _asr_dir_for(pack_id)
    if not _dir_is_asr_model(d):
        return False
    if pack_id == 'whisper-turbo':
        return os.path.isfile(os.path.join(d, 'tokenizer.json'))
    if pack_id == 'whisper-medium':
        return os.path.isfile(os.path.join(d, 'tokenizer.json'))
    return True


def get_active_asr_model_dir():
    return _active_asr_info()[1]


def get_active_asr_model_id():
    return _active_asr_info()[0]


def _active_json_candidates():
    """与 hw_policy 的读取顺序对齐，并附带旧路径镜像候选（只读，绝不在这里创建文件）。"""
    cands = []
    try:
        cands.append(os.path.join(_asr_data_dir(), 'active_model.json'))
    except Exception:
        pass
    cands.append(ACTIVE_ASR_JSON)  # ASR_MODELS_ROOT/active_model.json（旧 asr_models/active_model.json）
    try:
        cands.append(os.path.join(_asr_data_dir(), 'asr_models', 'active_model.json'))
    except Exception:
        pass
    for base in (getattr(paths, 'PROGRAM_DIR', ''), getattr(paths, 'SOURCE_DIR', ''), HERE):
        try:
            if base and not _in_meipass(base):
                cands.append(os.path.join(base, 'asr_models', 'active_model.json'))
            elif base and base == HERE and not _is_frozen():
                cands.append(os.path.join(base, 'asr_models', 'active_model.json'))
        except Exception:
            pass
    # EXE 下 _MEIPASS 内若曾打包过该文件，仅作为只读兜底候选，绝不写入
    if _is_frozen():
        cands.append(os.path.join(HERE, 'asr_models', 'active_model.json'))

    out, seen = [], set()
    for p in cands:
        try:
            if not p:
                continue
            ap = os.path.abspath(p)
            k = os.path.normcase(ap)
            if k not in seen:
                seen.add(k)
                out.append(ap)
        except Exception:
            pass
    return out


def _short_asr_id(raw_id, d):
    s = str(raw_id or '').strip().lower()
    mapping = {
        'turbo': 'turbo', 'whisper-turbo': 'turbo', 'whisper-large-v3-turbo': 'turbo', 'large-v3-turbo': 'turbo',
        'medium': 'medium', 'whisper-medium': 'medium', 'faster-whisper-medium': 'medium',
        'small': 'small', 'whisper-small': 'small', 'faster-whisper-small': 'small',
    }
    if s in mapping:
        return mapping[s]
    return _classify_asr_dir(d or '')


def _canonical_dir_for_short(short):
    if short == 'turbo' and _dir_is_asr_model(TURBO_DIR):
        return os.path.abspath(TURBO_DIR)
    if short == 'medium' and _dir_is_asr_model(MEDIUM_DIR):
        return os.path.abspath(MEDIUM_DIR)
    if short == 'small':
        sd = _small_model_dir()
        if sd and _dir_is_asr_model(sd):
            return os.path.abspath(sd)
    return ''


def _dirs_for_active_entry(raw_d, raw_id, jp):
    """按优先级给出该条 JSON 记录在本机可尝试的模型目录（含跨电脑路径失效自愈候选）。"""
    raw_d = str(raw_d or '').strip().strip('"')
    out = []

    def add(p):
        try:
            if not p:
                return
            ap = os.path.abspath(os.path.normpath(str(p)))
            if all(os.path.normcase(x) != os.path.normcase(ap) for x in out):
                out.append(ap)
        except Exception:
            pass

    # 1) 原始路径（绝对路径直接试；相对路径按多个基准目录解析）
    if raw_d:
        if os.path.isabs(raw_d):
            add(raw_d)
        else:
            for base in (
                os.path.dirname(jp), _asr_data_dir(), ASR_MODELS_ROOT,
                os.path.dirname(ASR_MODELS_ROOT), RUNTIME_BASE,
                getattr(paths, 'SOURCE_DIR', ''), getattr(paths, 'PROGRAM_DIR', ''), HERE,
            ):
                try:
                    if base:
                        add(os.path.join(base, raw_d))
                except Exception:
                    pass

    # 2) 跨电脑/移动目录失效自愈：按原目录名在本机 asr_models / models 下寻找同名模型目录
    base_name = os.path.basename(os.path.normpath(raw_d)) if raw_d else ''
    if base_name and base_name.lower() not in ('asr_models', 'models', '.', '..'):
        for parent in (
            ASR_MODELS_ROOT,
            os.path.join(_asr_data_dir(), 'models'),
            os.path.join(_asr_data_dir(), 'asr_models'),
            os.path.join(os.path.dirname(jp), 'asr_models'),
            os.path.join(os.path.dirname(ASR_MODELS_ROOT), 'asr_models'),
            os.path.join(getattr(paths, 'SOURCE_DIR', '') or HERE, 'asr_models'),
            os.path.join(getattr(paths, 'PROGRAM_DIR', '') or HERE, 'asr_models'),
        ):
            try:
                if parent:
                    add(os.path.join(parent, base_name))
            except Exception:
                pass

    # 3) 按记录中的模型档位 id 回退到本机对应标准目录
    short = _short_asr_id(raw_id, '') if raw_id else ''
    if short:
        add(_canonical_dir_for_short(short))

    # 直接路径在前、自愈路径在后：调用方逐个校验 model.bin 存在后采用
    return out, short


def _active_asr_info():
    """返回 ('small'|'turbo'|'medium', dir)。多位置读取 active_model.json 并做跨电脑路径自愈回退。"""
    env_d = (os.environ.get('BM_ASR_MODEL_DIR') or '').strip()
    if env_d and _dir_is_asr_model(env_d):
        return _classify_asr_dir(env_d), env_d

    for jp in _active_json_candidates():
        try:
            if not os.path.isfile(jp):
                continue
            with open(jp, 'r', encoding='utf-8') as f:
                aj = json.load(f)
            if not isinstance(aj, dict):
                continue
            raw_d = aj.get('dir')
            raw_id = aj.get('id')
            if not raw_d and not raw_id:
                continue
            dirs, short_hint = _dirs_for_active_entry(raw_d, raw_id, jp)
            for cd in dirs:
                if not _dir_is_asr_model(cd):
                    continue
                # 自愈候选目录若目录名能判定档位，则须与期望档位一致（避免拿 Small 冒充 Turbo）
                cd_short = _classify_asr_dir(cd)
                if short_hint and cd_short != short_hint:
                    # 自定义目录名无法从名字判断档位时不误杀（仅当路径明确包含其它档位关键词才跳过）
                    low = cd.lower()
                    other_hit = (
                        (short_hint != 'turbo' and ('large-v3-turbo' in low or 'faster-whisper-turbo' in low))
                        or (short_hint != 'medium' and 'medium' in low)
                        or (short_hint != 'small' and 'small' in low)
                    )
                    if other_hit:
                        continue
                sid = short_hint or _short_asr_id('', cd)
                return sid, cd
        except Exception:
            continue

    sd = _small_model_dir()
    if sd:
        return 'small', sd
    try:
        import asr_setup
        return 'small', asr_setup.effective_model_dir()
    except Exception:
        return 'small', os.path.join(ASR_MODELS_ROOT, 'faster-whisper-small')


def _write_active_asr_json(obj):
    """双写 paths.dir('asr')/active_model.json 与旧 asr_models/active_model.json 镜像，保证新旧读取方一致。"""
    targets = []
    for p in (
        os.path.join(_asr_data_dir(), 'active_model.json'),
        ACTIVE_ASR_JSON,
    ):
        try:
            ap = os.path.abspath(p)
            if _in_meipass(ap):
                continue
            if all(os.path.normcase(x) != os.path.normcase(ap) for x in targets):
                targets.append(ap)
        except Exception:
            pass
    ok_any = False
    errs = []
    for t in targets:
        try:
            _atomic_json(t, obj)
            ok_any = True
        except Exception as e:
            errs.append(str(e)[:80])
    if not ok_any:
        raise RuntimeError('active_model.json 写入失败：' + ' / '.join(errs[:2]))
    return ok_any


def _classify_asr_dir(d):
    nd = os.path.normpath(d or '').lower()
    if nd == os.path.normpath(TURBO_DIR).lower() or 'large-v3-turbo' in nd:
        return 'turbo'
    if nd == os.path.normpath(MEDIUM_DIR).lower() or 'faster-whisper-medium' in nd:
        return 'medium'
    return 'small'


# ------------------------- 硬件探测（软依赖 hw_policy + 自带回退） -------------------------

def _sim_no_gpu():
    try:
        return (os.environ.get('BM_SIM_NO_GPU') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    except Exception:
        return False


def _get_hw_policy():
    try:
        import hw_policy
        return hw_policy
    except Exception:
        return None


def _nvidia_smi_path():
    try:
        for c in (
            shutil.which('nvidia-smi'),
            os.path.join(os.environ.get('ProgramFiles') or r'C:\Program Files', 'NVIDIA Corporation', 'NVSMI', 'nvidia-smi.exe'),
            os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'System32', 'nvidia-smi.exe'),
        ):
            if c and os.path.isfile(c):
                return c
    except Exception:
        pass
    return ''


def _win32_display_names():
    out = []
    if os.name != 'nt':
        return out
    try:
        import ctypes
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
            dd.cb = ctypes.sizeof(dd)
    except Exception:
        pass
    return out


def _win32_ram_gb():
    try:
        import ctypes

        class MEMST(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                        ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                        ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                        ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                        ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
        ms = MEMST()
        ms.dwLength = ctypes.sizeof(ms)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        return round(ms.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        return 16.0


def _is_virtual_gpu_name(name, kind=''):
    if str(kind or '').lower() == 'virtual':
        return True
    nl = (name or '').lower()
    return any(k in nl for k in ('oray', 'idd', 'virtual', 'parsec', 'mirror', 'usbmmidd', 'indirect display'))


def _has_cuda_hw():
    if _sim_no_gpu():
        return False
    try:
        dev_env = (os.environ.get('BM_ASR_DEVICE') or '').strip().lower()
        if dev_env in ('cpu', 'none', 'off', 'disable'):
            return False
    except Exception:
        pass
    hp = _get_hw_policy()
    if hp is not None:
        try:
            return bool(hp.has_cuda())
        except Exception:
            pass
    # 回退：有 NVIDIA 且 nvidia-smi 可用
    if not _gpu_info()[0]:
        return False
    exe = _nvidia_smi_path()
    if not exe:
        return False
    try:
        r = subprocess.run([exe, '--query-gpu=name', '--format=csv,noheader'],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4, creationflags=NO_WIN)
        return r.returncode == 0 and bool((r.stdout or b'').strip())
    except Exception:
        return False


def _hw_summary(force=False):
    """汇总 GPU / CUDA / CPU / 内存 / 磁盘信息，所有探测均有回退且永不抛异常。"""
    sim = _sim_no_gpu()
    now = time.time()
    if not force and _HW_CACHE.get('info') is not None and _HW_CACHE.get('sim') == sim and now - _HW_CACHE.get('ts', 0) < 30:
        return dict(_HW_CACHE['info'])

    cpu_name, cpu_cores, cpu_threads, ram = '', 0, 0, 0.0
    gpu_entries = []
    try:
        import hw_detect
        hi = hw_detect.get_info(force=False) or {}
        cpu_name = str(hi.get('cpu_name') or '').strip()
        cpu_cores = int(hi.get('cpu_cores') or 0)
        cpu_threads = int(hi.get('cpu_threads') or 0)
        ram = float(hi.get('ram_gb') or 0.0)
        for g in (hi.get('gpus') or []):
            if isinstance(g, dict) and g.get('name'):
                gpu_entries.append({'name': str(g.get('name')), 'kind': str(g.get('kind') or '')})
    except Exception:
        pass

    hp = _get_hw_policy()
    has_nv = False
    has_cuda = False
    gpu_summary_name = ''
    if hp is not None:
        try:
            has_nv = bool(hp.has_nvidia())
            has_cuda = bool(hp.has_cuda())
            gpu_summary_name = str(hp.gpu_summary() or '').strip()
        except Exception:
            pass
    if cpu_cores <= 0 and hp is not None:
        try:
            cpu_threads = cpu_threads or int(hp.effective_cpu_count())
        except Exception:
            pass
    if not ram and hp is not None:
        try:
            ram = float(hp.ram_gb() or 0.0)
        except Exception:
            pass

    if not gpu_entries:
        for nm in _win32_display_names():
            gpu_entries.append({'name': nm, 'kind': ''})

    real_gpus = [g for g in gpu_entries if not _is_virtual_gpu_name(g['name'], g['kind'])]
    names = []
    for g in real_gpus:
        if g['name'] not in names:
            names.append(g['name'])
    for nm in names:
        nl = nm.lower()
        if 'nvidia' in nl or 'geforce' in nl or 'quadro' in nl:
            has_nv = True

    if not has_nv and not sim:
        ok_nv, nv_name = _gpu_info()
        if ok_nv:
            has_nv = True
            if nv_name and nv_name not in names:
                names.insert(0, nv_name)

    if sim:
        has_nv = False
        has_cuda = False
    else:
        if not has_cuda:
            has_cuda = _has_cuda_hw()
        if not gpu_summary_name and names:
            for n in names:
                if any(k in n.lower() for k in ('nvidia', 'geforce', 'quadro')):
                    gpu_summary_name = n
                    break
            if not gpu_summary_name:
                gpu_summary_name = names[0]

    if not gpu_summary_name or (sim and ('无独立' not in gpu_summary_name)):
        if sim:
            gpu_summary_name = '无独立显卡（CPU/核显环境）' if not names else (names[0] if names else '无独立显卡（CPU/核显环境）')
            if sim and has_nv:
                gpu_summary_name = '无独立显卡（CPU/核显环境）'
        elif names:
            gpu_summary_name = names[0]

    if not cpu_threads:
        cpu_threads = max(2, int(os.cpu_count() or 4))
    if not cpu_cores:
        cpu_cores = max(1, cpu_threads // 2)
    if not ram:
        ram = _win32_ram_gb()

    has_amd = any(('amd' in n.lower() or 'radeon' in n.lower()) for n in names)
    has_intel = any('intel' in n.lower() and not ('nvidia' in n.lower()) for n in names) and not has_nv and not has_amd
    has_dml_gpu = bool(has_amd or any('amd' in n.lower() or 'radeon' in n.lower() or 'intel' in n.lower() for n in names))

    try:
        free_gb = round(_free_disk_bytes(RUNTIME_BASE) / (1024 ** 3), 1)
    except Exception:
        free_gb = 0.0

    if has_cuda:
        acc_txt = 'CUDA 加速可用'
    elif has_nv:
        acc_txt = 'N 卡已识别（CUDA 暂未就绪，回退 CPU）'
    elif has_dml_gpu:
        acc_txt = '无 N 卡（可尝试 DirectML / CPU 推理）'
    else:
        acc_txt = '纯 CPU 推理'
    cpu_disp = cpu_name or ('CPU %d 线程' % cpu_threads)
    summary = '%s · %s · CPU %d 线程 · 内存 %.1fGB' % (gpu_summary_name, acc_txt, cpu_threads, ram)

    info = {
        'has_nvidia': bool(has_nv),
        'has_cuda': bool(has_cuda),
        'gpu_name': gpu_summary_name or '',
        'gpu_names': names,
        'has_amd': bool(has_amd),
        'has_intel': bool(has_intel),
        'has_dml_gpu': bool(has_dml_gpu and not has_nv),
        'cpu_name': cpu_name,
        'cpu_cores': int(cpu_cores),
        'cpu_threads': int(cpu_threads),
        'cpu_cores_text': cpu_disp if not cpu_name else '%s（%d 线程）' % (cpu_name, cpu_threads),
        'ram_gb': round(float(ram), 1),
        'free_disk_gb': free_gb,
        'summary': summary,
        'acc_text': acc_txt,
        'sim_no_gpu': bool(sim),
    }
    _HW_CACHE.update({'ts': now, 'sim': sim, 'info': dict(info)})
    return info


# ------------------------- 磁盘空间预检 -------------------------

def _free_disk_bytes(p):
    try:
        d = os.path.abspath(str(p))
        while d and not os.path.exists(d):
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
        return int(shutil.disk_usage(d or '.').free)
    except Exception:
        return 16 * 1024 ** 3


def _check_disk_space(target_dir, need_bytes, label=''):
    need = max(0, int(need_bytes or 0))
    if need <= 0:
        return True
    free = _free_disk_bytes(target_dir)
    if free < need:
        try:
            drv = os.path.splitdrive(os.path.abspath(target_dir))[0] or ''
        except Exception:
            drv = ''
        raise RuntimeError(
            '%s磁盘空间不足（%s 盘剩余约 %.1f GB，预计需要约 %.1f GB，已含临时分片与解压余量）。'
            '请清理磁盘空间，或在「设置 → 数据存储位置」把数据目录改到剩余空间充足的磁盘后重试。'
            % ((label + '：') if label else '', drv, free / (1024 ** 3), need / (1024 ** 3))
        )
    return True


def _sep_runtime_need_bytes():
    hw = _hw_summary()
    if hw.get('has_cuda') and not _sim_no_gpu():
        return 7 * 1024 ** 3
    return 3 * 1024 ** 3 + 512 * 1024 ** 2


def _precheck_pack_disk(pid):
    d = PACK_MAP.get(pid) or {}
    if d.get('kind') == 'asr':
        if pid == 'whisper-small':
            return True
        files = TURBO_FILES if pid == 'whisper-turbo' else MEDIUM_FILES
        rem = 0
        mdir = _asr_dir_for(pid)
        for fn, exp, _s, _u in files:
            p = os.path.join(mdir, fn)
            if not os.path.isfile(p):
                rem += (exp or 80 * 1024 * 1024)
        _check_disk_space(mdir or ASR_MODELS_ROOT, int(rem * 2) + 600 * 1024 ** 2, d.get('title') or pid)
        return True
    if d.get('kind') == 'sep':
        mfile = MDX_FILENAME if pid == 'sep-mdx' else ROFORMER_FILENAME
        mbytes = 66759214 if pid == 'sep-mdx' else (639331213 + 2273)
        extra = 0 if os.path.isfile(os.path.join(SEP_MODEL_DIR, mfile)) else mbytes
        _check_disk_space(SEP_MODEL_DIR, int(extra * 2) + 600 * 1024 ** 2, (d.get('title') or pid) + '模型')
        if not sep_backend_ready():
            _check_disk_space(RUNTIME_BASE, _sep_runtime_need_bytes(), 'AI 分离运行环境')
    return True


# ------------------------- 人声分离环境（venv 复用 + 便携 Python --target） -------------------------

def _portable_import_env():
    env = _clean_env(_ffmpeg_dir_on_path())
    return env


def sep_python_path():
    if os.path.isfile(SEP_VENV_PY):
        return SEP_VENV_PY
    if os.path.isfile(PORTABLE_PY_EXE) and _portable_backend_ready():
        return PORTABLE_PY_EXE
    return None


def _clean_env(extra_path=None):
    env = dict(os.environ)
    for k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'):
        env.pop(k, None)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['PIP_ROOT_USER_ACTION'] = 'ignore'
    env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    env['PIP_NO_CACHE_DIR'] = '1'
    if extra_path:
        env['PATH'] = extra_path + os.pathsep + env.get('PATH', '')
    return env


def _ffmpeg_dir_on_path():
    try:
        import karaoke
        ff = karaoke.find_ffmpeg()
        if ff:
            return os.path.dirname(ff)
    except Exception:
        pass
    ff = shutil.which('ffmpeg')
    if ff:
        return os.path.dirname(ff)
    for cand in (
        paths.resource_path('ffmpeg.exe'),
        os.path.join(getattr(paths, 'PROGRAM_DIR', '') or HERE, 'tools', 'ffmpeg.exe'),
        os.path.join(os.path.dirname(os.path.abspath(HERE)), 'tools', 'ffmpeg.exe'),
    ):
        try:
            if cand and os.path.isfile(cand):
                return os.path.dirname(cand)
        except Exception:
            pass
    return ''


def _portable_backend_ready(force=False):
    now = time.time()
    if not force and now - _SEP_ENV_CACHE.get('p_ts', 0.0) < 20:
        return bool(_SEP_ENV_CACHE.get('p_ok'))
    ok = False
    if os.path.isfile(PORTABLE_PY_EXE) and os.path.isfile(SEP_PORTABLE_MARKER) \
            and os.path.isfile(os.path.join(SEP_PKGS_DIR, 'audio_separator', '__init__.py')):
        try:
            if os.path.getmtime(SEP_PORTABLE_MARKER) >= os.path.getmtime(PORTABLE_PY_EXE) - 1:
                with open(SEP_PORTABLE_MARKER, 'r', encoding='utf-8') as f:
                    info = json.load(f)
                ok = bool((info or {}).get('ok'))
        except Exception:
            ok = False
    if not ok and os.path.isfile(PORTABLE_PY_EXE) and force:
        ok = _probe_portable_import()
    _SEP_ENV_CACHE.update({'p_ts': now, 'p_ok': ok})
    return ok


def _probe_portable_import():
    if not os.path.isfile(PORTABLE_PY_EXE):
        return False
    code = (
        'import sys, os\n'
        'sys.path.insert(0, %r)\n'
        'from audio_separator.separator import Separator\n'
        'print("SEP_IMPORT_OK")\n'
    ) % SEP_PKGS_DIR
    try:
        r = subprocess.run([PORTABLE_PY_EXE, '-X', 'utf8', '-c', code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                           env=_portable_import_env(), creationflags=NO_WIN)
        ok = (r.returncode == 0 and b'SEP_IMPORT_OK' in (r.stdout or b''))
    except Exception:
        ok = False
    if ok:
        _write_portable_marker()
    return ok


def _write_portable_marker(extra=None):
    info = {'ok': True, 'ts': time.time(), 'mode': 'portable'}
    try:
        code = (
            'import sys, json\n'
            'sys.path.insert(0, %r)\n'
            'import torch, onnxruntime as ort\n'
            'print("MKJSON:" + json.dumps({"torch": torch.__version__, "cuda": bool(torch.cuda.is_available()), "ort": ort.__version__, "providers": ort.get_available_providers()}))\n'
        ) % SEP_PKGS_DIR
        r = subprocess.run([PORTABLE_PY_EXE, '-X', 'utf8', '-c', code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                           env=_portable_import_env(), creationflags=NO_WIN)
        for line in (r.stdout or b'').decode('utf-8', 'replace').splitlines():
            if line.startswith('MKJSON:'):
                info.update(json.loads(line[len('MKJSON:'):]))
                break
    except Exception:
        pass
    if isinstance(extra, dict):
        info.update(extra)
    tmp = SEP_PORTABLE_MARKER + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SEP_PORTABLE_MARKER)
    _SEP_ENV_CACHE.update({'p_ts': time.time(), 'p_ok': True})


def sep_backend_ready(force=False):
    now = time.time()
    if not force and now - _SEP_ENV_CACHE['ts'] < 20:
        return _SEP_ENV_CACHE['ok']
    ok = False
    if os.path.isfile(SEP_VENV_PY) and os.path.isfile(SEP_OK_MARKER):
        try:
            st = os.stat(SEP_OK_MARKER)
            py_st = os.stat(SEP_VENV_PY)
            if st.st_mtime >= py_st.st_mtime - 1:
                with open(SEP_OK_MARKER, 'r', encoding='utf-8') as f:
                    info = json.load(f)
                ok = bool((info or {}).get('ok'))
        except Exception:
            ok = False
    # 兼容用户手动装进 venv 但未写 marker 的情况（低频复核）
    if not ok and os.path.isfile(SEP_VENV_PY):
        if force or now - _SEP_ENV_CACHE.get('last_probe', 0) > 120:
            try:
                r = subprocess.run(
                    [SEP_VENV_PY, '-c', 'from audio_separator.separator import Separator; print("OK")'],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                    env=_clean_env(_ffmpeg_dir_on_path()), creationflags=NO_WIN,
                )
                if r.returncode == 0 and b'OK' in (r.stdout or b''):
                    _write_sep_marker()
                    ok = True
            except Exception:
                pass
            _SEP_ENV_CACHE['last_probe'] = now
    if not ok:
        ok = _portable_backend_ready(force=force)
    _SEP_ENV_CACHE['ts'] = now
    _SEP_ENV_CACHE['ok'] = ok
    return ok


def _sep_python_for_runtime():
    """返回当前可用分离运行时的 (python_exe, pythonpath_list)：优先本机现有 venv，其次便携 --target。"""
    if os.path.isfile(SEP_VENV_PY) and sep_backend_ready():
        return SEP_VENV_PY, []
    if os.path.isfile(PORTABLE_PY_EXE) and _portable_backend_ready():
        return PORTABLE_PY_EXE, [SEP_PKGS_DIR]
    return '', []


def _write_sep_marker():
    try:
        info = {'ok': True, 'ts': time.time()}
        try:
            r = subprocess.run(
                [SEP_VENV_PY, '-c',
                 'import json, torch, onnxruntime as ort; print(json.dumps({"torch": torch.__version__, "cuda": bool(torch.cuda.is_available()), "ort": ort.__version__, "providers": ort.get_available_providers()}))'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45,
                env=_clean_env(_ffmpeg_dir_on_path()), creationflags=NO_WIN,
            )
            for line in reversed((r.stdout or b'').decode('utf-8', 'replace').splitlines()):
                line = line.strip()
                if line.startswith('{'):
                    info.update(json.loads(line))
                    break
        except Exception:
            pass
        tmp = SEP_OK_MARKER + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(info, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SEP_OK_MARKER)
    except Exception:
        pass
    _SEP_ENV_CACHE.update({'ts': time.time(), 'ok': True})


def _extract_zip_safe(zf, dest_dir):
    dest_real = os.path.realpath(dest_dir)
    os.makedirs(dest_real, exist_ok=True)
    for m in zf.infolist():
        target = os.path.realpath(os.path.join(dest_real, m.filename))
        if target != dest_real and not target.startswith(dest_real + os.sep):
            raise RuntimeError('压缩包含非法路径：' + m.filename)
    zf.extractall(dest_real)


def _write_embed_pth():
    """配置 embed Python 的 ._pth：加入 pkgs（--target 目录）并开启 import site。"""
    pth_name = None
    for fn in os.listdir(PORTABLE_PY_DIR):
        if fn.lower().endswith('._pth') and fn.lower().startswith('python'):
            pth_name = fn
            break
    if not pth_name:
        pth_name = 'python311._pth'
    zip_entry = 'python311.zip'
    try:
        for fn in os.listdir(PORTABLE_PY_DIR):
            if fn.lower().startswith('python') and fn.lower().endswith('.zip'):
                zip_entry = fn
                break
    except Exception:
        pass
    lines = [zip_entry, '.', 'pkgs', 'import site']
    pth_path = os.path.join(PORTABLE_PY_DIR, pth_name)
    with open(pth_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    return pth_path


def _ensure_embed_python(on_progress=None):
    if os.path.isfile(PORTABLE_PY_EXE):
        try:
            r = subprocess.run([PORTABLE_PY_EXE, '-X', 'utf8', '-c', 'import sys; print("%d.%d" % sys.version_info[:2])'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
                               env=_clean_env(), creationflags=NO_WIN)
            if r.returncode == 0 and b'3.11' in (r.stdout or b''):
                _write_embed_pth()
                return PORTABLE_PY_EXE
        except Exception:
            pass
    os.makedirs(PORTABLE_PY_DIR, exist_ok=True)
    zip_path = os.path.join(PORTABLE_PY_DIR, EMBED_ZIP_SPEC[0])

    def _cb(done, total, sp):
        if on_progress:
            on_progress(done, total, sp)

    download_file(EMBED_ZIP_SPEC, zip_path, _cb)
    with zipfile.ZipFile(zip_path, 'r') as zf:
        _extract_zip_safe(zf, PORTABLE_PY_DIR)
    try:
        os.remove(zip_path)
    except Exception:
        pass
    _write_embed_pth()
    if not os.path.isfile(PORTABLE_PY_EXE):
        raise RuntimeError('便携 Python 解压后未找到 python.exe')
    r = subprocess.run([PORTABLE_PY_EXE, '-X', 'utf8', '-c', 'import sys; print("EMBED_PY", sys.version_info[0], sys.version_info[1])'],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                       env=_clean_env(), creationflags=NO_WIN)
    if r.returncode != 0 or b'EMBED_PY 3 11' not in (r.stdout or b''):
        raise RuntimeError('便携 Python 3.11.9 自检失败：' + (r.stderr or b'').decode('utf-8', 'replace')[-160:])
    return PORTABLE_PY_EXE


def _ver_tuple(s):
    out = []
    for x in re.split(r'[.\-]', str(s or '')):
        out.append(int(x) if x.isdigit() else 0)
    return tuple(out[:4])


def _find_pip_wheel_urls():
    """优先国内阿里云镜像（实测快），PyPI 官方源放最后兜底，避免 files.pythonhosted.org 慢速卡住。"""
    wheel_urls = []
    for idx_url in PYPI_SIMPLE_PIP:
        try:
            with _fetch(idx_url, timeout=8) as r:
                html = r.read().decode('utf-8', 'replace')
            found = re.findall(r'href=["\']([^"\']+py3-none-any\.whl)[^"\']*["\']', html)
            if not found:
                continue

            def _vk(href):
                m = re.search(r'pip-([0-9]+(?:\.[0-9]+)*)-py3-none-any\.whl', href)
                return _ver_tuple(m.group(1)) if m else (0,)

            best = sorted(found, key=_vk)[-1]
            wheel_urls.append(urllib.parse.urljoin(idx_url, best))
            if len(found) > 1:
                wheel_urls.append(urllib.parse.urljoin(idx_url, sorted(found, key=_vk)[-2]))
        except Exception:
            continue
    if not wheel_urls:
        try:
            with _fetch('https://pypi.org/pypi/pip/json', timeout=8) as r:
                j = json.loads(r.read().decode('utf-8'))
            for f in (j.get('urls') or []):
                if str(f.get('filename') or '').endswith('py3-none-any.whl'):
                    u = f.get('url') or ''
                    if u:
                        wheel_urls.append(u)
                    break
        except Exception:
            pass
    uniq, seen = [], set()
    for u in wheel_urls:
        if u and u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq


def _ensure_pip_boot_for_portable(portable_py, on_progress=None):
    """用官方 pip wheel 直接解压做引导器（embed Python 无 ensurepip，绝不调用 ensurepip）。"""
    init_py = os.path.join(PIP_BOOT_DIR, 'pip', '__init__.py')
    check_code = 'import sys; sys.path.insert(0, %r); import pip; from pip._internal.cli.main import main; print("PIP_OK", pip.__version__)' % PIP_BOOT_DIR

    def _check():
        try:
            r = subprocess.run([portable_py, '-X', 'utf8', '-c', check_code],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25,
                               env=_clean_env(), creationflags=NO_WIN)
            return r.returncode == 0 and b'PIP_OK' in (r.stdout or b'')
        except Exception:
            return False

    if os.path.isfile(init_py) and _check():
        return PIP_BOOT_DIR

    urls = _find_pip_wheel_urls()
    if not urls:
        raise RuntimeError('获取 pip 安装器地址失败（网络不可达或镜像异常）')
    os.makedirs(PORTABLE_PY_DIR, exist_ok=True)
    whl_path = os.path.join(PORTABLE_PY_DIR, 'pip-bootstrap.whl')
    download_file(('pip-bootstrap.whl', 0, '', urls[:5]), whl_path, on_progress)

    tmp_dir = PIP_BOOT_DIR + '.extract.%d' % os.getpid()
    shutil.rmtree(tmp_dir, ignore_errors=True)
    with zipfile.ZipFile(whl_path, 'r') as zf:
        _extract_zip_safe(zf, tmp_dir)
    try:
        os.remove(whl_path)
    except Exception:
        pass
    if not os.path.isfile(os.path.join(tmp_dir, 'pip', '__init__.py')):
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise RuntimeError('pip 引导 wheel 解压不完整')

    old_dir = PIP_BOOT_DIR + '.old.%d' % os.getpid()
    if os.path.isdir(PIP_BOOT_DIR):
        try:
            os.rename(PIP_BOOT_DIR, old_dir)
        except Exception:
            shutil.rmtree(PIP_BOOT_DIR, ignore_errors=True)
    os.rename(tmp_dir, PIP_BOOT_DIR)
    shutil.rmtree(old_dir, ignore_errors=True)
    if not _check():
        raise RuntimeError('pip 引导器自检失败')
    return PIP_BOOT_DIR


# 用 pip 自身 API 执行 install；把 bdir 与 target_dir 同时放到 sys.path 前部：
# 一方面无需 ensurepip，另一方面让 pip 解析器能看到 --target 目录里已装好的 torch，避免重复下载 CUDA torch。
_PIP_BOOT_CODE = (
    'import sys, json\n'
    'bdir, tdir = sys.argv[1], sys.argv[2]\n'
    'sys.path.insert(0, bdir)\n'
    'if tdir and tdir not in sys.path:\n'
    '    sys.path.insert(1, tdir)\n'
    'from pip._internal.cli.main import main\n'
    'sys.argv = ["pip"] + json.loads(sys.argv[3])\n'
    'sys.exit(main())\n'
)


def _torch_pure_deps():
    return [
        'filelock', 'typing-extensions>=4.15.0', 'setuptools', 'sympy>=1.13.3',
        'networkx>=2.5.1', 'jinja2', 'fsspec>=0.8.5',
    ]


def _sep_target_install_plan():
    """按当前硬件生成 --target 安装计划（纯函数，供安装与测试校验复用）。

    保证无 N 卡（含 BM_SIM_NO_GPU=1）时 torch 走 CPU 计划且 --no-deps，deps 中绝不含 nvidia-*；
    AMD/Intel 非 N 卡选 audio-separator[dml]（装 onnxruntime-directml），纯 CPU 选 audio-separator[cpu]。
    """
    hw = _hw_summary(force=True)
    sim = _sim_no_gpu()
    has_cuda = bool(hw.get('has_cuda')) and not sim
    if sim or not hw.get('has_nvidia') or not has_cuda:
        # 无 N 卡：CPU 版 torch（--no-deps，绝不拉 nvidia-* CUDA 依赖）
        torch_plans = [
            (PYTORCH_CPU_INDEX, ['torch>=2.3,<3'], ['--no-deps'], 'CPU 版 PyTorch（不拉取 nvidia-* CUDA 依赖）'),
            (PIP_INDEXES[0], ['torch>=2.3,<3'], ['--no-deps'], 'CPU 版 PyTorch（镜像兜底，--no-deps 隔离 CUDA 包）'),
        ]
        if hw.get('has_dml_gpu') and not sim and (os.environ.get('BM_SEP_DML') or '1').strip().lower() not in ('0', 'off', 'false'):
            device_kind = 'dml'
            sep_spec = 'audio-separator[dml]==0.49.1'  # 依赖 extra=dml：onnxruntime-directml，不装 CPU onnxruntime
        else:
            device_kind = 'cpu'
            sep_spec = 'audio-separator[cpu]==0.49.1'  # 依赖 extra=cpu：onnxruntime CPU 版
    else:
        device_kind = 'cuda'
        torch_plans = [
            (PYTORCH_CU121_INDEX, ['torch==2.5.1+cu121'], ['--no-deps'], 'CUDA 12.1 版 PyTorch（N 卡 GPU 加速）'),
            (PYTORCH_CPU_INDEX, ['torch>=2.3,<3'], ['--no-deps'], 'CPU 版 PyTorch（CUDA 源不可达时回退）'),
        ]
        if os.environ.get('BM_SEP_ONNX_GPU') == '1':
            sep_spec = 'audio-separator[gpu]==0.49.1'
        else:
            sep_spec = 'audio-separator[cpu]==0.49.1'

    deps_pkgs = [sep_spec, 'numpy>=2.0,<2.2', 'numba==0.61.2'] + _torch_pure_deps()
    return {
        'device_kind': device_kind,
        'torch_plans': torch_plans,
        'deps_pkgs': deps_pkgs,
        'hw': hw,
    }


def _run_target_pip_once(portable_py, bdir, target_dir, pip_args, on_line=None):
    cmd = [portable_py, '-X', 'utf8', '-u', '-c', _PIP_BOOT_CODE, bdir, target_dir, json.dumps(list(pip_args))]
    p = subprocess.Popen(cmd, cwd=PORTABLE_PY_DIR, env=_clean_env(_ffmpeg_dir_on_path()), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WIN)
    tail = []
    try:
        for raw in iter(p.stdout.readline, b''):
            s = raw.decode('utf-8', 'replace').strip()
            if not s:
                continue
            tail.append(s)
            if len(tail) > 40:
                tail.pop(0)
            if on_line:
                on_line(s)
        p.stdout.close()
        rc = p.wait(timeout=30)
    finally:
        if p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass
    return rc, tail


def _install_pip_args(target_dir, index_url, pkgs, extra_flags=None):
    args = [
        'install', '--disable-pip-version-check', '--no-warn-script-location',
        '--no-cache-dir', '--retries', '4', '--timeout', '60', '--prefer-binary',
        '--progress-bar', 'off',
    ]
    args += list(extra_flags or [])
    args += ['--target', target_dir, '-i', index_url] + list(pkgs)
    return args


def _run_pip_target_with_progress(pid, portable_py, bdir, target_dir, attempts, pct_lo, pct_hi, stage_label):
    """attempts: [(index_url, pkgs, extra_flags, label), ...]，带平滑进度 ticker。"""
    last_err = ''
    for index_url, pkgs, extra_flags, label in attempts:
        t0 = time.time()
        stop_ev = threading.Event()
        state = {'pkg': pkgs[0][:40] if pkgs else '', 'phase': 'resolve'}

        def _on_line(s, state=state):
            low = s.lower()
            if low.startswith('collecting '):
                state['pkg'] = s[10:].split(' (')[0].strip()[:40]
            elif low.startswith('downloading '):
                tail_url = s[12:].split(' (')[0].strip()
                bn = tail_url.rsplit('/', 1)[-1]
                if bn and not bn.startswith('http') and len(bn) < 80:
                    state['pkg'] = re.sub(r'-\d.*\.whl$', '', bn)[:40]
            elif low.startswith('installing collected packages'):
                state['phase'] = 'install'
            elif low.startswith('successfully installed'):
                state['phase'] = 'done'

        def _ticker(state=state, t0=t0, stop_ev=stop_ev, pct_lo=pct_lo, pct_hi=pct_hi, stage_label=stage_label):
            while not stop_ev.wait(1.0):
                el = time.time() - t0
                try:
                    cur = float(_ensure_status(pid).get('pct') or pct_lo)
                    span = max(1.0, pct_hi - pct_lo)
                    target = pct_lo + span * (1.0 - pow(2.71828, -el / 75.0)) * 0.95
                    npct = max(cur, min(pct_hi, max(target, cur + 0.3)))
                    stg = '%s：%s（已进行 %ds）' % (stage_label, state.get('pkg') or '', int(el))
                    _set_status(pid, stage=stg, pct=round(npct, 1))
                except Exception:
                    pass

        _set_status(pid, stage='%s：准备安装 %s…' % (stage_label, label), pct=pct_lo)
        tt = threading.Thread(target=_ticker, daemon=True, name='sep-tpip-tick')
        tt.start()
        try:
            rc, tail = _run_target_pip_once(
                portable_py, bdir, target_dir,
                _install_pip_args(target_dir, index_url, pkgs, extra_flags),
                _on_line,
            )
        finally:
            stop_ev.set()
        if rc == 0:
            return True
        last_err = ' / '.join(tail[-5:])[:260]
    raise RuntimeError('%s失败（已尝试全部镜像/源）：%s' % (stage_label, last_err))


def _ensure_portable_sep_impl(pid):
    """安装便携 Python 3.11.9 + pip wheel 引导 + --target 依赖到 RUNTIME_BASE 下，不动现有 sep_env。"""
    _check_disk_space(RUNTIME_BASE, _sep_runtime_need_bytes(), 'AI 分离运行环境')
    os.makedirs(PORTABLE_PY_DIR, exist_ok=True)

    _set_status(pid, stage='正在下载便携 Python 3.11.9 运行环境（npmmirror / 官方源）…', pct=2)
    t_emb = [time.time()]

    def _emb_cb(done, total, sp):
        tot = total or EMBED_ZIP_SPEC[1]
        pct = 2.0 + min(9.0, (done / float(max(1, tot))) * 9.0)
        _set_status(pid, stage='下载便携 Python 3.11.9（%d%%）' % int(min(100, done * 100 // max(1, tot))),
                    pct=round(pct, 1), downloaded_mb=round(done / 1048576.0, 1),
                    total_mb=round(tot / 1048576.0, 1), speed_mbps=round((sp or 0) / 1048576.0, 2))

    py_exe = _ensure_embed_python(_emb_cb)

    _set_status(pid, stage='正在引导 pip 安装器（官方 wheel 直接解压，无需 ensurepip）…', pct=12)
    bdir = _ensure_pip_boot_for_portable(py_exe)

    plan = _sep_target_install_plan()
    os.makedirs(SEP_PKGS_DIR, exist_ok=True)
    _run_pip_target_with_progress(pid, py_exe, bdir, SEP_PKGS_DIR, plan['torch_plans'], 14.0, 32.0, '安装 PyTorch（--target 隔离）')

    _set_status(pid, stage='正在安装 audio-separator 与推理依赖（--target 隔离）…', pct=33)
    dep_attempts = [(idx_url, plan['deps_pkgs'], [], 'audio-separator 与依赖') for idx_url in PIP_INDEXES]
    _run_pip_target_with_progress(pid, py_exe, bdir, SEP_PKGS_DIR, dep_attempts, 33.0, 53.0, '安装分离引擎依赖（--target 隔离）')

    _set_status(pid, stage='自检 audio-separator 运行环境…', pct=54)
    if not _probe_portable_import():
        code = (
            'import sys, traceback\n'
            'sys.path.insert(0, %r)\n'
            'try:\n'
            '    from audio_separator.separator import Separator\n'
            '    print("SEP_IMPORT_OK")\n'
            'except Exception:\n'
            '    traceback.print_exc()\n'
        ) % SEP_PKGS_DIR
        r = subprocess.run([py_exe, '-X', 'utf8', '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=60, env=_portable_import_env(), creationflags=NO_WIN)
        err = (r.stderr or b'').decode('utf-8', 'replace')[-260:]
        raise RuntimeError('audio-separator 自检导入失败：' + err.strip())
    _write_portable_marker({'device_kind': plan['device_kind']})
    _SEP_ENV_CACHE.update({'ts': time.time(), 'ok': True, 'p_ts': time.time(), 'p_ok': True})
    return True


def _ensure_sep_env(pid):
    lk = _WinMutex('sep_env_setup', timeout_ms=1800000)
    with lk:
        return _ensure_sep_env_impl(pid)


def _ensure_sep_env_impl(pid):
    """确保存在可用的 audio-separator 运行环境（优先复用已装好的 sep_env；缺失时装便携 Python --target）。"""
    if sep_backend_ready(force=True):
        return True
    return _ensure_portable_sep_impl(pid)


# ------------------------- 统一分离运行时与持久 bm_sep_runner.py -------------------------

# 与 karaoke._SEP_RUNNER_CODE 完全兼容的 stdout 协议（logging/tqdm 的 NN%| 进度 + 末尾 SEP_OUTS: 列表）
# 与输出 WAV 命名（由 audio-separator 写入 output_dir，文件名含 Instrumental/Vocals 等 stem 标识），
# 额外支持 BM_SEP_PYTHONPATH（; 分隔）与 BM_SEP_DEVICE（cuda / cpu / dml）。
_SEP_RUNNER_SOURCE = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# audio-separator 持久运行脚本（由 ai_packs.get_sep_runtime 物化到可写持久目录，EXE 不写 _MEIPASS）。
# 用法: python bm_sep_runner.py <model_dir> <out_dir> <in_wav> <model_filename>
import os
import sys


def _setup_env():
    raw_pp = os.environ.get('BM_SEP_PYTHONPATH') or ''
    parts = [p.strip().strip('"') for p in raw_pp.split(os.pathsep) if p and p.strip()]
    for p in reversed(parts):
        try:
            ap = os.path.abspath(p)
            if ap not in sys.path:
                sys.path.insert(0, ap)
            if hasattr(os, 'add_dll_directory') and os.path.isdir(ap):
                try:
                    os.add_dll_directory(ap)
                except Exception:
                    pass
        except Exception:
            pass
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    dev = (os.environ.get('BM_SEP_DEVICE') or 'auto').strip().lower()
    sim = (os.environ.get('BM_SIM_NO_GPU') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    if sim or dev in ('cpu', 'none', 'off', 'disable'):
        os.environ['CUDA_VISIBLE_DEVICES'] = '-1'
        return 'cpu'
    if dev in ('dml', 'directml'):
        return 'dml'
    return dev or 'auto'


def main():
    dev = _setup_env()
    if len(sys.argv) < 5:
        sys.stderr.write('usage: bm_sep_runner.py <model_dir> <out_dir> <in_wav> <model_filename>\n')
        return 2
    mdir, work, in_wav, model_fn = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
    import logging
    logging.basicConfig(level=logging.INFO)
    from audio_separator.separator import Separator
    # 不在 Separator 构造时开 use_directml：未安装 torch_directml 时其 configure_dml 会直接 import 失败。
    s = Separator(model_file_dir=mdir, output_dir=work, output_format='WAV',
                  use_soundfile=True, log_level=logging.INFO, use_directml=False)
    if dev == 'dml':
        try:
            import onnxruntime as ort
            provs = ort.get_available_providers() or []
            if 'DmlExecutionProvider' in provs:
                s.onnx_execution_provider = ['DmlExecutionProvider', 'CPUExecutionProvider']
            else:
                s.onnx_execution_provider = ['CPUExecutionProvider']
        except Exception:
            s.onnx_execution_provider = ['CPUExecutionProvider']
        if getattr(s, 'torch_device_cpu', None) is not None:
            s.torch_device = s.torch_device_cpu
    s.load_model(model_filename=model_fn)
    outs = s.separate(in_wav)
    print('SEP_OUTS:' + '|'.join([str(x) for x in (outs or [])]), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
'''


def _ensure_sep_runner():
    """把内嵌的 bm_sep_runner.py 物化到可写持久目录（优先 paths.dir('karaoke')），返回其绝对路径。"""
    dirs = []
    try:
        dirs.append(paths.dir('karaoke'))
    except Exception:
        pass
    dirs.append(RUNTIME_BASE)
    dirs.append(os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'BiliMusic'))
    errs = []
    for d in dirs:
        try:
            if not d or _in_meipass(d):
                continue
            os.makedirs(d, exist_ok=True)
            p = os.path.abspath(os.path.join(d, SEP_RUNNER_FILENAME))
            if _in_meipass(p):
                continue
            if os.path.isfile(p):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        if f.read() == _SEP_RUNNER_SOURCE:
                            return p
                except Exception:
                    pass
            tmp = p + '.tmp.%d' % os.getpid()
            with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
                f.write(_SEP_RUNNER_SOURCE)
            os.replace(tmp, p)
            return p
        except Exception as e:
            errs.append(str(e)[:80])
            continue
    raise RuntimeError('无法写入 bm_sep_runner.py：' + ' / '.join(errs[:2]))


def _ort_dml_available(py, pythonpath):
    key = os.path.normcase(os.path.abspath(py or ''))
    now = time.time()
    if _ORT_DML_CACHE.get('key') == key and now - _ORT_DML_CACHE.get('ts', 0) < 120:
        return bool(_ORT_DML_CACHE.get('ok'))
    ok = False
    try:
        code = (
            'import sys, onnxruntime as ort\n'
            'print("ORT_PROVS:" + ",".join(ort.get_available_providers()))\n'
        )
        if pythonpath:
            code = 'import sys\nsys.path.insert(0, %r)\n' % (list(pythonpath)[0]) + code
        env = _clean_env(_ffmpeg_dir_on_path())
        if pythonpath:
            env['BM_SEP_PYTHONPATH'] = os.pathsep.join([str(x) for x in pythonpath if x])
            # 普通 Python（非 embed）可通过 PYTHONPATH 生效；embed 由上方 sys.path.insert 保证
            env['PYTHONPATH'] = env['BM_SEP_PYTHONPATH']
        r = subprocess.run([py, '-X', 'utf8', '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, env=env, creationflags=NO_WIN)
        ok = (r.returncode == 0 and b'DmlExecutionProvider' in (r.stdout or b''))
    except Exception:
        ok = False
    _ORT_DML_CACHE.update({'ts': now, 'key': key, 'ok': ok})
    return ok


def _sep_runtime_device():
    if _sim_no_gpu():
        return 'cpu'
    if _has_cuda_hw():
        return 'cuda'
    # 无 CUDA：仅当运行环境确实装了 onnxruntime-directml（含 DmlExecutionProvider）时才声明 dml，否则 CPU
    try:
        py, pp = '', []
        if os.path.isfile(SEP_VENV_PY) and sep_backend_ready():
            py, pp = SEP_VENV_PY, []
        elif os.path.isfile(PORTABLE_PY_EXE) and _portable_backend_ready():
            py, pp = PORTABLE_PY_EXE, [SEP_PKGS_DIR]
        if py and _ort_dml_available(py, pp):
            return 'dml'
    except Exception:
        pass
    return 'cpu'


def _default_sep_model_for_device(dev):
    """按设备给出建议分离模型：非 CUDA（CPU / DirectML）默认 sep-mdx（BS-RoFormer ckpt 在 CPU 上太慢）。"""
    act = get_active_sep() or {}
    active_id = act.get('id') or ''
    active_file = act.get('model') or ''
    mdx_ok = _sep_model_installed('sep-mdx')
    rof_ok = _sep_model_installed('sep-roformer')

    if dev != 'cuda':
        if mdx_ok:
            return SEP_MODEL_DIR, MDX_FILENAME, 'sep-mdx'
        if active_file and os.path.isfile(os.path.join(act.get('dir') or SEP_MODEL_DIR, active_file)):
            return act.get('dir') or SEP_MODEL_DIR, active_file, active_id or 'sep-roformer'
        if rof_ok:
            return SEP_MODEL_DIR, ROFORMER_FILENAME, 'sep-roformer'
        return SEP_MODEL_DIR, MDX_FILENAME, 'sep-mdx'

    # CUDA 可用：沿用用户当前激活模型；未显式设置时按 get_active_sep 已解析结果
    if active_file and active_id in ('sep-mdx', 'sep-roformer'):
        return act.get('dir') or SEP_MODEL_DIR, active_file, active_id
    if rof_ok:
        return SEP_MODEL_DIR, ROFORMER_FILENAME, 'sep-roformer'
    if mdx_ok:
        return SEP_MODEL_DIR, MDX_FILENAME, 'sep-mdx'
    return SEP_MODEL_DIR, MDX_FILENAME, 'sep-mdx'


def get_sep_runtime(force=False):
    """统一人声分离运行时描述（供 karaoke.py / hw_policy.py 调用，永不抛异常）。

    本机现有 venv 可用时返回：
      {'ready': True, 'mode': 'venv', 'python': <sep_env/Scripts/python.exe>,
       'runner_script': <持久目录/bm_sep_runner.py>, 'pythonpath': [], 'device': ..., ...}
    便携 Python --target 环境可用时返回 mode='portable', pythonpath=[SEP_PKGS_DIR]。
    """
    try:
        runner = _ensure_sep_runner()
    except Exception as e:
        runner = ''
        runner_err = str(e)[:120]
    try:
        dev = _sep_runtime_device()
    except Exception:
        dev = 'cpu'
    try:
        mdir, mfile, mid = _default_sep_model_for_device(dev)
    except Exception:
        mdir, mfile, mid = SEP_MODEL_DIR, MDX_FILENAME, 'sep-mdx'

    try:
        if os.path.isfile(SEP_VENV_PY) and sep_backend_ready(force=force):
            return {
                'ready': True, 'mode': 'venv', 'python': SEP_VENV_PY,
                'runner_script': runner, 'pythonpath': [],
                'device': dev, 'model_dir': mdir, 'model': mfile,
                'model_filename': mfile, 'model_id': mid, 'error': '',
            }
        if os.path.isfile(PORTABLE_PY_EXE) and _portable_backend_ready(force=force):
            pp = [SEP_PKGS_DIR] if os.path.isdir(SEP_PKGS_DIR) else []
            return {
                'ready': True, 'mode': 'portable', 'python': PORTABLE_PY_EXE,
                'runner_script': runner, 'pythonpath': pp,
                'device': dev, 'model_dir': mdir, 'model': mfile,
                'model_filename': mfile, 'model_id': mid, 'error': '',
            }
    except Exception as e:
        return {
            'ready': False, 'mode': 'error', 'python': '', 'runner_script': runner,
            'pythonpath': [], 'device': dev, 'model_dir': mdir, 'model': mfile,
            'model_filename': mfile, 'model_id': mid, 'error': str(e)[:160],
        }
    return {
        'ready': False, 'mode': 'none', 'python': '', 'runner_script': runner,
        'pythonpath': [], 'device': dev, 'model_dir': mdir, 'model': mfile,
        'model_filename': mfile, 'model_id': mid,
        'error': 'AI 人声分离运行环境尚未安装（可在「✨ AI 引擎」一键安装）',
    }


def _sep_model_installed(pack_id):
    if pack_id == 'sep-mdx':
        p = os.path.join(SEP_MODEL_DIR, MDX_FILENAME)
        try:
            return os.path.isfile(p) and os.path.getsize(p) == 66759214
        except Exception:
            return False
    if pack_id == 'sep-roformer':
        p = os.path.join(SEP_MODEL_DIR, ROFORMER_FILENAME)
        y = os.path.join(SEP_MODEL_DIR, ROFORMER_YAML)
        try:
            return os.path.isfile(p) and os.path.getsize(p) == 639331213 and os.path.isfile(y) and os.path.getsize(y) >= 2000
        except Exception:
            return False
    return False


def _pack_installed(pid):
    d = PACK_MAP.get(pid)
    if not d:
        return False
    if d['kind'] == 'asr':
        return _asr_installed(pid)
    return _sep_model_installed(pid) and sep_backend_ready()


# ------------------------- 安装任务 -------------------------

def _install_asr_pack(pid):
    d = _asr_dir_for(pid)
    files = TURBO_FILES if pid == 'whisper-turbo' else MEDIUM_FILES
    total_all = sum(exp for _n, exp, _s, _u in files if exp) or sum(1 for _ in files)
    done_base = 0
    for fn, exp, sha, _urls in files:
        p = os.path.join(d, fn)
        if os.path.isfile(p) and (not exp or os.path.getsize(p) == exp):
            if not sha or _sha256_file(p) == sha:
                done_base += os.path.getsize(p)
    _set_status(pid, stage='准备下载模型权重…', total_mb=round(total_all / 1048576.0, 1), pct=1)

    running_base = [done_base]
    cur_file_base = [0]
    cur_file_tot = [1]
    cur_speed = [0.0]
    last_push = [0.0]

    for fn, exp, sha, urls in files:
        dest = os.path.join(d, fn)
        file_done_initial = [0]

        def _cb(cur, tot, sp, fn=fn, fb=file_done_initial):
            now = time.time()
            if now - last_push[0] < 0.25 and cur < (tot or exp):
                return
            last_push[0] = now
            eff_tot = tot or exp or cur
            overall_done = running_base[0] + cur
            overall_tot = total_all if total_all else eff_tot
            pct = 1.0 + min(96.5, (overall_done / float(max(1, overall_tot))) * 96.5)
            mb_done = overall_done / 1048576.0
            mb_tot = overall_tot / 1048576.0
            speed_mb = (sp or 0.0) / 1048576.0
            label = '下载核心权重 ' + fn if fn == 'model.bin' else '下载配置文件 ' + fn
            _set_status(pid, stage='%s（%d%%）' % (label, int(min(100, cur / float(max(1, eff_tot)) * 100))),
                        pct=round(pct, 1), downloaded_mb=round(mb_done, 1), total_mb=round(mb_tot, 1),
                        speed_mbps=round(speed_mb, 2), file=fn)

        try:
            download_file((fn, exp, sha, urls), dest, _cb)
        except Exception as e:
            raise RuntimeError('%s 下载失败：%s' % (fn, str(e)[:160]))
        running_base[0] += os.path.getsize(dest) if os.path.isfile(dest) else (exp or 0)

    if not _asr_installed(pid):
        raise RuntimeError('模型文件不完整（缺少 model.bin 或 tokenizer.json）')
    _set_status(pid, state='done', pct=100, stage='安装完成，点击「使用此模型」即可启用',
                downloaded_mb=round(total_all / 1048576.0, 1), total_mb=round(total_all / 1048576.0, 1),
                speed_mbps=0.0, finished=time.time(), error='')


def _install_sep_pack(pid):
    _check_disk_space(SEP_MODEL_DIR, 2 * (66759214 if pid == 'sep-mdx' else 639331213) + 600 * 1024 ** 2, 'AI 分离模型')
    _ensure_sep_env(pid)
    files = SEP_COMMON_FILES + (MDX_MODEL_FILES if pid == 'sep-mdx' else ROFORMER_MODEL_FILES)
    big_total = sum(exp for _n, exp, _s, _u in files if exp) or 1
    done_base = [0]
    t0 = time.time()
    last_push = [0.0]

    for fn, exp, sha, urls in files:
        dest = os.path.join(SEP_MODEL_DIR, fn)

        def _cb(cur, tot, sp, fn=fn, exp=exp):
            now = time.time()
            if now - last_push[0] < 0.25 and cur < (tot or exp):
                return
            last_push[0] = now
            eff_tot = tot or exp or cur
            od = done_base[0] + cur
            ot = big_total
            pct = 56.0 + min(40.0, (od / float(max(1, ot))) * 40.0)
            is_model = fn.endswith(('.onnx', '.ckpt'))
            label = ('下载模型权重 ' if is_model else '下载分离器配置 ') + fn
            _set_status(pid, stage='%s（%d%%）' % (label, int(min(100, cur / float(max(1, eff_tot)) * 100))),
                        pct=round(pct, 1), downloaded_mb=round(od / 1048576.0, 1),
                        total_mb=round(ot / 1048576.0, 1), speed_mbps=round((sp or 0.0) / 1048576.0, 2), file=fn)

        try:
            download_file((fn, exp, sha, urls), dest, _cb)
        except Exception as e:
            raise RuntimeError('%s 下载失败：%s' % (fn, str(e)[:160]))
        done_base[0] += os.path.getsize(dest) if os.path.isfile(dest) else (exp or 0)

    if not _sep_model_installed(pid):
        raise RuntimeError('人声分离模型文件不完整')

    # 模型真实加载自检（不跑音频分离，确认 audio-separator 能离线读到权重与 yaml/config）
    model_file = MDX_FILENAME if pid == 'sep-mdx' else ROFORMER_FILENAME
    _set_status(pid, stage='正在加载模型做最终自检…', pct=97, speed_mbps=0.0)
    py_exe, py_pp = _sep_python_for_runtime()
    if not py_exe:
        py_exe, py_pp = SEP_VENV_PY, []
    code = (
        'import sys\n'
        'for p in %r:\n'
        '    if p not in sys.path: sys.path.insert(0, p)\n'
        'from audio_separator.separator import Separator\n'
        's = Separator(model_file_dir=%r, output_dir=%r, output_format="WAV", log_level=30, use_soundfile=True)\n'
        's.load_model(model_filename=%r)\n'
        'print("MODEL_LOAD_OK")\n'
    ) % ([str(x) for x in py_pp if x], SEP_MODEL_DIR, SEP_MODEL_DIR, model_file)
    env = _clean_env(_ffmpeg_dir_on_path())
    if py_pp:
        env['BM_SEP_PYTHONPATH'] = os.pathsep.join([str(x) for x in py_pp if x])
    r = subprocess.run(
        [py_exe, '-X', 'utf8', '-c', code],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240,
        env=env, creationflags=NO_WIN,
    )
    if r.returncode != 0 or b'MODEL_LOAD_OK' not in (r.stdout or b''):
        err = ((r.stderr or b'') + (r.stdout or b'')).decode('utf-8', 'replace')[-260:]
        raise RuntimeError('分离模型自检加载失败：' + err.strip())

    # 首个装好的分离包自动设为当前消音引擎（纯 CPU 环境默认 sep-mdx）；后续安装不覆盖用户选择
    if not get_active_sep():
        auto_pid = pid
        if pid == 'sep-roformer' and not _has_cuda_hw():
            auto_pid = 'sep-mdx' if _sep_model_installed('sep-mdx') else pid
        _write_sep_active(auto_pid)
    _set_status(pid, state='done', pct=100, stage='安装完成，K歌音源选「AI 人声分离」即可使用',
                downloaded_mb=round(big_total / 1048576.0, 1), total_mb=round(big_total / 1048576.0, 1),
                speed_mbps=0.0, finished=time.time(), error='')


def _run_install(pid):
    with _WinMutex('pack_install:' + pid, timeout_ms=0) as lk:
        if not lk.acquired:
            _set_status(pid, state='running', stage='另一进程正在安装该组件，等待其完成…')
            with _WinMutex('pack_install:' + pid, timeout_ms=1800000):
                pass
            if _pack_installed(pid):
                _set_status(pid, state='done', pct=100, stage='已安装完成', finished=time.time(), error='')
            else:
                _set_status(pid, state='idle', pct=0, stage='')
            return
        _run_install_inner(pid)


def _run_install_inner(pid):
    try:
        _set_status(pid, state='running', pct=0, stage='开始安装（预检磁盘空间…）', error='', speed_mbps=0.0,
                    downloaded_mb=0.0, started=time.time(), finished=0.0)
        _precheck_pack_disk(pid)
        if pid in ('whisper-turbo', 'whisper-medium'):
            _install_asr_pack(pid)
        elif pid in ('sep-mdx', 'sep-roformer'):
            _install_sep_pack(pid)
        else:
            raise RuntimeError('不支持的组件：' + str(pid))
    except Exception as e:
        # 保留已下好的分片以便重试断点续传（.partN 不会污染模型加载，因为正式文件名只有完整校验后才生成）
        _set_status(pid, state='error', error=str(e)[:240], stage='安装失败（点击重试可断点续传）',
                    speed_mbps=0.0, finished=time.time())


def start_install(pack_id: str) -> dict:
    pid = str(pack_id or '').strip()
    if pid == 'whisper-small':
        return {'ok': False, 'started': False, 'error': '内置 Small 模型已自带，无需安装，可直接点击「使用此模型」切换'}
    if pid not in INSTALLABLE_IDS:
        return {'ok': False, 'started': False, 'error': '未知的 AI 组件：' + pid}
    with _LOCK:
        st = _ensure_status(pid)
        if st.get('state') == 'running':
            out = dict(st)
            out.update({'ok': True, 'started': False, 'installing': True})
            return out
        if _pack_installed(pid):
            _set_status(pid, state='done', pct=100, stage='已安装',
                        error='', speed_mbps=0.0, finished=st.get('finished') or time.time())
            return {'ok': True, 'started': False, 'already_installed': True, 'state': 'done', 'pct': 100}
        try:
            _precheck_pack_disk(pid)
        except Exception as e:
            msg = str(e)[:240]
            return {'ok': False, 'started': False, 'state': 'error', 'error': msg, 'stage': '磁盘空间不足'}
        t = threading.Thread(target=_run_install, args=(pid,), daemon=True, name='ai-pack-' + pid)
        _THREADS[pid] = t
        t.start()
    return {'ok': True, 'started': True, 'installing': True, 'state': 'running'}


# ------------------------- 模型切换与查询 -------------------------

def _atomic_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp.%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _write_sep_active(pid):
    mfile = MDX_FILENAME if pid == 'sep-mdx' else ROFORMER_FILENAME
    _atomic_json(SEP_ACTIVE_JSON, {'id': pid, 'model': mfile, 'dir': SEP_MODEL_DIR, 'ts': time.time()})


def get_active_sep():
    """返回当前生效的人声分离包 {'id', 'model', 'dir'}；无已装包时返回 None。CPU 环境默认优先 sep-mdx。"""
    try:
        with open(SEP_ACTIVE_JSON, 'r', encoding='utf-8') as f:
            j = json.load(f)
        pid = str((j or {}).get('id') or '')
        if pid in ('sep-mdx', 'sep-roformer') and _sep_model_installed(pid):
            mfile = MDX_FILENAME if pid == 'sep-mdx' else ROFORMER_FILENAME
            return {'id': pid, 'model': mfile, 'dir': SEP_MODEL_DIR}
    except Exception:
        pass
    order = ('sep-roformer', 'sep-mdx') if _has_cuda_hw() else ('sep-mdx', 'sep-roformer')
    for pid in order:
        if _sep_model_installed(pid):
            mfile = MDX_FILENAME if pid == 'sep-mdx' else ROFORMER_FILENAME
            return {'id': pid, 'model': mfile, 'dir': SEP_MODEL_DIR}
    return None


def use_pack(pack_id: str) -> dict:
    pid = str(pack_id or '').strip()
    try:
        if pid in ('whisper-small', 'small'):
            d = _small_model_dir()
            if not _dir_is_asr_model(d):
                return {'ok': False, 'error': '未找到内置 Small 模型目录'}
            d = os.path.abspath(d)
            _write_active_asr_json({'id': 'small', 'dir': d, 'ts': time.time()})
            return {'ok': True, 'asr_model_active': 'small', 'active_model_dir': d,
                    'msg': '已切换为内置 Small 模型，下次识别 / 打轴生效'}
        if pid in ('whisper-turbo', 'turbo'):
            if not _asr_installed('whisper-turbo'):
                return {'ok': False, 'error': 'Large-v3-Turbo 模型尚未安装完整，请先点击「一键安装」'}
            d = os.path.abspath(TURBO_DIR)
            _write_active_asr_json({'id': 'turbo', 'dir': d, 'ts': time.time()})
            return {'ok': True, 'asr_model_active': 'turbo', 'active_model_dir': d,
                    'msg': '已切换为 Large-v3-Turbo 模型，下次识别 / 打轴生效'}
        if pid in ('whisper-medium', 'medium'):
            if not _asr_installed('whisper-medium'):
                return {'ok': False, 'error': 'Medium 模型尚未安装完整，请先点击「一键安装」'}
            d = os.path.abspath(MEDIUM_DIR)
            _write_active_asr_json({'id': 'medium', 'dir': d, 'ts': time.time()})
            return {'ok': True, 'asr_model_active': 'medium', 'active_model_dir': d,
                    'msg': '已切换为 Medium 模型，下次识别 / 打轴生效'}
    except Exception as e:
        return {'ok': False, 'error': '保存识别模型选择失败：' + str(e)[:140]}
    if pid in ('sep-mdx', 'sep-roformer'):
        if not _sep_model_installed(pid) or not sep_backend_ready():
            return {'ok': False, 'error': '该人声分离组件尚未安装完成'}
        _write_sep_active(pid)
        return {'ok': True, 'active_sep': pid, 'model_dir': SEP_MODEL_DIR,
                'msg': '已设为 AI 人声分离引擎，在 K 歌音源中选择「AI 人声分离」即可使用'}
    return {'ok': False, 'error': '未知的组件：' + pid}


# ------------------------- 状态汇总 -------------------------

def _gpu_info():
    sim = _sim_no_gpu()
    now = time.time()
    if _GPU_CACHE.get('sim') == sim and now - _GPU_CACHE['ts'] < 60:
        return _GPU_CACHE['ok'], _GPU_CACHE['name']
    if sim:
        _GPU_CACHE.update({'ts': now, 'ok': False, 'name': '', 'sim': sim})
        return False, ''
    ok, name = False, ''
    hp = _get_hw_policy()
    if hp is not None:
        try:
            ok = bool(hp.has_nvidia())
            if ok:
                name = str(hp.gpu_summary() or '').strip()
        except Exception:
            pass
    if not ok:
        exe = _nvidia_smi_path()
        if exe:
            try:
                r = subprocess.run(
                    [exe, '--query-gpu=name', '--format=csv,noheader'],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=4, creationflags=NO_WIN,
                )
                if r.returncode == 0 and r.stdout:
                    name = r.stdout.decode('utf-8', 'replace').strip().splitlines()[0].strip()
                    ok = bool(name)
            except Exception:
                pass
    _GPU_CACHE.update({'ts': now, 'ok': ok, 'name': name, 'sim': sim})
    return ok, name


def get_install_tasks():
    out = []
    with _LOCK:
        for pid, st in list(_PACK_STATUS.items()):
            if st.get('state') == 'running':
                d = PACK_MAP.get(pid) or {}
                out.append({
                    'kind': 'install',
                    'id': pid,
                    'name': d.get('title') or pid,
                    'stage': st.get('stage') or '安装中',
                    'pct': st.get('pct') or 0,
                    'started': st.get('started') or 0,
                    'elapsed': max(0.0, time.time() - (st.get('started') or time.time())),
                    'speed_mbps': st.get('speed_mbps') or 0.0,
                    'downloaded_mb': st.get('downloaded_mb') or 0.0,
                    'total_mb': st.get('total_mb') or 0.0,
                    'state': 'running',
                })
    return out


def _pack_hw_eval(pid, d, hw):
    """按硬件动态计算 recommended / hw_fit / hw_fit_label / warn_msg / rec_reason。

    hw_fit 取值：excellent（非常适合）/ good（适合）/ fair（可用但较慢）/ poor（不推荐）。
    """
    cuda = bool(hw.get('has_cuda'))
    nv = bool(hw.get('has_nvidia'))
    dml = bool(hw.get('has_dml_gpu'))
    rec_reason_def = d.get('rec_reason') or ''

    if pid == 'whisper-turbo':
        if cuda:
            return True, 'excellent', '本机非常适合（CUDA 加速）', '', (
                rec_reason_def or '有独显 CUDA 加速：效果优先，日语/多语种识别最准且速度与 Small 接近')
        if nv:
            return False, 'fair', '可用（CUDA 暂未就绪）', (
                '检测到 NVIDIA 显卡但 CUDA 加速当前不可用（驱动或推理运行库未就绪），Turbo 将回退 CPU int8 运行；'
                '可先安装下方「本地离线识别基础组件」或检查显卡驱动。'
            ), ''
        warn = ('当前为无 N 卡 / 纯 CPU 环境，Turbo 大模型将以 CPU int8 推理，长音频识别耗时明显增加；'
                '日常快速打轴可先用内置 Small，确需多语种精度再装 Turbo。')
        return False, 'fair', '纯 CPU 可用（较慢）', warn, ''

    if pid == 'whisper-medium':
        if cuda:
            return False, 'good', '适合（GPU 可跑，体积偏大）', '', ''
        return False, 'fair', 'CPU 精度档（较慢）', (
            '纯 CPU 环境下 Medium 推理速度比内置 Small 慢数倍、模型体积也与 Turbo 接近，'
            '仅在不追求速度、需要更高精度时选择。'
        ), ''

    if pid == 'whisper-small':
        if not cuda:
            return False, 'excellent', '纯 CPU 轻量快速', '', ''
        return False, 'good', '轻量快速备用', '', ''

    if pid == 'sep-mdx':
        if cuda:
            return False, 'excellent', '本机极速（随时可跑）', '', ''
        if dml:
            return True, 'good', '无 N 卡首选（可尝试 DirectML）', (
                '未检测到 NVIDIA CUDA：MDX 轻量模型将使用 DirectML（运行库支持时）或 CPU 推理，'
                '分离速度依然远快于 BS-RoFormer；若追求极致干净度且无原版伴奏可再考虑更高档模型。'
            ), '无 N 卡环境首选：MDX 为 64MB 轻量 ONNX 模型，支持 DirectML / CPU 快速分离，速度远超 BS-RoFormer'
        return True, 'good', '纯 CPU 首选（速度最快）', (
            '纯 CPU 模式下分离不占用显卡、速度最快；复杂混音歌曲的干净度略逊于 BS-RoFormer，'
            '如需更干净伴奏且已有原版伴奏可优先用原版。'
        ), '无 N 卡 / 纯 CPU 环境首选：模型仅 64MB，CPU 也能快速出伴奏'

    if pid == 'sep-roformer':
        if cuda:
            return True, 'excellent', '本机非常适合（GPU 音质首选）', '', (
                rec_reason_def or '极致音质：BS-RoFormer SDR 12.98，最接近官方原版伴奏，有 N 卡可 GPU 加速')
        return False, 'poor', '纯 CPU 极慢 · 不推荐', (
            '未检测到可用 CUDA（N 卡加速）：BS-RoFormer 为约 610MB 的 PyTorch 大模型，在纯 CPU 上分离一首歌曲往往需要数分钟'
            '甚至更久并占满 CPU；当前硬件推荐改用「sep-mdx 性价比极速包」，或优先使用 B 站原版伴奏。'
        ), ''
    return False, 'good', '', '', ''


def list_packs() -> dict:
    hw = _hw_summary()
    gpu_ok, gpu_name = _gpu_info()
    if hw.get('has_nvidia'):
        gpu_ok = True
        gpu_name = hw.get('gpu_name') or gpu_name
    else:
        gpu_ok, gpu_name = False, ''
    active_id, active_dir = _active_asr_info()
    sep_ready = sep_backend_ready()
    active_sep = get_active_sep()
    active_sep_id = (active_sep or {}).get('id') or ''

    try:
        rt = get_sep_runtime()
        sep_rt_mode = rt.get('mode') or 'none'
        sep_dev = rt.get('device') or ('cuda' if hw.get('has_cuda') else 'cpu')
        sep_rt_ready = bool(rt.get('ready'))
    except Exception:
        sep_rt_mode, sep_dev, sep_rt_ready = 'none', ('cuda' if hw.get('has_cuda') else 'cpu'), False

    hw_out = dict(hw)
    hw_out['sep_device'] = sep_dev
    hw_out['sep_runtime_mode'] = sep_rt_mode
    hw_out['sep_runtime_ready'] = sep_rt_ready
    hw_out['sep_backend_ready'] = bool(sep_ready)

    top_warn = ''
    if not hw.get('has_cuda'):
        top_warn = hw.get('acc_text') or '未启用 NVIDIA CUDA 加速，大模型包请留意下方 CPU 性能提示。'
    if hw.get('free_disk_gb') and hw.get('free_disk_gb') < 12:
        disk_warn = '当前数据盘剩余空间约 %.1f GB，安装大模型前建议预留充足空间。' % hw.get('free_disk_gb')
        top_warn = (top_warn + ' ' + disk_warn) if top_warn else disk_warn

    packs = []
    for d in PACK_DEFS:
        pid = d['id']
        st = _ensure_status(pid)
        with _LOCK:
            st_state = st.get('state') or 'idle'
            pct = st.get('pct') or 0
            stage = st.get('stage') or ''
            err = st.get('error') or ''
            downloaded_mb = st.get('downloaded_mb') or 0.0
            total_mb = st.get('total_mb') or 0.0
            speed_mbps = st.get('speed_mbps') or 0.0
            installing = (st_state == 'running')

        installed = _pack_installed(pid)
        # 已安装但状态为 idle 时，显示为 done 已就绪
        disp_state = st_state
        disp_pct = pct
        if installed and not installing and st_state in ('idle', 'done'):
            disp_state = 'done'
            disp_pct = 100
            if not stage or st_state == 'idle':
                stage = '已安装'
        elif installed and st_state == 'error':
            disp_pct = pct

        recommended, hw_fit, hw_fit_label, warn_msg, rec_reason = _pack_hw_eval(pid, d, hw)

        item = {
            'id': pid,
            'title': d['title'],
            'desc': d['desc'],
            'tier': d['tier'],
            'kind': d['kind'],
            'size_mb': d['size_mb'],
            'badges': list(d.get('badges') or []),
            'recommended': bool(recommended),
            'hw_fit': hw_fit,
            'hw_fit_label': hw_fit_label,
            'warn_msg': warn_msg or '',
            'rec_reason': rec_reason,
            'installed': installed,
            'installing': installing,
            'pct': disp_pct,
            'stage': stage,
            'state': disp_state,
            'error': err if (disp_state == 'error') else '',
            'downloaded_mb': downloaded_mb,
            'total_mb': total_mb,
            'speed_mbps': speed_mbps,
            'started': st.get('started') or 0,
            'finished': st.get('finished') or 0,
            'can_use': bool(installed and not installing),
            'in_use': (active_id == pid.replace('whisper-', '') if d['kind'] == 'asr' else active_sep_id == pid),
            'sep_backend_ready': (sep_ready if d['kind'] == 'sep' else None),
        }
        packs.append(item)

    active_asr_short = active_id  # small / turbo / medium
    if active_asr_short == 'small' and not _small_model_dir():
        active_asr_short = _classify_asr_dir(active_dir)

    return {
        'ok': True,
        'gpu': bool(gpu_ok),
        'gpu_name': gpu_name or '',
        'hw': hw_out,
        'warn_msg': top_warn,
        'sep_runtime_mode': sep_rt_mode,
        'asr_model_active': active_asr_short,
        'active_model_dir': active_dir,
        'active_sep': active_sep_id,
        'sep_backend_ready': sep_ready,
        'sep_model_dir': SEP_MODEL_DIR,
        'packs': packs,
    }
