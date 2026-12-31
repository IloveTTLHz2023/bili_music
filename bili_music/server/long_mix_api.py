# -*- coding: utf-8 -*-
"""W12：长混剪动态拼接歌词 —— 后端接口适配层（app.py 只做薄路由）。

职责：
- 把播放器路由（/api/lyric/long_mix/start、/status、/api/lyrics/<key> auto、smart_gen）接到
  wave9_out/long_mix_lyric.py 的线程 runner + 生产依赖（build_prod_deps）；
- 统一输出前端轮询所需状态字段：version / updating / stable_until / lines / done / error / stage / pct；
- 已完成结果复用 lyric_archive + 正式歌词缓存（二次进入 0 ASR）；
- 全部重依赖都可通过 build_deps 注入/替换，离线测试全 mock。
"""
from __future__ import annotations

import json
import threading
import time

_LOCK = threading.RLock()
_DELTAS = {}          # key -> {version: delta}
_DELTA_KEEP = 12


def _lm():
    import long_mix_lyric as _m
    return _m


def _persisted_llm_cfg():
    """从服务端 ui_prefs.json（bm_llm_assist_cfg）读取前端保存的大模型辅助开关；读不到返回 {}（沿用后端默认 enabled=True）。"""
    try:
        import portable_pack as _pp
        prefs = _pp.load_ui_prefs() or {}
        raw = prefs.get('bm_llm_assist_cfg')
        if raw is None:
            raw = prefs.get('llm_assist_cfg')
        d = None
        if isinstance(raw, str) and raw.strip():
            d = json.loads(raw)
        elif isinstance(raw, dict):
            d = raw
        if not isinstance(d, dict):
            return {}
        out = {}
        if 'enabled' in d:
            v = d.get('enabled')
            if isinstance(v, str):
                v = str(v).strip().lower() in ('1', 'true', 'yes', 'on')
            out['enabled'] = bool(v)
        prov = str(d.get('provider') or '').strip()
        if prov and prov.lower() not in ('auto', 'default', 'none'):
            out['provider'] = prov
        return out
    except Exception:
        return {}


def _merge_llm_cfg(config, llm_assist=None, item=None):
    """把 ui_prefs 持久化开关 < config['llm_assist'] < llm_assist 参数 < item['llm_assist'] 合并进 config。

    全都没有时返回等价空配置（LongMixScheduler 仍按 DEFAULT_CONFIG['llm_assist'] enabled=True 执行）。
    """
    cfg = dict(config) if isinstance(config, dict) else {}
    merged = {}
    merged.update(_persisted_llm_cfg())
    cur = cfg.get('llm_assist')
    if isinstance(cur, bool):
        merged['enabled'] = cur
    elif isinstance(cur, dict):
        merged.update(cur)
    if isinstance(llm_assist, bool):
        merged['enabled'] = llm_assist
    elif isinstance(llm_assist, dict):
        merged.update(llm_assist)
    elif isinstance(llm_assist, str):
        s = llm_assist.strip().lower()
        if s in ('1', 'true', 'yes', 'on'):
            merged['enabled'] = True
        elif s in ('0', 'false', 'no', 'off'):
            merged['enabled'] = False
    it_llm = item.get('llm_assist') if isinstance(item, dict) else None
    if isinstance(it_llm, bool):
        merged['enabled'] = it_llm
    elif isinstance(it_llm, dict):
        merged.update(it_llm)
    prov = str(merged.get('provider') or '').strip()
    if prov.lower() in ('auto', 'default', 'none'):
        merged.pop('provider', None)
    if merged:
        cfg['llm_assist'] = merged
    return cfg


def _preview_rows(lines):
    out = []
    for x in (lines or [])[:500]:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                out.append([round(float(x[0]), 2), str(x[1] or '')])
            except Exception:
                pass
    return out


