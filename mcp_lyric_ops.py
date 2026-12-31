# -*- coding: utf-8 -*-
"""mcp_lyric_ops.py —— MCP 歌词操作与模型调度的后端业务实现（运行在生产 8766 进程内，经 lyric_auto_api 暴露 HTTP）。

设计铁律：
1. 显式指定 provider（本地或在线或 custom_*）时，绝不静默回退/切换到其它 provider（绝不偷换成 online_deepseek）：
   - 预览/llm_assist：用 lyric_llm_router.run_chain(chain=[pid], max_attempts=1, probe_first=False) 直达该模型；
   - 全量写回：用 lyric_auto_prod.run_item_auto(provider_pin=pid) 钉住该模型裁判 LRC 候选池，走原时间轴/_finish 链路。
2. P0 终态写保护：confirmed_by_user / manual_aligned / lyrics_unreliable / meme_unreliable 永不覆盖（写前预检 + 写前复检）。
3. 写缓存前 deepcopy（_read_cache 返回 _MEM 引用，原地改会污染内存）、过 lyric_task_manager.should_block_write 预检、
   用 lyrics._write_cache 落盘，并读回逐行核对文本一致后才回报 written=True。绝不伪造 written=True。
4. 不读取、不返回任何 API Key / Token。
"""
from __future__ import annotations

import copy
import json
import os
import re
import socket
import time
from typing import Any, Dict, List, Optional, Tuple

_BUDGETS = ('auto', 'eco', 'balanced', 'quality')


def _tcp_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def _find_item(key: str):
    k = str(key or '').strip()
    if not k:
        return None
    import sys
    mods = []
    for mod_name in ('app', '__main__'):
        m = sys.modules.get(mod_name)
        if m is not None and m not in mods:
            mods.append(m)
    for m in mods:
        for fn_name in ('find_item', 'item_from_bvid'):
            fn = getattr(m, fn_name, None)
            if not callable(fn):
                continue
            try:
                it = fn(k)
                if it:
                    return it
            except Exception:
                pass
    return None


def _line_text(ln: Any) -> str:
    if isinstance(ln, (list, tuple)) and len(ln) > 1:
        return str(ln[1] or '').strip()
    if isinstance(ln, dict):
        return str(ln.get('text') or ln.get('line') or '').strip()
    return str(ln or '').strip()


def _cmp_norm(s: Any) -> str:
    return re.sub(r'\s+', '', str(s or ''))


def _default_provider() -> str:
    return ''


def list_providers(force_policy_probe: bool = False) -> Dict[str, Any]:
    """列出可用于歌词 MCP 操作的模型（只含安全字段，不含 Key）。"""
    import lyric_llm_router as llr
    import lyric_auto_prod as lap_prod
    llr.sync_profiles()
    br = llr.br
    provs: List[Dict[str, Any]] = []
    for pid, prof in list((getattr(br, 'PROFILES', {}) or {}).items()):
        if not isinstance(prof, dict):
            continue
        pid = str(pid)
        kind = str(prof.get('kind') or 'local')
        lport = prof.get('local_port')
        avail = None
        try:
            avail = bool((br._profile_status(pid) or {}).get('available'))
        except Exception:
            avail = None
        running_local = None
        if kind == 'local' and lport:
            running_local = _tcp_open('127.0.0.1', int(lport), 0.2)
        ab_ok = None
        try:
            ab_ok = bool(br.ability_allowed(pid))
        except Exception:
            ab_ok = None
        provs.append({
            'id': pid, 'label': str(prof.get('label') or pid)[:80], 'kind': kind,
            'model': str(prof.get('model') or '')[:80], 'local_port': lport,
            'available': avail, 'ability_enabled': ab_ok,
            'local_port_open': running_local,
        })
    pol = {}
    try:
        snap = lap_prod.get_policy_status_snapshot(force=bool(force_policy_probe))
        pol = {
            'budget': (snap.get('cfg') or {}).get('budget'),
            'enabled': (snap.get('cfg') or {}).get('enabled'),
            'privacy_mode': (snap.get('cfg') or {}).get('privacy_mode'),
            'hw_tier': snap.get('hw_tier'), 'net_tier': snap.get('net_tier'),
            'local_running': snap.get('local_running'),
            'online_usable': snap.get('online_usable'),
            'preview_chain_when_gate_triggers': snap.get('preview_chain_when_gate_triggers'),
        }
    except Exception:
        pol = {}
    return {'ok': True, 'count': len(provs), 'providers': provs, 'auto_policy': pol,
            'note': 'provider 传具体 id 时只调用该模型；传 auto 或留空时 llm_assist 走自适应门控策略。全部不含 Key。'}


