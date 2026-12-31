#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""W57 语音输入 · 一次性短句子进程（由 voice_input_api 按需拉起，进程退出即释放模型内存）。

用法: python -X utf8 voice_asr_short.py <16k_mono_pcm16.wav>
stdout 最后一行输出 JSON：
  {"ok":true,"text":"播放音乐","lang":"zh","lang_prob":0.98,"confidence":0.86,
   "duration_ms":1230,"load_ms":1800,"infer_ms":620,"threads":4}
  {"ok":true,"text":"","no_speech":true,"duration_ms":400,...}          # 静音：不加载模型
  {"ok":false,"error":"engine_unavailable|model_load_failed|bad_audio|internal","detail":"..."}
环境变量（由父进程 voice_input_api 传入）：
  BM_ASR_PKGS_DIR     runtime_pkgs 目录（faster_whisper / ctranslate2 / numpy）
  BM_VOICE_MODEL_DIR  faster-whisper 模型目录（model.bin 等）
  BM_VOICE_LANG       zh|en|ja|ko|yue|auto（auto=自动检测）
  BM_VOICE_THREADS    CPU 线程数
  BM_VOICE_MAX_SECONDS 最长识别秒数（默认 15，超出部分截断）
"""
import json
import math
import os
import sys
import time
import wave

try:
    import paths as _paths
    HERE = _paths.resource_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
SR = 16000
SILENCE_RMS = 0.0025


def _emit(obj):
    """只输出一行 JSON（父进程解析最后一行 JSON）。"""
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
        sys.stdout.flush()
    except Exception:
        pass


def _setup_runtime():
    pkgs = (os.environ.get('BM_ASR_PKGS_DIR') or '').strip()
    cands = []
    if pkgs:
        cands.append(pkgs)
    cands.append(os.path.join(HERE, 'runtime_pkgs'))
    cands.append(os.path.join(HERE, '_asrpkgs'))
    chosen = ''
    for d in cands:
        if d and os.path.isdir(d) and os.path.isfile(os.path.join(d, 'faster_whisper', '__init__.py')):
            chosen = d
            break
    # 只有选中的运行库目录能进 sys.path 头部：其它候选（如 _asrpkgs 里是 cp311 的 ctranslate2）
    # 若也 insert(0) 会遮蔽 runtime_pkgs 的 cp313 版本，导致 ctranslate2 缺 StorageView、faster_whisper 导入失败。
    if chosen and chosen not in sys.path:
        sys.path.insert(0, chosen)
    for d in ([chosen] if chosen else []) + [c for c in cands if c and os.path.isdir(c)]:
        # ctranslate2 / av / numpy(.libs) 的原生 DLL 搜索目录（numpy 2.x 需要 numpy.libs 才能加载 C 扩展）
        for sub in ('', 'ctranslate2', 'av', 'numpy.libs', 'av.libs'):
            p = os.path.join(d, sub) if sub else d
            if os.path.isdir(p):
                try:
                    os.add_dll_directory(p)
                except Exception:
                    pass
    return chosen


def _resolve_model_dir():
    cands = [os.environ.get('BM_VOICE_MODEL_DIR') or '', os.environ.get('BM_ASR_MODEL_DIR') or '',
             os.path.join(HERE, 'asr_models', 'faster-whisper-small')]
    for d in cands:
        if d and os.path.isfile(os.path.join(d, 'model.bin')):
            return d
    return ''


def _read_wav(path):
    with wave.open(path, 'rb') as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        nf = w.getnframes()
        raw = w.readframes(nf)
    if sw != 2:
        raise ValueError('only 16bit pcm wav supported (sampwidth=%s)' % sw)
    import numpy as np
    a = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if sr != SR and len(a) > 1:
        dur = len(a) / float(sr)
        n16 = max(1, int(round(dur * SR)))
        x_old = np.linspace(0.0, dur, num=len(a), endpoint=False)
        x_new = np.linspace(0.0, dur, num=n16, endpoint=False)
        a = np.interp(x_new, x_old, a).astype(np.float32)
    return a


def _main():
    t_all = time.time()
    if len(sys.argv) < 2:
        _emit({'ok': False, 'error': 'internal', 'detail': 'missing wav path'})
        return 0
    wav_path = sys.argv[1]
    try:
        max_sec = float(os.environ.get('BM_VOICE_MAX_SECONDS') or 15.0)
    except Exception:
        max_sec = 15.0
    try:
        pkgs = _setup_runtime()
        if not pkgs:
            _emit({'ok': False, 'error': 'engine_unavailable', 'detail': 'runtime_pkgs missing faster_whisper'})
            return 0
        try:
            import numpy as np  # noqa: F401  (faster-whisper 依赖 numpy；这里先确认可用)
        except Exception as e:
            _emit({'ok': False, 'error': 'engine_unavailable', 'detail': 'numpy import failed: %r' % (e,)})
            return 0
        try:
            audio = _read_wav(wav_path)
        except Exception as e:
            _emit({'ok': False, 'error': 'bad_audio', 'detail': 'wav decode failed: %r' % (e,)})
            return 0
        dur_ms = int(round(len(audio) * 1000.0 / SR))
        if len(audio) > int(max_sec * SR):
            audio = audio[:int(max_sec * SR)]
        peak = float(abs(audio).max()) if len(audio) else 0.0
        if peak < SILENCE_RMS:
            # 静音/麦克风没收到声音：不加载模型直接返回，避免白占 CPU/内存
            _emit({'ok': True, 'text': '', 'no_speech': True, 'lang': '', 'lang_prob': 0.0, 'confidence': 0.0,
                   'duration_ms': dur_ms, 'load_ms': 0, 'infer_ms': 0, 'peak': round(peak, 5),
                   'threads': 0, 'total_ms': int(round((time.time() - t_all) * 1000))})
            return 0
        model_dir = _resolve_model_dir()
        if not model_dir:
            _emit({'ok': False, 'error': 'engine_unavailable', 'detail': 'model dir not found (faster-whisper-small)'})
            return 0
        try:
            from faster_whisper import WhisperModel
        except Exception as e:
            _emit({'ok': False, 'error': 'engine_unavailable', 'detail': 'faster_whisper import failed: %r' % (e,)})
            return 0
        try:
            threads = int(os.environ.get('BM_VOICE_THREADS') or 0)
        except Exception:
            threads = 0
        if threads <= 0:
            threads = max(2, min(4, (os.cpu_count() or 8) // 4))
        t0 = time.time()
        try:
            # 统一 CPU int8（与 asr_worker 一致；不依赖独显/CUDA 库）
            model = WhisperModel(model_dir, device='cpu', compute_type='int8', cpu_threads=int(threads))
        except Exception as e:
            _emit({'ok': False, 'error': 'model_load_failed', 'detail': 'load failed: %r' % (str(e)[:120],)})
            return 0
        load_ms = int(round((time.time() - t0) * 1000))
        lang = (os.environ.get('BM_VOICE_LANG') or 'zh').strip().lower()
        kw = {}
        if lang and lang not in ('auto', 'detect', '*'):
            kw['language'] = lang
        t1 = time.time()
        try:
            segs, info = model.transcribe(
                audio, beam_size=1, vad_filter=False, condition_on_previous_text=False,
                no_speech_threshold=0.85, temperature=[0.0], **kw)
            texts, lps = [], []
            for s in segs:
                t = (getattr(s, 'text', '') or '').strip()
                if t:
                    texts.append(t)
                try:
                    lps.append(float(getattr(s, 'avg_logprob', 0) or 0))
                except Exception:
                    pass
        except Exception as e:
            _emit({'ok': False, 'error': 'internal', 'detail': 'transcribe failed: %r' % (str(e)[:120],)})
            return 0
        infer_ms = int(round((time.time() - t1) * 1000))
        det = str(getattr(info, 'language', '') or lang or '')
        try:
            lp = float(getattr(info, 'language_probability', 0) or 0)
        except Exception:
            lp = 0.0
        avg_lp = (sum(lps) / len(lps)) if lps else -1.0
        try:
            conf = max(0.0, min(1.0, math.exp(avg_lp)))
        except Exception:
            conf = 0.0
        sep = '' if det in ('zh', 'ja', 'ko', 'yue') else ' '
        text = sep.join(texts).strip()
        _emit({'ok': True, 'text': text, 'lang': det, 'lang_prob': round(lp, 3), 'confidence': round(conf, 3),
               'duration_ms': dur_ms, 'load_ms': load_ms, 'infer_ms': infer_ms, 'peak': round(peak, 4),
               'threads': int(threads), 'total_ms': int(round((time.time() - t_all) * 1000))})
        return 0
    except Exception as e:
        try:
            _emit({'ok': False, 'error': 'internal', 'detail': repr(e)[:160]})
        except Exception:
            pass
        return 0


if __name__ == '__main__':
    sys.exit(_main())