def _norm_err_cancel(st, err):
    """长混剪状态归一：取消/内部抢占原因绝不作为致命 error 返回。"""
    st = st if isinstance(st, dict) else {}
    cancelled = bool(st.get('cancelled')) or str(st.get('state') or '') in ('cancelled', 'stopped')
    err = str(err or '')
    try:
        import lyric_task_manager as _tm_lm
        if _tm_lm.is_internal_cancel_text(err):
            cancelled = True
    except Exception:
        pass
    if cancelled:
        return '', True
    return err, False


def _item_key(item):
    it = item if isinstance(item, dict) else {}
    return str(it.get('key') or it.get('bvid') or '').strip()


def is_candidate(item):
    try:
        it = item or {}
        r = _lm().is_long_mix_candidate(it)
        # 模块返回 {'use': bool, 'signals': [...]}；旧实现直接 bool(dict) 恒真，会把所有歌误接进长混剪分支
        if isinstance(r, dict):
            use = bool(r.get('use'))
            signals = [str(x) for x in (r.get('signals') or [])]
        else:
            use = bool(r)
            signals = []
        if not use:
            return False
        # 强信号（标题混剪/串烧/显式歌单等）直接走长混剪
        strong = any((s in ('title_mix', 'explicit', 'explicit_playlist', 'multi_song') or s.startswith(('title_tracklist', 'desc_tracklist')))
                     for s in signals)
        if strong:
            return True
        # 仅靠时长兜底时：若已有可信的普通完整歌词缓存（非 asr_local/非 long_mix），不自动抢占，
        # 避免 6~15 分钟普通长歌/长 Live 被降级长混剪覆盖成 0 行（如 BV1Dh4y1y78Z 428s）。
        try:
            k = _item_key(it)
            cur = _read_cache(k) if k else None
            if isinstance(cur, dict) and cur.get('ok') and isinstance(cur.get('lines'), list) and len(cur.get('lines')) >= 4:
                if not _is_lm_cache(cur):
                    src = str(cur.get('source') or '')
                    # W79-Iter5：普通缓存若只覆盖极短片段（如 12652s 视频只有 32 行），不能阻断长混剪接管
                    _dur = float(it.get('duration') or it.get('page_duration') or 0) or 0.0
                    _last = 0.0
                    for _x in cur['lines']:
                        try: _last = max(_last, float(_x[0]))
                        except Exception: pass
                    _covers = (_dur > 0 and _last >= _dur * 0.5)
                    if src and src != 'asr_local' and _covers:
                        return False
        except Exception:
            pass
        return True
    except Exception:
        return False


def auto_enabled():
    """字幕自动生成开关（沿用现有 play_modes.bg_subtitle_auto_enabled）。"""
    try:
        import play_modes as _pm
        return bool(_pm.bg_subtitle_auto_enabled())
    except Exception:
        return False


def _read_cache(key):
    try:
        import lyrics as _lyr
        d = _lyr._read_cache(str(key or ''))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _is_lm_cache(cur):
    return bool(isinstance(cur, dict) and (cur.get('long_mix') or str(cur.get('source') or '') == 'long_mix'))


def _lm_cache_done(cur):
    if not _is_lm_cache(cur):
        return False
    # 修复：旧版 survival 对超长歌单只产出极少行（如 38 首仅 3 行）的降级完成缓存，视为未完成以触发重建
    try:
        import long_mix_lyric as _lmv
        if str(cur.get('long_mix_tier') or '') == 'survival' and cur.get('long_mix_alg') != _lmv.MODULE_VERSION:
            return False
        _lines = cur.get('lines') or []
        _dur = float(cur.get('duration') or cur.get('dur') or 0)
        if (str(cur.get('long_mix_tier') or '') == 'survival' and _dur >= 900.0 and len(_lines) < 5):
            return False
    except Exception:
        pass
    if cur.get('long_mix_done') is True:
        return True
    if cur.get('partial') is True or cur.get('updating') is True:
        return False
    return str(cur.get('long_mix_state') or '') in ('done', 'degraded', 'done_degraded', 'degraded_done')