def _timed_subset_for_selection(cand: Dict[str, Any], selected_lines: List[str]) -> Optional[List[List[Any]]]:
    """把模型 provenance 验证过的 selected_lines 按单调顺序映射回候选 timed_lines 的原始时间戳。

    任一选中行无法按顺序在原候选中找到 → 返回 None（拒绝写回，不伪造时间轴）。
    """
    tl = cand.get('timed_lines') if isinstance(cand.get('timed_lines'), list) else []
    plain = cand.get('lines') if isinstance(cand.get('lines'), list) else []
    pairs: List[Tuple[float, str]] = []
    if tl and plain and abs(len(tl) - len(plain)) <= 2:
        n = min(len(tl), len(plain))
        for k in range(n):
            row = tl[k]
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                try:
                    t = float(row[0])
                except Exception:
                    continue
                txt = str(plain[k] or row[1] or '').strip()
                pairs.append((t, txt))
    elif plain and all(isinstance(x, (list, tuple)) and len(x) >= 2 for x in plain):
        for row in plain:
            try:
                pairs.append((float(row[0]), str(row[1] or '').strip()))
            except Exception:
                continue
    if len(pairs) < 5:
        return None
    matched: List[List[Any]] = []
    pos = 0
    for s in selected_lines:
        target = _cmp_norm(s)
        if not target:
            continue
        found = -1
        for k in range(pos, len(pairs)):
            if _cmp_norm(pairs[k][1]) == target:
                found = k
                break
        if found < 0:
            return None
        t = pairs[found][0]
        if matched and t < float(matched[-1][0]):
            # 时间戳回退异常：跳过该异常时间行而不乱序写盘
            continue
        matched.append([round(t, 3), str(s)])
        pos = found + 1
    return matched if len(matched) >= 5 else None


def _pre_block_reason(key: str, data: Dict[str, Any]) -> str:
    try:
        import lyric_task_manager as ltm
        blk, why = ltm.should_block_write(key, data)
        if blk:
            return str(why or 'task_guard_blocked')[:120]
    except Exception:
        pass
    return ''


def _write_cache_verified(key: str, data_new: Dict[str, Any], expected_texts: List[str]) -> Tuple[bool, str]:
    import lyrics as lyr
    if not isinstance(expected_texts, list) or len(expected_texts) < 1:
        return False, 'empty_lines'
    try:
        data_new.pop('_task_gen', None)
        try:
            lyr._ensure_phonetics_synced(data_new)
        except Exception:
            pass
    except Exception:
        pass
    blk = _pre_block_reason(key, data_new)
    if blk:
        return False, 'blocked:' + blk
    try:
        ok_w = lyr._write_cache(key, data_new)
    except Exception as e:
        return False, 'write_exc:' + str(e)[:80]
    if ok_w is False:
        return False, 'write_cache_returned_false'
    try:
        rb = lyr._read_cache(key)
        rb_lines = rb.get('lines') if isinstance(rb, dict) else None
        if isinstance(rb_lines, list) and len(rb_lines) == len(expected_texts):
            rb_texts = [_line_text(x) for x in rb_lines]
            if rb_texts == [str(x).strip() for x in expected_texts]:
                return True, ''
    except Exception as e:
        return False, 'verify_read_exc:' + str(e)[:80]
    return False, 'verify_lines_mismatch'


