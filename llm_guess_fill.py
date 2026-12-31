# -*- coding: utf-8 -*-
"""llm_guess_fill.py —— 大模型猜词补句（W93-B 任务 1）。

用途
----
很多歌在线源找不到原歌词，或改编歌的原词本身就是错的。本模块在「无可靠原词可用」时，
让大模型依据：ASR 原始转写（含时间戳）+ 读音 + 上下文语义 + 曲目信息（标题/UP/简介/tags）
+ 已知部分原词/候选原词，自己“猜”出读音近似且语义连贯的歌词行，每行带时间轴与置信度。
宁补勿缺：补错的句可人工修正，缺句则时间轴都填不进去。

安全与纪律
----------
- 只读预览：**绝不写 lyrics/ 用户歌词缓存**；结果标 ``ephemeral=True`` / ``needs_review=True``，
  由上层（手动生成优先级流程）以未固化新结果展示，只有用户显式点「固化」才落盘。
- 隐私：默认只允许本地模型（1B 档）；显式指定在线 provider 时还需 ``allow_online=True``
  （否则拒绝——避免把用户歌单/ASR 内容外传）。
- GPU 纪律：模块级串行锁，一次只跑一个推理任务；默认 ``local_minicpm5_1b_q4``（1B 档，
  端口 18206，须服务已在监听；本模块**不启动/不重启任何服务**）。
- 纯音乐保护：强纯音乐证据（``lyrics._instrumental_evidence``）一律零行，绝不硬猜。

配置（``llm_guess_fill.json``，env ``BM_GUESS_FILL_CFG`` 可覆盖路径）
--------------------------------------------------------------------
mode: 'off'（全关）| 'auto_no_orig'（默认，仅无可靠原词场景）| 'on'（全场景，配合 scenarios 细分）
scenarios: 分场景开关（默认见 SCENARIO_DEFAULTS；on 模式下未列出的场景默认 False 除非 manual_request）
provider: '' = 默认 local_minicpm5_1b_q4；显式写在线 id 需 allow_online=True
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

GUESS_FILL_VERSION = 'w93b.1'

# 分场景开关默认值：默认只在「无原词可用」类场景启用，避免污染有可靠原词的歌
SCENARIO_DEFAULTS: Dict[str, bool] = {
    'no_orig': True,           # 单曲多源（CC/平台 LRC/候选池）均未找到可靠原词
    'asr_only': True,          # 只有本机 ASR 粗稿可用（无任何原词候选）
    'manual_request': True,    # 用户在 UI 手动点「猜词补句/生成」（manual_generate 路径）
    'cover_adapted': False,    # 改编/翻唱/Live 填词版（原词存在但版本不符）
    'mashup': False,           # 短/中多首混剪
    'medley_segment': False,   # 剪辑型串烧段
    'long_mix_segment': False, # 长混剪段（逐段原词缺失时）
}

CFG_DEFAULT: Dict[str, Any] = {
    'mode': 'auto_no_orig',
    'scenarios': {},
    'provider': '',
    'allow_online': False,
    'max_tokens': 1800,
    'temperature': 0.2,
    'timeout_sec': 120.0,
    'min_asr_lines': 4,
    'max_asr_lines_in_prompt': 80,
    'min_line_conf': 0.25,
}

_DEFAULT_PROVIDER = 'local_minicpm5_1b_q4'

_GUESS_LOCK = threading.Lock()  # 串行推理锁：一次只跑一个推理任务
_CFG_CACHE: Dict[str, Any] = {'path': '', 'mtime': -1.0, 'cfg': None}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def cfg_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.environ.get('BM_GUESS_FILL_CFG') or os.path.join(here, 'llm_guess_fill.json')


def load_cfg() -> Dict[str, Any]:
    p = cfg_path()
    try:
        st = os.stat(p)
        if (_CFG_CACHE.get('path') == p and _CFG_CACHE.get('mtime') == st.st_mtime
                and _CFG_CACHE.get('cfg') is not None):
            return dict(_CFG_CACHE['cfg'])
    except Exception:
        pass
    cfg = dict(CFG_DEFAULT)
    cfg['scenarios'] = dict(SCENARIO_DEFAULTS)
    try:
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict):
            for k, v in d.items():
                if k == 'scenarios' and isinstance(v, dict):
                    cfg['scenarios'].update({str(a): bool(b) for a, b in v.items()})
                elif k in CFG_DEFAULT:
                    cfg[k] = v
    except Exception:
        pass
    try:
        _CFG_CACHE.update({'path': p, 'mtime': os.stat(p).st_mtime if os.path.isfile(p) else -1.0,
                           'cfg': dict(cfg)})
    except Exception:
        pass
    return cfg


def save_cfg(cfg: Dict[str, Any]) -> bool:
    p = cfg_path()
    try:
        d = dict(CFG_DEFAULT)
        d.update({k: v for k, v in (cfg or {}).items() if k in CFG_DEFAULT})
        d['scenarios'] = dict(SCENARIO_DEFAULTS)
        d['scenarios'].update({str(a): bool(b) for a, b in ((cfg or {}).get('scenarios') or {}).items()})
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
        _CFG_CACHE.update({'path': p, 'mtime': os.stat(p).st_mtime, 'cfg': d})
        return True
    except Exception:
        return False


def allowed(scenario: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    """某场景当前是否允许 LLM 猜词。mode='off' 一律 False；'auto_no_orig' 只认 no_orig/asr_only/
    manual_request；'on' 认全部场景开关（默认关闭，显式打开才允许）。"""
    cfg = cfg or load_cfg()
    mode = str(cfg.get('mode') or 'auto_no_orig')
    if mode == 'off':
        return False
    sc = str(scenario or 'no_orig')
    if mode == 'auto_no_orig':
        if sc in ('no_orig', 'asr_only', 'manual_request'):
            return bool((cfg.get('scenarios') or {}).get(sc, SCENARIO_DEFAULTS.get(sc, True)))
        return bool((cfg.get('scenarios') or {}).get(sc, False))
    # mode == 'on'
    return bool((cfg.get('scenarios') or {}).get(sc, SCENARIO_DEFAULTS.get(sc, False)))


# ---------------------------------------------------------------------------
# 场景判定
# ---------------------------------------------------------------------------

_COVER_MARK_RE = re.compile(r'(live|翻唱|改编|重编|填词|remix|cover\s*ver|cover版|改词|粤语词|国语词|rewritten)', re.I)


def detect_scenario(item: Dict[str, Any], res: Optional[Dict[str, Any]] = None,
                    cur: Optional[Dict[str, Any]] = None,
                    branch: str = '') -> str:
    """判定当前曲目/结果属于哪个猜词场景（返回 '' 表示不需要猜词）。纯音乐优先返回 'instrumental'。"""
    try:
        import lyrics as lyr
        it_i, _ev_s, _ev_w = lyr._instrumental_evidence(item, cur if isinstance(cur, dict) else None)
        if it_i:
            return 'instrumental'
        # 缓存 ASR 无持续人声证据（仅幻听模板）同样视为纯音乐场景
        _nv, _nvw = lyr._asr_cached_vocal_evidence(item)
        if _nv is True:
            return 'instrumental'
    except Exception:
        pass
    if branch in ('mashup', 'medley', 'long_mix'):
        return {'mashup': 'mashup', 'medley': 'medley_segment', 'long_mix': 'long_mix_segment'}[branch]
    ttl = str((item or {}).get('title') or '')
    match_s = str((cur or {}).get('match') or (res or {}).get('match') or '')
    src_s = str((cur or {}).get('source') or '')
    has_lines = bool(isinstance(cur, dict) and cur.get('lines'))
    res_lines = bool(isinstance(res, dict) and res.get('lines'))
    # 已有固化/可靠缓存且正常结果 → 不猜
    if isinstance(cur, dict) and (cur.get('confirmed_by_user') or cur.get('manual_aligned')) and has_lines:
        return ''
    if res is not None and res.get('ok') and res_lines:
        # 管线出了可用结果：仅当疑似改编/翻唱错配时才可能进入 cover_adapted（默认关）
        if _COVER_MARK_RE.search(ttl) or _COVER_MARK_RE.search(match_s):
            return 'cover_adapted'
        return ''
    if isinstance(cur, dict) and (cur.get('lyrics_unreliable') or cur.get('meme_unreliable')):
        return 'no_orig'
    if _COVER_MARK_RE.search(ttl) or _COVER_MARK_RE.search(match_s):
        return 'cover_adapted'
    if src_s in ('bgm_rhythm_lyric',):
        return ''
    return 'no_orig'


def result_is_poor(res: Any) -> bool:
    """管线结果是否“差到值得猜词补句”：失败 / 零行 / 明确 P0_none。"""
    if not isinstance(res, dict):
        return True
    if res.get('instrumental'):
        return False
    lines = res.get('lines')
    if not isinstance(lines, list) or len(lines) < 3:
        return True
    return bool(str(res.get('path_id') or '') == 'P0_none' and not lines)


# ---------------------------------------------------------------------------
# 上下文收集与 prompt
# ---------------------------------------------------------------------------

def _line_time(x: Any) -> float:
    if isinstance(x, (list, tuple)) and x:
        try:
            return float(x[0] or 0.0)
        except Exception:
            return 0.0
    if isinstance(x, dict):
        try:
            return float(x.get('t', x.get('time', x.get('start', 0.0))) or 0.0)
        except Exception:
            return 0.0
    return 0.0


def _line_text(x: Any) -> str:
    if isinstance(x, (list, tuple)) and len(x) >= 2:
        return str(x[1] or '').strip()
    if isinstance(x, dict):
        return str(x.get('text') or x.get('line') or '').strip()
    return str(x or '').strip()


def _norm_cmp(s: Any) -> str:
    return re.sub(r'[^0-9A-Za-z一-鿿぀-ヿ가-힣]', '', str(s or '')).lower()


def collect_context(item: Dict[str, Any], asr_lines: Optional[Sequence[Any]] = None,
                    known_lines: Optional[Sequence[Any]] = None,
                    cand_lines: Optional[Sequence[Any]] = None,
                    cand_name: str = '') -> Dict[str, Any]:
    """汇总猜词输入：ASR 原始转写 + 曲目信息 + 已知原词/候选（全部原样传入，不改写）。"""
    import lyrics as lyr
    it = item if isinstance(item, dict) else {}
    key = str(it.get('key') or it.get('bvid') or '').strip()
    asr, asr_tag = [], ''
    if isinstance(asr_lines, list) and asr_lines:
        asr = [[_line_time(x), _line_text(x)] for x in asr_lines]
        asr_tag = 'provided'
    else:
        try:
            ls, tg = lyr._asr_cached_lines(it)
            if isinstance(ls, list) and ls:
                asr = [[_line_time(x), _line_text(x)] for x in ls]
                asr_tag = 'cache:%s' % (tg or 'asr')
        except Exception:
            pass
    # 滤掉署名/幻听模板行，但保留时间轴原值（猜词输入=ASR 原始转写）
    clean_asr = []
    for t, tx in asr:
        tx = tx.strip()
        if not tx:
            continue
        try:
            if lyr._is_credit_line(tx):
                continue
        except Exception:
            pass
        try:
            if hasattr(lyr, '_is_stock_asr_line') and lyr._is_stock_asr_line(tx):
                continue
        except Exception:
            pass
        if len(_norm_cmp(tx)) < 1:
            continue
        clean_asr.append([round(float(t or 0.0), 2), tx])
    clean_asr.sort(key=lambda r: r[0])
    dur = 0.0
    try:
        dur = float(it.get('page_duration') or it.get('duration') or 0.0)
    except Exception:
        dur = 0.0
    return {
        'key': key,
        'title': str(it.get('title') or it.get('part') or ''),
        'part': str(it.get('part') or ''),
        'upper': str(it.get('upper') or it.get('author') or it.get('owner') or ''),
        'desc': str(it.get('desc') or it.get('description') or '')[:400],
        'tags': str(it.get('tags') or it.get('tname') or '')[:120],
        'duration': dur,
        'asr_lines': clean_asr,
        'asr_tag': asr_tag,
        'known_lines': [[_line_time(x), _line_text(x)] for x in (known_lines or []) if _line_text(x)],
        'cand_lines': [[_line_time(x), _line_text(x)] for x in (cand_lines or []) if _line_text(x)],
        'cand_name': str(cand_name or ''),
    }


def _build_prompt(ctx: Dict[str, Any], cfg: Dict[str, Any]) -> List[Dict[str, str]]:
    max_asr = int(cfg.get('max_asr_lines_in_prompt') or 80)
    asr = ctx['asr_lines'][:max_asr]
    sys_p = (
        '你是歌词整理助手。任务：把语音识别(ASR)的粗糙转写整理成一份连贯的歌词。'
        '要求：1) 尽量保留每句 ASR 的时间；2) 依据读音(谐音/空耳)和上下文语义，把识别错、'
        '识别乱的句子改写成读音近似、语义符合歌曲主题的歌词；3) 没被识别到但明显存在的句子，'
        '按上下文与已知歌词补写（宁补勿缺，时间取前后句之间）；4) 不确定的行给低置信度 conf(0~1)；'
        '5) 绝不输出制作名单/署名行；6) 若 ASR 里几乎没有真实演唱内容（纯音乐），输出空数组。'
        '只输出 JSON：{"lines":[{"t":秒数,"text":"歌词","conf":0到1}]}'
    )
    parts = ['曲目：%s' % (ctx.get('title') or '（无标题）')]
    if ctx.get('part'):
        parts.append('分P：%s' % ctx['part'])
    if ctx.get('upper'):
        parts.append('UP主：%s' % ctx['upper'])
    if ctx.get('tags'):
        parts.append('标签：%s' % ctx['tags'])
    if ctx.get('desc'):
        parts.append('简介：%s' % ctx['desc'])
    if ctx.get('duration'):
        parts.append('时长：%.0f 秒' % float(ctx['duration']))
    if ctx.get('known_lines'):
        kl = ['%.1f %s' % (t, tx) for t, tx in ctx['known_lines'][:60]]
        parts.append('已知部分原词（可信，优先沿用/衔接）：\n' + '\n'.join(kl))
    if ctx.get('cand_lines'):
        cl = ['%s' % tx for t, tx in ctx['cand_lines'][:60]]
        parts.append(('候选原词《%s》（可能版本不符，仅参考主题与用词）：\n' % (ctx.get('cand_name') or '')) + '\n'.join(cl))
    al = ['%.2f %s' % (t, tx) for t, tx in asr]
    parts.append('ASR 原始转写（时间 文本）：\n' + '\n'.join(al))
    return [
        {'role': 'system', 'content': sys_p},
        {'role': 'user', 'content': '\n'.join(parts)},
    ]


# ---------------------------------------------------------------------------
# LLM 调用与解析
# ---------------------------------------------------------------------------

def _resolve_provider(cfg: Dict[str, Any]) -> Tuple[str, str, str, str]:
    """返回 (provider_id, base_url, model, api_key)。只允许本地；在线需 allow_online=True。"""
    import llm_lyric_bridge as br
    pid = str(cfg.get('provider') or '').strip() or _DEFAULT_PROVIDER
    prof = br.PROFILES.get(pid)
    if not isinstance(prof, dict):
        raise ValueError('未知 provider: %s' % pid[:40])
    kind = str(prof.get('kind') or 'local')
    if kind != 'local':
        if not bool(cfg.get('allow_online')):
            raise ValueError('隐私保护：默认仅允许本地模型猜词（在线需 allow_online=true 且明确指定 provider）')
        key, _src = br._resolve_key(prof)
        if not key:
            raise ValueError('该在线模型未配置 Key')
        return pid, str(prof.get('base_url')), str(prof.get('model') or 'local'), key
    port = int(prof.get('local_port') or 0)
    if not port or not br._port_open('127.0.0.1', port):
        raise ValueError('本地模型 %s 未在监听（127.0.0.1:%d）；本模块不启动服务，请先在「AI 能力」面板加载' % (pid, port))
    return pid, str(prof.get('base_url')), str(prof.get('model') or 'local'), ''


def _call_llm(messages: List[Dict[str, str]], cfg: Dict[str, Any]) -> str:
    pid, base_url, model, api_key = _resolve_provider(cfg)
    mods = None
    try:
        import llm_lyric_bridge as br
        mods = br._ensure_skill_modules()
    except Exception as e:
        raise RuntimeError('Skill 依赖未就绪: %s' % str(e)[:80])
    llm = mods.get('llm')
    if llm is None or not hasattr(llm, 'call_chat'):
        raise RuntimeError('llm_fill_align.call_chat 不可用')
    txt = llm.call_chat(
        base_url, model, messages, api_key=api_key,
        max_tokens=int(cfg.get('max_tokens') or 1800),
        temperature=float(cfg.get('temperature') or 0.2),
        timeout=float(cfg.get('timeout_sec') or 120.0),
    )
    if isinstance(txt, (tuple, list)) and txt:
        txt = txt[0]  # llm_fill_align.call_chat 返回 (content, metrics)
    return str(txt or '')


_JSON_BLOCK_RE = re.compile(r'\{[\s\S]*\}')


def _strip_think(txt: str) -> str:
    t = re.sub(r'<think>[\s\S]*?</think>', '', str(txt or ''), flags=re.I)
    t = re.sub(r'^\s*```(?:json)?\s*', '', t, flags=re.M)
    t = re.sub(r'```\s*$', '', t)
    return t.strip()


def _repair_truncated_json(t: str) -> str:
    """截断 JSON 修复：补齐缺失的引号/括号到最近的完整行。"""
    t = t.strip()
    # 去掉最后一个不完整的 "..." 片段后补括号
    if t.count('{') > t.count('}'):
        # 截到最后一个完整对象
        last = t.rfind('}')
        if last > 0:
            t = t[:last + 1]
        # 补齐数组和对象收尾
        if t.count('[') > t.count(']'):
            t = t + ']'
        if t.count('{') > t.count('}'):
            t = t + '}'
    return t


def _parse_llm_lines(raw: str) -> List[Dict[str, Any]]:
    t = _strip_think(raw)
    m = _JSON_BLOCK_RE.search(t)
    if not m:
        # 输出被 max_tokens 截断（无收尾 }）→ 从首个 { 开始修复
        i = t.find('{')
        if i < 0:
            return []
        t_cand = t[i:]
    else:
        t_cand = m.group(0)
    for cand in (t_cand, _repair_truncated_json(t_cand), re.sub(r',\s*([}\]])', r'\1', _repair_truncated_json(t_cand))):
        try:
            d = json.loads(cand)
            rows = d.get('lines') if isinstance(d, dict) else None
            if isinstance(rows, list):
                out = []
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    try:
                        tt = float(r.get('t', r.get('time', 0.0)) or 0.0)
                    except Exception:
                        continue
                    tx = str(r.get('text') or r.get('line') or '').strip()
                    if not tx:
                        continue
                    try:
                        cf = float(r.get('conf', r.get('confidence', 0.5)))
                    except Exception:
                        cf = 0.5
                    out.append({'t': tt, 'text': tx[:200], 'conf': max(0.0, min(1.0, cf))})
                if out:
                    return out
        except Exception:
            continue
    return []
    rows = d.get('lines') if isinstance(d, dict) else None
    out = []
    for r in (rows or []) if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        try:
            tt = float(r.get('t', r.get('time', 0.0)) or 0.0)
        except Exception:
            continue
        tx = str(r.get('text') or r.get('line') or '').strip()
        if not tx:
            continue
        try:
            cf = float(r.get('conf', r.get('confidence', 0.5)))
        except Exception:
            cf = 0.5
        out.append({'t': tt, 'text': tx[:200], 'conf': max(0.0, min(1.0, cf))})
    return out


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def guess_fill(item: Dict[str, Any], asr_lines: Optional[Sequence[Any]] = None,
               known_lines: Optional[Sequence[Any]] = None,
               cand_lines: Optional[Sequence[Any]] = None, cand_name: str = '',
               scenario: str = '', branch: str = '', provider: str = '',
               write: bool = False, cfg: Optional[Dict[str, Any]] = None,
               cur_cache: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """大模型猜词补句主入口。返回只读预览结果；write 参数仅为兼容签名，**恒不写歌词缓存**。"""
    import lyrics as lyr
    t0 = time.time()
    it = item if isinstance(item, dict) else {}
    key = str(it.get('key') or it.get('bvid') or '').strip()
    cfg = dict(cfg) if isinstance(cfg, dict) else load_cfg()
    if provider:
        cfg['provider'] = str(provider)
    sc = str(scenario or '').strip() or detect_scenario(it, cur=cur_cache, branch=branch)
    out: Dict[str, Any] = {'ok': False, 'key': key, 'source': 'llm_guess_fill',
                           'guess_fill': True, 'version': GUESS_FILL_VERSION,
                           'scenario': sc, 'ephemeral': True, 'needs_review': True,
                           'written': False, 'lines': [], 'line_meta': []}
    if sc == 'instrumental':
        out.update({'ok': True, 'instrumental': True, 'lines': [],
                    'message': '强纯音乐证据：不进行 LLM 猜词（零行）',
                    'elapsed_sec': round(time.time() - t0, 2)})
        return out
    # 纯音乐守卫（第二道）：缓存 ASR 无持续人声证据（仅幻听模板）→ 零行，绝不硬猜
    try:
        _no_vocal, _nv_why = lyr._asr_cached_vocal_evidence(it)
        if _no_vocal is True:
            out.update({'ok': True, 'instrumental': True, 'lines': [],
                        'message': 'ASR 人声证据判定无持续演唱（%s）：不进行 LLM 猜词（零行）' % str(_nv_why)[:60],
                        'elapsed_sec': round(time.time() - t0, 2)})
            return out
    except Exception:
        pass
    if not allowed(sc, cfg):
        out.update({'error': 'guess_fill_disabled', 'error_code': 'scenario_not_allowed',
                    'message': '场景 %s 未启用 LLM 猜词（mode=%s）' % (sc, cfg.get('mode')),
                    'elapsed_sec': round(time.time() - t0, 2)})
        return out
    ctx = collect_context(it, asr_lines=asr_lines, known_lines=known_lines,
                          cand_lines=cand_lines, cand_name=cand_name)
    if len(ctx['asr_lines']) < int(cfg.get('min_asr_lines') or 4):
        out.update({'error': 'no_asr', 'error_code': 'no_asr',
                    'message': '本机无可用 ASR 粗稿（<%d 行），无法猜词' % int(cfg.get('min_asr_lines') or 4),
                    'elapsed_sec': round(time.time() - t0, 2)})
        return out
    if len(_norm_cmp(''.join(tx for _t, tx in ctx['asr_lines']))) < 12:
        out.update({'ok': True, 'instrumental': True, 'lines': [],
                    'message': 'ASR 实唱内容过少，按纯音乐处理（零行）',
                    'elapsed_sec': round(time.time() - t0, 2)})
        return out
    msgs = _build_prompt(ctx, cfg)
    with _GUESS_LOCK:  # 串行推理：一次只跑一个任务
        try:
            raw = _call_llm(msgs, cfg)
        except Exception as e:
            out.update({'error': 'llm_error', 'error_code': 'llm_error',
                        'message': 'LLM 调用失败：%s' % str(e)[:140],
                        'elapsed_sec': round(time.time() - t0, 2)})
            return out
    rows = _parse_llm_lines(raw)
    if not rows:
        out.update({'error': 'no_output', 'error_code': 'parse_failed',
                    'message': '模型未产出可解析歌词 JSON',
                    'raw_head': _strip_think(raw)[:200], 'elapsed_sec': round(time.time() - t0, 2)})
        return out
    dur = float(ctx.get('duration') or 0.0)
    cap = (dur - 0.5) if dur and dur > 10 else max(10.0, rows[-1]['t'] + 2.0)
    asr_norms = [_norm_cmp(tx) for _t, tx in ctx['asr_lines']]
    lines: List[List[Any]] = []
    meta: List[Dict[str, Any]] = []
    last_t = -1e9
    last_txt = ''
    same_run = 0
    for r in sorted(rows, key=lambda x: x['t']):
        t = max(0.0, min(cap, r['t']))
        tx = str(r['text'] or '').strip()
        if not tx:
            continue
        try:
            if lyr._is_credit_line(tx):
                continue
        except Exception:
            pass
        try:
            if hasattr(lyr, '_is_stock_asr_line') and lyr._is_stock_asr_line(tx):
                continue
        except Exception:
            pass
        if len(_norm_cmp(tx)) < 2:  # 单字符/无实义行（如模型复述 ASR 幻听碎片）
            continue
        _nt0 = _norm_cmp(tx)
        if _nt0.isascii() and len(_nt0) < 5:  # 英文碎片（The/Oh/Thank you 等幻听复述）不足成句
            continue
        # 幻听复述去重：同一文本连续超过 2 次只保留前 2 次（如 “The The The…”）
        if tx == last_txt:
            same_run += 1
            if same_run > 2:
                continue
        else:
            same_run = 0
            last_txt = tx
        if t < last_t:
            t = last_t
        last_t = t
        nt = _norm_cmp(tx)
        best_sim = 0.0
        if nt and asr_norms:
            for an in asr_norms:
                if not an:
                    continue
                if nt in an or (len(nt) >= 4 and nt in an):
                    best_sim = 1.0
                    break
                best_sim = max(best_sim, difflib.SequenceMatcher(None, nt, an, autojunk=False).ratio())
        conf = float(r['conf'])
        guessed = best_sim < 0.35
        if guessed:
            conf = min(conf, 0.5)
        conf = round(max(0.05, min(1.0, conf)), 2)
        if conf < float(cfg.get('min_line_conf') or 0.25) and not guessed:
            continue
        lines.append([round(t, 2), tx])
        meta.append({'t': round(t, 2), 'text': tx, 'conf': conf,
                     'guessed': bool(guessed), 'asr_sim': round(best_sim, 3)})
    n_guessed = sum(1 for m in meta if m.get('guessed'))
    if len(meta) < 2:
        out.update({'error': 'too_few_lines', 'error_code': 'too_few_lines',
                    'message': '模型输出有效歌词行过少（%d 行）' % len(meta),
                    'elapsed_sec': round(time.time() - t0, 2)})
        return out
    out.update({
        'ok': True,
        'lines': lines,
        'line_meta': meta,
        'lines_count': len(lines),
        'provider': str(cfg.get('provider') or _DEFAULT_PROVIDER),
        'scenario': sc,
        'stats': {
            'n_lines': len(lines), 'n_guessed': n_guessed, 'n_anchored': len(lines) - n_guessed,
            'guessed_ratio': round(n_guessed / max(1, len(lines)), 3),
            'asr_span': [ctx['asr_lines'][0][0], ctx['asr_lines'][-1][0]] if ctx['asr_lines'] else [],
            'asr_n': len(ctx['asr_lines']),
            'mean_conf': round(sum(m['conf'] for m in meta) / max(1, len(meta)), 3),
        },
        'message': 'LLM 猜词补句完成：%d 行（其中 %d 行为低把握补句，全部未固化，仅供预览/人工确认）'
                   % (len(lines), n_guessed),
        'elapsed_sec': round(time.time() - t0, 2),
    })
    return out


def guess_fill_for_result(item: Dict[str, Any], res: Dict[str, Any],
                          cur_cache: Optional[Dict[str, Any]] = None,
                          branch: str = '', provider: str = '',
                          manual: bool = False,
                          cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """编排器钩子：管线结果差（result_is_poor）时按配置决定是否猜词补句。

    manual=True（用户手动生成）视作 manual_request 场景强制放行（仍受 mode='off' 与纯音乐保护约束）。
    """
    cfg = dict(cfg) if isinstance(cfg, dict) else load_cfg()
    _locked = bool(isinstance(cur_cache, dict) and cur_cache.get('lines')
                   and (cur_cache.get('confirmed_by_user') or cur_cache.get('manual_aligned')))
    if _locked and not manual:
        # 自动路径：已有固化/手动对轴缓存 → 绝不猜词（防污染；猜词只走手动流程）
        return {'ok': False, 'skipped': True, 'reason': 'confirmed_cache_exists',
                'message': '已有固化歌词缓存，不自动猜词覆盖'}
    if result_is_poor(res) and cur_cache is not None and isinstance(cur_cache, dict) \
            and cur_cache.get('lines') and (cur_cache.get('lyrics_unreliable') or cur_cache.get('meme_unreliable')) \
            and not manual:
        return {'ok': False, 'skipped': True, 'reason': 'unreliable_preserved',
                'message': '宁缺勿错保护缓存，自动路径不猜词（手动入口可用 manual=True）'}
    sc = detect_scenario(item, res=res, cur=cur_cache, branch=branch) or ('manual_request' if manual else 'no_orig')
    if manual and sc in ('', 'no_orig', 'asr_only', 'cover_adapted'):
        sc = 'manual_request'
    try:
        known = list((cur_cache or {}).get('lines') or [])
    except Exception:
        known = []
    known = known if (isinstance(known, list) and len(known) < 400) else []
    return guess_fill(item, known_lines=known, scenario=sc, branch=branch,
                      provider=provider, cfg=cfg, cur_cache=cur_cache)


def cli_status() -> Dict[str, Any]:
    cfg = load_cfg()
    prov = ''
    try:
        prov, _u, _m, _k = _resolve_provider(cfg)
    except Exception as e:
        prov = 'unavailable: %s' % str(e)[:80]
    return {'version': GUESS_FILL_VERSION, 'cfg': cfg, 'provider': prov,
            'cfg_path': cfg_path()}