def _make_emit(key):
    k = str(key or '')

    def _emit(ev):
        try:
            if not isinstance(ev, dict):
                return
            if ev.get('type') == 'long_mix_delta':
                v = int(ev.get('version') or 0)
                d = ev.get('delta')
                if v > 0 and isinstance(d, dict):
                    with _LOCK:
                        box = _DELTAS.setdefault(k, {})
                        box[v] = d
                        if len(box) > _DELTA_KEEP:
                            for old in sorted(box.keys())[:-_DELTA_KEEP]:
                                box.pop(old, None)
            elif ev.get('type') in ('long_mix_error', 'long_mix_done'):
                pass
        except Exception:
            pass

    return _emit


def build_deps(item, key):
    """生产依赖（测试可整体替换本函数）。"""
    lm = _lm()
    return lm.build_prod_deps(item, key=key, emit=_make_emit(key))


def _idle_payload(key, error=''):
    return {
        'ok': not bool(error), 'key': key, 'running': False, 'done': False, 'updating': False,
        'state': 'idle', 'version': 0, 'long_mix_version': 0, 'long_mix': True,
        'stable_until': 0.0, 'covered_to': 0.0, 'lines': [], 'lines_count': 0,
        'error': str(error or ''), 'partial': False, 'stage': '', 'pct': 0,
        'tier': '', 'tier_label': '', 'cached': False, 'segments': [], 'result': None,
    }


def _from_cache_payload(key, cur):
    done = _lm_cache_done(cur)
    lines = cur.get('lines') if isinstance(cur.get('lines'), list) else []
    err_c, can_c = _norm_err_cancel(cur, cur.get('error'))
    out = {
        'ok': True, 'key': key, 'running': False, 'done': bool(done),
        'updating': False, 'state': str(cur.get('long_mix_state') or ('done' if done else 'idle')),
        'cancelled': can_c,
        'version': int(cur.get('long_mix_version') or cur.get('version') or 1),
        'long_mix_version': int(cur.get('long_mix_version') or cur.get('version') or 1),
        'long_mix': True,
        'stable_until': round(float(cur.get('stable_until') or 0.0), 2),
        'covered_to': round(float(cur.get('covered_to') or cur.get('last_time') or 0.0), 2),
        'lines': [list(x) for x in lines], 'lines_count': len(lines),
        'preview_lines': _preview_rows(lines),
        'error': err_c, 'partial': not done,
        'stage': ('已完成（长视频拼接）' if done else '已缓存部分歌词'),
        'pct': 100 if done else 0, 'tier': str(cur.get('long_mix_tier') or ''),
        'tier_label': str(cur.get('long_mix_tier_label') or ''),
        'cached': True, 'from_cache': True, 'segments': cur.get('segments') or [],
        'finished': float(cur.get('finished') or cur.get('ts') or 0.0),
        'result': cur if not can_c else None,
    }
    return out