def _safe_judge_summary(mode: str, explicit: bool, req_provider: str, res: Dict[str, Any],
                        extra: Dict[str, Any]) -> Dict[str, Any]:
    sel = [str(x) for x in (res.get('selected_lines') or [])]
    actual_prov = res.get('llm_provider_used') or res.get('provider')
    llm_used = bool(res.get('llm_used')) if 'llm_used' in res else (str(res.get('status')) == 'ok' if explicit else False)
    out = {
        'ok': bool(res.get('ok') if not explicit else (str(res.get('status')) == 'ok' and len(sel) >= 5)),
        'mode': mode, 'status': res.get('status'),
        'provider': actual_prov or (req_provider or 'auto'),
        'requested_provider': req_provider or 'auto',
        'llm_provider_used': actual_prov, 'llm_used': llm_used,
        'source': res.get('source') or ('llm_judge' if explicit else None),
        'policy_mode': res.get('mode') if not explicit else None,
        'degraded': bool(res.get('degraded')),
        'chosen_cid': res.get('chosen_cid') or res.get('chosen_candidate_id'),
        'chosen_track': res.get('chosen_track'), 'chosen_artist': res.get('chosen_artist'),
        'n_selected': len(sel), 'selected_lines': sel[:120],
        'ranges': res.get('ranges') or [],
        'guard_escape': int(((res.get('guard') or {}).get('escape')) or 0),
        'prompt_tokens': int(res.get('prompt_tokens') or 0),
        'completion_tokens': int(res.get('completion_tokens') or 0),
        'llm_calls': int(res.get('llm_calls') or 0),
        'llm_wall_sec': res.get('llm_wall_sec'),
        'elapsed_sec': res.get('elapsed_sec'),
        'chain_attempts': [
            {'provider': a.get('provider'), 'ok': a.get('ok'), 'status': a.get('status'),
             'stage': a.get('stage'), 'error': (str(a.get('error') or '')[:80] if a.get('error') else None),
             'latency_ms': a.get('latency_ms')}
            for a in (res.get('chain_attempts') or [])
        ],
        'written': False, 'preview_only': True,
    }
    if res.get('error'):
        out['error'] = str(res.get('error'))[:160]
    out.update(extra)
    return out


