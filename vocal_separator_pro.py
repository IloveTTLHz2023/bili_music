# -*- coding: utf-8 -*-
"""独立低优先级 CPU ONNX 人声/伴奏分离模块（MDX-Net 纯 numpy STFT + onnxruntime，不加载 torch、不占显存）。

对外接口：
    from vocal_separator_pro import separate
    info = separate(input_path, out_dir, model_path=None)
        -> {'ok': True, 'instrumental_path': ..., 'vocals_path': ..., 'model_name': ...,
            'took_sec': ..., 'device': 'cpu', ...}

特点：
- 强制 CPUExecutionProvider + CUDA_VISIBLE_DEVICES='-1'，进程优先级 BELOW_NORMAL（不抢 Qwen/播放器资源）。
- ffmpeg 一律 `-threads 2` 且低优先级无窗口子进程；所有输出先写临时文件再 os.replace 原子重命名。
- 只跑一次主声轨推理即得伴奏（不像 audio-separator 默认再跑一遍 is_match_mix），并完整保留原音频采样点数（进度零偏移）。
- 在缺少 numpy/onnxruntime 的解释器（如系统 Python 3.13）中直接 import 调用时，自动转交项目 sep_env 的 Python 低优先级子进程执行。
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid

# 强制纯 CPU（在导入任何数值库之前设置）
os.environ['CUDA_VISIBLE_DEVICES'] = '-1'
os.environ.setdefault('OMP_NUM_THREADS', '4')
os.environ.setdefault('MKL_NUM_THREADS', '4')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '4')

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = r'C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music'
DEFAULT_SEP_ENV_PY = os.path.join(PROJECT_DIR, 'sep_env', 'Scripts', 'python.exe')
DEFAULT_FFMPEG_CANDIDATES = [
    os.environ.get('FFMPEG') or '',
    os.path.normpath(os.path.join(PROJECT_DIR, '..', 'tools', 'ffmpeg.exe')),
    os.path.join(PROJECT_DIR, 'ffmpeg.exe'),
    shutil.which('ffmpeg') or '',
]

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LOW_PRIO = getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)
CHILD_FLAGS = NO_WIN | LOW_PRIO

# 官方 UVR 参数表核对值（来自 TRvlvr/application_data model_data_new.json 与模型仓库 manifest）
# 键为 UVR 模型哈希（文件最后 10000 KiB 的 MD5）或规范文件名小写。
MODEL_PRESETS = {
    'uvr-mdx-net-inst_hq_3.onnx': {
        'n_fft': 6144, 'hop_length': 1024, 'dim_f': 3072, 'dim_t': 256,
        'compensate': 1.022, 'primary_stem': 'Instrumental', 'uvr_md5': '55657dd70583b0fedfba5f67df11d711',
    },
    'uvr-mdx-net-inst_hq_4.onnx': {
        'n_fft': 5120, 'hop_length': 1024, 'dim_f': 2560, 'dim_t': 256,
        'compensate': 1.019, 'primary_stem': 'Instrumental', 'uvr_md5': '0f2a6bc5b49d87d64728ee40e23bceb1',
    },
    'kim_vocal_2.onnx': {
        'n_fft': 7680, 'hop_length': 1024, 'dim_f': 3072, 'dim_t': 256,
        'compensate': 1.009, 'primary_stem': 'Vocals', 'uvr_md5': '970b3f9492014d18fefeedfe4773cb42',
    },
    'uvr-mdx-net-voc_ft.onnx': {
        'n_fft': 7680, 'hop_length': 1024, 'dim_f': 3072, 'dim_t': 256,
        'compensate': 1.021, 'primary_stem': 'Vocals', 'uvr_md5': '77d07b2667ddf05b9e3175941b4454a0',
    },
}

# 默认模型：实测后默认用 Kim_Vocal_2（见同目录 report.md 对比数据），不存在时回退项目内置 HQ_3。
LOCAL_DEFAULT_MODEL = os.path.join(MODULE_DIR, 'models', 'Kim_Vocal_2.onnx')
PROJECT_HQ3_MODEL = os.path.join(PROJECT_DIR, 'karaoke', 'models', 'UVR-MDX-NET-Inst_HQ_3.onnx')


def find_ffmpeg():
    for c in DEFAULT_FFMPEG_CANDIDATES:
        if c and os.path.isfile(c):
            return c
    return None


def _lower_process_priority():
    """把当前进程设为低于正常优先级，避免拖卡前台播放器。"""
    if os.name == 'nt':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
        except Exception:
            pass
    else:
        try:
            os.nice(10)
        except Exception:
            pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def uvr_model_md5(path):
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        sz = f.tell()
        take = min(sz, 10000 * 1024)
        f.seek(sz - take)
        return hashlib.md5(f.read()).hexdigest()


def resolve_model_path(model_path=None):
    if model_path:
        p = os.path.abspath(str(model_path))
        if not os.path.isfile(p):
            raise FileNotFoundError('模型文件不存在：%s' % p)
        return p
    if os.path.isfile(LOCAL_DEFAULT_MODEL):
        return os.path.abspath(LOCAL_DEFAULT_MODEL)
    if os.path.isfile(PROJECT_HQ3_MODEL):
        return os.path.abspath(PROJECT_HQ3_MODEL)
    raise FileNotFoundError('未指定 model_path 且找不到默认可用 ONNX 模型')


def resolve_model_params(model_path, params_override=None):
    if params_override:
        p = dict(params_override)
    else:
        base = os.path.basename(model_path).lower()
        p = dict(MODEL_PRESETS.get(base) or {})
        # 支持模型同目录同名 sidecar json 覆盖
        sidecar = os.path.splitext(model_path)[0] + '.params.json'
        if os.path.isfile(sidecar):
            with open(sidecar, 'r', encoding='utf-8') as f:
                p.update(json.load(f) or {})
        if not p:
            # 按 UVR MD5 查内置预设表
            h = uvr_model_md5(model_path)
            for v in MODEL_PRESETS.values():
                if v.get('uvr_md5') == h:
                    p = dict(v)
                    break
    req = ['n_fft', 'hop_length', 'dim_f', 'compensate', 'primary_stem']
    missing = [k for k in req if k not in p]
    if missing:
        raise ValueError('未知 MDX 模型参数 %s，请提供 params_override 或 <模型>.params.json（缺 %s）' % (
            os.path.basename(model_path), ', '.join(missing)))
    p.setdefault('dim_t', 2 ** 8)
    p['n_fft'] = int(p['n_fft'])
    p['hop_length'] = int(p['hop_length'])
    p['dim_f'] = int(p['dim_f'])
    p['dim_t'] = int(p['dim_t'])
    p['compensate'] = float(p['compensate'])
    if p['primary_stem'] not in ('Vocals', 'Instrumental'):
        raise ValueError('primary_stem 必须为 Vocals 或 Instrumental')
    return p


def _periodic_hann(n):
    import numpy as np
    return (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n, dtype=np.float64) / n)).astype(np.float32)


def _mdx_stft(x, n_fft, hop, dim_f, win):
    """与 torch.stft(..., center=True, pad_mode='reflect', periodic hann, return_complex=False) 等价。

    输入 x: (B, 2, L) -> 输出 (B, 4, dim_f, T)，平面顺序 [L_re, L_im, R_re, R_im]。
    """
    import numpy as np
    B, C, L = x.shape
    trim = n_fft // 2
    xp = np.pad(x, ((0, 0), (0, 0), (trim, trim)), mode='reflect')
    T = 1 + (xp.shape[-1] - n_fft) // hop
    out = np.empty((B, 4, dim_f, T), dtype=np.float32)
    for b in range(B):
        for c in range(2):
            frames = np.empty((n_fft, T), dtype=np.float32)
            for t in range(T):
                s = t * hop
                frames[:, t] = xp[b, c, s:s + n_fft] * win
            spec = np.fft.rfft(frames, axis=0)[:dim_f]
            out[b, c * 2, :, :] = spec.real
            out[b, c * 2 + 1, :, :] = spec.imag
    return out


def _mdx_istft(spek, n_fft, hop, win):
    """与 torch.istft(..., center=True) 等价（含 NOLA 窗平方包络归一化）。

    输入 spek: (B, 4, dim_f, T) -> 输出 (B, 2, chunk_len)。
    """
    import numpy as np
    B, _, _, T = spek.shape
    n_bins = n_fft // 2 + 1
    chunk_len = n_fft + hop * (T - 1)
    trim = n_fft // 2
    out = np.zeros((B, 2, chunk_len), dtype=np.float64)
    norm = np.zeros(chunk_len, dtype=np.float64)
    w64 = win.astype(np.float64)
    # 预计算窗平方累加包络
    for t in range(T):
        s = t * hop
        norm[s:s + n_fft] += w64 * w64
    safe_norm = np.where(norm > 1e-11, norm, 1.0)
    for b in range(B):
        for c in range(2):
            z = np.zeros((n_bins, T), dtype=np.complex128)
            z[:spek.shape[2], :] = spek[b, c * 2].astype(np.float64) + 1j * spek[b, c * 2 + 1].astype(np.float64)
            frames = np.fft.irfft(z, n=n_fft, axis=0)  # (F, T) -> (n_fft, T)
            for t in range(T):
                s = t * hop
                out[b, c, s:s + n_fft] += frames[:, t] * w64
        out[b] /= safe_norm[None, :]
    return out[:, :, trim:trim + (chunk_len - 2 * trim)].astype(np.float32)


def run_mdx_demix_primary(mix, params, session, input_name, overlap=0.25, batch_size=1):
    """单次主声轨推理，返回与 mix 同长度同比例的 (2, N) float32 主声轨。"""
    import numpy as np
    n_fft = params['n_fft']
    hop = params['hop_length']
    dim_f = params['dim_f']
    dim_t = params['dim_t']
    N = mix.shape[1]
    trim = n_fft // 2
    chunk_size = hop * (dim_t - 1)
    gen_size = chunk_size - 2 * trim
    step = max(1, int((1.0 - overlap) * chunk_size))
    pad = gen_size + trim - (N % gen_size)
    mixture = np.concatenate([
        np.zeros((2, trim), dtype=np.float32),
        mix.astype(np.float32, copy=False),
        np.zeros((2, pad), dtype=np.float32),
    ], axis=1)
    L = mixture.shape[1]
    result = np.zeros((2, L), dtype=np.float32)
    divider = np.zeros((2, L), dtype=np.float32)
    win = _periodic_hann(n_fft)
    starts = list(range(0, L, step))
    for bi in range(0, len(starts), max(1, batch_size)):
        batch_starts = starts[bi:bi + max(1, batch_size)]
        specs = []
        meta = []
        for start in batch_starts:
            end = min(start + chunk_size, L)
            actual = end - start
            part = mixture[:, start:end]
            if actual < chunk_size:
                part = np.pad(part, ((0, 0), (0, chunk_size - actual)), mode='constant')
            w = np.hanning(actual).astype(np.float32) if overlap != 0 else None
            sp = _mdx_stft(part[None], n_fft, hop, dim_f, win)[0]
            sp[:, :3, :] = 0.0
            specs.append(sp)
            meta.append((start, end, actual, w))
        arr = np.stack(specs, axis=0).astype(np.float32)
        preds = session.run(None, {input_name: arr})[0]
        for k, (start, end, actual, w) in enumerate(meta):
            wav = _mdx_istft(preds[k:k + 1], n_fft, hop, win)[0][:, :actual]
            if w is not None:
                result[:, start:end] += wav * w[None, :]
                divider[:, start:end] += w[None, :]
            else:
                result[:, start:end] += wav
                divider[:, start:end] += 1.0
    out = result / np.maximum(divider, 1e-8)
    return out[:, trim:trim + N].astype(np.float32)


def _decode_audio_float32(input_path, ffmpeg, sr=44100):
    cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-threads', '2',
           '-i', input_path, '-vn', '-sn', '-dn', '-f', 'f32le', '-acodec', 'pcm_f32le', '-ar', str(sr), '-ac', '2', '-']
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=300, creationflags=CHILD_FLAGS)
    if r.returncode != 0 or len(r.stdout) < 16:
        raise RuntimeError('ffmpeg 解码失败 rc=%s: %s' % (r.returncode, (r.stderr or b'').decode('utf-8', 'replace')[-300:]))
    import numpy as np
    flat = np.frombuffer(r.stdout, dtype=np.float32)
    n = flat.size // 2
    mix = np.ascontiguousarray(flat[:n * 2].reshape(n, 2).T)
    return mix


def _encode_m4a_atomic(mix, out_path, ffmpeg, sr=44100):
    """先写同目录临时 wav，再 ffmpeg AAC 256k 编码到临时 m4a，成功后 os.replace 原子替换。"""
    import soundfile as sf
    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    uid = '%d_%s' % (os.getpid(), uuid.uuid4().hex[:8])
    tmp_wav = os.path.join(out_dir, '.%s.tmp_%s.wav' % (os.path.basename(out_path), uid))
    tmp_m4a = os.path.join(out_dir, '.%s.tmp_%s.m4a' % (os.path.basename(out_path), uid))
    try:
        sf.write(tmp_wav, np_clip_f32(mix), sr, subtype='FLOAT', format='WAV')
        cmd = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin', '-threads', '2',
               '-i', tmp_wav, '-vn', '-c:a', 'aac', '-b:a', '256k', '-ar', str(sr), '-movflags', '+faststart', tmp_m4a]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=180, creationflags=CHILD_FLAGS)
        if r.returncode != 0 or not os.path.isfile(tmp_m4a) or os.path.getsize(tmp_m4a) < 1000:
            raise RuntimeError('AAC 编码失败 rc=%s: %s' % (r.returncode, (r.stderr or b'').decode('utf-8', 'replace')[-240:]))
        os.replace(tmp_m4a, out_path)
    finally:
        for p in (tmp_wav, tmp_m4a):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
    return out_path


def np_clip_f32(arr):
    import numpy as np
    a = np.asarray(arr, dtype=np.float32)
    return np.clip(a, -0.999, 0.999).T


def _separate_inprocess(input_path, out_dir, model_path=None, threads=4, overlap=0.25, fmt='m4a',
                        write_vocals=True, params_override=None, basename=None):
    import numpy as np
    import onnxruntime as ort

    _lower_process_priority()
    t0 = time.time()
    mp = resolve_model_path(model_path)
    if not mp.lower().endswith('.onnx'):
        raise ValueError('vocal_separator_pro 仅支持 ONNX 模型（CPU 推理），收到：%s' % mp)
    params = resolve_model_params(mp, params_override)
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('未找到 ffmpeg')

    # 解码原曲（44.1kHz 双声道 float32）
    t_dec0 = time.time()
    mix = _decode_audio_float32(input_path, ffmpeg, 44100)
    t_decode = time.time() - t_dec0

    # 纯 CPU 会话，限制线程数，避免占满 CPU
    threads = max(1, min(16, int(threads or 4)))
    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.log_severity_level = 3
    session = ort.InferenceSession(mp, sess_options=so, providers=['CPUExecutionProvider'])
    input_name = session.get_inputs()[0].name

    # 与 audio-separator 一致的峰值保护（>0.9 才压低）
    peak = float(np.max(np.abs(mix)))
    scale = (0.9 / peak) if peak > 0.9 else 1.0
    mix_in = mix * scale

    t_inf0 = time.time()
    primary = run_mdx_demix_primary(mix_in, params, session, input_name, overlap=overlap) / scale
    t_infer = time.time() - t_inf0

    if params['primary_stem'] == 'Instrumental':
        inst = primary
        voc = mix - inst * params['compensate']
    else:
        voc = primary
        inst = mix - voc * params['compensate']
    # 严格对齐原曲长度，保证播放进度/画面帧不差一帧
    N = mix.shape[1]
    inst = inst[:, :N]
    voc = voc[:, :N]

    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    stem = basename or os.path.splitext(os.path.basename(input_path))[0]
    mslug = os.path.splitext(os.path.basename(mp))[0].replace('UVR-MDX-NET-', '').replace(' ', '_')
    ext = '.m4a' if fmt == 'm4a' else '.wav'
    inst_out = os.path.join(out_dir, '%s_%s_inst%s' % (stem, mslug, ext))
    voc_out = os.path.join(out_dir, '%s_%s_voc%s' % (stem, mslug, ext)) if write_vocals else ''

    if ext == '.m4a':
        _encode_m4a_atomic(inst, inst_out, ffmpeg, 44100)
        if write_vocals:
            _encode_m4a_atomic(voc, voc_out, ffmpeg, 44100)
    else:
        import soundfile as sf
        for arr, pth in ((inst, inst_out), (voc, voc_out)) if write_vocals else ((inst, inst_out),):
            tmp = pth + '.tmp_%d.wav' % os.getpid()
            sf.write(tmp, arr.T, 44100, subtype='FLOAT', format='WAV')
            os.replace(tmp, pth)

    return {
        'ok': True,
        'instrumental_path': inst_out,
        'vocals_path': voc_out,
        'model_path': mp,
        'model_name': os.path.basename(mp),
        'primary_stem': params['primary_stem'],
        'compensate': params['compensate'],
        'device': 'cpu',
        'providers': session.get_providers(),
        'threads': threads,
        'duration_sec': round(N / 44100.0, 4),
        'samples': int(N),
        't_decode_sec': round(t_decode, 3),
        't_infer_sec': round(t_infer, 3),
        'took_sec': round(time.time() - t0, 3),
    }


def _find_runtime_python():
    cands = [
        os.environ.get('BM_VOCAL_SEP_PYTHON') or '',
        DEFAULT_SEP_ENV_PY,
        os.path.join(PROJECT_DIR, 'karaoke', 'sep_env', 'Scripts', 'python.exe'),
    ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return sys.executable


def _has_runtime_deps():
    try:
        import importlib.util
        return all(importlib.util.find_spec(m) is not None for m in ('numpy', 'soundfile', 'onnxruntime'))
    except Exception:
        return False


def separate(input_path, out_dir, model_path=None, threads=4, overlap=0.25, fmt='m4a',
             write_vocals=True, params_override=None, basename=None, python_exe=None):
    """分离人声与伴奏（默认输出 AAC 256k .m4a，原子写入）。

    - input_path: 本地音频/视频文件路径（绝不请求后端 8766 下载）。
    - out_dir: 输出目录（全部写此目录）。
    - model_path: ONNX 模型路径；None 时用本模块默认模型。
    - threads: ONNX CPU 线程数（默认 4，低优先级）。
    - fmt: 'm4a'（默认，试听/播放用）或 'wav'（无损 float）。
    """
    if not os.path.isfile(input_path):
        raise FileNotFoundError('输入文件不存在：%s' % input_path)
    if _has_runtime_deps():
        try:
            return _separate_inprocess(input_path, out_dir, model_path, threads=threads, overlap=overlap,
                                       fmt=fmt, write_vocals=write_vocals, params_override=params_override,
                                       basename=basename)
        except (ImportError, OSError):
            # 当前解释器依赖加载异常时转交 sep_env 子进程执行
            pass
    py = python_exe or _find_runtime_python()
    payload = {
        'input_path': os.path.abspath(input_path),
        'out_dir': os.path.abspath(out_dir),
        'model_path': model_path,
        'threads': threads, 'overlap': overlap, 'fmt': fmt,
        'write_vocals': write_vocals, 'params_override': params_override, 'basename': basename,
    }
    env = dict(os.environ)
    for k in ('PYTHONPATH', 'PYTHONHOME'):
        env.pop(k, None)
    env['CUDA_VISIBLE_DEVICES'] = '-1'
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    r = subprocess.run([py, '-X', 'utf8', os.path.abspath(__file__), '--worker-json'],
                       input=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=900,
                       creationflags=CHILD_FLAGS)
    out_txt = (r.stdout or b'').decode('utf-8', 'replace').strip()
    marker = '__VSP_JSON__'
    idx = out_txt.rfind(marker)
    if idx >= 0:
        return json.loads(out_txt[idx + len(marker):].strip())
    raise RuntimeError('外部分离子进程失败 rc=%s: %s %s' % (
        r.returncode, out_txt[-500:], (r.stderr or b'').decode('utf-8', 'replace')[-500:]))


def main():
    ap = argparse.ArgumentParser(description='本地 ONNX CPU 人声/伴奏分离（低优先级）')
    ap.add_argument('input', nargs='?', help='输入音频/视频路径')
    ap.add_argument('out_dir', nargs='?', help='输出目录')
    ap.add_argument('--model', default=None, help='ONNX 模型路径（可选）')
    ap.add_argument('--threads', type=int, default=4, help='ONNX CPU 线程数（默认 4）')
    ap.add_argument('--overlap', type=float, default=0.25, help='分块重叠率（默认 0.25）')
    ap.add_argument('--fmt', default='m4a', choices=['m4a', 'wav'], help='输出格式')
    ap.add_argument('--worker-json', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.worker_json:
        payload = json.loads(sys.stdin.buffer.read().decode('utf-8'))
        res = _separate_inprocess(**payload)
        sys.stdout.write('__VSP_JSON__' + json.dumps(res, ensure_ascii=False) + '\n')
        sys.stdout.flush()
        return 0
    if not args.input or not args.out_dir:
        ap.error('需要 input 与 out_dir 参数（或使用 separate()）')
    res = separate(args.input, args.out_dir, model_path=args.model, threads=args.threads,
                   overlap=args.overlap, fmt=args.fmt)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