def _from_snapshot(key, st):
    st = st if isinstance(st, dict) else {}
    res = st.get('result') if isinstance(st.get('result'), dict) else None
    lines = []
    if res and isinstance(res.get('lines'), list):
        lines = [list(x) for x in res['lines']]
    err, cancelled = _norm_err_cancel(st, st.get('error') or st.get('runner_error') or (res or {}).get('error') or '')
    done = bool(st.get('done')) and not cancelled
    # 完成收尾（固化档案/写缓存）未结束前仍视为 updating，避免二次进入抢在缓存写入前重复 ASR
    if done and st.get('finalized') is False:
        done = False
    updating = bool(st.get('updating') if 'updating' in st else st.get('running')) and not cancelled
    if done and st.get('finalized') is False:
        updating = True
    if err:
        updating = False
    version = int(st.get('version') or (res or {}).get('long_mix_version') or 0)
    out = {
        'ok': bool(st.get('ok', True)) or bool(lines) or cancelled,
        'key': key,
        'running': bool(st.get('running', updating)) and not cancelled,
        'done': done,
        'cancelled': cancelled,
        'updating': updating,
        'state': ('cancelled' if cancelled else str(st.get('state') or (res or {}).get('long_mix_state') or ('idle' if not res else 'running'))),
        'version': version,
        'long_mix_version': version,
        'long_mix': True,
        'stable_until': round(float(st.get('stable_until') or (res or {}).get('stable_until') or 0.0), 2),
        'covered_to': round(float(st.get('covered_to') or (res or {}).get('covered_to') or 0.0), 2),
        'lines': lines,
        'lines_count': len(lines),
        'preview_lines': _preview_rows(lines),
        'error': err,
        'partial': bool(updating),
        'stage': ('旧任务已让位' if cancelled else str(st.get('stage') or '')),
        'pct': st.get('pct') if st.get('pct') is not None else 0,
        'tier': str(st.get('tier') or (res or {}).get('long_mix_tier') or ''),
        'tier_label': str(st.get('tier_label') or (res or {}).get('long_mix_tier_label') or ''),
        'cached': bool(st.get('cached') or (res or {}).get('long_mix_cached') or (res or {}).get('cached')),
        'segments': st.get('segments') if isinstance(st.get('segments'), list) else ((res or {}).get('segments') or []),
        'finished': float(st.get('finished') or st.get('updated_at') or 0.0),
        'result': (res if not cancelled else None),
    }
    if st.get('started') is not None:
        out['started'] = bool(st.get('started'))
    if st.get('already_running') is not None:
        out['already_running'] = bool(st.get('already_running'))
    return out


def start(item, force=False, config=None, deps=None, llm_assist=None):
    """启动/复用长混剪任务，立即返回快照（不阻塞请求、不在请求线程跑 ASR）。

    llm_assist：None=自动（显式 config > 前端保存在 ui_prefs 的开关 bm_llm_assist_cfg > 后端 DEFAULT enabled=True）；
    传 bool 或 dict 可覆盖本次任务的 LLM 找词辅助配置。
    """
    it = dict(item or {})
    key = _item_key(it)
    if not key:
        return dict(_idle_payload('', '缺少视频 key'), started=False, already_running=False)
    it['key'] = key
    try:
        lm = _lm()
        d = deps if isinstance(deps, dict) else build_deps(it, key)
        cfg = _merge_llm_cfg(config, llm_assist=llm_assist, item=it)
        snap = lm.start_long_mix(it, deps=d, config=cfg, force=bool(force), background=True)
    except Exception as e:
        out = _idle_payload(key, '长混剪任务启动失败：' + str(e)[:120])
        out.update({'started': False, 'already_running': False})
        return out
    out = _from_snapshot(key, snap)
    out['started'] = bool((snap or {}).get('started', True))
    out['already_running'] = bool((snap or {}).get('already_running', False))
    return out


def status(key, item=None, since=None):
    """按 key 查询当前版本 / updating / stable_until / lines / done / error。"""
    k = str(key or '').strip()
    if not k:
        return _idle_payload('', '缺少 key 参数')
    try:
        lm = _lm()
        st = lm.get_long_mix_status(k)
    except Exception as e:
        return _idle_payload(k, '状态查询失败：' + str(e)[:100])
    state = str((st or {}).get('state') or '')
    if not st or state == 'idle':
        cur = _read_cache(k)
        if _is_lm_cache(cur):
            out = _from_cache_payload(k, cur)
            return out
        return _idle_payload(k)
    out = _from_snapshot(k, st)
    # since=上一版本：命中则附带服务端增量（前端也可自行做共同前缀 diff）
    try:
        if since is not None and str(since) != '':
            s_v = int(since)
            if s_v < out['version']:
                with _LOCK:
                    d = (_DELTAS.get(k) or {}).get(out['version'])
                if d:
                    out['delta'] = d
    except Exception:
        pass
    return out