def regenerate(body: Dict[str, Any]) -> Dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    import lyrics as lyr
    import lyric_auto_prod as lap_prod
    import lyric_auto_policy as lap
    import lyric_llm_router as llr
    llr.sync_profiles()

    key = str(body.get('key') or '').strip()[:80]
    if not key:
        return {'ok': False, 'error': 'missing_key', 'written': False, 'executed': False,
                'hint': '请传 key（曲目 BV 号，如 BV1xxxx）'}
    mode = str(body.get('mode') or 'auto').strip().lower()
    if mode not in ('auto', 'smart', 'refresh', 'llm_assist'):
        return {'ok': False, 'error': 'invalid_mode', 'hint': 'mode 支持 auto | smart | refresh | llm_assist',
                'written': False, 'executed': False}
    req_provider = str(body.get('provider') or '').strip()[:60]
    explicit = bool(req_provider and req_provider.lower() not in ('auto', 'default'))
    pid = req_provider if explicit else ''
    if explicit:
        info = llr.provider_info(pid)
        if not info:
            return {'ok': False, 'error': 'unknown_provider', 'provider': pid, 'written': False, 'executed': False,
                    'hint': '未知模型 id：%s；可先调 lyric_auto_status 或 list_models 查可用模型 id' % pid}

    write_arg = body.get('write')
    if write_arg is None:
        write_arg = body.get('apply')
    if mode == 'llm_assist':
        do_write = bool(write_arg) if write_arg is not None else False
    else:
        do_write = bool(True if write_arg is None else write_arg)
    allow_asr = bool(body.get('allow_local_asr', mode != 'llm_assist'))
    refresh_cand = bool(body.get('refresh') or body.get('refresh_candidates'))
    budget_sec = min(180.0, max(20.0, float(body.get('budget_sec') or 110.0)))

    it = _find_item(key)
    if not it:
        return {'ok': False, 'key': key, 'error': 'item_not_found', 'written': False, 'executed': False,
                'hint': '曲库中找不到该 key（可传 key=BV号 或 BV号#pN）'}
    it = dict(it)
    it['key'] = str(it.get('key') or key)

    try:
        cur = lyr._read_cache(key)
    except Exception:
        cur = None
    locked, lpath, lmsg = lap_prod._is_p0_locked(cur)
    if locked and do_write:
        return {
            'ok': True, 'key': key, 'mode': mode, 'provider': pid or 'auto', 'locked': True,
            'manual_preserved': True, 'path_id': lpath, 'written': False, 'preview_only': True,
            'executed': True, 'n_lines': len(cur.get('lines') or []), 'message': lmsg,
            'note': 'P0 锁定保护：未调用大模型、未写入任何歌词缓存。',
        }

    # 路径 1：非 llm_assist 模式（或显式 provider 且明确要求写回）：走完整生产管线 + 原时间轴/_finish + P0 保护
    if mode != 'llm_assist' and (do_write or not explicit):
        if not do_write:
            # 非 llm_assist 但调用方明确 write=false：只读执行仍会有副作用风险，改为提示使用 llm_assist 预览
            return {'ok': False, 'key': key, 'mode': mode, 'written': False, 'executed': False,
                    'error': 'write_false_on_regenerate_mode',
                    'hint': 'mode=auto/smart/refresh 属于生成写缓存模式；只想预览指定模型选句请用 mode=llm_assist&write=false'}
        pin_for_run = pid if explicit else ''
        r = lap_prod.run_item_auto(
            it, force_refresh=True, allow_local_asr=allow_asr, budget_sec=budget_sec,
            provider_pin=pin_for_run,
        )
        ap = r.get('auto_policy') or {}
        written = bool(r.get('ok') and not r.get('locked') and int(r.get('n_lines') or 0) > 0)
        llm_used = bool(ap.get('llm_used')) if isinstance(ap, dict) and 'llm_used' in ap else None
        out = dict(r)
        out.update({
            'mode': mode, 'provider': (ap.get('llm_provider') if isinstance(ap, dict) and ap.get('llm_provider') else (pid or 'auto')),
            'requested_provider': pid or 'auto',
            'llm_provider_used': (ap.get('llm_provider') if isinstance(ap, dict) else None),
            'llm_used': llm_used,
            'written': written, 'preview_only': False, 'executed': True,
        })
        if explicit and ap.get('llm_used') is False:
            out['llm_participated'] = False
            out['note'] = (str(out.get('message') or '') + '；注意：指定模型本次未成功接管选句（详见 auto_policy.degraded/error），未切换其它模型。')[:200]
        else:
            out['llm_participated'] = (bool(llm_used) and not bool(ap.get('degraded'))) if isinstance(ap, dict) and llm_used is not None else (True if explicit else None)
        out['llm_called'] = bool(ap.get('llm_called', llm_used)) if isinstance(ap, dict) else None
        return out

    # 路径 2：llm_assist（或 mode!=llm_assist 但 write=false）—— 指定模型直达裁判，可选安全写回
    import llm_lyric_bridge as br  # 与 8766 同进程模块
    meta = br._build_meta(it)
    meta['key'] = key
    asr, asr_tag = br._asr_lines_for_item(it, None)
    if not asr:
        # 无缓存 ASR 且要求写回：走完整管线（可自动算 ASR + 钉住模型）完成，避免假装完成
        if do_write and mode == 'llm_assist':
            r = lap_prod.run_item_auto(
                it, force_refresh=True, allow_local_asr=True, budget_sec=budget_sec,
                provider_pin=(pid if explicit else ''),
            )
            ap = r.get('auto_policy') or {}
            out = dict(r)
            out.update({
                'mode': mode, 'provider': (ap.get('llm_provider') if isinstance(ap, dict) and ap.get('llm_provider') else (pid or 'auto')),
                'requested_provider': pid or 'auto',
                'llm_provider_used': (ap.get('llm_provider') if isinstance(ap, dict) else None),
                'written': bool(r.get('ok') and not r.get('locked') and int(r.get('n_lines') or 0) > 0),
                'preview_only': False, 'executed': True,
                'note': '原曲无缓存 ASR，已走完整管线自动计算 ASR 并由指定/自适应策略完成选句写回。',
            })
            return out
        return {'ok': False, 'key': key, 'mode': mode, 'provider': pid or 'auto', 'error': 'no_asr_cache',
                'written': False, 'preview_only': True, 'executed': False,
                'hint': '该曲暂无本机 ASR 粗文本缓存；可先 mode=auto 生成一次（自动算 ASR），或设 allow_local_asr=true 走完整流程。'}
    meta['asr_lines'] = asr

    sk = {'max_candidates': 8, 'enable_web_search': bool(refresh_cand)}
    try:
        mods = br._ensure_skill_modules()
        cand_data, cand_src = br._ensure_candidates(meta, br._cand_cache_dir(), refresh_cand, sk, mods)
    except Exception as e:
        return {'ok': False, 'key': key, 'mode': mode, 'error': 'candidate_load_failed: %s' % str(e)[:100],
                'written': False, 'preview_only': True, 'executed': False}
    raw_cands = [c for c in (cand_data.get('candidates') or []) if isinstance(c, dict) and len(c.get('lines') or []) >= 3][:8]
    if not raw_cands:
        return {'ok': False, 'key': key, 'mode': mode, 'error': 'no_candidates', 'candidate_source': cand_src,
                'written': False, 'preview_only': True, 'executed': False,
                'hint': '未找到可用原词候选（可设 refresh=true 尝试联网补查候选）'}

    norm_cands = []
    for i, c in enumerate(raw_cands):
        cid = str(c.get('candidate_id') or ('C%d' % (i + 1)))
        norm_cands.append({
            'candidate_id': cid, 'lines': [str(x) for x in c.get('lines')],
            'track_name': c.get('track_name') or '', 'artist': c.get('artist') or '',
            'source': c.get('source') or '', 'duration_sec': c.get('duration_sec') or 0,
        })
    cand_by_cid = {str(c.get('candidate_id') or ('C%d' % (i + 1))): c for i, c in enumerate(raw_cands)}

    if explicit:
        res = llr.run_chain(
            meta, asr, norm_cands, chain=[pid], max_attempts=1, probe_first=False,
            skill_overrides={'timeout_sec': 35.0, 'max_tokens_cap': 512, 'retries': 0},
        )
        res = res if isinstance(res, dict) else {}
        # run_chain 单模型直跑返回 run_llm_opt 原始结构（provider 字段为实际调用的模型 id）
        out = _safe_judge_summary(mode, True, pid, res, {
            'candidate_source': cand_src, 'asr_tag': asr_tag, 'executed': True,
            'preview_only': not do_write,
        })
        actual = str(res.get('provider') or '')
        if actual and actual != pid:
            out['ok'] = False
            out['error'] = 'provider_mismatch:' + actual
        if locked:
            out['locked'] = True
        cand = cand_by_cid.get(str(out.get('chosen_cid') or ''))
        judge_ok_for_write = (
            out.get('ok') and str(out.get('status')) == 'ok' and int(out.get('guard_escape') or 0) == 0
            and out.get('provider') == pid and cand is not None and len(out['selected_lines']) >= 5
        )
    else:
        cfg = lap.load_cfg()
        cfg['max_provider_switches'] = min(int(cfg.get('max_provider_switches') or 1), 1)
        res = lap.run_auto(meta, asr, norm_cands, cfg=cfg, timeout_sec_override=20.0)
        out = _safe_judge_summary(mode, False, 'auto', res, {
            'candidate_source': cand_src, 'asr_tag': asr_tag, 'executed': True,
            'preview_only': not do_write, 'guard_escape': 0,
        })
        cand = cand_by_cid.get(str(out.get('chosen_cid') or ''))
        judge_ok_for_write = bool(out.get('ok') and cand is not None and len(out['selected_lines']) >= 5)

    if do_write:
        # 写前复检 P0 锁
        try:
            cur2 = lyr._read_cache(key)
        except Exception:
            cur2 = cur
        lk2, lp2, lm2 = lap_prod._is_p0_locked(cur2)
        if lk2:
            out.update({'written': False, 'preview_only': True, 'locked': True, 'path_id': lp2, 'message': lm2})
            return out
        if not judge_ok_for_write or cand is None:
            out.update({'written': False, 'write_ok': False, 'write_skipped_reason': 'judge_result_not_acceptable',
                        'message': '模型选句未通过采纳条件（状态/护栏/行数/候选校验），未写入缓存、未切换其它模型'})
            return out
        timed = _timed_subset_for_selection(cand, out['selected_lines'])
        if not timed:
            out.update({'written': False, 'write_ok': False, 'write_skipped_reason': 'timemap_mismatch',
                        'message': '选句与原候选时间轴无法单调一一对应，已拒绝写回以防错轴'})
            return out
        texts = [_line_text(x) for x in timed]
        base = copy.deepcopy(cur2) if isinstance(cur2, dict) and cur2 else {}
        mstr = str(out.get('chosen_track') or cand.get('track_name') or '')
        if out.get('chosen_artist') or cand.get('artist'):
            mstr = (mstr + ' - ' + str(out.get('chosen_artist') or cand.get('artist'))).strip(' -')
        base.update({
            'ok': True, 'key': key, 'lines': timed, 'has_time': True, 'time_ok': True,
            'source': 'llm_assist', 'source_name': ('LLM裁判(%s)' % out.get('provider'))[:60],
            'llm_assist': {'provider': out.get('provider'), 'requested_provider': out.get('requested_provider'),
                           'chosen_cid': out.get('chosen_cid'), 'n_lines': len(timed), 'ts': round(time.time(), 2)},
            'align_note': '指定/自适应模型选句写回（保留原候选 LRC 时间轴）',
        })
        if mstr:
            base['match'] = mstr
        base.pop('confirmed_by_user', None)
        base.pop('manual_aligned', None)
        ok_w, why_w = _write_cache_verified(key, base, texts)
        out['written'] = bool(ok_w)
        out['write_ok'] = bool(ok_w)
        out['preview_only'] = not bool(ok_w)
        if ok_w:
            out['lines_written'] = len(timed)
            out['message'] = '已用模型 %s 选句写回 %d 行歌词（保留原时间轴，已读回核对一致）' % (out.get('provider'), len(timed))
        else:
            out['ok'] = False
            out['error'] = why_w or 'cache_write_failed'
            out['message'] = '模型选句完成，但写入缓存被守卫拦截或落盘校验失败：%s' % why_w
    return out


