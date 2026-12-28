#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""W57 语音输入 · 短句转写后端（只做「语音 → 文字」，不做语义/意图理解）。

职责边界（硬约束）：
- 本模块 + voice_asr_short.py：语音 → 文字（复用现成的 faster-whisper-small，CPU int8，一次性短子进程）。
- 语义识别 / 意图理解：交给既有助手 `POST /api/assistant/chat`（W56 能力路由/LLM）或前端确定性命令解析；
  绝不把 ASR 小模型当语义模型用。前端识别完把文本写入 #bmAsstInput，再按设置自动发送或让用户编辑/取消。

接口（app.py 只加 2 条最小路由）：
  GET  /api/voice/status      → 本地 ASR 就绪探测（只查文件/标记，不加载模型、不起子进程）
  POST /api/voice/transcribe  → 请求 JSON：{audio_base64|audio, format?:'wav'|'pcm16', sample_rate?, lang?, duration_ms?}
                                或 raw body（Content-Type: audio/wav）
                                响应：{ok, text, lang, lang_prob, confidence, duration_ms, elapsed_ms, engine, ...}
结构化错误（不抛异常给 app、不崩服务）：
  forbidden_origin | bad_request | too_large | too_long | empty_audio | bad_audio |
  engine_unavailable | busy | timeout | asr_failed | internal