def has_state(key):
    k = str(key or '').strip()
    if not k:
        return False
    try:
        lm = _lm()
        st = lm.get_long_mix_status(k)
        if st and str(st.get('state') or '') != 'idle':
            return True
    except Exception:
        pass
    return _is_lm_cache(_read_cache(k))


def _with_phonetics(res):
    """返回出口统一补齐与 lines 对齐的 phonetics/phon_hash（纯内存副本，不污染 runner/缓存对象）。"""
    if not isinstance(res, dict):
        return res
    out = dict(res)
    lines = out.get('lines')
    if isinstance(lines, list):
        out['lines'] = [list(x) if isinstance(x, (list, tuple)) else (dict(x) if isinstance(x, dict) else x)
                        for x in lines]
    if isinstance(out.get('phonetics'), list):
        out['phonetics'] = [list(p) if isinstance(p, (list, tuple)) else p for p in out['phonetics']]
    try:
        import lyrics as _lyr_ph
        _lyr_ph._ensure_phonetics_synced(out)
    except Exception:
        pass
    return out


def lyrics_response(item, key, force=False):
    """供 GET /api/lyrics/<key>（src=auto）返回长混剪部分结果。

    - 已完成且非 force：直接返回缓存（0 ASR 复用）；
    - 用户已固化（confirmed_by_user）：返回 None 走现有权威缓存逻辑；
    - 否则启动/复用后台任务并立即返回当前部分结果（不阻塞，不跑 ASR）。
    """
    it = dict(item or {})
    k = str(key or _item_key(it)).strip()
    if not it or not k:
        return None
    it['key'] = k
    if not force:
        cur = _read_cache(k)
        if isinstance(cur, dict) and cur.get('ok') and cur.get('lines'):
            if cur.get('confirmed_by_user'):
                return None
            # 已有可信普通歌词缓存（非 asr_local/非长混剪半成品）时不让长混剪覆盖/抢答
            if (not _is_lm_cache(cur)) and str(cur.get('source') or '') not in ('', 'asr_local') and len(cur.get('lines') or []) >= 4:
                return None
            if _is_lm_cache(cur) and _lm_cache_done(cur):
                out = dict(cur)
                out.update({
                    'key': k, 'cached': True, 'long_mix': True, 'long_mix_done': True,
                    'updating': False, 'partial': False, 'done': True, 'smart_pending': False,
                    'long_mix_version': int(cur.get('long_mix_version') or 1),
                    'long_mix_state': str(cur.get('long_mix_state') or 'done'),
                    'stable_until': cur.get('stable_until', 0),
                    'updating_flag': False,
                })
                return _with_phonetics(out)
    snap = start(it, force=bool(force))
    if snap.get('started') is False and snap.get('already_running') is False and snap.get('ok') is False:
        res = {
            'ok': True, 'key': k, 'source': 'long_mix', 'source_name': '长视频动态拼接歌词',
            'lines': [], 'phonetics': [], 'has_time': True, 'long_mix': True,
            'long_mix_version': 0, 'long_mix_state': 'error', 'long_mix_done': False,
            'updating': False, 'partial': False, 'done': False, 'smart_pending': True,
            'stable_until': 0, 'error': str(snap.get('error') or '任务启动失败'),
        }
        return _with_phonetics(res)
    res = dict(snap.get('result') or {})
    lines = res.get('lines') if isinstance(res.get('lines'), list) else []
    version = int(snap.get('version') or res.get('long_mix_version') or 0)
    done = bool(snap.get('done'))
    err = str(snap.get('error') or res.get('error') or '')
    updating = bool(snap.get('updating')) and not done and not err
    res.update({
        'key': k,
        'ok': bool(res.get('ok', True)) or bool(lines),
        'source': 'long_mix',
        'source_name': res.get('source_name') or '长视频动态拼接歌词',
        'has_time': True,
        'long_mix': True,
        'long_mix_done': bool(done and not err),
        'long_mix_version': version,
        'long_mix_state': str(snap.get('state') or res.get('long_mix_state') or 'running'),
        'long_mix_tier': snap.get('tier') or res.get('long_mix_tier') or '',
        'long_mix_tier_label': snap.get('tier_label') or res.get('long_mix_tier_label') or '',
        'long_mix_cached': bool(snap.get('cached') or res.get('long_mix_cached')),
        'updating': updating,
        'partial': updating,
        'done': done,
        'stable_until': snap.get('stable_until') if snap.get('stable_until') is not None else res.get('stable_until', 0),
        'lines': lines,
        # 空行时用 smart_pending 走现有 loadLyric 的「后台生成中」安全分支（不触发 asrAuto）
        'smart_pending': bool(updating or not lines),
    })
    if err:
        res['error'] = err
        res['long_mix_state'] = 'error'
    if not lines:
        res.setdefault('phonetics', [])
    return _with_phonetics(res)