def proofread(body: Dict[str, Any]) -> Dict[str, Any]:
    """保守校对：默认只出预览；write=true 时按「行号+原文匹配」双校验保守替换文本（不动时间戳），P0 锁定拒绝写。"""
    body = body if isinstance(body, dict) else {}
    import lyrics as lyr
    import lyric_auto_prod as lap_prod
    import assistant_api as aa

    key = str(body.get('key') or '').strip()[:80]
    if not key:
        return {'ok': False, 'error': 'missing_key', 'written': False}
    max_lines = body.get('max_lines')
    try:
        max_lines = int(max_lines) if max_lines not in (None, '') else 40
    except Exception:
        max_lines = 40
    max_lines = max(1, min(60, max_lines))
    write_flag = bool(body.get('write') if body.get('write') is not None else body.get('apply'))
    req_provider = str(body.get('provider') or '').strip()[:60]

    cur = lyr._read_cache(key)
    if not isinstance(cur, dict) or not isinstance(cur.get('lines'), list) or not cur.get('lines'):
        return {'ok': False, 'key': key, 'error': 'no_lyric_cache', 'written': False,
                'hint': '本地缓存暂无该曲歌词（lyrics/%s.json 为空或不存在），无法校对' % key}
    raw_lines = list(cur.get('lines') or [])
    locked, lpath, lmsg = lap_prod._is_p0_locked(cur)
    if locked and write_flag:
        return {'ok': True, 'key': key, 'locked': True, 'written': False, 'preview_only': True,
                'provider': req_provider or 'auto', 'path_id': lpath, 'lines_checked': 0,
                'message': lmsg + '；如需仅查看校对建议请使用 write=false',
                'note': 'P0 锁定曲目未调用 LLM、未写缓存。'}

    # 解析模型：_resolve_pid 内部会同步 custom_*，显式 provider 不可用时返回 perr 而绝不偷换其它模型
    pid, perr, _st = aa._resolve_pid(req_provider or None, ensure_local=True)
    if perr or not pid:
        return {'ok': False, 'key': key, 'provider': pid or (req_provider or 'auto'), 'error': (perr or 'provider_unavailable').split(':')[0],
                'detail': perr or 'provider_unavailable', 'written': False,
                'hint': '指定模型不可用时不偷换其它模型；可换 provider 或先 load_local_model'}

    # 保留原始行下标（不跳过空行），确保模型返回的 1-based 行号精确对应 raw_lines[line-1]
    slice_lines = raw_lines[:max_lines]
    texts = [_line_text(x)[:120] for x in slice_lines]
    title = _censor_short(cur.get('song_name') or cur.get('match') or cur.get('title') or key, 60)
    numbered = '\n'.join('%d. %s' % (i + 1, t) for i, t in enumerate(texts))
    messages = [
        {'role': 'system', 'content': aa.PROOFREAD_SYS},
        {'role': 'user', 'content': '歌名：%s\n歌词前 %d 行（行号 N 严格对应原始第 N 行，不得错位；空行也占行号）：\n%s' % (title, len(texts), numbered)},
    ]
    r = aa._call_llm(pid, messages, max_tokens=700, temperature=0.1)
    if not r.get('ok'):
        return {'ok': False, 'key': key, 'provider': pid, 'requested_provider': req_provider or 'auto',
                'error': 'proofread_llm_failed', 'detail': r.get('error'), 'written': False,
                'usage': r.get('usage') or {}, 'elapsed_sec': r.get('elapsed_sec')}
    content = str(r.get('content') or '')
    obj = aa._extract_json(content)
    issues: List[Dict[str, Any]] = []
    summary = ''
    parsed = isinstance(obj, dict)
    if parsed:
        summary = str(obj.get('summary') or '')[:200]
        for it in (obj.get('issues') or [])[:12]:
            if not isinstance(it, dict):
                continue
            try:
                ln = int(it.get('line'))
            except Exception:
                ln = 0
            issues.append({
                'line': ln,
                'type': str(it.get('type') or 'other')[:16],
                'before': str(it.get('before') if it.get('before') is not None else '')[:120],
                'after': str(it.get('after') if it.get('after') is not None else '')[:120],
                'note': str(it.get('note') or '')[:80],
            })
    else:
        summary = content[:200]

    out = {
        'ok': True, 'key': key, 'provider': pid, 'requested_provider': req_provider or 'auto',
        'model': r.get('model'), 'usage': r.get('usage') or {}, 'elapsed_sec': r.get('elapsed_sec'),
        'summary': summary, 'parsed': parsed, 'lines_checked': len(texts),
        'issues': issues, 'issues_count': len(issues),
        'preview_only': True, 'written': False, 'applied_count': 0,
        'locked': bool(locked),
    }
    if not write_flag:
        out['note'] = '仅预览未写缓存（preview_only=true, written=false）；要应用需传 write=true 且服务端开启写权限，固化/手动对轴曲目受 P0 保护。'
        return out
    if locked:
        out.update({'locked': True, 'path_id': lpath, 'message': lmsg, 'write_skipped_reason': 'p0_locked'})
        return out
    if not issues:
        out['note'] = '模型未给出需修改的 issues，未改动缓存。'
        return out

    # 写前再次读取最新缓存并复检锁与长度，避免模型推理期间用户固化了歌词
    cur_now = lyr._read_cache(key)
    lk_now, lp_now, lm_now = lap_prod._is_p0_locked(cur_now)
    if lk_now:
        out.update({'ok': True, 'locked': True, 'path_id': lp_now, 'message': lm_now, 'write_skipped_reason': 'p0_locked_during_llm'})
        return out
    if not isinstance(cur_now, dict) or not isinstance(cur_now.get('lines'), list):
        out.update({'ok': False, 'error': 'cache_changed_during_llm', 'write_skipped_reason': 'cache_missing'})
        return out
    cur_lines_now = list(cur_now.get('lines') or [])
    new_lines = [list(x) if isinstance(x, (list, tuple)) else (dict(x) if isinstance(x, dict) else x) for x in cur_lines_now]
    # 只允许改模型看过的前 max_lines 行；按行号从大到小应用，删除行不影响前面行号
    todo = sorted([x for x in issues if 1 <= int(x['line']) <= min(len(texts), len(cur_lines_now))],
                  key=lambda d: int(d['line']), reverse=True)
    seen_idx = set()
    applied, skipped = [], []
    for iss in todo:
        ln = int(iss['line'])
        idx = ln - 1
        if idx in seen_idx:
            skipped.append({'line': ln, 'reason': 'duplicate_line_issue'})
            continue
        cur_txt = _line_text(new_lines[idx])
        before_cmp = _cmp_norm(iss.get('before') or '')
        cur_cmp = _cmp_norm(cur_txt)
        # before 非空必须与当前原文一致（忽略空白差异）；before 空仅允许当前行本身为空或删除署名类明确匹配
        if before_cmp:
            if before_cmp != cur_cmp:
                skipped.append({'line': ln, 'reason': 'before_mismatch', 'before': iss['before'][:40], 'actual': cur_txt[:40]})
                continue
        elif cur_cmp and iss.get('type') not in ('credit', 'empty', 'duplicate'):
            skipped.append({'line': ln, 'reason': 'before_missing_not_safe'})
            continue
        after = str(iss.get('after') or '').strip()
        orig = new_lines[idx]
        if after == '':
            new_lines.pop(idx)
            applied.append({'line': ln, 'type': iss['type'], 'action': 'delete', 'before': cur_txt[:60]})
        else:
            if len(after) > 150:
                skipped.append({'line': ln, 'reason': 'after_too_long'})
                continue
            if isinstance(orig, (list, tuple)) and len(orig) >= 2:
                repl: Any = list(orig)
                repl[1] = after
            elif isinstance(orig, dict):
                repl = dict(orig)
                repl['text'] = after
            else:
                repl = after
            new_lines[idx] = repl
            applied.append({'line': ln, 'type': iss['type'], 'action': 'replace', 'before': cur_txt[:60], 'after': after[:60]})
        seen_idx.add(idx)

    if applied:
        # 应用顺序是从大到小，但记录列表保持行号升序更易读
        applied.sort(key=lambda d: d['line'])
        data_new = copy.deepcopy(cur_now)
        data_new['lines'] = new_lines
        data_new['proofread_provider'] = pid
        data_new.pop('_task_gen', None)
        exp_texts = [_line_text(x) for x in new_lines]
        ok_w, why_w = _write_cache_verified(key, data_new, exp_texts)
        if not ok_w:
            out.update({'ok': False, 'written': False, 'preview_only': True, 'applied_count': 0,
                        'error': 'proofread_write_failed', 'detail': why_w, 'applied_preview': applied[:12],
                        'skipped': skipped[:12]})
            return out
        out.update({'written': True, 'preview_only': False, 'applied_count': len(applied),
                    'applied': applied[:20], 'skipped': skipped[:20],
                    'n_lines_after': len(new_lines),
                    'note': '已将 %d 条通过原文匹配的校对修改写入缓存（未改动保留行的时间戳，已读回核对）；跳过 %d 条不匹配建议。' % (len(applied), len(skipped))})
    else:
        out.update({'written': False, 'preview_only': True, 'applied_count': 0, 'applied': [],
                    'skipped': skipped[:20],
                    'note': '所有建议均未通过原文/安全校验，未修改缓存。'})
    return out


