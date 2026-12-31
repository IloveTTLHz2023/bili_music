# -*- coding: utf-8 -*-
"""W29 Kim_Vocal_2 强消音生产桥接（纯 CPU ONNX 低优先级，原子写缓存，不破坏旧缓存）"""
import os
import subprocess
import sys
import tempfile
import threading
import time

try:
    import paths as _paths
    HERE = _paths.resource_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
DEFAULT_MODEL = os.path.join(HERE, 'models', 'Kim_Vocal_2.onnx')
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)
_LOCKS_GUARD = threading.Lock()
_LOCKS = {}


def _key_lock(key):
    with _LOCKS_GUARD:
        lk = _LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _LOCKS[key] = lk
        return lk


def _local_src(item):
    for k in ('local_audio', 'audio_path', 'local_path'):
        p = item.get(k) or ''
        if p and isinstance(p, str) and os.path.isfile(p):
            return os.path.abspath(p)
    return ''


def run_pro_strip(item, target_out_path, ff_path=None, ua='', log_fn=None, set_prog=None):
    def _log(m):
        if log_fn:
            try:
                log_fn(m)
            except Exception:
                pass

    key = str(item.get('key') or item.get('bvid') or 'x')
    target_out_path = os.path.abspath(target_out_path)
    if os.path.exists(target_out_path) and os.path.getsize(target_out_path) > 20000:
        return {'ok': True, 'cached': True, 'size': os.path.getsize(target_out_path), 'model': 'Kim_Vocal_2'}

    lk = _key_lock(key)
    if not lk.acquire(timeout=600):
        return {'ok': False, 'error': '强消音排队超时'}
    t0 = time.time()
    work_dir = None
    try:
        if os.path.exists(target_out_path) and os.path.getsize(target_out_path) > 20000:
            return {'ok': True, 'cached': True, 'size': os.path.getsize(target_out_path), 'model': 'Kim_Vocal_2'}
        out_dir = os.path.dirname(target_out_path)
        os.makedirs(out_dir, exist_ok=True)
        work_dir = tempfile.mkdtemp(prefix='.prosep_%s_' % ''.join(c for c in key if c.isalnum())[:12], dir=out_dir)
        src_wav = os.path.join(work_dir, 'src.wav')

        src_local = _local_src(item)
        src_in = src_local
        headers = []
        if not src_in:
            app_mod = sys.modules.get('app')
            if app_mod is None:
                import app as app_mod  # noqa
            ent = app_mod.fetch_playurl(item)
            urls = (ent or {}).get('urls') or []
            if not urls:
                return {'ok': False, 'error': '拿不到音频流地址'}
            src_in = urls[0]
            if not ua:
                ua = getattr(app_mod, 'UA', '') or ''
            if ua:
                headers = ['-user_agent', ua, '-headers', 'Referer: https://www.bilibili.com/\r\nOrigin: https://www.bilibili.com/\r\n']

        if set_prog:
            set_prog(key, pct=10, stage='解码原声为 WAV（准备强力消音）…')
        if not ff_path:
            import vocal_separator_pro as _vsp0
            ff_path = _vsp0.find_ffmpeg() or 'ffmpeg'
        ff_cmd = [ff_path, '-y', '-nostdin', '-hide_banner', '-loglevel', 'error', '-threads', '2']
        ff_cmd += headers
        ff_cmd += ['-i', src_in, '-vn', '-t', '1800', '-ac', '2', '-ar', '44100', '-c:a', 'pcm_s16le', src_wav]
        r_ff = subprocess.run(ff_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240, creationflags=FLAGS)
        if r_ff.returncode != 0 or not os.path.isfile(src_wav) or os.path.getsize(src_wav) < 10000:
            return {'ok': False, 'error': 'ffmpeg 解码原声失败 rc=%s' % r_ff.returncode}

        if set_prog:
            set_prog(key, pct=30, stage='Kim_Vocal_2 正在分离人声与伴奏（CPU 低优先级）…')
        import vocal_separator_pro as vsp
        mp = DEFAULT_MODEL if os.path.isfile(DEFAULT_MODEL) else None
        r = vsp.separate(src_wav, work_dir, model_path=mp, threads=4, fmt='m4a', write_vocals=False)
        inst_p = r.get('instrumental_path') or ''
        if not inst_p or not os.path.isfile(inst_p) or os.path.getsize(inst_p) < 20000:
            return {'ok': False, 'error': '分离未产出有效伴奏文件'}
        tmp_out = os.path.join(out_dir, '.%s.pro_%d.part.m4a' % (os.path.basename(target_out_path), os.getpid()))
        shutil.copyfile(inst_p, tmp_out)
        os.replace(tmp_out, target_out_path)
        took = round(time.time() - t0, 1)
        _log('pro Kim_Vocal_2 strip ok: %s %.1fs' % (key, took))
        return {'ok': True, 'cached': False, 'size': os.path.getsize(target_out_path), 'took': took, 'model': 'Kim_Vocal_2'}
    except Exception as e:
        _log('pro strip err %s: %r' % (key, e))
        return {'ok': False, 'error': str(e)[:140]}
    finally:
        if work_dir and os.path.isdir(work_dir):
            import shutil as _sh
            _sh.rmtree(work_dir, ignore_errors=True)
        lk.release()


import shutil  # noqa: E402