资源约束：
- 并发 1（非阻塞锁，忙直接返回 busy/429，不排队）；
- 单次 ≤15 秒、≤5MB；子进程超时 20 秒（超时由 subprocess.run kill 子进程）；
- 临时 WAV 写到 asr/voice_tmp（或 BM_VOICE_TMP_DIR），每次调用清理 >10 分钟的陈旧文件并在 finally 删除本次文件；
- 不常驻模型：子进程加载模型→识别→退出即释放；绝不进整曲 ASR 文件队列（asr_queue）。
"""
import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = 'faster-whisper-small'
MAX_SECONDS = 15.0            # 单次语音时长上限（秒）
LONG_TOLERANCE = 0.5          # 客户端 15s 自动停可能多几十毫秒，超过 15.5s 才判 too_long；子进程按 15.0s 截断
MIN_SECONDS = 0.25            # 低于此视为空录音
MAX_AUDIO_BYTES = 5 * 1024 * 1024
MAX_BODY_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = float(os.environ.get('BM_VOICE_TIMEOUT') or 20.0)
TARGET_RATE = 16000
TEMP_MAX_AGE = 600.0
LANGS = ('zh', 'en', 'ja', 'ko', 'yue')
DEFAULT_LANG = 'zh'
NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
BELOW_NORMAL = 0x00004000     # BELOW_NORMAL_PRIORITY_CLASS：短句识别不抢前台音频/画面渲染

_MODEL_FILES = (
    ('config.json', 1000),
    ('vocabulary.txt', 100000),
    ('tokenizer.json', 500000),
    ('model.bin', 400 * 1024 * 1024),
)

_BUSY = threading.Lock()
_LAST = {'ts': 0.0, 'ok': None, 'error': '', 'elapsed_ms': 0, 'chars': 0}

# 短句里 Whisper 在静音/噪声上常见的幻觉句（整句丢弃）
_HALLU_RE = re.compile(
    r'^((谢谢|感谢)(大家|各位|您的|你的)?(观看|收看|支持).{0,6}'
    r'|请不吝点赞.{0,12}|点赞.{0,6}订阅.{0,12}|订阅.{0,6}转发.{0,12}'
    r'|(本)?字幕(由|制作|提供|志愿者).{0,16}|amara\.org|明镜与点点栏目'
    r'|thank(s| you)?\s*(so much)?\s*for\s*(watching|viewing|listening).{0,10}'
    r'|thanks?\s*for\s*(watching|listening).{0,10}'
    r'|please\s*subscribe.{0,20}|(don\'?t|do not)\s*forget\s*to\s*(like|subscribe).{0,20})$', re.I)
_PUNCT_ONLY = re.compile(r'^[\s\.,;:!?，。；：！？、。~～\-—_…\'"“”‘’()（）\[\]【】♪♫♪]+$')


class VoiceError(Exception):
    def __init__(self, code, message, status=400):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# 日志 / 临时目录（全部带环境变量覆盖，方便测试隔离、不碰生产数据）
# ---------------------------------------------------------------------------
def _asr_write_dir():
    env = (os.environ.get('BM_VOICE_TMP_DIR') or '').strip()
    if env:
        return env
    try:
        import paths as _paths
        return os.path.join(_paths.dir('asr'), 'voice_tmp')
    except Exception:
        return os.path.join(tempfile.gettempdir(), 'bm_voice_input')


def _tmp_dir():
    d = _asr_write_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = os.path.join(tempfile.gettempdir(), 'bm_voice_input')
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
    return d


def _log(msg):
    try:
        p = (os.environ.get('BM_VOICE_LOG') or '').strip()
        if not p:
            base = _asr_write_dir()
            try:
                os.makedirs(base, exist_ok=True)
            except Exception:
                pass
            p = os.path.join(os.path.dirname(base), 'voice_input.log') if os.path.basename(base) == 'voice_tmp' else os.path.join(base, 'voice_input.log')
        if isinstance(msg, str):
            parts = [msg]
        elif isinstance(msg, (list, tuple)):
            parts = [str(x) for x in msg]
        else:
            parts = [str(msg)]
        with open(p, 'a', encoding='utf-8') as f:
            f.write(time.strftime('[%m-%d %H:%M:%S] ') + ' '.join(parts) + '\n')
    except Exception:
        pass


def _ms(t0):
    return int(round((time.time() - float(t0 or time.time())) * 1000))


# ---------------------------------------------------------------------------
# 探测：模型 / 运行库（只查文件，不加载模型、不启动子进程）
# ---------------------------------------------------------------------------
def _dir_has_model(d):
    if not d or not os.path.isdir(d):
        return False
    for name, min_sz in _MODEL_FILES:
        try:
            if os.path.getsize(os.path.join(d, name)) < min_sz:
                return False
        except Exception:
            return False
    return True


def _model_candidates():
    # 显式环境变量具权威性（测试/部署可钉死；指向不存在目录 → 判定模型未就绪，不再回落搜索）
    if 'BM_VOICE_MODEL_DIR' in os.environ:
        return [os.environ.get('BM_VOICE_MODEL_DIR') or '']
    cands = []
    try:
        import asr_setup  # 复用现有本机识别组件的模型定位（与整曲 ASR 同一份模型）
        try:
            cands.append(asr_setup.effective_model_dir())
        except Exception:
            pass
    except Exception:
        pass
    cands.append(os.path.join(HERE, 'asr_models', ENGINE))
    try:
        import paths as _paths
        cands.append(os.path.join(_paths.SOURCE_DIR, 'asr_models', ENGINE))
    except Exception:
        pass
    return cands


def _pkgs_candidates():
    if 'BM_VOICE_PKGS_DIR' in os.environ:
        return [os.environ.get('BM_VOICE_PKGS_DIR') or '']
    cands = []
    try:
        import asr_setup
        cands.append(asr_setup.pkgs_dir())
    except Exception:
        pass
    cands.append(os.path.join(HERE, 'runtime_pkgs'))
    cands.append(os.path.join(HERE, '_asrpkgs'))
    return cands


def _pyd_ok(d):
    """ctranslate2 的 _ext 二进制必须匹配当前解释器 ABI（当前服务进程为 cp313）。"""
    cdir = os.path.join(d, 'ctranslate2')
    tag = 'cp%d%d' % sys.version_info[:2]
    try:
        names = os.listdir(cdir)
    except Exception:
        return False
    return any(fn.startswith('_ext.') and tag in fn and (fn.endswith('.pyd') or fn.endswith('.so')) for fn in names)


def _dir_has_runtime(d):
    return bool(d) and os.path.isdir(d) and os.path.isfile(os.path.join(d, 'faster_whisper', '__init__.py')) and _pyd_ok(d)


def _model_mb(d):
    try:
        return round(os.path.getsize(os.path.join(d, 'model.bin')) / 1048576.0, 1)
    except Exception:
        return 0.0


def probe():
    """就绪探测（只读文件/目录；<1ms 级）。返回 dict，永远不抛异常。"""
    t0 = time.time()
    try:
        model_dir = ''
        for d in _model_candidates():
            if _dir_has_model(d):
                model_dir = os.path.abspath(d)
                break
        pkgs_dir = ''
        for d in _pkgs_candidates():
            if _dir_has_runtime(d):
                pkgs_dir = os.path.abspath(d)
                break
        worker = os.path.join(HERE, 'voice_asr_short.py')
        worker_ok = os.path.isfile(worker)
        frozen = bool(getattr(sys, 'frozen', False))
        reason = ''
        if frozen:
            reason = 'frozen_not_supported'
        elif not model_dir:
            reason = 'model_missing'
        elif not pkgs_dir:
            reason = 'runtime_missing'
        elif not worker_ok:
            reason = 'worker_missing'
        return {
            'ok': True,
            'engine': ENGINE,
            'kind': 'local_asr',
            'supports_semantics': False,
            'ready': not reason,
            'reason': reason,
            'model_ready': bool(model_dir),
            'runtime_ready': bool(pkgs_dir),
            'worker_ok': worker_ok,
            'model_dir': model_dir,
            'model_mb': _model_mb(model_dir),
            'pkgs_dir': pkgs_dir,
            'python': sys.executable,
            'py_ver': '%d.%d' % sys.version_info[:2],
            'busy': _BUSY.locked(),
            'limits': {
                'max_seconds': MAX_SECONDS, 'min_seconds': MIN_SECONDS,
                'max_audio_bytes': MAX_AUDIO_BYTES, 'max_body_bytes': MAX_BODY_BYTES,
                'timeout_s': TIMEOUT_SECONDS,
            },
            'default_lang': DEFAULT_LANG,
            'session_limit_seconds': MAX_SECONDS,
            'fallback_chain': ['local', 'browser_sr', 'system_ime'],
            'probe_ms': _ms(t0),
        }
    except Exception as e:
        return {'ok': False, 'engine': ENGINE, 'ready': False, 'reason': 'probe_error', 'error': str(e)[:120],
                'supports_semantics': False}


def status():
    st = probe()
    st['last'] = dict(_LAST)
    return st


# ---------------------------------------------------------------------------
# 文本后处理（短句幻觉过滤 / 空白归一）
# ---------------------------------------------------------------------------
def clean_text(text):
    t = str(text or '').replace('\u3000', ' ')
    t = re.sub(r'\s+', ' ', t).strip()
    t = t.strip('♪♫ ').strip()
    # Whisper 偶尔在中日韩字之间插空格；中文/日文汉字假名之间去掉
    t = re.sub(r'(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])', '', t)
    t = re.sub(r'(?<=[\u4e00-\u9fff])\s+(?=[\u3040-\u30ff])|(?<=[\u3040-\u30ff])\s+(?=[\u4e00-\u9fff])', '', t)
    if not t or _PUNCT_ONLY.match(t):
        return ''
    if len(t) <= 24 and _HALLU_RE.match(t):
        return ''
    return t[:500]


# ---------------------------------------------------------------------------
# 音频校验（16bit PCM WAV；浏览器端已重采样为 16k 单声道）
# ---------------------------------------------------------------------------
def _wrap_pcm16(data, sample_rate):
    sr = int(sample_rate or TARGET_RATE)
    if sr < 8000 or sr > 48000:
        raise VoiceError('bad_audio', '采样率不支持：%d' % sr)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data)
    return buf.getvalue()


def wav_info(data):
    try:
        with wave.open(io.BytesIO(data), 'rb') as w:
            ch = w.getnchannels()
            sw = w.getsampwidth()
            sr = w.getframerate()
            nf = w.getnframes()
            comp = w.getcomptype()
    except Exception as e:
        raise VoiceError('bad_audio', '无法解析 WAV 音频（需 16bit PCM WAV）：%s' % str(e)[:60])
    if comp != 'NONE':
        raise VoiceError('bad_audio', '仅支持未压缩 PCM WAV')
    if sw != 2:
        raise VoiceError('bad_audio', '仅支持 16bit PCM WAV（当前 %d bit）' % (sw * 8))
    if ch < 1 or ch > 2:
        raise VoiceError('bad_audio', '声道数不支持：%d' % ch)
    if sr < 8000 or sr > 48000:
        raise VoiceError('bad_audio', '采样率不支持：%d' % sr)
    if nf <= 0:
        raise VoiceError('empty_audio', '音频为空')
    dur = nf / float(sr)
    if dur < MIN_SECONDS:
        raise VoiceError('empty_audio', '录音太短（%.2f 秒，至少 %.2f 秒）' % (dur, MIN_SECONDS))
    if dur > MAX_SECONDS + LONG_TOLERANCE:
        raise VoiceError('too_long', '录音过长（%.1f 秒，单次上限 %.0f 秒）' % (dur, MAX_SECONDS))
    return {'channels': ch, 'sampwidth': sw, 'rate': sr, 'frames': nf, 'duration_ms': int(round(dur * 1000))}


def _extract_audio(raw, content_type):
    raw = raw or b''
    ct = str(content_type or '').lower()
    if raw[:4] == b'RIFF' and raw[8:12] == b'WAVE':
        return raw, {}, ''
    try:
        body = json.loads(raw.decode('utf-8', 'replace') or '{}')
    except Exception:
        raise VoiceError('bad_request', '请求体不是合法 JSON（或 raw WAV）')
    if not isinstance(body, dict):
        raise VoiceError('bad_request', '请求体必须是 JSON 对象')
    lang = str(body.get('lang') or '')
    fmt = str(body.get('format') or 'wav').lower()
    s = body.get('audio_base64')
    if s is None:
        s = body.get('audio')
    if s is None:
        s = body.get('pcm_base64')
    s = str(s or '').strip()
    if s.startswith('data:'):
        s = s.split(',', 1)[1] if ',' in s else ''
    if not s:
        raise VoiceError('bad_request', '缺少 audio_base64（16k 单声道 PCM16 WAV 的 base64）')
    try:
        data = base64.b64decode(re.sub(r'\s+', '', s), validate=False)
    except Exception:
        raise VoiceError('bad_request', 'audio_base64 解码失败')
    if not data:
        raise VoiceError('empty_audio', '音频为空')
    if data[:4] != b'RIFF':
        if fmt == 'pcm16':
            data = _wrap_pcm16(data, body.get('sample_rate'))
        else:
            raise VoiceError('bad_audio', '音频不是 WAV（请由浏览器端转 16k 单声道 PCM16 WAV）')
    return data, body, lang


def _norm_lang(lang):
    v = str(lang or '').strip().lower().replace('_', '-')
    if not v or v in ('auto', 'detect', '*', 'none'):
        return 'auto' if v else DEFAULT_LANG
    if '-' in v:
        v = v.split('-', 1)[0]
    return v if v in LANGS else 'auto'


def _origin_ok(remote, origin, host):
    r = str(remote or '').strip()
    if r not in ('127.0.0.1', '::1', 'localhost', ''):
        return False
    o = str(origin or '').strip()
    if not o:
        return True
    try:
        netloc = urllib.parse.urlsplit(o).netloc
    except Exception:
        return False
    return (not host) or (netloc == str(host).strip())


# ---------------------------------------------------------------------------
# 子进程调用（一次性；测试可 monkeypatch `_run_child`）
# ---------------------------------------------------------------------------
def _threads():
    try:
        v = int(os.environ.get('BM_VOICE_THREADS') or 0)
        if v > 0:
            return max(1, min(16, v))
    except Exception:
        pass
    cores = os.cpu_count() or 8
    return max(2, min(4, cores // 4))


def _child_env(pr, lang):
    env = dict(os.environ)
    # 与 asr._child_env 一致：子解释器不继承宿主的外来 Python 注入路径
    for k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE'):
        env.pop(k, None)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['BM_ASR_PKGS_DIR'] = pr.get('pkgs_dir') or ''
    env['BM_VOICE_MODEL_DIR'] = pr.get('model_dir') or ''
    env['BM_VOICE_LANG'] = _norm_lang(lang)
    env['BM_VOICE_THREADS'] = str(_threads())
    env['BM_VOICE_MAX_SECONDS'] = str(MAX_SECONDS)
    return env


def _run_child(cmd, env, timeout_s):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout_s, env=env, cwd=HERE,
                          creationflags=NO_WIN | BELOW_NORMAL)


def _parse_child(stdout):
    text = (stdout or b'').decode('utf-8', 'replace') if isinstance(stdout, (bytes, bytearray)) else str(stdout or '')
    for line in reversed([x.strip() for x in text.splitlines() if x.strip()]):
        if line[0] == '{' and line[-1] == '}':
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    return None


def _cleanup_old_temps(tmp_dir):
    now = time.time()
    try:
        names = os.listdir(tmp_dir)
    except Exception:
        return
    for fn in names:
        if not (fn.startswith('voice_') and fn.endswith('.wav')):
            continue
        p = os.path.join(tmp_dir, fn)
        try:
            if now - os.path.getmtime(p) > TEMP_MAX_AGE:
                os.remove(p)
        except Exception:
            pass


def _unavail_msg(pr):
    why = str(pr.get('reason') or 'not_ready')
    if why == 'model_missing':
        return '本地语音识别模型未安装（faster-whisper-small 不存在或不完整）'
    if why == 'runtime_missing':
        return '本地语音识别运行库未就绪（runtime_pkgs 缺 faster_whisper / ctranslate2）'
    if why == 'frozen_not_supported':
        return '当前打包运行方式未启用本地短句语音识别'
    if why == 'worker_missing':
        return '缺少 voice_asr_short.py 子进程脚本'
    return '本地语音识别不可用（%s）' % why


def _err(code, message, t0, **extra):
    out = {'ok': False, 'error': code, 'message': message, 'engine': ENGINE, 'elapsed_ms': _ms(t0)}
    out.update(extra)
    return out


def _f(v, default=None):
    try:
        n = float(v)
        if n != n:
            return default
        return round(n, 3)
    except Exception:
        return default


# ---------------------------------------------------------------------------
# 核心：转写（并发 1、限时、临时文件清理、结构化错误）
# ---------------------------------------------------------------------------
def transcribe_wav(data, info=None, lang='zh', t0=None):
    t0 = float(t0 or time.time())
    pr = probe()
    if not pr.get('ready'):
        _LAST.update({'ts': time.time(), 'ok': False, 'error': 'engine_unavailable', 'elapsed_ms': _ms(t0), 'chars': 0})
        return _err('engine_unavailable', _unavail_msg(pr), t0, reason=pr.get('reason') or 'not_ready',
                    model_ready=bool(pr.get('model_ready')), runtime_ready=bool(pr.get('runtime_ready')))
    if info is None:
        info = wav_info(data)
    if not _BUSY.acquire(blocking=False):
        _LAST.update({'ts': time.time(), 'ok': False, 'error': 'busy', 'elapsed_ms': _ms(t0), 'chars': 0})
        return _err('busy', '本地语音识别正忙（同一时刻只处理 1 条），请稍后再试', t0)
    wav_path = ''
    try:
        tmp_dir = _tmp_dir()
        _cleanup_old_temps(tmp_dir)
        wav_path = os.path.join(tmp_dir, 'voice_%d_%s.wav' % (int(time.time() * 1000), uuid.uuid4().hex[:6]))
        with open(wav_path, 'wb') as f:
            f.write(data)
        env = _child_env(pr, lang)
        timeout_s = float(os.environ.get('BM_VOICE_TIMEOUT') or TIMEOUT_SECONDS)
        cmd = [sys.executable, '-X', 'utf8', os.path.join(HERE, 'voice_asr_short.py'), wav_path]
        t_child = time.time()
        try:
            r = _run_child(cmd, env, timeout_s)
        except subprocess.TimeoutExpired:
            _log('timeout lang=%s bytes=%d timeout=%.0fs' % (lang, len(data), timeout_s))
            _LAST.update({'ts': time.time(), 'ok': False, 'error': 'timeout', 'elapsed_ms': _ms(t0), 'chars': 0})
            return _err('timeout', '本地语音识别超时（>%.0f 秒），已终止子进程并释放资源；请重试或改用浏览器/系统语音输入' % timeout_s,
                        t0, timeout_s=timeout_s)
        rc = getattr(r, 'returncode', 0)
        out = _parse_child(getattr(r, 'stdout', b''))
        if rc != 0 or not isinstance(out, dict):
            tail = (getattr(r, 'stderr', b'') or b'').decode('utf-8', 'replace')[-200:].strip() if isinstance(getattr(r, 'stderr', b''), (bytes, bytearray)) else str(getattr(r, 'stderr', ''))[-200:]
            _log('child_failed rc=%s err=%s' % (rc, tail.replace('\n', ' ')))
            _LAST.update({'ts': time.time(), 'ok': False, 'error': 'asr_failed', 'elapsed_ms': _ms(t0), 'chars': 0})
            return _err('asr_failed', '本地语音识别进程异常退出（rc=%s）' % rc, t0, detail=tail[:160])
        if not out.get('ok'):
            code = str(out.get('error') or 'asr_failed')
            detail = str(out.get('detail') or '')[:160]
            if code not in ('engine_unavailable', 'model_load_failed', 'bad_audio'):
                code = 'asr_failed'
            _log('child_err code=%s detail=%s peak=%s' % (code, detail.replace('\n', ' '), out.get('peak')))
            _LAST.update({'ts': time.time(), 'ok': False, 'error': code, 'elapsed_ms': _ms(t0), 'chars': 0,
                          'peak': _f(out.get('peak'), None)})
            if code in ('engine_unavailable', 'model_load_failed'):
                msg = '本地语音识别模型未能加载：' + (detail or code)
            else:
                msg = '本地语音识别失败：' + (detail or code)
            return _err(code, msg, t0, detail=detail, peak=_f(out.get('peak'), None))
        text = clean_text(out.get('text'))
        dur_ms = int(out.get('duration_ms') or info.get('duration_ms') or 0)
        res = {
            'ok': True,
            'text': text,
            'empty': (text == ''),
            'lang': str(out.get('lang') or '').strip(),
            'lang_prob': _f(out.get('lang_prob'), 0.0),
            'confidence': _f(out.get('confidence'), None),
            'duration_ms': dur_ms,
            'elapsed_ms': _ms(t0),
            'child_ms': int(round((time.time() - t_child) * 1000)),
            'infer_ms': int(out.get('infer_ms') or 0),
            'load_ms': int(out.get('load_ms') or 0),
            'engine': ENGINE,
            'source': 'local_asr',
            'threads': int(out.get('threads') or 0),
            'peak': _f(out.get('peak'), None),
            'total_ms': int(out.get('total_ms') or 0),
        }
        if not text:
            res['no_speech'] = True
            _pk = res.get('peak')
            res['message'] = '没有听清说话内容（静音或过长空白已忽略）'
            if isinstance(_pk, float):
                res['message'] += '，输入电平 peak=%.4f' % _pk
                if _pk < 0.01:
                    res['message'] += '（麦克风可能没收到声音：请换一个麦克风设备或检查是否被静音）'
        _LAST.update({'ts': time.time(), 'ok': True, 'error': '' if text else 'no_speech',
                      'elapsed_ms': res['elapsed_ms'], 'chars': len(text), 'peak': res.get('peak')})
        _log('done chars=%d dur_ms=%d elapsed_ms=%d load_ms=%d infer_ms=%d peak=%s lang=%s text=%s' % (
            len(text), dur_ms, res['elapsed_ms'], res['load_ms'], res['infer_ms'],
            res.get('peak'), res['lang'], text[:48]))
        return res
    finally:
        try:
            if wav_path and os.path.exists(wav_path):
                os.remove(wav_path)
        except Exception:
            pass
        try:
            _BUSY.release()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# HTTP 入口（app.py 只做最小转发；测试直接调用这两个函数）
# ---------------------------------------------------------------------------
def http_get(query_params=None):
    try:
        return 200, status()
    except Exception as e:
        return 200, {'ok': False, 'ready': False, 'engine': ENGINE, 'error': 'internal', 'message': str(e)[:100]}


def http_post(raw, content_type='', remote='127.0.0.1', origin='', host='', query_params=None):
    t0 = time.time()
    try:
        if not _origin_ok(remote, origin, host):
            return 403, _err('forbidden_origin', '仅允许本机同源页面使用语音转写（不以局域网/跨站接口暴露）', t0)
        raw = raw or b''
        if len(raw) > MAX_BODY_BYTES:
            return 413, _err('too_large', '请求体超过 %d MB 上限' % (MAX_BODY_BYTES // (1024 * 1024)), t0)
        if not raw:
            return 400, _err('bad_request', '请求体为空（需要 JSON：{audio_base64} 或 raw WAV）', t0)
        data, body, lang = _extract_audio(raw, content_type)
        if len(data) > MAX_AUDIO_BYTES:
            return 413, _err('too_large', '音频超过 %d MB 上限' % (MAX_AUDIO_BYTES // (1024 * 1024)), t0)
        info = wav_info(data)
        q = query_params or {}
        qlang = ''
        if isinstance(q, dict) and q.get('lang'):
            try:
                qlang = str((q.get('lang') or [''])[0] or '')
            except Exception:
                qlang = str(q.get('lang') or '')
        if not qlang:
            qlang = lang
        res = transcribe_wav(data, info=info, lang=_norm_lang(qlang), t0=t0)
        if not res.get('ok'):
            code = res.get('error') or 'asr_failed'
            status_map = {'engine_unavailable': 503, 'busy': 429, 'timeout': 504,
                          'model_load_failed': 503, 'asr_failed': 200}
            return status_map.get(code, 200), res
        return 200, res
    except VoiceError as ve:
        return ve.status, _err(ve.code, ve.message, t0)
    except Exception as e:
        _log('internal err: %r' % (e,))
        return 200, _err('internal', '语音转写内部错误：' + str(e)[:100], t0)