def _censor_short(s: Any, n: int) -> str:
    t = str(s or '')[:n]
    t = re.sub(r'sk-[A-Za-z0-9_\-]{8,}', '[key已脱敏]', t)
    return t


def model_action(body: Dict[str, Any]) -> Dict[str, Any]:
    """本地/在线模型动作（支持 deploy/undeploy/test/ensure）。已在监听端口的本地模型 deploy/ensure 直接报 already_running，绝不重复拉起。"""
    body = body if isinstance(body, dict) else {}
    mid = str(body.get('id') or body.get('model_id') or '').strip()[:60]
    action = str(body.get('action') or 'ensure').strip().lower()
    if action not in ('deploy', 'undeploy', 'test', 'ensure'):
        return {'ok': False, 'error': 'invalid_action', 'id': mid, 'allowed': ['deploy', 'undeploy', 'test', 'ensure']}
    if not mid:
        return {'ok': False, 'error': 'missing_id'}
    import lyric_llm_router as llr
    llr.sync_profiles()
    info = llr.provider_info(mid)
    if not info:
        return {'ok': False, 'error': 'unknown_model', 'id': mid}
    if info.get('kind') == 'local':
        lport = int(info.get('local_port') or 0)
        if lport and _tcp_open('127.0.0.1', lport, 0.3) and action in ('deploy', 'ensure'):
            return {
                'ok': True, 'id': mid, 'action': action, 'already_running': True,
                'running': True, 'port': lport,
                'note': '本地模型服务已在运行（端口 %d 监听中），无需重复启动任何进程' % lport,
            }
    import ai_ability_api as ab
    r = ab.model_action(mid, action)
    r = r if isinstance(r, dict) else {'ok': False, 'error': 'bad_return'}
    out = dict(r)
    out.setdefault('id', mid)
    out.setdefault('action', action)
    out['provider_kind'] = info.get('kind')
    # 外部托管网关（如 8091 Qwen4-35B，由 ai_ctl.py 管理）：白名单拒绝自管时，若官方 start_hint 指向存在的 py 脚本，按官方脚本后台拉起（仅 ensure）
    if action == 'ensure' and not out.get('ok') and out.get('manual_required') and info.get('kind') == 'local':
        try:
            import llm_lyric_bridge as _br2, shlex, subprocess as _sp, sys as _sys, shutil as _sh
            _hint = str(((_br2.PROFILES or {}).get(mid) or {}).get('start_hint') or '').strip()
            _parts = shlex.split(_hint) if _hint else []
            if len(_parts) == 3 and _parts[2] == 'start' and os.path.isfile(_parts[1]):
                _py = _sh.which('python') or _sys.executable
                _flags = getattr(_sp, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(_sp, 'DETACHED_PROCESS', 0)
                _sp.Popen([_py, _parts[1], 'start'], cwd=os.path.dirname(_parts[1]), close_fds=True, creationflags=_flags)
                out['ok'] = True
                out['started_via_hint'] = True
                out['note'] = '已调用官方启动脚本（%s），35B 等大模型加载约需 30~120 秒，请稍后查看运行状态' % _parts[1]
        except Exception as _he:
            out['hint_start_error'] = str(_he)[:120]
    if info.get('kind') == 'local':
        lport = int(info.get('local_port') or 0)
        out['port_open_after'] = bool(lport and _tcp_open('127.0.0.1', lport, 0.3))
    # 确保不回传任何密钥字段
    out.pop('api_key', None)
    out.pop('key', None) if out.get('key') != mid else None
    return out
