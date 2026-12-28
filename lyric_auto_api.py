# -*- coding: utf-8 -*-
"""lyric_auto_api.py —— 歌词自适应策略 / 一键生成的 HTTP 路由薄封装（供 app.py 挂载）。

路由：
  GET  /api/lyric/auto_policy/status?key=...&probe=0|1  策略+环境状态快照（非阻塞缓存）、可选附带某曲状态
  GET  /api/lyric/auto_policy/config                    读取策略配置
  POST /api/lyric/auto_policy/config                    保存策略配置（budget/enabled/privacy_mode 等白名单键）
  GET  /api/lyric/auto_policy/quality_prefs             读取歌词质量档位偏好（含 schema/默认值/场景默认表）
  POST /api/lyric/auto_policy/quality_prefs             保存歌词质量档位偏好（仅白名单 normalize_prefs，body 可为偏好或 {prefs:{...}}）
  POST /api/lyric/auto_policy/one_click                 一键自适应生成 {key, force_refresh?, allow_local_asr?, budget?}
  GET  /api/lyric/auto_policy/job?job_id=...|key=...    查询一键任务进度与结果摘要

安全：不返回任何 provider api_key / token；写操作由 app.py 挂载处做回环+同源 Origin 校验。
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.parse
from typing import Any, Dict

import lyric_auto_policy as lap
import lyric_auto_prod as lap_prod

_BUDGETS = ('auto', 'eco', 'balanced', 'quality')
_MEDIA_SEP_LOCK = threading.Lock()


def _find_item(key: str):
    k = str(key or '').strip()
    if not k:
        return None
    candidates = []
    for mod_name in ('app', '__main__'):
        m = sys.modules.get(mod_name)
        if m is not None and callable(getattr(m, 'find_item', None)):
            candidates.append(m)
    if not candidates:
        try:
            import app as _m  # type: ignore
            if callable(getattr(_m, 'find_item', None)):
                candidates.append(_m)
        except Exception:
            pass
    for m in candidates:
        try:
            it = m.find_item(k)
            if it:
                return it
        except Exception:
            pass
        try:
            if callable(getattr(m, 'item_from_bvid', None)):
                it = m.item_from_bvid(k)
                if it:
                    return it
        except Exception:
            pass
    return None


def handle_get(path: str, query_str: str = '') -> Dict[str, Any]:
    try:
        qs = urllib.parse.parse_qs(query_str or '')
        if path == '/api/lyric/auto_policy/status':
            probe = str((qs.get('probe') or qs.get('force') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
            out = lap_prod.get_policy_status_snapshot(force=probe)
            out['ok'] = True
            out['budgets'] = list(_BUDGETS)
            try:
                import media_tier_policy as _mtp
                out['media_policy'] = _mtp.policy_snapshot(force=False)
            except Exception:
                pass
            k = str((qs.get('key') or [''])[0] or '').strip()
            if k:
                it = None
                try:
                    it = _find_item(k)
                except Exception:
                    it = None
                out['key_state'] = lap_prod.get_key_state(it, key=k)
                job = lap_prod.get_job(key=k)
                out['key_state']['latest_job_status'] = job.get('status') if job else None
                out['key_state']['latest_job_id'] = job.get('job_id') if job else None
            return out
        if path == '/api/lyric/auto_policy/quality_prefs':
            import lyric_quality_policy as lqp
            info = lqp.load_prefs_ex()
            return {'ok': True, 'prefs': info.get('prefs'), 'key': lqp.PREF_KEY, 'version': lqp.PREF_VERSION,
                    'source': info.get('source'), 'migrated': bool(info.get('migrated')),
                    'defaults': lqp.default_prefs(), 'schema': lqp.prefs_schema(),
                    'scene_default_table': lqp.scene_default_table()}
        if path == '/api/lyric/auto_policy/config':
            return {'ok': True, 'cfg': lap.load_cfg(), 'budgets': list(_BUDGETS)}
        if path == '/api/lyric/auto_policy/job':
            jid = str((qs.get('job_id') or [''])[0] or '').strip()
            k = str((qs.get('key') or [''])[0] or '').strip()
            job = lap_prod.get_job(job_id=jid, key=k)
            if not job:
                return {'ok': False, 'error': 'job_not_found'}
            return {'ok': True, 'job': job}
        if path == '/api/lyric/auto_policy/force_ai_job':
            import force_ai_engine as _fae
            jid = str((qs.get('job_id') or [''])[0] or '').strip()
            k = str((qs.get('key') or [''])[0] or '').strip()
            job = _fae.get_force_ai_job(job_id=jid, key=k)
            if not job:
                return {'ok': False, 'error': 'force_ai_job_not_found'}
            return {'ok': True, 'job': job}
        if path == '/api/lyric/auto_policy/media_policy':
            import media_tier_policy as _mtp
            force = str((qs.get('force') or qs.get('probe') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
            return _mtp.policy_snapshot(force=force)
        if path == '/api/lyric/auto_policy/model_tier/state':
            import model_auto_tier
            return model_auto_tier.get_state()
        if path == '/api/lyric/auto_policy/model_tier/job':
            import model_auto_tier
            jid = str((qs.get('job_id') or qs.get('id') or [''])[0] or '')
            return model_auto_tier.get_job(jid)
        if path == '/api/lyric/auto_policy/model_tier/env':
            import model_auto_tier
            return model_auto_tier.env_status()
        if path == '/api/lyric/auto_policy/mcp_providers':
            import mcp_lyric_ops
            probe = str((qs.get('probe') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
            return mcp_lyric_ops.list_providers(force_policy_probe=probe)
        return {'ok': False, 'error': 'unknown_path'}
    except Exception as e:
        return {'ok': False, 'error': 'auto_policy_get_error: ' + str(e)[:120]}


def handle_post(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    try:
        if path == '/api/lyric/auto_policy/model_tier/deploy':
            import model_auto_tier
            action = str(body.get('action') or 'deploy').strip().lower()
            if action == 'reset':
                return model_auto_tier.reset_auto_routing()
            if action in ('asr_sep', 'sep_asr'):
                return model_auto_tier.set_asr_sep(body.get('asr_model'), body.get('sep_mode'))
            if action in ('infer_backend', 'backend', 'set_backend'):
                return model_auto_tier.set_infer_backend(body.get('backend') if body.get('backend') is not None else (body.get('value') or ''))
            if action in ('deploy_env', 'env_deploy', 'min_env', 'env', 'install_env'):
                r = model_auto_tier.start_env_job()
                if isinstance(r, dict):
                    r.setdefault('inference', model_auto_tier._inference_view())
                return r
            key = str(body.get('key') or body.get('tier') or '').strip()
            r = model_auto_tier.start_deploy_job(key, body.get('asr_model'), body.get('sep_mode'))
            return r
        if path == '/api/lyric/auto_policy/model_tier/asr_sep':
            import model_auto_tier
            return model_auto_tier.set_asr_sep(body.get('asr_model'), body.get('sep_mode'))
        if path == '/api/lyric/auto_policy/model_tier/infer_backend':
            import model_auto_tier
            return model_auto_tier.set_infer_backend(body.get('backend') if body.get('backend') is not None else (body.get('value') or ''))
        if path in ('/api/lyric/auto_policy/model_tier/env_deploy', '/api/lyric/auto_policy/model_tier/deploy_env'):
            import model_auto_tier
            r = model_auto_tier.start_env_job()
            if isinstance(r, dict):
                r.setdefault('inference', model_auto_tier._inference_view())
            return r
        if path == '/api/lyric/auto_policy/config':
            patch = dict(body.get('cfg') or {}) if isinstance(body.get('cfg'), dict) else dict(body)
            if 'budget' in patch and str(patch['budget']) not in _BUDGETS:
                patch.pop('budget', None)
            cfg = lap.save_cfg(patch)
            return {'ok': True, 'cfg': cfg}
        if path == '/api/lyric/auto_policy/quality_prefs':
            import lyric_quality_policy as lqp
            if body.get('reset') is True:
                raw = {}
            elif 'prefs' in body:
                raw = body.get('prefs')
            else:
                raw = {k: v for k, v in body.items() if k not in ('ok', 'reset')}
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except Exception:
                    raw = None
            if not isinstance(raw, dict):
                return {'ok': False, 'error': 'invalid_prefs'}
            known = set(lqp.default_prefs().keys())
            if raw and not (set(raw.keys()) & known):
                return {'ok': False, 'error': 'no_known_prefs_fields', 'allowed': sorted(known)}
            if body.get('reset') is not True and 'prefs' not in body and not raw:
                return {'ok': False, 'error': 'empty_body', 'allowed': sorted(known)}
            saved = lqp.save_prefs(raw)
            return {'ok': True, 'prefs': saved, 'key': lqp.PREF_KEY, 'version': lqp.PREF_VERSION,
                    'defaults': lqp.default_prefs(), 'scene_default_table': lqp.scene_default_table()}
        if path == '/api/lyric/auto_policy/force_ai':
            import force_ai_engine as _fae
            k = str(body.get('key') or '').strip()
            it = body.get('item') if isinstance(body.get('item'), dict) else None
            if not it and k:
                it = _find_item(k)
            if not it:
                return {'ok': False, 'error': '找不到曲目：%s（可传 key=BV号 或 BV号#pN）' % (k or '空')[:60]}
            return _fae.start_force_ai_job(it, body)
        if path == '/api/lyric/auto_policy/one_click':
            b = body.get('budget')
            if b and str(b) in _BUDGETS and str(b) != str(lap.load_cfg().get('budget')):
                try:
                    lap.save_cfg({'budget': str(b)})
                except Exception:
                    pass
            k = str(body.get('key') or '').strip()
            it = body.get('item') if isinstance(body.get('item'), dict) else None
            if not it and k:
                it = _find_item(k)
            if not it:
                return {'ok': False, 'error': '找不到曲目：%s（可传 key=BV号 或 BV号#pN）' % (k or '空')[:60]}
            # W74：请求级质量策略信号（可选）：scenario/visible/gaming 写入 item 副本供闸门读取；不传不影响旧行为
            it = dict(it)
            for _qk in ('scenario', 'visible', 'gaming'):
                if _qk in body and _qk not in it:
                    it[_qk] = body.get(_qk)
            out = lap_prod.start_oneclick_job(
                it,
                force_refresh=bool(body.get('force_refresh', True)),
                allow_local_asr=bool(body.get('allow_local_asr', True)),
                budget_sec=min(180.0, max(20.0, float(body.get('budget_sec') or 110.0))),
            )
            return out
        if path == '/api/lyric/auto_policy/media_policy':
            import media_tier_policy as _mtp
            b = str(body.get('budget') or body.get('media_budget') or '').strip().lower()
            if b not in _BUDGETS:
                return {'ok': False, 'error': 'invalid_budget', 'allowed': list(_BUDGETS)}
            r = _mtp.set_budget(b)
            if not r.get('ok'):
                return r
            return {'ok': True, 'budget': b, 'media_policy': _mtp.policy_snapshot(force=True)}
        if path == '/api/lyric/auto_policy/media_sep':
            import media_tier_policy as _mtp
            b = body.get('budget')
            if b is not None and str(b).strip():
                b = str(b).strip().lower()
                if b not in _BUDGETS:
                    return {'ok': False, 'error': 'invalid_budget', 'allowed': list(_BUDGETS)}
            else:
                b = None
            k = str(body.get('key') or '').strip()
            it = body.get('item') if isinstance(body.get('item'), dict) else None
            if not it and k:
                it = _find_item(k)
            if not it:
                return {'ok': False, 'error': '找不到曲目：%s（可传 key=BV号 或 BV号#pN）' % (k or '空')[:60]}
            if not _MEDIA_SEP_LOCK.acquire(blocking=False):
                return {'ok': False, 'busy': True, 'error': '已有人声分离识别任务在运行，请稍候再试'}
            prog_log = []

            def _on_prog(msg):
                prog_log.append(str(msg)[:120])

            try:
                for_manual = bool(body.get('force', True))
                ikey = str(it.get('key') or k or '')
                r = _mtp.run_sep_asr(it, budget=b, for_manual=for_manual, key=ikey, progress_cb=_on_prog)
                lines = r.get('lines') or []
                n_lines = len(lines)
                summary = {
                    'ok': bool(r.get('ok')), 'n_lines': n_lines,
                    'lines_preview': lines[:8],
                    'sep_mode': r.get('sep_mode') or '', 'sep_label': r.get('sep_label') or '',
                    'asr_label': r.get('asr_label') or '', 'model_id': r.get('model_id') or '',
                    'device': r.get('device') or '', 'compute': r.get('compute') or '',
                    'lang': r.get('lang') or '', 'took': r.get('took'),
                    'sep_cached': r.get('sep_cached'), 'from_cache': r.get('from_cache'),
                    'error': r.get('error') or '', 'progress': prog_log[-3:],
                    'note': '分离结果仅写入独立 .sep_asr.json 与人声缓存，不覆盖现有歌词或解锁曲目；模型签名一致时后续生成可自动复用。',
                }
                return {'ok': bool(r.get('ok')), 'key': ikey, 'media_sep': summary,
                        'media_policy': _mtp.policy_snapshot(force=False),
                        'message': ('分离人声识别完成：%d 行（%s / %s，耗时 %.1fs）' % (
                            n_lines, summary['sep_label'] or summary['sep_mode'],
                            summary['asr_label'] or summary['model_id'], float(r.get('took') or 0)))
                        if r.get('ok') else ('分离人声识别未完成：' + str(summary['error'] or '无有效人声行'))}
            finally:
                _MEDIA_SEP_LOCK.release()
        if path in ('/api/lyric/auto_policy/mcp_regenerate', '/api/lyric/auto_policy/mcp_proofread',
                    '/api/lyric/auto_policy/mcp_model_action'):
            import mcp_lyric_ops
            if path.endswith('mcp_regenerate'):
                return mcp_lyric_ops.regenerate(body)
            if path.endswith('mcp_proofread'):
                return mcp_lyric_ops.proofread(body)
            return mcp_lyric_ops.model_action(body)
        return {'ok': False, 'error': 'unknown_path'}
    except Exception as e:
        return {'ok': False, 'error': 'auto_policy_post_error: ' + str(e)[:120]}