def smart_gen_start(item, force=True):
    """POST /api/lyric/smart_gen：长混剪候选走 start_long_mix(force=True)。"""
    it = dict(item or {})
    k = _item_key(it)
    snap = start(it, force=True)
    ok = bool(snap.get('ok', True)) and not (snap.get('ok') is False)
    if snap.get('started') is False and snap.get('already_running') is False and not snap.get('ok', True):
        return {'ok': False, 'key': k, 'started': False, 'already_running': False, 'long_mix': True,
                'error': str(snap.get('error') or '任务启动失败')}
    return {
        'ok': True, 'key': k, 'started': bool(snap.get('started')),
        'already_running': bool(snap.get('already_running')),
        'long_mix': True, 'state': snap.get('state') or 'running',
        'stage': snap.get('stage') or '长视频动态拼接歌词', 'pct': snap.get('pct') or 0,
        'version': snap.get('version') or 0, 'done': bool(snap.get('done')),
        'updating': bool(snap.get('updating')),
        'error': str(snap.get('error') or ''),
    }


def smart_status(key):
    """GET /api/lyric/smart_gen_status：若该 key 属于长混剪，返回兼容智能面板的状态；否则 None 交回现有逻辑。"""
    k = str(key or '').strip()
    if not k:
        return None
    if not has_state(k):
        return None
    st = status(k)
    lines = st.get('lines') or []
    cancelled = bool(st.get('cancelled'))
    err = '' if cancelled else str(st.get('error') or '')
    done = bool(st.get('done')) and not cancelled
    updating = bool(st.get('updating')) and not cancelled
    res = st.get('result')
    if not isinstance(res, dict) or not res.get('lines'):
        if lines:
            res = dict(res or {})
            res.update({'ok': True, 'key': k, 'source': 'long_mix', 'source_name': '长视频动态拼接歌词',
                        'lines': lines, 'has_time': True, 'long_mix': True, 'long_mix_done': bool(done and not err),
                        'long_mix_version': st.get('version') or 0, 'stable_until': st.get('stable_until') or 0})
        else:
            res = None
    return {
        'ok': True, 'key': k,
        'running': bool(updating and not err and not cancelled),
        'done': bool(done),
        'cancelled': cancelled,
        'error': err,
        'stage': ('旧任务已让位' if cancelled else str(st.get('stage') or ('已完成' if done else '长视频动态拼接歌词'))),
        'pct': 100 if done else (st.get('pct') or 0),
        'video_type': 'long_mix', 'video_type_label': '长视频动态拼接歌词',
        'method_note': '先出第一首，后台按播放进度增量拼接；缺词人声段用本机识别原句补齐',
        'lines_count': len(lines),
        'result': (res if (done and not cancelled) else None),
        'long_mix': True,
        'version': st.get('version') or 0,
        'updating': updating,
        'stable_until': st.get('stable_until') or 0,
        'lines': lines,
        'preview_lines': st.get('preview_lines') or _preview_rows(lines),
        'finished': st.get('finished') or 0.0,
    }


def reset_for_tests():
    with _LOCK:
        _DELTAS.clear()
