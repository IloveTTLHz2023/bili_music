# -*- coding: utf-8 -*-
"""统一自动歌词生成编排器（多路径受控降级 + 打轴优先级）。

工作顺序（严格按「官方性 + 内容一致性 + 时长覆盖 + 时间轴准确」递减）：
  P0  用户固化/手动锁定保护（永不打断用户手动锁定歌词）
  P1  B站 UP 主 CC 字幕 / 平台原声字幕（同源、时间轴直接可用）           timeout=10s
  P2a 多平台官方 LRC（网易 / 酷狗 / 咪咕 / LRCLIB）横向择优 + 跨源互证   timeout=14s（并发共享预算）
  P2b 酷我官方 LRC 补充（P2a 无合格候选时）                              timeout=8s
  P3  缓存内健康词重打轴（有健康缓存文本但时间轴不可用时）                timeout=12s（零缓存模式自动跳过）
  P4  本地 ASR 转写 + 原词文本/人声逐句对齐打轴                           硬超时默认 60s（可配置），并发=1
  P5  纯本地 ASR 原声字幕兜底（无原词可配时的最后兜底，标注来源）          复用 P4 的 ASR 结果，不重复转写

每一步都检查 TaskContext 取消信号与总预算 deadline；失败/超时/取消自动进入下一步；
被取消或超时的任务绝不写歌词缓存或档案。云端 bcut 不自动阻塞主流程（默认关闭自动云转写）。
"""
import os
import re
import threading
import time

import lyric_task_manager as tm

# W56：资源感知降级阶梯（L0-L3，消费 Capability Router）+ B 站 AI 翻译轨轻量兜底（缺失/异常时全部安全降级为原管线）
try:
    import w56_degrade_policy as _w56_dp
except Exception:
    _w56_dp = None
try:
    import w56_bitran_fallback as _w56_bf
except Exception:
    _w56_bf = None


def _w56_enabled():
    try:
        return (_w56_dp is not None) and bool(_w56_dp.is_enabled())
    except Exception:
        return False


_W56_POL_MEMO = {'ts': 0.0, 'sig': None, 'pol': None}


def _w56_policy(item, allow_local_asr=None, manual=False, force_refresh=False, meta=None):
    """W56：按任务开始时的资源探测/负载/路由算降级档与关键节点 AI 决策；关闭/异常返回 None（回退原管线）。"""
    if not _w56_enabled():
        return None
    try:
        _ov = (meta or {}).get('w56_level') or (meta or {}).get('w56_tier') or None
        _sig = (_key_of(item or {}), str(item.get('title') or '') if isinstance(item, dict) else '',
                bool(allow_local_asr), bool(manual), bool(force_refresh), _ov)
        _now_p = time.time()
        if _W56_POL_MEMO.get('pol') is not None and _W56_POL_MEMO.get('sig') == _sig and (_now_p - float(_W56_POL_MEMO.get('ts') or 0)) < 12.0:
            return dict(_W56_POL_MEMO['pol'])
        try:
            _pol = _w56_dp.policy_for_item(
                item or {}, allow_local_asr=allow_local_asr, manual=bool(manual),
                force_refresh=bool(force_refresh), level_override=_ov, compute_ai_decisions=False)
        except TypeError:
            _pol = _w56_dp.policy_for_item(
                item or {}, allow_local_asr=allow_local_asr, manual=bool(manual),
                force_refresh=bool(force_refresh), level_override=_ov)
        if isinstance(_pol, dict):
            _W56_POL_MEMO.update({'ts': _now_p, 'sig': _sig, 'pol': dict(_pol)})
        return _pol
    except Exception:
        return None


_LRC_CORE_PIDS = ('netease', 'kugou', 'migu', 'lrclib')
_LRC_SRC_SET = ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')


def _recall_pool_k(default_k=4, hard_cap=20):
    """[recall-topk] 候选池保留上限：BM_RECALL_POOL_K 默认 10（夹取 1~20）；
    BM_RECALL_EXPAND=0/off/false/no 时回退旧值 default_k（不改变旧行为）。"""
    try:
        if str(os.environ.get('BM_RECALL_EXPAND', '1')).strip().lower() in ('0', 'false', 'off', 'no'):
            return int(default_k)
        raw = str(os.environ.get('BM_RECALL_POOL_K', '') or '').strip()
        k = int(raw) if raw else 10
        k = max(1, min(int(hard_cap), k))
        return max(int(default_k), k)
    except Exception:
        return int(default_k)


def _recall_upstream_enabled():
    """[recall-upstream] 上游多候选总开关：BM_RECALL_UPSTREAM=0/off/false/no 回退旧行为（每源 1 候选、上游 Top3）。"""
    try:
        return str(os.environ.get('BM_RECALL_UPSTREAM', '1')).strip().lower() not in ('0', 'false', 'off', 'no')
    except Exception:
        return True


def _lrc_src_k(hard_cap=3):
    """[recall-upstream] P2 每源候选上限：BM_LRC_SRC_K 默认 1（保守，等同旧行为）；2~3 启用同源备选（零新增网络）。"""
    try:
        if not _recall_upstream_enabled():
            return 1
        raw = str(os.environ.get('BM_LRC_SRC_K', '') or '').strip()
        k = int(raw) if raw else 1
        return max(1, min(int(hard_cap), k))
    except Exception:
        return 1


def _upstream_shadow(event, rec):
    """[recall-upstream] 影子日志（只记录不改流程；写 monitor_logs/recall_shadow.jsonl，异常/关闭时静默）。"""
    try:
        if str(os.environ.get('BM_RECALL_SHADOW', '1')).strip().lower() in ('0', 'false', 'off', 'no'):
            return
        import json as _json_u
        _d = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'monitor_logs')
        try:
            os.makedirs(_d, exist_ok=True)
        except Exception:
            pass
        _r = {'t': round(time.time(), 3), 'event': event}
        if isinstance(rec, dict):
            _r.update(rec)
        with open(os.path.join(_d, 'recall_shadow.jsonl'), 'a', encoding='utf-8') as _f:
            _f.write(_json_u.dumps(_r, ensure_ascii=False) + '\n')
    except Exception:
        pass


_BAD_VER_RE = re.compile(r'伴奏|纯音乐|卡拉\s*OK|无人声|instrumental|karaoke|off\s*vocal', re.I)
_OTHER_VER_ORCH_RE = re.compile(r'粤语翻唱|国语翻唱|中文翻唱|中文填词|粤语版|国语版|中文版|粤语填词')
_EN_VER_RE = re.compile(r'(?<![A-Za-z])(?:english|eng\.?)\s*(?:ver\.?|version)|英文版|英文填词|英文翻唱|英语版|英语翻唱', re.I)
_JA_VER_RE = re.compile(r'(?<![A-Za-z])(?:japanese|jp(?:n)?\.?)\s*(?:ver\.?|version)|日文版|日语版|日文填词|日语填词', re.I)
_KO_VER_RE = re.compile(r'(?<![A-Za-z])(?:korean|kr\.?)\s*(?:ver\.?|version)|韩语版|韩文版|韩语填词|韩文填词', re.I)
# W99：其它语种版本（German Version / French Ver. 等）按「视频标题未标同名语种版本」拒答
_FOREIGN_LANG_VER_RE = re.compile(r'(?<![A-Za-z])(german|deutsch|french|fran[çc]ais|spanish|espa[ñn]ol|italian|russian|portuguese|chinese|mandarin|cantonese)\s*(?:ver\.?|version)', re.I)
_OTHER_LANG_HINT_RE = re.compile(r'英文|英语|english|日文|日语|japanese|韩语|韩文|korean|外语|德语|法语|西语|俄语|rap|clean', re.I)
_LIVE_ORCH_RE = re.compile(r'live|现场|演唱会|live版|演出|弾き語り', re.I)
_SPEED_VER_RE = re.compile(r'\d(?:\.\d+)?\s*x\b|倍速|加速版|变速版|慢速版|降速|升调版|降调版|dj\s*版|(?<![A-Za-z])dj(?![A-Za-z])|remix|remaster(?:ed)?|混音', re.I)
_MEDLEY_ORCH_RE = re.compile(r'串烧|歌曲合集|热歌合集|经典合集|连唱|medley|合集|《[^》]*[x×][^》]*》|\bdj\b|升\s*\d*\s*key', re.I)


def _title_refs(item, queries):
    """生成干净的标题参照（排除 _queries_for 第 2~4 位常混入的分区/风格标签如 '治愈'/'翻唱总动员'）。"""
    import lyrics as lyr
    refs = []
    raw_title = str((item or {}).get('title') or '')
    for b in re.findall(r'《([^《》]{1,24})》|「([^「」]{1,24})」', raw_title):
        s = next((x for x in b if x), '')
        s = s.strip()
        if s and not re.search(r'^(完整版|加长版|纯享版|官方|高音质|无损|现场版)$', s):
            refs.append(s)
    if queries and queries[0]:
        refs.append(str(queries[0]))
    # 去掉【】装饰前缀后的标题主体（如 【万恶之源】——心墙 -> 心墙）
    t2 = re.sub(r'【[^】]*】', ' ', raw_title)
    t2 = re.sub(r'^[\s—–\-_:：·|丨「“"《（(\[]+', '', t2).strip(' —–-_·|丨】」》”)\"')
    try:
        t2 = lyr._strip_track_index(t2)
    except Exception:
        pass
    if len(lyr._norm(t2)) >= 2:
        refs.append(t2[:40])
    _pt_ref = ''
    try:
        _pt_ref = lyr._part_title_of(item)
    except Exception:
        _pt_ref = ''
    if _pt_ref and len(lyr._norm(_pt_ref)) >= 2:
        refs.append(_pt_ref)               # 多P：只认当前分P曲名，合集主标题不进参照
    mt = str((item or {}).get('main_title') or '').strip()
    if not _pt_ref and len(lyr._norm(mt)) >= 2:
        refs.append(mt)
    for qx in _extra_title_queries(item):
        if re.search(r'[\u4e00-\u9fff]', qx) and 2 <= len(lyr._norm(qx)) <= 18:
            refs.append(qx)
    out = []
    for r in refs:
        if r and lyr._norm(r) and r not in out:
            out.append(r)
    return out[:10]


def qn_has_cjk(s):
    return bool(re.search(r'[\u4e00-\u9fff\u3040-\u30ff]', s))


def _own_name_score(res, item, queries):
    """独立重算纯歌名部分的相关度（0~56）：优先用 provider 纯歌名 song_name（避免歌手名 Anon/Key 骗分），
    并排除英文短词在长标题里的 accidental 子串（如 'Key' 撞 '升3key'）。"""
    import difflib
    import lyrics as lyr
    sn = str((res or {}).get('song_name') or '').strip()
    if sn:
        # 候选歌名本体 + 去括号版本后缀的本体（如「雨爱 (Live)」取「雨爱」，但版本后缀仍由 _is_version_mismatch 把关）
        parts = [sn]
        base_b = re.sub(r'[（(][^）)]*[）)]', '', sn).strip()
        if base_b and base_b != sn:
            parts.append(base_b)
    else:
        mt = str((res or {}).get('match') or '')
        parts = [p.strip() for p in re.split(r'\s+[-–—]\s+', mt) if p and p.strip()] or [mt]
    # 曲库别名/译名（如 Группа крови 的官方别名「血液型」）同样参与歌名相关度，避免跨语种同曲被判名分 0
    def _as_list(v):
        if isinstance(v, str):
            return [v] if v.strip() else []
        return list(v) if isinstance(v, (list, tuple)) else []

    _als = (_as_list((res or {}).get('aliases')) or _as_list((res or {}).get('alia')) or _as_list((res or {}).get('alias')))
    _als = list(_als) + _as_list((res or {}).get('tns'))
    for al in _als[:6]:
        s_al = str(al.get('name') if isinstance(al, dict) else al or '').strip()
        if s_al and s_al not in parts:
            parts.append(s_al)
    raw_refs = [lyr._strip_artist_from_query(r, item, lyr._artist_only_tokens(item)) or r for r in _title_refs(item, queries)]
    refs_n = [lyr._norm(r) for r in raw_refs]
    refs_tok = [set(re.findall(r'[a-z0-9]+', r.lower())) for r in raw_refs]
    best = 0.0
    for p in parts[:8]:
        nn = lyr._norm(p)
        if len(nn) < 2:
            continue
        is_latin = bool(re.fullmatch(r'[a-z0-9]+', nn))
        _hit_lat = ''
        try:
            _hit_lat = lyr._title_latin_name_hit(item, p) if is_latin else ''
        except Exception:
            _hit_lat = ''
        for idx, qn in enumerate(refs_n):
            if nn == qn:
                s = 1.0
            else:
                s = difflib.SequenceMatcher(None, nn, qn).ratio()
                if nn in qn or qn in nn:
                    shorter = min(len(nn), len(qn))
                    longer = max(len(nn), len(qn))
                    ok_sub = shorter >= 2 and (shorter / float(longer) >= 0.42 or shorter >= 3 or not is_latin)
                    if is_latin and len(nn) <= 8 and nn != qn:
                        # 拉丁短词必须作为独立单词出现在参照标题中，且不能只占含大量日文/中文标题的一小部分（如 Anon 撞 Anonの雨爱）
                        ok_sub = nn in refs_tok[idx] and not (
                            re.search(r'[\u4e00-\u9fff\u3040-\u30ff]', qn) and len(nn) < len(qn) * 0.6)
                    if ok_sub:
                        s = max(s, min(0.98, 0.72 + 0.25 * (shorter / float(longer))))
            if is_latin and qn_has_cjk(qn) and len(nn) < len(qn) * 0.6 and nn != qn:
                s = min(s, 0.22)
            if _hit_lat and _hit_lat == nn:
                # W91/W95：标题整词点名（中文句子外壳）或视频标签原样点名（标题党标题）的拉丁歌名按高置信歌名命中计
                s = max(s, 0.90)
            v = s * 56.0
            if v > best:
                best = v
    return round(best, 2)


def _extra_title_queries(item):
    """从标题中提取干净的候选歌名片段补充查询（如 'Anonの雨爱（DDSP6.3版）' -> '雨爱'），避开风格标签污染。"""
    import lyrics as lyr
    _pt_ex = ''
    try:
        _pt_ex = lyr._part_title_of(item)
    except Exception:
        _pt_ex = ''
    raw = _pt_ex or str((item or {}).get('title') or '')
    t = re.sub(r'【[^】]*】', ' ', raw)
    cands = []
    if _pt_ex:
        # 分P名先按「歌名-歌手」拆干净（24.无归-叶里 → 无归 叶里 / 无归 / 叶里），不再输出带序号的原始串
        _segs = [x.strip(' -_|·') for x in re.split(r'\s*[-–—]\s*', _pt_ex) if x.strip(' -_|·')]
        if len(_segs) >= 2:
            cands.append((_segs[0] + ' ' + _segs[-1]).strip())
            cands.append(_segs[0])
            cands.append(_segs[-1])
        else:
            cands.append(_pt_ex)
    for m in re.findall(r'《([^《》]+)》|「([^「」]+)」', raw):
        s = next((x for x in m if x), '').strip()
        if s:
            cands.append(s)
    # 去括号注释后的主体与括号前主体（分P已按歌名-歌手拆好时不再追加原始串）
    if not _pt_ex:
        base = re.sub(r'[（(【\[][^）)】\]]*[）)】\]]', ' ', t).strip(' —–-_·|丨:：')
        if base:
            cands.append(base)
    extra = []
    import lyrics as lyr
    for c in list(cands):
        pieces = [c] + re.split(r'の|[x×]|/|／|~|～|\s+', c)
        for p in pieces:
            p = re.sub(r'[（(][^）)]*[）)]', '', p).strip(' —–-_·|丨:：')
            if not (2 <= len(lyr._norm(p)) <= 18):
                continue
            if re.fullmatch(r'(?i)\d+(?:\.\d+)?版?|ddsp|cover|ai', p):
                continue
            if p not in extra:
                extra.append(p)
    return extra[:8]


def _dur_of(item):
    try:
        import lyrics as lyr
        d = lyr._it_dur(item)
        if d:
            return float(d)
    except Exception:
        pass
    try:
        return float((item or {}).get('page_duration') or (item or {}).get('duration') or 0.0)
    except Exception:
        return 0.0


def _key_of(item):
    return str((item or {}).get('key') or (item or {}).get('bvid') or '')


def _fetch_provider_direct(pid, item, queries, want_alts=False):
    """不读/不写 _PROBE_CACHE 的直调 provider（零缓存基准保证新鲜结果）。"""
    import lyrics as lyr
    if not want_alts:
        if pid == 'netease':
            return lyr._match_netease(item, queries, align=False)
        if pid == 'bilibili':
            return lyr._prov_bilibili(item, queries)
        fn = lyr.PROVIDER_MAP.get(pid, (None, None))[1]
        if not fn:
            return None
        return fn(item, queries)
    # [recall-upstream] want_alts=True：仅 netease/kugou/kuwo/lrclib 附带回本次已取回并校验过的同源备选（零新增网络），
    # 其它源（migu/字幕类）行为不变；任何异常回退原单候选调用。
    try:
        if pid == 'netease':
            return lyr._match_netease(item, queries, align=False, want_alts=True)
        if pid in ('kugou', 'kuwo', 'lrclib'):
            fn = lyr.PROVIDER_MAP.get(pid, (None, None))[1]
            if not fn:
                return None
            return fn(item, queries, want_alts=True)
    except Exception:
        try:
            if pid == 'netease':
                return lyr._match_netease(item, queries, align=False)
            fn = lyr.PROVIDER_MAP.get(pid, (None, None))[1]
            return fn(item, queries) if fn else None
        except Exception:
            return None
    if pid == 'bilibili':
        return lyr._prov_bilibili(item, queries)
    fn = lyr.PROVIDER_MAP.get(pid, (None, None))[1]
    if not fn:
        return None
    return fn(item, queries)


def _title_version_song_bases(item):
    """W96：标题括号里的「X版」取 X（如「（雨爱版）」→ 雨爱），仅用于放行与视频明确标注同曲名的 DJ/Remix 候选。"""
    blob = (str((item or {}).get('title') or '') + ' ' + str((item or {}).get('main_title') or '')
            + ' ' + str((item or {}).get('part') or ''))
    out = []
    for m in re.finditer(r'[（(\[【]([^（）()\[\]【】]{1,24}?)\s*版[）)\]】]', blob):
        b = re.sub(r'[\W_]+', '', m.group(1).lower())
        if len(b) >= 2 and b not in {
                '完整', '纯享', '高清', '高燃', '超燃', '女声', '男声', '女生', '男生', '翻唱', '现场', '伴奏',
                '纯音乐', '加长', '官方', '原唱', '原版', '无损', '合集', '串烧', '联动', '舞台', '变速', '加速',
                '升调', '降调', '混剪', '剪辑', '中文', '英文', '日语', '粤语', 'live', 'dj', 'remix', 'mix', 'ai', 'mv', 'bgm'}:
            out.append(b)
    return out


def _is_version_mismatch(res, item):
    """剔除伴奏版/翻唱语种版/非目标现场版错配。"""
    match = str((res or {}).get('match') or '')
    title = str((item or {}).get('title') or '')
    blob = title + ' ' + str((item or {}).get('main_title') or '') + ' ' + str((item or {}).get('part') or '')
    if _BAD_VER_RE.search(match):
        # 视频标题本身明确是伴奏/纯音乐时允许（但常规 vocal 视频一律拒绝）
        if not re.search(r'伴奏|纯音乐|instrumental|off\s*vocal', title, re.I):
            return '候选为伴奏/纯音乐版本（%s）' % match[:40]
    if _OTHER_VER_ORCH_RE.search(match) and not _OTHER_VER_ORCH_RE.search(blob):
        # 视频明确标注翻唱/国语版时才允许对应版本
        if not re.search(r'翻唱|国语|粤语|中文|cover', blob, re.I):
            return '候选为其它语种翻唱版（%s）' % match[:40]
    # 视频非现场而候选明确是 Live 现场版且时长/结构不同（studio LRC 现场版常慢很多）
    if _LIVE_ORCH_RE.search(match) and not _LIVE_ORCH_RE.search(blob):
        # 若视频标签/标题有 live 线索不排除；_LIVE_ORCH_RE 已查 blob
        return '候选为 Live 现场版而视频非现场标注（%s）' % match[:40]
    if _SPEED_VER_RE.search(match) and not _SPEED_VER_RE.search(blob):
        # W96：标题用「（X版）」明确标注是 X 的版本（如「（雨爱版）」），该曲的 DJ/Remix 候选放行
        _allow_ver = False
        try:
            _sn = str((res or {}).get('song_name') or '') or re.split(r'\s+-\s+', match, 1)[0]
            _sn_n = re.sub(r'[\W_]+', '', _sn.lower())
            if _sn_n:
                for _vb in _title_version_song_bases(item):
                    if _sn_n == _vb or (len(_vb) >= 2 and (_vb in _sn_n or _sn_n in _vb)):
                        _allow_ver = True
                        break
        except Exception:
            _allow_ver = False
        if not _allow_ver:
            return '候选为变速/DJ/Remix 版而视频未标注（时间轴速度不同，%s）' % match[:40]
    # W24 语种版本后缀守卫：候选明确标注 English/Japanese/Korean Ver.，而视频标题/分P未标对应语种版本 → 剔除
    if _EN_VER_RE.search(match) and not re.search(r'英文|英语|english', blob, re.I):
        return '候选为英文版歌词而视频未标注英文版本（%s）' % match[:40]
    if _JA_VER_RE.search(match) and not re.search(r'日文|日语|japanese', blob, re.I):
        return '候选为日文版歌词而视频未标注日文版本（%s）' % match[:40]
    if _KO_VER_RE.search(match) and not re.search(r'韩语|韩文|korean', blob, re.I):
        return '候选为韩文版歌词而视频未标注韩文版本（%s）' % match[:40]
    # W99：其它明确版本后缀（German Version / Rap Ver. / Clean Edit 等）若视频标题未标注对应版本词，拒答
    _fv = _FOREIGN_LANG_VER_RE.search(match)
    if _fv:
        _fv_tok = re.sub(r'[^A-Za-z]', '', _fv.group(1) or '').lower()
        _fv_zh = {'german': '德语|德文', 'deutsch': '德语|德文', 'french': '法语|法文',
                  'francais': '法语|法文', 'spanish': '西语|西班牙语', 'espanol': '西语|西班牙语',
                  'italian': '意大利语', 'russian': '俄语|俄文', 'portuguese': '葡语',
                  'chinese': '中文|国语|华语', 'mandarin': '国语|普通话', 'cantonese': '粤语',
                  'rap': 'rap|说唱', 'acoustic': '不插电|acoustic', 'piano': '钢琴|piano',
                  'stripped': 'stripped', 'clean': 'clean|干净版'}.get(_fv_tok, '')
        if _fv_tok and not re.search(re.escape(_fv_tok), blob, re.I) and not (_fv_zh and re.search(_fv_zh, blob, re.I)):
            return '候选为其它版本歌词而视频未标注（%s）' % match[:40]
    # 英文版标题拒中文填词歌词；中文歌名（未标日文版）拒日文假名主导候选（精卫/南山南英文版类错配）
    try:
        import lyrics as _lyr_vm
        vb_why = _lyr_vm._candidate_script_version_block(item, (res or {}).get('lines') or [], match)
        if vb_why:
            return vb_why
    except Exception:
        pass
    return ''


def _orch_time_gate(lines, lyr, dur, min_ratio, medley, item):
    """时间轴合格门：返回 (ok, reason, cov_ratio)。"""
    ok_v, why = lyr._validate_lines(lines, dur, True, min_ratio=min_ratio)
    if not ok_v:
        return False, '时间轴/覆盖校验未过：' + str(why)[:60], None
    try:
        if not medley:
            ov_b, ov_w = lyr.lyric_overrun_bad(lines, dur)
            if ov_b:
                return False, ov_w, None
    except Exception:
        pass
    cov_ratio = None
    try:
        ok_cov, cov_ratio, why_cov = lyr.coverage_guard_ok(
            lines, dur, video_type=('mashup' if medley else 'regular_song'),
            title=str(item.get('title') or ''), instrumental=False)
        if not ok_cov and not medley:
            return False, why_cov, cov_ratio
    except Exception:
        pass
    return True, '', cov_ratio


def _cand_artist_and_song_names(res):
    """提取候选纯歌名候选集合与歌手名列表（通用解析，不针对具体歌曲）。"""
    sn = str((res or {}).get('song_name') or '').strip()
    mt = str((res or {}).get('match') or '').strip()
    artist_list = []
    for k in ('artist',):
        v = str((res or {}).get(k) or '').strip()
        if v:
            artist_list.extend(x.strip() for x in re.split(r'[/／、,，]+', v) if x.strip())
    sn_n = re.sub(r'[\W_]+', '', sn.lower())
    if not sn and mt:
        # 无 song_name 字段时按「 - 」拆，若某段像纯歌名则作兜底（优先靠后段或短段，歌手段另行收集）
        segs = [s.strip() for s in re.split(r'\s+-\s+', mt) if s.strip()]
        if len(segs) >= 2:
            sn = segs[0]
            sn_n = re.sub(r'[\W_]+', '', sn.lower())
            artist_list.extend(re.split(r'[/／、,，]+', segs[-1]))
        else:
            sn = mt
            sn_n = re.sub(r'[\W_]+', '', sn.lower())
    for seg in re.split(r'\s+-\s+', mt):
        seg = seg.strip()
        if not seg:
            continue
        seg_n = re.sub(r'[\W_]+', '', seg.lower())
        if sn_n and len(sn_n) >= 2 and (sn_n in seg_n or seg_n == sn_n):
            subs = re.split(r'\s*[/／]\s*', seg)
            if len(subs) >= 2:
                for sb in subs[:-1]:
                    if sb.strip():
                        artist_list.append(sb.strip())
        elif sn_n and len(seg_n) >= 2 and seg_n in sn_n:
            # 如 match="落子无悔-叶里 - 叶里"：右段「叶里」是歌名段结尾的真子串 → 应记为歌手，不能丢弃
            artist_list.append(seg.strip())
        else:
            artist_list.extend(x.strip() for x in re.split(r'[/／、,，]+', seg) if x.strip())
    # 纯歌名候选（去括号后缀本体 + 括号内别名 + 原文）
    song_names = []
    for cand in [sn]:
        cand = cand.strip()
        if not cand:
            continue
        bases = [cand, re.sub(r'[（(\[【][^）)\]】]*[）)\]】]', ' ', cand).strip(' -_')]
        for m in re.findall(r'[「『《]([^」』》]{1,20})[」』》]', cand):
            bases.append(m)
        for b in bases:
            b = b.strip(' -_· ')
            if len(re.sub(r'[\W_]+', '', b)) >= 1 and b not in song_names:
                song_names.append(b)
    artists_out = []
    for a in artist_list:
        a = re.sub(r'\s+', ' ', a).strip(' -_')
        if a and len(re.sub(r'[\W_]+', '', a)) >= 2 and a.lower() not in [x.lower() for x in artists_out]:
            artists_out.append(a)
    return song_names, artists_out


def _artist_only_mismatch(res, item, queries):
    """判定候选是否「只命中歌手名、歌名本体完全不符」（防止把歌手另一首热门歌当成目标歌）。
    通用规则：候选歌手名出现在视频标题中，但候选歌名本体与标题中非歌手名的曲名片段相似度极低 → 判错歌。"""
    import difflib
    import lyrics as lyr
    song_names, artists = _cand_artist_and_song_names(res)
    if not song_names or not artists:
        return False, ''
    title = str((item or {}).get('title') or '')
    main_t = str((item or {}).get('main_title') or '')
    t_all = title + ' ' + main_t
    hit_artists = []
    for a in artists:
        an = re.sub(r'[\W_]+', '', a.lower())
        if len(an) < 2:
            continue
        if re.fullmatch(r'[a-z0-9]+', an):
            if re.search(r'(?<![a-z0-9])' + re.escape(a.lower()) + r'(?![a-z0-9])', t_all.lower()):
                hit_artists.append(a)
        elif an in re.sub(r'[\W_]+', '', t_all.lower()):
            hit_artists.append(a)
    if not hit_artists:
        return False, ''
    # 排除所有歌手名后的标题曲名参照
    refs = _title_refs(item, queries)
    clean_refs = []
    for r in refs:
        rr = r
        for a in hit_artists + artists:
            rr = re.sub(re.escape(a), ' ', rr, flags=re.I)
        rr = re.sub(r'(?i)arrange|纯音乐|无人声|翻唱|原唱|纯享版|完整版|歌单|playlist', ' ', rr)
        rr = rr.strip(' -_~～·|丨')
        nn = lyr._norm(rr)
        if len(nn) >= 2 and rr not in clean_refs:
            clean_refs.append(rr)
    if not clean_refs:
        return False, ''
    best = 0.0
    best_pair = ''
    for sn in song_names:
        nsn = lyr._norm(sn)
        if len(nsn) < 1:
            continue
        # 英文版/版本后缀词本身不应参与歌名相似度
        nsn_clean = re.sub(r'(english|ver|version|怪物english|中文版|英文版)$', '', nsn) or nsn
        for cr in clean_refs:
            ncr = lyr._norm(cr)
            if not ncr:
                continue
            s = difflib.SequenceMatcher(None, nsn_clean, ncr).ratio()
            if nsn_clean == ncr or (len(nsn_clean) >= 2 and nsn_clean in ncr) or (len(ncr) >= 2 and ncr in nsn_clean):
                # 拉丁短词必须单词边界
                if nsn_clean.isascii() and not ncr.isascii():
                    if re.search(r'(?<![a-z0-9])' + re.escape(nsn_clean) + r'(?![a-z0-9])', cr.lower()):
                        s = max(s, 0.95)
                else:
                    s = max(s, min(0.95, 0.7 + 0.25 * min(len(nsn_clean), len(ncr)) / max(len(nsn_clean), len(ncr))))
            if s > best:
                best, best_pair = s, '%s~%s' % (sn, cr)
    if best < 0.45:
        return True, '仅命中歌手名(%s)而歌名本体(%s)与标题曲名不符（最高相似 %.2f，疑同歌手其它歌）' % (
            ','.join(hit_artists)[:20], song_names[0][:20], best)
    return False, ''


def _cc_sub_is_translation(rr, item):
    """W99：判定 B 站人工 CC 字幕是否为「翻译轨」（非作者原词），避免中文译文压过官方原词。

    复用既有 _cached_asr_lang / _part_title_of，不新增实体或缓存：
      1) 有本机 ASR 语种缓存时，CC 语种与实测人声语种不符 → 翻译轨；
      2) 无 ASR 语种时，中文 CC 而标题含 ≥6 拉丁字母或日语假名 → 翻译轨（视频标题常被中文上传者标注污染）。
    原语种 CC（如英文歌配 English CC、日文歌配 日本語 CC、匈牙利语配 Magyar CC）保持 P1 优先。
    """
    import lyrics as lyr
    rr = rr or {}
    if rr.get('ai_sub') or str(rr.get('match') or '') == '平台AI原声识别':
        return False
    def _fam(x):
        x = str(x or '').lower()
        for p in ('zh', 'ja', 'en', 'ko', 'hu'):
            if x.startswith(p):
                return p
        return x.split('-')[0] if x else ''
    cc = _fam(rr.get('sub_lan') or '')
    if not cc:
        return False
    try:
        vocal = _fam(lyr._cached_asr_lang(item))
    except Exception:
        vocal = ''
    if vocal and vocal != cc:
        return True
    if cc == 'zh' and not vocal:
        try:
            t = lyr._part_title_of(item) or str((item or {}).get('title') or '')
        except Exception:
            t = str((item or {}).get('title') or '')
        if re.search(r'[\u3040-\u30ff]', t) or re.search(r'[A-Za-z]{6,}', t):
            return True
    return False


def _validate_and_rank(res, pid, item, queries, dur, medley=False):
    """校验候选并返回 (score, reject_reason)。分数综合官方性、歌名相关、语种、覆盖与时长。"""
    import lyrics as lyr
    if not isinstance(res, dict) or not res.get('lines'):
        return 0.0, '未命中/无歌词行'
    lines = res.get('lines') or []
    if len(lines) < 4 or not res.get('has_time', True):
        return 0.0, '行数不足或无时间轴'
    try:
        co, _eff = lyr._credit_only_lines(lines)
        if co:
            return 0.0, '仅制作名单/版权信息无唱词'
    except Exception:
        pass
    if pid in _LRC_SRC_SET or pid == 'bilibili':
        why_ver = _is_version_mismatch(res, item)
        if why_ver:
            return 0.0, why_ver
    # 歌名相关性：独立重算 match 中纯歌名部分得分，避免 provider 自带 name_ns 偏高或歌手名粘连骗分
    mt = str(res.get('match') or '')
    if pid in _LRC_SRC_SET:
        name_ns = _own_name_score(res, item, queries)
        res['provider_name_ns'] = res.get('name_ns')
        res['own_name_ns'] = round(name_ns, 2)
        if name_ns < 9.0 or (medley and name_ns < 24.0):
            return 0.0, '歌名独立相关度过低(own_ns=%.1f%s)' % (name_ns, '，混剪/DJ/变速标题需精确同名' if medley else '')
        am_bad, am_why = _artist_only_mismatch(res, item, queries)
        if am_bad:
            return 0.0, am_why
        res['_orch_name_ns'] = name_ns
    else:
        name_ns = res.get('name_ns')
        try:
            name_ns = float(name_ns if name_ns is not None else 56.0)
        except Exception:
            name_ns = 56.0
        res['name_ns'] = round(name_ns, 2)
    # 语种检查（中文翻唱词配日语原唱等）
    lang_lbl = lyr._lang_of_lines(lines)
    try:
        _named_t = ''
        try:
            _named_t = lyr._title_latin_name_hit(item, str(res.get('song_name') or ''))
        except Exception:
            _named_t = ''
        sc_lang = lyr._lang_bonus(item, lines, named_title=bool(_named_t))
    except Exception:
        sc_lang = 0.0
    min_ratio = None
    if not medley:
        try:
            min_ratio = lyr.regular_cover_min_ratio(item, dur)
        except Exception:
            min_ratio = None
    ok_t, why_t, cov_ratio = _orch_time_gate(lines, lyr, dur, min_ratio, medley, item)
    if not ok_t and not res.get('manual_aligned') and not res.get('confirmed_by_user'):
        # 自动候选超尾/长短不匹配先走裁尾或整体比例缩放 rescue（不改文本原词），不再整条丢弃好原词
        try:
            _rl, _rn, _rf = lyr.rescue_timeline_lines(lines, dur, min_ratio=min_ratio)
            if _rl and _rf:
                ok_r, _w_r, cov_r = _orch_time_gate(_rl, lyr, dur, min_ratio, medley, item)
                if ok_r:
                    lines = _rl
                    res['lines'] = _rl
                    res.update(_rf)
                    res['align_note'] = ((res.get('align_note') or '') + '；' + _rn).strip('；')
                    ok_t, why_t, cov_ratio = True, '', cov_r
        except Exception:
            pass
    if not ok_t:
        return 0.0, str(why_t)[:90]

    official_base = {
        'bilibili': 38.0, 'netease': 30.0, 'kugou': 28.0, 'migu': 28.0,
        'lrclib': 26.0, 'kuwo': 24.0,
    }.get(pid, 20.0)
    score_v = float(res.get('score') or 40.0)
    last_t = max([float(x[0]) for x in lines if x] or [0.0])
    first_t = min([float(x[0]) for x in lines if x] or [0.0])
    cov_part = min(1.05, (last_t / dur)) * 28.0 if dur > 30 else 20.0
    off = abs(float(res.get('auto_offset') or 0.0))
    sc = official_base + name_ns * 0.9 + score_v * 0.35 + cov_part + sc_lang * 0.8 - off * 1.2
    if dur > 30 and first_t > min(100.0, dur * 0.38):
        sc -= 14.0
    res['has_time'] = True
    res['time_ok'] = True
    res['_orch_official_score'] = round(official_base, 1)
    res['_orch_cov_ratio'] = round(cov_ratio if cov_ratio is not None else (last_t / dur if dur else 0.0), 3)
    return round(sc, 2), ''


def _text_blob(lines, limit=80):
    return ' '.join(str(x[1] or '') for x in (lines or [])[:limit] if isinstance(x, (list, tuple)) and len(x) >= 2)


def _cross_source_bonus(cands, item):
    """跨平台歌词文本互证：两个不同曲库返回文本高度一致，说明确实是同一首歌同一版本。

    cands 元素为 3 元组 (score, pid, res_dict)。
    """
    import lyrics as lyr
    n = len(cands)
    bon = [0.0] * n
    blobs = [_text_blob(c[2].get('lines')) for c in cands]
    _cpids = [str(c[1] or '') for c in cands]
    for i in range(n):
        for j in range(i + 1, n):
            if _cpids[i] and _cpids[i] == _cpids[j]:
                continue  # [recall-upstream] 同源不计跨源互证（旧池每源 1 个故结果不变）
            try:
                sim = lyr._text_sim(blobs[i], blobs[j])
            except Exception:
                sim = 0.0
            if sim >= 0.35:
                add = min(18.0, (sim - 0.30) * 45.0)
                bon[i] += add
                bon[j] += add
    for i in range(n):
        cands[i] = (round(cands[i][0] + bon[i], 2), cands[i][1], cands[i][2])
        if bon[i] > 0:
            cands[i][2]['cross_source_bonus'] = round(bon[i], 1)
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands


_ASR_GATE_SKIP_SOURCES = ('asr', 'asr_local', 'bcut', 'bilibili', 'bitran')


def _asr_corroboration_ok(res, item, pid='', own_ns=None, min_ratio=0.25, min_avg=0.20):
    """W41：候选歌词 vs 本机 ASR 缓存文本核验，返回 (是否放行, 拒绝原因)。

    - 候选为空 / 无本机 ASR 缓存 / 缓存句数 < 10 / 候选本身属平台字幕或 ASR 类 / 歌名强匹配(own_ns>=60) → 放行；
    - 命中率与平均相似度双低（ratio<min_ratio 且 avg<min_avg）→ 判疑似错歌，交由后续 ASR 路径处理。
    """
    try:
        if not res or not isinstance(res, dict):
            return True, ''
        import lyrics as _lyr_g
        _al = _lyr_g._asr_cached_lines(item)
        _rows = _al[0] if isinstance(_al, tuple) else _al
        rows = [(float(x[0]), str(x[1])) for x in (_rows or [])
                if isinstance(x, (list, tuple)) and len(x) >= 2 and str(x[1] or '').strip()]
        if len(rows) < 10:
            return True, ''
        if str(pid or res.get('source') or '') in _ASR_GATE_SKIP_SOURCES:
            return True, ''
        try:
            if _lyr_g._title_latin_name_hit(item, str(res.get('song_name') or '')):
                return True, ''  # W91：标题整词点名该歌名（中文句子外壳），不被本机 ASR 误听写否决
        except Exception:
            pass
        lines = res.get('lines') or []
        if len(lines) < 4:
            return True, ''
        try:
            _own = float(own_ns if own_ns is not None else res.get('_orch_name_ns', res.get('name_ns') or 50.0))
        except Exception:
            _own = 50.0
        if _own >= 60.0:
            return True, ''
        ratio, avg, _off = _lyr_g._asr_match_info(lines, rows)
        if ratio < float(min_ratio) and avg < float(min_avg):
            return False, ('与本曲本机 ASR 文本不符（命中 %.0f%%、平均相似 %.2f、own_ns=%.1f），判为疑似错歌'
                           % (ratio * 100.0, avg, _own))
        return True, ''
    except Exception:
        return True, ''


def _asr_timeline_rerank(cands, item, dur, tried):
    """W63：用本曲缓存 ASR 的真实人声时间戳给官方 LRC 候选做一致性择优（纯内存，不新增 ASR/不联网）。

    - 一致（同编曲、整体偏移）：加 6 分；强证据（>=8 句、一致率>=70%、离散<=1.5s、2.5s<|偏移|<=8s）时做保守整体平移校正；
    - 不一致（女版/cover/不同编曲）：若同池存在一致候选 → 直接剔除并记 tried 原因；全池都不一致 → 保留最优但标
      asr_timeline_conflict / needs_confirm 并在 align_note 如实提示「疑似错版/错轴，请人工确认」，不再静默冒充正版。
    """
    if not cands:
        return cands
    try:
        import lyrics as _lyr_tl
        _al = _lyr_tl._asr_cached_lines(item)
        _rows = _al[0] if isinstance(_al, tuple) else _al
        rows = []
        for x in (_rows or []):
            if isinstance(x, (list, tuple)) and len(x) >= 2 and str(x[1] or '').strip():
                try:
                    rows.append((float(x[0]), str(x[1])))
                except Exception:
                    pass
            elif isinstance(x, dict) and str(x.get('text', x.get('txt', '')) or '').strip():
                try:
                    rows.append((float(x.get('t', x.get('start', 0.0))), str(x.get('text', x.get('txt', '')))))
                except Exception:
                    pass
        if len(rows) < 6:
            return cands
    except Exception:
        return cands
    marks = []
    for (sc, pid, res) in cands:
        if not isinstance(res, dict):
            marks.append(None)
            continue
        if (res.get('manual_aligned') or res.get('linewise_aligned') or res.get('confirmed_by_user')
                or res.get('subset_extracted')):
            marks.append({'skip': True})
            continue
        if str(pid or res.get('source') or '') in _ASR_GATE_SKIP_SOURCES:
            marks.append({'skip': True})
            continue
        try:
            chk = _lyr_tl.asr_timeline_check(res.get('lines') or [], rows, dur)
        except Exception:
            chk = None
        marks.append(chk if isinstance(chk, dict) and chk.get('checked') else None)
    any_ok = any(bool(m and not m.get('skip') and m.get('consistent')) for m in marks)
    out = []
    for idx, (sc, pid, res) in enumerate(cands):
        m = marks[idx] if idx < len(marks) else None
        if m and not m.get('skip'):
            res['asr_timeline'] = {k: m.get(k) for k in
                                   ('pairs', 'inliers', 'offset_median', 'mad', 'inlier_ratio', 'consistent', 'bad')}
            if m.get('bad'):
                if any_ok:
                    tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False,
                                  'reason': m.get('reason') or '与本曲本机 ASR 时间轴不一致（疑似错版/错轴）'})
                    continue
                res['asr_timeline_conflict'] = True
                res['needs_confirm'] = True
                res['align_note'] = ((res.get('align_note') or '') + '；注意：' + (m.get('reason') or '与本曲本机 ASR 时间轴不一致')
                                     + '，已保留为待人工确认').strip('；')
                sc = round(float(sc) - 6.0, 2)
            elif m.get('consistent'):
                try:
                    _pairs = int(m.get('pairs') or 0)
                    _ir = float(m.get('inlier_ratio') or 0.0)
                    _mad = float(m.get('mad') or 99.0)
                    _sh = m.get('shift_used')
                    if (_sh is not None and m.get('shifts') and _pairs >= 8 and _ir >= 0.70
                            and _mad <= 1.5 and 2.5 < abs(float(_sh)) <= 8.0):
                        res['lines'] = m['shifts']
                        res['auto_offset'] = round(float(res.get('auto_offset') or 0.0) + float(_sh), 2)
                        res['asr_timeline_shift'] = float(_sh)
                        res['align_note'] = ((res.get('align_note') or '') + '；' + (m.get('shift_note') or '')).strip('；')
                except Exception:
                    pass
                sc = round(float(sc) + 6.0, 2)
        out.append((sc, pid, res))
    return out or cands


def _long_mix_timeline_guard(res, item, key):
    """W63：长混剪/长合集时间轴质量闸（不伪造「已对齐」，不破坏 W62 生成状态机字段）。

    针对 BV1a1UKBdEpt（盘点古风戏腔第二期，9 段 1952s）这类 long_mix 降级（survival）结果：
    1) 识别「比例定位签名」：每段首行都贴在段首 +0.8s、末行贴段尾 → align_quality=proportional_degraded；
    2) 有本机 ASR 缓存时逐段做偏移检测：一致偏移自动平移校正（offset_fixed_segments），不一致/过大标 suspect_segments；
    3) 降级/疑似时统一写 timeline_suspect=True / needs_confirm=True / align_quality / align_notice 供前端如实提示，
       原 long_mix_state / long_mix_tier / segments / lines 等字段保持不变。
    """
    if not isinstance(res, dict):
        return res
    out = dict(res)
    lines = out.get('lines') or []
    segs = out.get('segments') or []
    if not lines:
        return out
    state = str(out.get('long_mix_state') or out.get('state') or '')
    tier = str(out.get('long_mix_tier') or out.get('tier') or '')
    degraded = (bool(out.get('timeline_suspect')) or state in ('degraded', 'done_degraded', 'degraded_done')
                or tier == 'survival')
    seg_ranges = []
    prop_hits = 0
    for s in segs:
        if not isinstance(s, dict):
            continue
        try:
            a, b = float(s.get('start') or 0.0), float(s.get('end') or 0.0)
        except Exception:
            continue
        if b <= a:
            continue
        rows = [x for x in lines if isinstance(x, (list, tuple)) and x and a - 0.01 <= float(x[0]) < b - 0.01]
        if not rows:
            continue
        seg_ranges.append((s, a, b, rows))
        try:
            ft = min(float(x[0]) for x in rows)
            lt = max(float(x[0]) for x in rows)
        except Exception:
            continue
        if abs(ft - (a + 0.8)) <= 0.2 and (b - a) > 20.0 and lt >= b - max(4.0, (b - a) * 0.12):
            prop_hits += 1
    if seg_ranges and prop_hits >= max(1, int(len(seg_ranges) * 0.6)):
        degraded = True
        out['align_quality'] = 'proportional_degraded'
    elif degraded and not out.get('align_quality'):
        out['align_quality'] = 'degraded'
    fixed, suspect = [], []
    if seg_ranges:
        try:
            import lyrics as _lyr_lm
            _al = _lyr_lm._asr_cached_lines(dict(item or {}, key=key))
            _rows_all = _al[0] if isinstance(_al, tuple) else _al
            rows_all = []
            for x in (_rows_all or []):
                if isinstance(x, (list, tuple)) and len(x) >= 2 and str(x[1] or '').strip():
                    try:
                        rows_all.append((float(x[0]), str(x[1])))
                    except Exception:
                        pass
                elif isinstance(x, dict) and str(x.get('text', x.get('txt', '')) or '').strip():
                    try:
                        rows_all.append((float(x.get('t', x.get('start', 0.0))), str(x.get('text', x.get('txt', '')))))
                    except Exception:
                        pass
            if len(rows_all) >= 6:
                new_lines = []
                for (s, a, b, rows) in seg_ranges:
                    w_rows = [r for r in rows_all if a - 2.0 <= r[0] <= b + 2.0]
                    seg_lines = [[float(x[0]), x[1]] for x in rows if isinstance(x, (list, tuple)) and len(x) >= 2]
                    chk = _lyr_lm.asr_timeline_check(seg_lines, w_rows, b - a) if len(w_rows) >= 4 else {}
                    sid = str(s.get('sid') or s.get('idx') or '')
                    sname = str(s.get('name') or s.get('lyric_name') or '')
                    if chk.get('bad'):
                        suspect.append({'sid': sid, 'name': sname, 'offset_median': chk.get('offset_median'),
                                        'inlier_ratio': chk.get('inlier_ratio'), 'reason': chk.get('reason') or ''})
                        new_lines.extend(seg_lines)
                    elif chk.get('shift_used') is not None and chk.get('shifts'):
                        fixed.append({'sid': sid, 'name': sname, 'shift': round(float(chk['shift_used']), 2)})
                        new_lines.extend(chk['shifts'])
                    else:
                        new_lines.extend(seg_lines)
                if fixed:
                    kept = []
                    for x in lines:
                        if not isinstance(x, (list, tuple)) or not x:
                            continue
                        try:
                            tx = float(x[0])
                        except Exception:
                            continue
                        if not any(a - 0.01 <= tx < b - 0.01 for (_s, a, b, _r) in seg_ranges):
                            kept.append(list(x))
                    out['lines'] = sorted(new_lines + kept, key=lambda z: float(z[0]))
        except Exception:
            fixed, suspect = [], []
    if fixed:
        out['offset_fixed_segments'] = fixed
    if suspect:
        out['suspect_segments'] = suspect
    if degraded or suspect:
        out['timeline_suspect'] = True
        out['needs_confirm'] = True
        out['align_quality'] = out.get('align_quality') or 'degraded'
        out['align_notice'] = ('长合集当前为降级比例定位（无本机人声锚点），时间轴可能整体偏移、仅供参考；'
                               '已标疑似偏移，点此重新匹配/本机识别重算后再确认')
    elif fixed:
        out['align_note'] = ((out.get('align_note') or '') + '；W63 已按本机 ASR 逐段校正偏移 %d 段' % len(fixed)).strip('；')
    return out


def _run_lrc_pool(pids, item, queries, timeout, ctx, tried, exclude, dur, medley, zero_cache=False, partial_box=None, rescue_box=None):
    """并发拉取多个官方 LRC 源并横向择优。每个源失败/超时立即记原因，不拖累整体。"""
    results = {}
    t0 = time.time()
    threads = []
    res_lock = threading.Lock()

    pool_abort = threading.Event()

    def _make_one(pid):
        def _body():
            if ctx.is_cancelled() or pool_abort.is_set():
                return None
            r = _fetch_provider_direct(pid, item, queries, want_alts=(_lrc_src_k() > 1))
            if ctx.is_cancelled() or pool_abort.is_set():
                return None
            with res_lock:
                results[pid] = r
            return r
        return _body

    for pid in pids:
        if pid in exclude:
            tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False, 'reason': '测试隔离/排除源', 'ms': 0})
            continue
        if ctx.is_cancelled():
            tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False, 'reason': '任务已取消', 'ms': 0})
            continue
        th = threading.Thread(target=tm.bound_runner(_make_one(pid), ctx=ctx, abort_event=pool_abort),
                              daemon=True, name='lrc-src-' + pid)
        threads.append((pid, th, time.time()))
        th.start()

    # 各源独立预算等待，共享阶段总超时上限；取消时立即退出等待，不再阻塞切歌后的新任务
    deadline = t0 + float(timeout)
    for pid, th, t_st in threads:
        if ctx.is_cancelled():
            pool_abort.set()
            tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False,
                          'reason': '任务已取消，中断该源等待', 'ms': round((time.time() - t_st) * 1000)})
            continue
        # W96：按配置的 lrc_timeout 等待（原硬编码 8s 会误杀网易云多候选取词约 10~12s 的正常返回）
        # W111：lrclib 跨境慢源在其余核心源已返回 >=2 份非空歌词时缩短尾等（避免核心 LRC 已齐仍空等 lrclib 8~12s）
        join_dl = deadline
        _soft_lrclib = False
        if pid == 'lrclib':
            try:
                _soft_lim = float(os.environ.get('BM_LRCLIB_SOFT_JOIN_S') or 4.5)
            except Exception:
                _soft_lim = 4.5
            with res_lock:
                _ok_others = sum(1 for p_o, _, _ in threads
                                 if p_o != 'lrclib' and isinstance(results.get(p_o), dict) and bool((results.get(p_o) or {}).get('lines')))
            if _ok_others >= 2 and _soft_lim > 0:
                _sd = min(deadline, max(time.time() + 0.8, t0 + max(1.5, min(float(timeout), _soft_lim))))
                if _sd < join_dl:
                    join_dl = _sd
                    _soft_lrclib = True
        th.join(timeout=max(0.0, join_dl - time.time()))
        with res_lock:
            r = results.get(pid)
            got = pid in results
        if not got and not any(t.get('source') == pid and t.get('reason') == '任务已取消，中断该源等待' for t in tried):
            tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False,
                          'reason': ('源查询软超时（核心曲库已命中，慢源 lrclib 提前放行）' if (_soft_lrclib and th.is_alive())
                                     else '源查询超时（>%gs/预算耗尽）' % float(timeout)),
                          'ms': round((time.time() - t_st) * 1000)})
    if ctx.is_cancelled():
        pool_abort.set()
        return None

    raw_pool = []
    src_k = _lrc_src_k()
    alt_n = 0

    def _prep_pool_cand(pid, rr0, is_alt=False, alt_rank=0):
        """[recall-upstream] 单候选预处理：缓存人声对齐 + 校验 + 失败原因登记（主候选/同源备选同口径，异常丢弃该候选）。"""
        try:
            # 若本机已有缓存人声 chars（零新 ASR 子进程），先尝试按本曲人声逐句/抽句对齐再校验；
            # 若对齐结果未过校验（如锚点稀疏导致首句被挤到 >111s），回退未重打轴的原候选再校验，绝不因对齐失败丢弃整源候选。
            rr_al = _try_cached_vocal_align(dict(rr0), item, dur, zero_cache=zero_cache)
            # _validate_and_rank 会原地写入超尾裁尾/缩放救援结果（lines/align_note/_orch_name_ns），必须传 rr_al 本体而非字典副本
            sc, why = _validate_and_rank(rr_al, pid, item, queries, dur, medley=medley)
            if why and rr_al is not rr0 and rr_al.get('lines') != rr0.get('lines'):
                if not is_alt:
                    tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False,
                                  'reason': '缓存人声对齐结果未过校验，回退原轴候选：' + why[:60]})
                rr_use = dict(rr0)
                sc, why = _validate_and_rank(rr_use, pid, item, queries, dur, medley=medley)
            else:
                rr_use = rr_al
            if why:
                try:
                    if isinstance(rescue_box, dict) and any(k in why for k in ('变速/DJ/Remix', '与本曲本机 ASR 文本不符', '歌名相关度偏低')):
                        rescue_box.setdefault('rejected', []).append((float(sc or 0), pid, dict(rr_use)))
                except Exception:
                    pass
                if not is_alt:
                    tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False, 'reason': why})
                # W-COV：歌名/版本合格但覆盖门未过的候选不直接丢弃，登记为部分覆盖备选（终态无完整版时安全降级）
                try:
                    import lyric_covfix as _lcf_p
                    if partial_box is not None and _lcf_p.is_time_gate_reason(why):
                        _lcf_p.note_partial(partial_box, pid, rr_use if isinstance(rr_use, dict) else rr0, dur)
                except Exception:
                    pass
                return None
            if is_alt and isinstance(rr_use, dict):
                rr_use['recall_upstream_alt'] = {'alt_of': pid, 'alt_rank': int(alt_rank)}
            return (sc, pid, rr_use)
        except Exception:
            return None

    for pid in pids:
        with res_lock:
            if pid not in results:
                continue
            r = results[pid]
        if not r or not r.get('lines'):
            if not any(t.get('source') == pid and t.get('ok') is False for t in tried):
                tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False, 'reason': '未命中'})
            continue
        _alts = None
        try:
            if isinstance(r, dict) and '_lw_alts' in r:
                r = dict(r)
                _alts = r.pop('_lw_alts', None)
        except Exception:
            _alts = None
        rr0 = dict(r)
        rr0['source'] = pid
        _pr = _prep_pool_cand(pid, rr0, False, 0)
        if _pr is not None:
            raw_pool.append(_pr)
        if src_k > 1 and isinstance(_alts, (list, tuple)):
            # [recall-upstream] 同源备选：来自该源本次已取回并校验过的候选（零新增网络/零新增 provider 调用），
            # 仅合格者排在该源主候选之后入池；环境/预算/超时/取消/异常时 _alts 缺失即自动退化为旧单候选。
            _acc_alt = 0
            for _ai, _ar in enumerate(list(_alts)[:4]):
                if _acc_alt >= max(0, src_k - 1):
                    break
                try:
                    if not isinstance(_ar, dict) or not _ar.get('lines'):
                        continue
                    _ar = dict(_ar)
                    _ar['source'] = pid
                    _ar['alt_of'] = pid
                    _ar['alt_rank'] = _ai + 1
                    _pa = _prep_pool_cand(pid, _ar, True, _ai + 1)
                    if _pa is not None:
                        raw_pool.append(_pa)
                        alt_n += 1
                        _acc_alt += 1
                except Exception:
                    continue
    if alt_n > 0:
        try:
            tried.append({'stage': 'P2_upstream_multi', 'source': 'multi_lrc', 'ok': True,
                          'reason': '[recall-upstream] 每源上限=%d 入池=%d 同源备选=%d' % (src_k, len(raw_pool), alt_n)})
        except Exception:
            pass
        _upstream_shadow('p2_src_multi', {'n': len(raw_pool), 'src_k': src_k, 'alt_n': alt_n,
                                          'key': str((item or {}).get('key') or '')})
    if not raw_pool:
        return None

    # 跨源文本互证前置：歌名相关度中等偏低(10~24)的单源候选，若无其它曲库歌词文本互证则判错歌剔除；
    # 例如标题某行歌词搜到《雨爱》会被酷狗/网易/酷我多个源同时印证而保留，而长标题撞上《世界》只有单源且名分低则被剔除。
    import lyrics as _lyr_sim
    blobs = [_text_blob(x[2].get('lines')) for x in raw_pool]
    own_ns_list = [float(x[2].get('_orch_name_ns', x[2].get('name_ns') or 50.0)) for x in raw_pool]
    corrob = [0] * len(raw_pool)
    _rpids = [str(x[1] or '') for x in raw_pool]
    for i in range(len(raw_pool)):
        for j in range(len(raw_pool)):
            if i == j or (_rpids[i] and _rpids[i] == _rpids[j]):
                continue  # [recall-upstream] 同源（主候选与同源备选）不计跨源互证；旧池每源 1 个故结果不变
            # W38: 互证对方本身歌名相关度须 >=14（防同名异曲两个坏源仅凭文本雷同互相背书、绕过 own_ns<24 剔除）
            if own_ns_list[i] < 14.0 or own_ns_list[j] < 14.0:
                continue
            try:
                sim = _lyr_sim._text_sim(blobs[i], blobs[j])
            except Exception:
                sim = 0.0
            if sim >= 0.35:
                corrob[i] += 1
    cands = []
    for i, (sc, pid, rr) in enumerate(raw_pool):
        own_ns = float(rr.get('_orch_name_ns', rr.get('name_ns') or 50.0))
        rr['cross_corroborations'] = corrob[i]
        if own_ns < 24.0 and corrob[i] == 0:
            if isinstance(rescue_box, dict):
                rescue_box.setdefault('rejected', []).append((float(sc or 0), pid, dict(rr)))
            tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False,
                          'reason': '歌名相关度偏低(own_ns=%.1f)且无跨源文本互证，判为疑似错歌' % own_ns})
            continue
        # W41：本机 ASR 文本核验闸门——有本曲 ASR 缓存且无跨源互证时，官方曲库候选必须与真实人声文本吻合；
        # 否则判为疑似错歌（例如标题只剩「英文版」等泛词、曲库撞到同歌手另一首英文歌），交由后续 ASR 路径处理。
        if corrob[i] == 0:
            try:
                _g_ok, _g_why = _asr_corroboration_ok(rr, item, pid, own_ns)
            except Exception:
                _g_ok, _g_why = True, ''
            if not _g_ok:
                if isinstance(rescue_box, dict):
                    rescue_box.setdefault('rejected', []).append((float(sc or 0), pid, dict(rr)))
                tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': False, 'reason': _g_why})
                continue
        # 有跨源互证的中低名分候选给予小幅加分，鼓励被多源印证的真实歌词
        if corrob[i] > 0 and own_ns < 32.0:
            sc = round(sc + min(12.0, corrob[i] * 6.0), 2)
        tried.append({'stage': 'P2_lrc', 'source': pid, 'ok': True,
                      'reason': '合格候选 rank=%.1f own_ns=%.1f corrob=%d' % (sc, own_ns, corrob[i])})
        cands.append((sc, pid, rr))
        if isinstance(rescue_box, dict):
            rescue_box.setdefault('survivors', []).append((float(sc or 0), pid, dict(rr)))
    if not cands:
        return None
    # W63：本机 ASR 时间轴一致性择优（错版/错轴检测 + 保守整体平移校正），在跨源加分前完成
    # [recall-upstream] 旧主候选单独走既有 W63+跨源加分（与旧行为逐项一致，旧 cands[0] 保持第一）；
    # 同源备选另行做 W63 核验与跨源加分（只加给备选、不改旧主候选分数）后追加在主候选之后，全部进入 rerank 候选池。
    prim_cands = [c for c in cands if not (isinstance(c[2], dict) and c[2].get('recall_upstream_alt'))]
    alt_cands = [c for c in cands if isinstance(c[2], dict) and c[2].get('recall_upstream_alt')]
    try:
        prim_cands = _asr_timeline_rerank(prim_cands, item, dur, tried) or prim_cands
    except Exception:
        pass
    try:
        prim_cands = _cross_source_bonus(prim_cands, item) or prim_cands
    except Exception:
        pass
    if alt_cands:
        try:
            alt_cands = _asr_timeline_rerank(alt_cands, item, dur, tried) or alt_cands
        except Exception:
            pass
        try:
            import lyrics as _lyr_ab
            _prim_blobs = [_text_blob(c[2].get('lines')) for c in prim_cands]
            _alt_blobs = [_text_blob(c[2].get('lines')) for c in alt_cands]
            _prim_pids = [str(c[1] or '') for c in prim_cands]
            _alt_pids = [str(c[1] or '') for c in alt_cands]
            _na = len(alt_cands)
            _abon = [0.0] * _na
            for i in range(_na):
                for j in range(len(prim_cands)):
                    if _alt_pids[i] and _alt_pids[i] == _prim_pids[j]:
                        continue
                    try:
                        _sim = _lyr_ab._text_sim(_alt_blobs[i], _prim_blobs[j])
                    except Exception:
                        _sim = 0.0
                    if _sim >= 0.35:
                        _abon[i] += min(18.0, (_sim - 0.30) * 45.0)
                for j in range(i + 1, _na):
                    if _alt_pids[i] and _alt_pids[i] == _alt_pids[j]:
                        continue
                    try:
                        _sim = _lyr_ab._text_sim(_alt_blobs[i], _alt_blobs[j])
                    except Exception:
                        _sim = 0.0
                    if _sim >= 0.35:
                        _add = min(18.0, (_sim - 0.30) * 45.0)
                        _abon[i] += _add
                        _abon[j] += _add
            for i in range(_na):
                if _abon[i] > 0:
                    alt_cands[i] = (round(alt_cands[i][0] + _abon[i], 2), alt_cands[i][1], alt_cands[i][2])
                    try:
                        alt_cands[i][2]['cross_source_bonus'] = round(_abon[i], 1)
                    except Exception:
                        pass
            alt_cands.sort(key=lambda x: x[0], reverse=True)
        except Exception:
            pass
        cands = prim_cands + alt_cands
    else:
        cands = prim_cands
    # 自适应歌词工作流挂钩（默认零操作：L1规则清洗/跨度择优 + 门控触发的有限LLM版本纠偏）：
    # 仅调整已合格候选排序并完整保留中选 LRC 时间轴；规则安全弃答时让出 P2 交后续字幕/ASR 兜底。
    # P0 用户固化/手动对轴/unreliable 终态保护仍由 run_auto_pipeline 写缓存前统一把关，绝不绕过。
    try:
        import lyric_auto_prod as _lap_prod
        cands, _lap_abst = _lap_prod.rerank_lrc_cands(cands, item, dur, tried, ctx=ctx)
        if _lap_abst and not cands:
            return None
    except Exception:
        pass
    if not cands:
        return None
    best_sc, best_pid, best_res = cands[0]
    best_res['orch_score'] = best_sc
    best_res['orch_alts'] = [
        {'source': p, 'score': s, 'match': x.get('match'), 'lines': len(x.get('lines') or [])}
        for s, p, x in cands[1:4]
    ]
    return best_res


def _has_healthy_text(cached, item, dur):
    """P3 缓存词健康检查：仅文本与歌名/语种健康但时间轴需要重打的缓存才可用于重打轴。"""
    import lyrics as lyr
    if not isinstance(cached, dict) or not cached.get('ok') or len(cached.get('lines') or []) < 6:
        return ''
    lines = cached.get('lines') or []
    try:
        co, _ = lyr._credit_only_lines(lines)
        if co:
            return ''
    except Exception:
        pass
    mt = str(cached.get('match') or '')
    try:
        ok_rel, ns = lyr.song_name_relevant(mt, item, None)
    except Exception:
        ok_rel, ns = True, 40.0
    if not ok_rel and not cached.get('confirmed_by_user') and not cached.get('manual_aligned'):
        return ''
    ok_v, _ = lyr._validate_lines(lines, dur, True)
    # 时间轴本身健康则无需在 P3 重打（force_refresh 时 P1/P2 已先尝试新源）
    return 'healthy_words_bad_axis' if not ok_v else 'healthy_words_retime_verify'


def out_fail_generic_too_few(out, path_id, t0, tried, key):
    return {'ok': False, 'key': key, 'lines': [], 'error': '清洗制作名单/非唱词后有效歌词行不足，未硬配',
            'path_id': path_id, 'tried': tried, 'elapsed_sec': round(time.time() - t0, 2), 'smart_pending': False}


def _try_cached_vocal_align(rr, item, dur, zero_cache=False):
    """用磁盘已有的缓存人声 chars 对网络 LRC 做逐句对齐（allow_run=False：绝不新起 ASR 子进程/GPU）。"""
    if zero_cache or not isinstance(rr, dict) or not rr.get('lines') or rr.get('linewise_aligned'):
        return rr
    try:
        import lyrics as lyr
        key = _key_of(item)
        if len(lyr._lw_read_cached_chars(key, dur)) < 30:
            return rr
        nl, note, info = lyr._align_lines_linewise(
            rr['lines'], item, dur, allow_run=False, lock_wait=1, allow_multi=False)
        # 验收守卫：缓存人声对齐不得把开头主歌整段砍掉（如语种误听写 ASR 只在后半段凑出少量匹配就把首句推到 100s 后）
        if nl and info.get('applied') and int(info.get('anchors') or 0) >= 3:
            nl_ts = [float(x[0]) for x in nl if isinstance(x, (list, tuple)) and x]
            first_nl = min(nl_ts) if nl_ts else 0.0
            last_nl = max(nl_ts) if nl_ts else 0.0
            is_sub = bool(info.get('subset_extracted'))
            old_first_ok = max(35.0, dur * 0.20) if is_sub else max(28.0, dur * 0.16)
            max_first_ok = max(old_first_ok, dur * 0.30)
            min_keep_ok = int(len(rr['lines']) * (0.45 if is_sub else 0.65))
            # W95：现场/长前奏曲真人声本来就在 30% 处才进（如 292s 视频 78.6s 起唱），
            # 强锚点(>=6)且对齐后不超尾时允许超过旧阈值；弱锚点（ASR 误听写只在后半段凑少量匹配）仍按旧守卫拒绝。
            if first_nl > old_first_ok:
                _anc_n = int(info.get('anchors') or 0)
                if _anc_n < 6 or (dur and last_nl > dur * 1.05):
                    return rr
            if first_nl > max_first_ok or len(nl) < max(6, min_keep_ok):
                return rr
            rr = dict(rr)
            rr['lines'] = nl
            rr['linewise_aligned'] = True
            rr['asr_assisted'] = True
            rr['align_note'] = note or rr.get('align_note')
            if info.get('subset_extracted'):
                rr['subset_extracted'] = True
    except Exception:
        pass
    return rr


# ============================================================================
# W34 新一代歌词引擎 v2 旁路挂接（BM_LYRIC_ENGINE_V2 控制；W38 起默认 1=影子/预览，只写诊断不改输出）
#   0/未设置环境变量但显式设 0：关闭，不 import v2、不写日志、不改返回结构（与原链路逐字段等价）；
#   1：影子/预览模式——在 _finish 收敛点跑 v2，只写 lyric_v2_shadow.log 与 out['lyric_engine_v2']
#      诊断字段，绝不改变 out['lines'] 与实际落盘歌词；
#   2：合并模式——仅当 v2 ok 且 should_apply=True、非低置信、置信度>=阈值、无写保护标记、行覆盖充足时，
#      才把 v2 读音锚点重打轴结果并入 out['lines']（仍在原 _finish 写盘守卫内：write_cache / confirmed /
#      取消保护全部照旧生效）；任何不满足或异常一律回退旧链路。
#   可选环境变量：
#     BM_LYRIC_ENGINE_V2_BUDGET = auto|eco|balanced|quality（默认：影子 eco；合并 auto）
#     BM_LYRIC_ENGINE_V2_LLM    = 0|1（默认：影子 0；合并 1；未配置 LLM 端点时绑定优雅返回 None）
#     BM_LYRIC_ENGINE_V2_SEP    = 0|1（默认 0；显式开启且预算解析为 balanced/quality 且低置信才真跑分离）
#     BM_LYRIC_ENGINE_V2_GATEWAY= auto|offline（auto=生产目录 Gateway 真实探测；offline=v2 内置离线画像）
#     BM_LYRIC_ENGINE_V2_LOG    = 影子日志路径（默认 bili_music\lyric_v2_shadow.log）
# ============================================================================
V2_SWITCH_ENV = 'BM_LYRIC_ENGINE_V2'
V2_PROTECT_MARKERS = ('manual_aligned', 'confirmed_by_user', 'lyrics_unreliable', 'meme_unreliable')
V2_PURE_MARKERS = ('pure_instrumental', 'instrumental', 'music_only', 'is_pure_instrumental', 'no_lyrics')
_V2_GATEWAY_HOLDER = {'tried': False, 'gw': None}
_V2_MISSING = object()


def _v2_switch_mode():
    """读取 BM_LYRIC_ENGINE_V2：仅精确的 '1'（影子）/'2'（合并）生效，其余一律视为关闭。"""
    try:
        v = str(os.environ.get(V2_SWITCH_ENV, '1') or '1').strip()
    except Exception:
        return ''
    return v if v in ('1', '2') else ''


def _v2_flag(name, default=False):
    v = os.environ.get(name)
    if v is None or str(v).strip() == '':
        return bool(default)
    return str(v).strip().lower() in ('1', 'true', 'yes', 'on')


def _v2_log_path():
    p = str(os.environ.get('BM_LYRIC_ENGINE_V2_LOG') or '').strip()
    if p:
        return p
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lyric_v2_shadow.log')


def _v2_json_safe(obj, _depth=0):
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if obj == obj and obj not in (float('inf'), float('-inf')) else str(obj)
    if _depth > 4:
        return str(obj)[:200]
    if isinstance(obj, dict):
        return {str(k): _v2_json_safe(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_v2_json_safe(v, _depth + 1) for v in obj]
    return str(obj)[:200]


def _v2_log_shadow(rec):
    """追加一行 JSON 到影子日志；任何失败静默忽略，绝不影响主流程。"""
    try:
        import json as _json
        path = _v2_log_path()
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.isdir(parent):
            try:
                os.makedirs(parent, exist_ok=True)
            except Exception:
                pass
        line = _json.dumps(_v2_json_safe(rec), ensure_ascii=False, default=str)
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


def _v2_get_gateway():
    """懒加载生产目录 ai_capability_gateway.Gateway 单例；失败/offline 模式返回 None（走 v2 离线画像）。"""
    try:
        mode = str(os.environ.get('BM_LYRIC_ENGINE_V2_GATEWAY') or 'auto').strip().lower()
    except Exception:
        mode = 'auto'
    if mode in ('offline', '0', 'off'):
        return None
    if _V2_GATEWAY_HOLDER['tried']:
        return _V2_GATEWAY_HOLDER['gw']
    _V2_GATEWAY_HOLDER['tried'] = True
    gw = None
    try:
        import ai_capability_gateway as _gwmod
        gw = _gwmod.Gateway()
    except Exception:
        gw = None
    _V2_GATEWAY_HOLDER['gw'] = gw
    return gw


def _v2_protected_flags(out, cur0):
    """汇总旧链路结果/旧缓存上的写保护与纯音乐标记（命中任意一项 v2 一律不得合并）。"""
    flags = {}
    for src in (out if isinstance(out, dict) else {}, cur0 if isinstance(cur0, dict) else {}):
        for k in V2_PROTECT_MARKERS + V2_PURE_MARKERS:
            if src.get(k):
                flags[k] = True
    return flags


def _v2_query_of(item):
    """v2 识别对象：优先当前分 P 曲名，其次标题参照，最后原始标题。"""
    q = ''
    try:
        import lyrics as _lyr_q
        q = str(_lyr_q._part_title_of(item) or '').strip()
    except Exception:
        q = ''
    if not q:
        try:
            refs = _title_refs(item, [])
            q = str(refs[0] if refs else '').strip()
        except Exception:
            q = ''
    if not q:
        q = str((item or {}).get('title') or (item or {}).get('name') or '').strip()
    return q[:120]


def _v2_resolve_audio_path(item):
    """只接受 item 上已存在且可读的本地音频路径（绝不下载/转码/触网）。"""
    if not isinstance(item, dict):
        return ''
    for k in ('audio_path', 'audio_file', 'local_audio', 'local_path', 'file_path', 'media_path', 'path', 'file'):
        v = item.get(k)
        if isinstance(v, str) and v.strip() and os.path.isfile(v.strip()):
            return os.path.abspath(v.strip())
    return ''


def _v2_validate_lines(lines):
    """校验 v2 输出行：[[t, text], ...] 数值有限、时间单调递增、文本非空；非法返回 None。"""
    if not isinstance(lines, list) or len(lines) < 4:
        return None
    out = []
    prev = None
    for x in lines:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            return None
        try:
            t = float(x[0])
        except (TypeError, ValueError):
            return None
        try:
            import math as _math
            if not _math.isfinite(t) or t < 0:
                return None
        except Exception:
            return None
        txt = str(x[1] if x[1] is not None else '').strip()
        if not txt:
            return None
        if prev is not None and t < prev:
            return None
        prev = t
        out.append([round(t, 2), txt])
    return out


def _v2_compact_result(res):
    r = res if isinstance(res, dict) else {}
    st = r.get('stats') if isinstance(r.get('stats'), dict) else {}
    try:
        conf = float(r.get('confidence') or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    n_lines = len(r.get('lines') or []) if isinstance(r.get('lines'), list) else 0
    return {
        'ok': bool(r.get('ok')), 'status': str(r.get('status') or ''),
        'budget': str(r.get('budget') or ''), 'confidence': conf,
        'low_confidence': bool(r.get('low_confidence')), 'should_apply': bool(r.get('should_apply')),
        'used_llm': bool(r.get('used_llm')), 'used_vocal_sep': bool(r.get('used_vocal_sep')),
        'n_lines': n_lines,
        'origin_sources': sorted(set(str(x) for x in (r.get('origin_sources') or [])))[:8],
        'protected_markers': [str(x) for x in (st.get('protected_markers') or [])][:8],
        'llm_attempted': bool(st.get('llm_attempted')), 'llm_rejected': bool(st.get('llm_rejected')),
        'llm_reject_reason': str(st.get('llm_reject_reason') or '')[:120],
        'vocal_sep_attempted': bool(st.get('vocal_sep_attempted')),
        'vocal_sep_trigger': str(st.get('vocal_sep_trigger') or ''),
        'vocal_sep_error': str(st.get('vocal_sep_error') or '')[:160],
        'excluded_ai_count': int(st.get('excluded_ai_count') or 0),
        'cand_source': st.get('cand_source'), 'cand_cid': st.get('cand_cid'),
        'n_anchors': st.get('n_anchors'), 'mean_anchor_sim': st.get('mean_anchor_sim'),
        'strategy_used': st.get('strategy_used'),
    }


def _v2_finish_bypass(item, out, key, cur0, confirmed_cur, dur, path_id):
    """_finish 收敛点的 v2 旁路挂接。默认模式 0 直接原样返回；任何异常回退旧链路、绝不抛出。"""
    mode = _v2_switch_mode()
    if mode not in ('1', '2') or not isinstance(out, dict):
        return out
    snap = {k: out.get(k, _V2_MISSING) for k in (
        'lines', 'trans', 'phonetics', 'phon_hash', 'phon_ver', 'linewise_info',
        'has_time', 'time_ok', 'align_note', 'v2_retimed', 'lyric_engine_v2', 'lyric_v2_preview')}
    diag = {'mode': mode, 'applied': False, 'path_id': str(path_id or '')}
    try:
        lines = out.get('lines') if isinstance(out.get('lines'), list) else []
        if not lines:
            diag['reason'] = '无候选行可交给 v2'
            out['lyric_engine_v2'] = _v2_json_safe(diag)
            return out
        import lyric_engine_v2 as v2
        budget = str(os.environ.get('BM_LYRIC_ENGINE_V2_BUDGET') or '').strip().lower()
        if budget not in ('auto', 'eco', 'balanced', 'quality'):
            budget = 'auto' if mode == '2' else 'eco'
        allow_llm = _v2_flag('BM_LYRIC_ENGINE_V2_LLM', mode == '2')
        # 媒体梯度分离开关：默认模式 1 影子诊断不烧 GPU；模式 2 正式应用且媒体分离计划 auto=True 时自动开启
        _sep_auto_default = False
        if mode == '2':
            try:
                import media_tier_policy as _mtp0
                _sep_auto_default = bool(_mtp0.resolve_sep_plan().get('auto'))
            except Exception:
                _sep_auto_default = False
        allow_sep = _v2_flag('BM_LYRIC_ENGINE_V2_SEP', _sep_auto_default)
        query = _v2_query_of(item)
        try:
            dur_f = float(dur or 0.0)
        except (TypeError, ValueError):
            dur_f = 0.0
        norm_lines = []
        for x in lines:
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                try:
                    norm_lines.append([round(float(x[0]), 2), str(x[1])])
                except (TypeError, ValueError):
                    pass
        if not norm_lines:
            diag['reason'] = '候选行格式非法，跳过 v2'
            out['lyric_engine_v2'] = _v2_json_safe(diag)
            return out
        # 唯一候选 = 旧链路已选定的文本与时间轴（v2 只按本曲读音锚点重打轴，不引入新文本）
        cand = {
            'text_lines': [str(x[1]) for x in norm_lines],
            'timed_lines': norm_lines,
            'has_time': True,
            'source': str(out.get('source') or 'pipeline'),
            'match': str(out.get('match') or query)[:120],
            'cid': 'pipeline_current',
            'duration': dur_f,
        }
        asr_lines, asr_tag = [], ''
        try:
            import lyrics as lyr
            asr_lines, asr_tag = lyr._asr_cached_lines(item)
        except Exception:
            asr_lines, asr_tag = [], ''
        if not isinstance(asr_lines, list):
            asr_lines = []
        diag['asr_cache_tag'] = str(asr_tag or '')
        diag['asr_lines'] = len(asr_lines)
        protected = _v2_protected_flags(out, cur0)
        if protected:
            diag['protected_markers'] = sorted(protected.keys())
        audio_path = _v2_resolve_audio_path(item) if allow_sep else ''
        llm_fn, sep_fn, bind_state = None, None, {}
        if allow_llm or (allow_sep and audio_path):
            try:
                bindings = v2.build_real_bindings(budget=budget)
                if isinstance(bindings, dict):
                    llm_fn = bindings.get('llm_select') if allow_llm else None
                    sep_fn = bindings.get('vocal_sep') if (allow_sep and audio_path) else None
                    bind_state = bindings.get('state') if isinstance(bindings.get('state'), dict) else {}
                    diag['llm_configured'] = bool(bindings.get('llm_configured'))
            except Exception as e:
                diag['bindings_error'] = '%s: %s' % (e.__class__.__name__, str(e)[:120])
                llm_fn, sep_fn, bind_state = None, None, {}
        opts = {
            'enabled': True,
            'protected': protected,
            'existing_cache': cur0 if isinstance(cur0, dict) else {},
            'call_timeout_s': 6.0,
            'vocal_timeout_s': 300.0,
            'force_vocal_sep': False,
        }
        if dur_f > 0:
            opts['duration'] = dur_f
        gw = _v2_get_gateway() if (mode == '2' or budget != 'eco') else None
        if gw is not None:
            opts['gateway'] = gw
        res = v2.run_v2(query=query, audio_path=(audio_path or None), candidates=[cand],
                        asr_lines=(asr_lines or None), budget=budget,
                        llm_select=llm_fn, vocal_sep=sep_fn, opts=opts)
        compact = _v2_compact_result(res)
        diag.update(compact)
        if bind_state:
            diag['bindings'] = {k: bind_state.get(k) for k in (
                'llm_calls', 'llm_ok', 'llm_last', 'llm_last_error',
                'sep_calls', 'sep_ok', 'sep_last', 'sep_last_error') if k in bind_state}
        # -------- 模式 2：全部安全条件满足才允许合并 --------
        clean = None
        if mode == '2':
            why = ''
            min_conf = 0.62
            try:
                st0 = res.get('stats') if isinstance(res.get('stats'), dict) else {}
                min_conf = max(0.62, float(st0.get('apply_threshold') or 0.62))
            except (TypeError, ValueError):
                min_conf = 0.62
            v2_lines = res.get('lines') if isinstance(res.get('lines'), list) else []
            try:
                conf = float(res.get('confidence') or 0.0)
            except (TypeError, ValueError):
                conf = 0.0
            if not res.get('ok') or str(res.get('status') or '') != 'ok':
                why = 'v2 未成功(降级)'
            elif not bool(res.get('should_apply')):
                why = 'v2 should_apply=False'
            elif bool(res.get('low_confidence')):
                why = 'v2 低置信'
            elif conf < min_conf:
                why = 'v2 置信度 %.3f 低于阈值 %.2f' % (conf, min_conf)
            elif protected or compact.get('protected_markers'):
                why = '命中写保护标记'
            elif confirmed_cur is not None:
                why = '已有用户固化缓存'
            elif len(v2_lines) < max(4, int(len(norm_lines) * 0.8)):
                why = 'v2 行数覆盖不足(%d/%d)' % (len(v2_lines), len(norm_lines))
            else:
                clean = _v2_validate_lines(v2_lines)
                if not clean:
                    why = 'v2 输出行结构非法'
            if why:
                diag['apply_skipped_reason'] = why
                clean = None
            else:
                diag['applied'] = True
        # W38: 模式 1（影子/预览）把 v2 重打轴结果作为「待确认预览」随结果下发（不入缓存，不改 out['lines']），
        # 供前端「新引擎预览/采用」与低置信提示；采用与否由用户确认，旧链路输出保持原样。
        if mode == '1' and res.get('ok') and isinstance(res.get('lines'), list) and res.get('lines'):
            try:
                _pv_lines = _v2_validate_lines(res.get('lines')) or []
                diag['preview_lines'] = len(_pv_lines)
                out['lyric_v2_preview'] = _v2_json_safe({
                    'lines': _pv_lines[:300],
                    'confidence': round(float(res.get('confidence') or 0.0), 3),
                    'low_confidence': bool(res.get('low_confidence')),
                    'should_apply': bool(res.get('should_apply')),
                    'reason': str(res.get('reason') or '')[:200],
                    'source': str(res.get('budget') or ''),
                })
            except Exception:
                out.pop('lyric_v2_preview', None)
        else:
            out.pop('lyric_v2_preview', None)
        # 影子日志（模式 1/2 均记录；写日志失败静默）
        _v2_log_shadow({
            'ts': round(time.time(), 3), 'switch': V2_SWITCH_ENV, 'mode': mode,
            'key': str(key or ''), 'query': query, 'path_id': str(path_id or ''),
            'budget_req': budget, 'allow_llm': bool(llm_fn), 'allow_sep': bool(sep_fn),
            'diag': diag,
            'v2_lines': (res.get('lines') or [])[:120] if isinstance(res.get('lines'), list) else [],
        })
        if mode == '2' and clean:
            # 最后一步才替换 lines；此前/此后的任何异常都会按 snap 完整回滚
            out['lyric_engine_v2'] = _v2_json_safe(diag)
            n_old = len(norm_lines)
            out['lines'] = clean
            out['has_time'] = True
            out['time_ok'] = True
            if len(clean) != n_old:
                out.pop('trans', None)
            for _k in ('phonetics', 'phon_hash', 'phon_ver', 'linewise_info'):
                out.pop(_k, None)
            _note = '新一代歌词引擎v2读音锚点重打轴(置信度%.2f)' % float(res.get('confidence') or 0.0)
            _old_note = str(out.get('align_note') or '').strip()
            out['align_note'] = (_old_note + '；' + _note) if (_old_note and _note not in _old_note) else _note
            out['v2_retimed'] = True
            return out
        out['lyric_engine_v2'] = _v2_json_safe(diag)
        return out
    except Exception as e:
        # 任何异常回退旧链路：恢复 hook 前字段，仅保留可选诊断
        for k, v in snap.items():
            if v is _V2_MISSING:
                out.pop(k, None)
            else:
                out[k] = v
        try:
            diag['applied'] = False
            diag['error'] = '%s: %s' % (e.__class__.__name__, str(e)[:160])
            out['lyric_engine_v2'] = _v2_json_safe(diag)
            _v2_log_shadow({'ts': round(time.time(), 3), 'switch': V2_SWITCH_ENV, 'mode': mode,
                            'key': str(key or ''), 'path_id': str(path_id or ''), 'diag': diag})
        except Exception:
            pass
        return out


_P4_NS_HARD_TASKS = ('full_align_single', 'long_mix', 'mashup', 'partial_clip')
_P4_NS_MODE_RANK = {'none': 0, 'off': 0, 'fast': 1, 'enhanced': 2, 'full': 3, 'max': 4}
_P4_NS_MIN_SIZE_B = 3.0
_P4_NS_LOCAL_MAX_SIZE_B = 14.0


def _p4_new_skill_mode_name():
    """路由模式：env（默认，仅 BM_NEW_SKILL=1 开启，保持现网不变）/ auto（按任务/档位/场景+provider 能力）。"""
    return 'auto' if str(os.environ.get('BM_NEW_SKILL_MODE') or '').strip().lower() == 'auto' else 'env'


def _p4_new_skill_on():
    """兼容旧接口：BM_NEW_SKILL=1 全局强制开；默认关闭。auto 模式下最终是否启用由 _p4_new_skill_route 决定。"""
    return str(os.environ.get('BM_NEW_SKILL') or '').strip() == '1'


def _p4_ns_model_size_b(spec):
    """从 provider id/model/label 粗略解析参数规模（单位 B）；解析不到返回 None（由能力校验保守处理）。"""
    if not isinstance(spec, dict):
        return None
    txt = ' '.join(str(spec.get(k) or '') for k in ('id', 'model', 'label')).lower()
    best = None
    try:
        for m in re.finditer(r'(?<![a-z0-9.])(\d+)(?:[._](\d+))?\s*b(?![a-z0-9])', txt):
            v = float(m.group(1) + ('.' + m.group(2) if m.group(2) else ''))
            if v > 0 and (best is None or v > best):
                best = v
    except Exception:
        best = None
    if best is None:
        m2 = re.search(r'e(\d+(?:\.\d+)?)b(?![a-z0-9])', txt)
        if m2:
            try:
                best = float(m2.group(1))
            except Exception:
                best = None
    return best


def _p4_ns_provider_cap(pid, want_kind=None):
    """校验 provider 是否适合新 Skill，返回 (ok, size_b, tier, why)。只读 provider_info，不联网、不拉起模型。
    规则：仅 local/online（online 需 has_key）；want_kind 可限定 local/online（自动挑选用）；
    规模 <3B（含 ≤2B）拒绝；本地规模未知保守拒绝；
    BM_NEW_SKILL_ALLOW_SMALL=1 仅用于实验放行，默认不设。
    """
    pid = str(pid or '').strip()
    if not pid:
        return False, None, '', 'provider 为空'
    try:
        import lyric_llm_router as _llr
        spec = _llr.provider_info(pid) or {}
    except Exception as e:
        return False, None, '', 'provider 查询异常：%s' % _p4_ns_scrub(e, 50)
    if not spec:
        return False, None, '', '未知 provider：%s' % pid
    kind = str(spec.get('kind') or '')
    if kind not in ('local', 'online'):
        return False, None, '', '不支持的 provider 类型：%s' % (kind or '?')
    if want_kind and kind != want_kind:
        return False, None, '', 'provider 类型=%s 不符合要求(%s)：%s' % (kind or '?', want_kind, pid)
    if kind == 'online' and not spec.get('has_key'):
        return False, None, '', 'provider 缺少密钥：%s' % pid
    size_b = _p4_ns_model_size_b(spec)
    allow_small = str(os.environ.get('BM_NEW_SKILL_ALLOW_SMALL') or '').strip() == '1'
    if size_b is not None and size_b < _P4_NS_MIN_SIZE_B - 0.05:
        if not allow_small:
            return False, size_b, '', 'provider 规模 %.1fB 低于 3B 门槛（≤2B 不启用新 Skill）：%s' % (size_b, pid)
    elif kind == 'local' and size_b is None:
        if not allow_small:
            return False, None, '', '本地 provider 规模未知（保守拒绝）：%s' % pid
    if size_b is None:
        tier = 'online'
    elif size_b >= 9.0:
        tier = '9b+'
    elif size_b >= 4.0:
        tier = '4b'
    else:
        tier = '3b'
    return True, size_b, tier, 'ok'


def _p4_ns_scrub(v, n=60):
    """异常/说明文本脱敏：去掉 URL 与疑似密钥片段并截断，避免把 base_url/key 写入 tried/route。"""
    t = str(v if v is not None else '')
    try:
        t = re.sub(r'https?://[^\s\'"，；）)\]]+', '<url>', t)
        t = re.sub(r'(?i)(sk-|bearer\s+)[A-Za-z0-9_\-\.]{4,}', '<redacted>', t)
    except Exception:
        pass
    return t[:n]


def _p4_ns_bool(v):
    """宽松布尔（偏好字段可能是 bool/0/1/字符串）；不抛错。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _p4_ns_online_allowed(prefs, scene='', view=None):
    """只读判断本次是否允许在线官方 API（仅 max 档且用户显式 allow_online_api=True，或决策明确 max+online）。
    返回 (allow, why)。不联网、不输出密钥/URL；异常保守返回 False。决策被钳制到非 max 档时不使用在线。
    """
    try:
        v = view if isinstance(view, dict) else {}
        mp = v.get('model_plan') if isinstance(v.get('model_plan'), dict) else {}
        vm = str(v.get('mode') or '').strip().lower()
        act = str(v.get('action') or '').strip().lower()
        if act in ('subtitle_off', 'abstain', 'recall_first') or vm in ('none', 'off'):
            return False, '决策动作/档位=%s/%s 不允许在线' % (act or '?', vm or '?')
        if mp.get('online') is True and vm == 'max':
            return True, '决策 model_plan.online=True 且档位=max'
        if vm in ('fast', 'enhanced', 'full'):
            return False, '决策档位=%s（非 max），不选在线' % vm
        p = prefs if isinstance(prefs, dict) else {}
        if _p4_ns_bool(p.get('game_mode')):
            return False, 'game_mode 开启，不选在线'
        if not _p4_ns_bool(p.get('allow_online_api')):
            return False, 'allow_online_api 未开启'
        sc = str(scene or '').strip().lower()
        scenes = p.get('scenes') if isinstance(p.get('scenes'), dict) else {}
        scm = 'auto'
        if sc and isinstance(scenes.get(sc), dict):
            scm = str(scenes[sc].get('mode') or 'auto').strip().lower() or 'auto'
        gm = str(p.get('mode') or 'auto').strip().lower() or 'auto'
        eff = scm if scm != 'auto' else gm
        if eff == 'max':
            return True, '偏好有效档位=max 且 allow_online_api=True'
        return False, '偏好有效档位=%s（非 max），不选在线' % (eff or '?')
    except Exception as e:
        return False, '在线许可判断异常保守不使用：%s' % _p4_ns_scrub(e, 50)


def _p4_ns_online_candidates():
    """只读列出候选在线 provider id，按偏好顺序（DEFAULT_ONLINE_CANDIDATES 优先，再补 list_provider_ids 其余）。
    仅调用只读函数；不联网、不拉模型、不输出密钥或 URL。
    """
    order = []
    try:
        import lyric_auto_policy as _lap_o
        for p in (getattr(_lap_o, 'DEFAULT_ONLINE_CANDIDATES', ()) or ()):
            p = str(p or '').strip()
            if p and p not in order:
                order.append(p)
    except Exception:
        pass
    try:
        import lyric_llm_router as _llr_o
        fn = getattr(_llr_o, 'list_provider_ids', None)
        if callable(fn):
            for p in (fn() or []):
                p = str(p or '').strip()
                if p and p not in order:
                    order.append(p)
    except Exception:
        pass
    return order


def _p4_pick_new_skill_provider(allow_online=False):
    """为新 Skill 选 provider，返回 (pid, 说明)。不硬编码端口/密钥、不联网探测/下载、不自动拉起模型。
    - 显式 BM_NEW_SKILL_PROVIDER 最高优先，但必须通过能力校验（≤2B/本地规模未知/缺密钥拒绝并记录原因）；
    - allow_online=True（仅 max 档且用户显式 allow_online_api=True 或决策明确 max+online）时，优先选已配
      官方密钥的在线 provider（kind=online 且 has_key）；无可用在线再回退本地；
    - 自动挑选只从 detect_local_running() 的已运行本地 provider 中按参数规模选 9B/4B/3B，
      跳过 ≤2B 与 >14B 本地超大模型（本机显存放不下，仅显式/在线）；
    - 无合格 provider 返回 ('', 原因)，由调用方回退原 linewise；说明文本不含密钥/URL/base_url。
    """
    pid = str(os.environ.get('BM_NEW_SKILL_PROVIDER') or '').strip()
    if pid:
        ok, size_b, tier, why = _p4_ns_provider_cap(pid)
        if not ok:
            return '', '显式 provider 不合格：%s' % why
        return pid, '显式指定（%s，%s）' % (tier, ('%.1fB' % size_b) if size_b is not None else '在线')
    online_bad = []
    if allow_online:
        try:
            online_ids = _p4_ns_online_candidates()
        except Exception:
            online_ids = []
            online_bad.append('在线候选列表异常')
        if not online_ids:
            online_bad.append('无候选在线 provider')
        for opid in online_ids:
            ok, size_b, tier, why = _p4_ns_provider_cap(opid, want_kind='online')
            if not ok:
                if why:
                    online_bad.append('%s(%s)' % (str(opid), why))
                continue
            return str(opid), '在线官方 API 优先（max+allow_online_api，已配密钥，%s）' % tier
    bad = []
    try:
        import lyric_auto_policy as _lap
        running = list(_lap.detect_local_running() or [])
    except Exception as e:
        note = ('；在线不可用（%s）' % '；'.join(online_bad[:2])[:80]) if (allow_online and online_bad) else ''
        return '', '本地 provider 探测异常：%s%s' % (_p4_ns_scrub(e, 50), note)
    best = None
    for idx, cand in enumerate(running):
        ok, size_b, tier, why = _p4_ns_provider_cap(cand, want_kind='local')
        if ok and size_b is not None and size_b > _P4_NS_LOCAL_MAX_SIZE_B:
            ok, why = False, '本地规模 %.1fB 超出自动选择上限 %.0fB（显存放不下，仅显式指定/在线）' % (
                size_b, _P4_NS_LOCAL_MAX_SIZE_B)
        if not ok:
            if why:
                bad.append('%s(%s)' % (str(cand), why))
            continue
        key = (float(size_b if size_b is not None else 0.0), -idx)
        if best is None or key > (best[0], best[1]):
            best = (key[0], key[1], str(cand), tier)
    onote = ('；在线不可用：%s' % '；'.join(online_bad[:2])[:100]) if (allow_online and online_bad) else ''
    if best is not None:
        return best[2], '自动选择已运行本地 provider（%s，%.1fB）%s' % (best[3], best[0], onote)
    if bad:
        return '', '无合格本地 provider（%s）%s' % ('；'.join(bad[:3])[:140], onote[:120])
    return '', '无已启动的本地 provider（不自动拉起模型）%s' % onote[:120]


def _p4_ns_quality_view(item, ctx=None):
    """只读获取任务/档位/场景决策，返回 (view_dict, source)。优先复用 ctx.meta 已算好的 gate 结果避免重复计算；
    其次只读调用 lyric_quality_policy.choose_quality_mode（内部复用 lyric_task_router.classify_task），
    再退 classify_task；全部失败返回 ({}, 'error')，由调用方保守不启用。绝不抛异常、不写文件、不触网。
    """
    try:
        meta = getattr(ctx, 'meta', None)
        if isinstance(meta, dict):
            for k in ('quality_decision', 'quality_gate', 'q_gate'):
                v = meta.get(k)
                if isinstance(v, dict) and k != 'quality_decision' and isinstance(v.get('decision'), dict):
                    v = v['decision']
                if isinstance(v, dict) and (v.get('mode') or v.get('task_type')):
                    return v, 'ctx.meta.' + k
    except Exception:
        pass
    try:
        item_d = dict(item or {}) if isinstance(item, dict) else {}
    except Exception:
        item_d = {}
    scenario = ''
    try:
        scenario = str(item_d.get('scenario') or '').strip()
        if not scenario:
            scenario = str(os.environ.get('BM_QUALITY_SCENARIO') or '').strip()
        if not scenario:
            import lyric_auto_prod as _lap_q
            scenario = str((_lap_q._quality_play_mode_scenario() or ('', ''))[0] or '').strip()
    except Exception:
        scenario = ''
    if not scenario:
        scenario = 'daily_listen'
    try:
        import lyric_quality_policy as _lqp
        try:
            _u_pref = _lqp.load_prefs()
        except Exception:
            _u_pref = _lqp.default_prefs()
        dec = _lqp.choose_quality_mode(item_d, None, None, scenario=scenario, user_pref=_u_pref)
        if isinstance(dec, dict) and (dec.get('mode') or dec.get('task_type')):
            return dec, 'choose_quality_mode(%s)' % scenario
    except Exception:
        pass
    try:
        import lyric_task_router as _ltr
        rr = _ltr.classify_task(item_d, None, None)
        if isinstance(rr, dict) and rr.get('task_type'):
            return {'task_type': rr.get('task_type'), 'route': rr.get('route'),
                    'difficulty': rr.get('difficulty'), 'scene': scenario}, 'classify_task(%s)' % scenario
    except Exception:
        pass
    return {}, 'error'


def _p4_new_skill_route(item, ctx=None):
    """P4 新 Skill 路由决策，返回 dict(on, reason, mode, task_type, difficulty, scene, qmode, qsource,
    provider_pid, provider_why, online_allowed, online_why)。
    - env 模式（默认）：仅 BM_NEW_SKILL=1 开启，其余一律关闭（现网行为不变，不导入策略模块）；
    - auto 模式：BM_NEW_SKILL=1 强制开 / 0 强制关；否则仅 hard 任务（任务类型在 _P4_NS_HARD_TASKS 或 difficulty=hard，
      且档位不是显式 fast）或 karaoke/display 场景且档位 full/max 才进入 provider 校验；
      普通歌（fast_single/enhanced_single 且 daily 或 enhanced 档）不启用，保留旧低成本路径；
    - 在线官方 API 仅在 max 档且用户显式 allow_online_api=True（或决策 model_plan.online=True 且 max）时优先，
      其他档位/未允许/无密钥一律只用本地；前置 gate（subtitle off / game_mode 等）已拦截的不会到达这里；
    - 任何情况下都要 provider 能力合格（≥3B 本地或已配密钥的在线）才启用；无合格 provider/异常/未知一律不启用。
    """
    out = {'on': False, 'reason': '', 'mode': _p4_new_skill_mode_name(), 'task_type': '', 'difficulty': '',
           'scene': '', 'qmode': '', 'qsource': '', 'provider_pid': '', 'provider_why': '',
           'online_allowed': False, 'online_why': ''}
    view = {}
    try:
        flag = str(os.environ.get('BM_NEW_SKILL') or '').strip()
        mode = out['mode']
        if flag == '0':
            out['reason'] = '%s:BM_NEW_SKILL=0 强制关' % mode
            return out
        forced = (flag == '1')
        if mode != 'auto':
            if not forced:
                out['reason'] = 'env:BM_NEW_SKILL 未设为 1（默认关闭，原 linewise 路径不变）'
                return out
            out['on'] = True
            out['reason'] = 'env:BM_NEW_SKILL=1 强制开'
        else:
            if forced:
                out['on'] = True
                out['reason'] = 'auto:BM_NEW_SKILL=1 强制开'
            else:
                view, src = _p4_ns_quality_view(item, ctx)
                out['qsource'] = src
                if not isinstance(view, dict) or not view:
                    out['reason'] = 'auto:无法确定任务/档位（%s），保守不启用' % (src or '无决策')
                    return out
                task = str(view.get('task_type') or '').strip()
                diff = str(view.get('difficulty') or '').strip().lower()
                scene = str(view.get('scene') or '').strip().lower()
                qmode = str(view.get('mode') or view.get('requested_mode') or '').strip().lower()
                action = str(view.get('action') or '').strip().lower()
                out.update({'task_type': task, 'difficulty': diff, 'scene': scene, 'qmode': qmode})
                if not task:
                    out['reason'] = 'auto:任务类型未知，保守不启用'
                    return out
                if task in ('instrumental', 'unknown_identity'):
                    out['reason'] = 'auto:任务=%s 不启用新 Skill' % task
                    return out
                if action in ('subtitle_off', 'abstain', 'recall_first') or qmode in ('none', 'off'):
                    out['reason'] = 'auto:策略动作/档位=%s/%s 不启用新 Skill' % (action or '?', qmode or '?')
                    return out
                if scene in ('wallpaper', 'screensaver', 'bigscreen', 'bigscreen_mv', 'display_mv'):
                    scene = 'display'
                elif scene in ('ktv', 'karaoke_hardsub'):
                    scene = 'karaoke'
                elif scene not in ('daily_listen', 'karaoke', 'display'):
                    scene = 'daily_listen'
                out['scene'] = scene
                rank = _P4_NS_MODE_RANK.get(qmode, 0)
                hard = (task in _P4_NS_HARD_TASKS) or (diff == 'hard')
                if hard:
                    # 按场景精度：日常听歌 hard 也仅 full/max 才上重流程（daily auto=enhanced 保留旧低档）；K歌/展示 enhanced 即可
                    _need_rank = _P4_NS_MODE_RANK['full'] if scene == 'daily_listen' else _P4_NS_MODE_RANK['enhanced']
                    if rank >= _need_rank or not qmode:
                        out['on'] = True
                        out['reason'] = 'auto:hard 任务（task=%s diff=%s scene=%s mode=%s）' % (
                            task, diff or '?', scene, qmode or '?')
                    else:
                        out['reason'] = 'auto:hard 任务但场景/档位=%s/%s 未达门槛（daily需full，K歌/展示需enhanced），保留旧路径' % (
                            scene, qmode or '?')
                elif scene in ('karaoke', 'display') and rank >= _P4_NS_MODE_RANK['full']:
                    out['on'] = True
                    out['reason'] = 'auto:%s 场景高档位（task=%s mode=%s）' % (scene, task, qmode)
                else:
                    out['reason'] = 'auto:普通歌/低档位（task=%s diff=%s scene=%s mode=%s），保留旧低成本路径' % (
                        task, diff or '?', scene, qmode or '?')
        if out['on']:
            _o_allow, _o_why = False, ''
            try:
                import lyric_quality_policy as _lqp_o
                try:
                    _o_pref = _lqp_o.load_prefs()
                except Exception:
                    _o_pref = _lqp_o.default_prefs()
            except Exception:
                _o_pref = {}
            try:
                _o_allow, _o_why = _p4_ns_online_allowed(_o_pref, out.get('scene') or '', view)
            except Exception as e:
                _o_allow, _o_why = False, '在线许可判断异常保守不使用：%s' % _p4_ns_scrub(e, 50)
            out['online_allowed'], out['online_why'] = bool(_o_allow), str(_o_why or '')[:120]
            try:
                pid, pwhy = _p4_pick_new_skill_provider(allow_online=bool(_o_allow))
            except Exception as e:
                pid, pwhy = '', 'provider 选择异常：%s' % _p4_ns_scrub(e, 50)
            out['provider_pid'], out['provider_why'] = pid, pwhy
            if not pid:
                out['on'] = False
                out['reason'] = out['reason'] + '；无合格 provider：' + str(pwhy)
            else:
                out['reason'] = out['reason'] + '；provider=%s（%s）' % (pid, pwhy)
        return out
    except Exception as e:
        out['on'] = False
        out['reason'] = '路由异常保守不启用：%s' % _p4_ns_scrub(e, 80)
        return out



def _p4_ns_cid(cand, idx):
    """与 lyric_new_skill._cand_to_pool_entry 保持一致的候选 ID 规则。"""
    if isinstance(cand, dict):
        return str(cand.get('candidate_id') or cand.get('id') or ('C%d' % (idx + 1)))
    return 'C%d' % (idx + 1)


def _p4_ns_find_hit(res, pool):
    """把 run_new_skill 返回的 chosen_candidate/candidate_id 映射回 orig_pool 命中项。"""
    targets = []
    for k in ('candidate_id', 'chosen_candidate'):
        v = (res or {}).get(k)
        if isinstance(v, dict):
            v = v.get('candidate_id') or v.get('id')
        v = str(v or '').strip()
        if v and v not in targets:
            targets.append(v)
    if not targets:
        return None, ''
    for idx, cand in enumerate(pool or []):
        cid = _p4_ns_cid(cand, idx)
        if cid not in targets:
            continue
        if isinstance(cand, dict):
            return cand, cid
        if isinstance(cand, (list, tuple)) and len(cand) >= 3 and isinstance(cand[2], dict):
            rr = dict(cand[2])
            if not rr.get('source'):
                rr['source'] = str(cand[1] or '')
            return rr, cid
    return None, targets[0]


def _p4_new_skill_try(item, clean_asr, orig_pool, dur, provider_pid, timeout=30.0):
    """调用新 Skill；仅 ok 且 verdict=accept/status=accepted 且有效行 >=4 时构造 P4 结果。
    返回 (rr_or_None, tried_entry)，任何失败/异常/超时均只返回失败记录，绝不抛错。
    """
    t_ns = time.time()

    def _fail(why, **kw):
        entry = {'stage': 'P4_new_skill', 'ok': False, 'reason': ('新 Skill：' + str(why))[:180],
                 'ms': round((time.time() - t_ns) * 1000)}
        entry.update(kw)
        return None, entry

    if not str(provider_pid or '').strip():
        return _fail('无可用 provider')
    if not isinstance(orig_pool, (list, tuple)) or not orig_pool:
        return _fail('原词候选池为空')
    if not clean_asr:
        return _fail('ASR 行为空')
    try:
        import lyric_new_skill as _lns
    except Exception as e:
        return _fail('模块不可用：%s' % str(e)[:80], error=type(e).__name__)
    try:
        res = _lns.run_new_skill(item, clean_asr, orig_pool, provider_pid=str(provider_pid),
                                 timeout=float(timeout or 30.0))
    except TimeoutError as e:
        return _fail('超时：%s' % str(e)[:80], error='TimeoutError')
    except Exception as e:
        return _fail('异常：%s' % str(e)[:100], error=type(e).__name__)
    if not isinstance(res, dict):
        return _fail('返回非字典：%s' % type(res).__name__)
    status = str(res.get('status') or '')
    verdict = str(res.get('verdict') or '')
    diag = {'status': status, 'verdict': verdict}
    if not (bool(res.get('ok')) and (verdict == 'accept' or status == 'accepted')):
        why = res.get('reasons') or []
        if isinstance(why, (list, tuple)):
            why = ','.join(str(x) for x in why[:3])
        return _fail('未通过（ok=%s status=%s verdict=%s%s）' % (
            bool(res.get('ok')), status, verdict, ((' reasons=' + str(why)[:60]) if why else '')), **diag)
    lines = []
    for ln in (res.get('final_lines') or []):
        if not (isinstance(ln, (list, tuple)) and len(ln) >= 2):
            continue
        try:
            ts = float(ln[0])
        except Exception:
            continue
        txt = str(ln[1] if ln[1] is not None else '').strip()
        if not txt or ts != ts or ts in (float('inf'), float('-inf')) or ts < 0:
            continue
        lines.append([round(ts, 2), txt])
    if len(lines) < 4:
        return _fail('有效行数不足（%d < 4）' % len(lines), **diag)
    hit, cid = _p4_ns_find_hit(res, orig_pool)
    if hit is None:
        return _fail('命中候选无法映射回原词池（cid=%s）' % (cid or '?'), **diag)
    rr = dict(hit)
    rr['lines'] = lines
    rr['new_skill'] = True
    rr['new_skill_path'] = 'P4_new_skill'
    rr['new_skill_version'] = str(res.get('version') or '')
    rr['new_skill_candidate_id'] = cid
    rr['new_skill_verdict'] = verdict or status
    rr['asr_assisted'] = True
    rr['has_time'] = True
    rr['time_ok'] = True
    rr['align_note'] = '新 Skill 全栈对齐（候选 %s，%d 行，%s）' % (cid, len(lines), verdict or status)
    entry = {'stage': 'P4_new_skill', 'source': str(rr.get('source') or ''), 'ok': True,
             'reason': '新 Skill 对齐 %d 行（候选 %s，%s）' % (len(lines), cid, verdict or status),
             'ms': round((time.time() - t_ns) * 1000)}
    return rr, entry


# ===== W55：听歌识曲歌词候选自动兜底（免手动点「应用识曲歌词」） =====
def _songid_auto_candidate(item, key):
    """读取本曲识曲结果与识曲歌词候选；仅在「可信 + 标题与本视频吻合」时返回 (res, meta)。
    不写任何缓存；只给自动管线多一个可靠候选（解决 7 分钟《桃源恋歌》等 MMD/脏标题自动搜不到词）。"""
    try:
        import json as _json_s
        import lyrics as _lyr_s
        key = str(key or '')
        if not key:
            return None, None
        sp = os.path.join(_lyr_s.LYRIC_DIR, _lyr_s._safe_key(key) + '.songid_lyric.json')
        rp = os.path.join(_lyr_s.LYRIC_DIR, _lyr_s._safe_key(key) + '.songid.json')
        if not os.path.isfile(sp):
            return None, None
        rec = {}
        if os.path.isfile(rp):
            try:
                rec = _json_s.load(open(rp, 'r', encoding='utf-8')) or {}
            except Exception:
                rec = {}
        if rec and (rec.get('title_conflict') or rec.get('trusted') is False or rec.get('matched') is False):
            return None, None
        d = _json_s.load(open(sp, 'r', encoding='utf-8')) or {}
        lo = d.get('lyric') if isinstance(d.get('lyric'), dict) else d
        lines = lo.get('lines') or []
        if not lo.get('ok') or len(lines) < 3:
            return None, None
        stitle = str(rec.get('title') or '').strip()
        artist = str(rec.get('artist') or '').strip()
        # 标题吻合校验：识曲歌名需出现在视频标题/别名/歌词候选匹配里（防止《青衣》被识成《好可惜》这类错歌）
        vtitle = str((item or {}).get('title') or '')
        try:
            aliases = [str(x) for x in (rec.get('aliases') or []) if x]
        except Exception:
            aliases = []
        title_ok = False
        if stitle:
            # 去版本后缀的本体也参与比对（「桃源恋歌 (Live)」取「桃源恋歌」）；只用视频标题/别名，不用识曲自带的 match（会自证）
            _st_base = re.sub(r'[（(\[【][^）)\]】]*[）)\]】]', '', stitle).strip()
            _st_cands = [x for x in (stitle, _st_base) if x]
            if any(s and (s in vtitle or any(s in a for a in aliases)) for s in _st_cands):
                title_ok = True
            else:
                try:
                    import difflib
                    for s in _st_cands:
                        if difflib.SequenceMatcher(None, s, vtitle).ratio() >= 0.45:
                            title_ok = True
                            break
                except Exception:
                    pass
        meta = {'title': stitle, 'artist': artist} if stitle else None
        if not title_ok:
            return None, meta
        res = {
            'ok': True, 'key': key,
            'source': str(lo.get('source') or 'netease'),
            'source_name': str(lo.get('source_name') or '听歌识曲·网易云音乐'),
            'match': str(lo.get('match') or ('%s - %s' % (stitle, artist)).strip(' -')),
            'lines': [[round(float(x[0]), 2), str(x[1])] for x in lines if isinstance(x, (list, tuple)) and len(x) >= 2],
            'has_time': True, 'time_ok': True,
            'auto_offset': lo.get('auto_offset') or rec.get('lyric_offset') or 0,
            'songid_auto': True,
        }
        if len(res['lines']) < 3:
            return None, meta
        # W99：识曲缓存此前绕过 _is_version_mismatch，导致 Instrumental / Eng Ver. / German Version /
        # DJ冷冰冰 等错版本直接免确认采用；复用既有版本守卫，不通过则交 P2 曲库按本曲重选
        _sid_ver_why = _is_version_mismatch(res, item)
        if _sid_ver_why:
            return None, None
        # W96：识曲缓存可能命中另一版本（如 Live 版词覆盖到 116s 而视频只有 95s），超尾严重则不自动采用，交给 P2 曲库按本曲重选
        try:
            _dur_sid = float((item or {}).get('duration') or 0.0)
            if _dur_sid > 30.0:
                _ov_sid, _ = _lyr_s.lyric_overrun_bad(res['lines'], _dur_sid)
                if _ov_sid:
                    return None, None
        except Exception:
            pass
        return res, meta
    except Exception:
        return None, None


def run_auto_pipeline(item, force_refresh=False, task_ctx=None, on_progress=None,
                      exclude_sources=None, allow_local_asr=None, cloud_asr_fallback=None,
                      budget_sec=60.0, bilibili_timeout=10.0, lrc_timeout=14.0, kuwo_timeout=8.0,
                      retime_timeout=12.0, asr_timeout=60.0, asr_max_dur=600.0, asr_max_sec=0,
                      zero_cache=False, write_cache=True, respect_manual_lock=True, asr_rebuild=False,
                      respect_instrumental=True, respect_unreliable=True, manual_override=False):
    """统一自动歌词入口。返回完整结果 dict（含 path_id / tried / elapsed_sec / cancelled 等）。

    W53 manual_override=True：仅由「用户手动点击生成」入口显式传入——不再被 P0 固化锁短路返回旧固化歌词，
    真正跑生成流程得到新歌词返回当前会话；但绝不写/覆盖已固化缓存（固化缓存原样保留，下次重播仍命中原固化），
    只有用户再次显式「固化」才覆盖。自动/后台 force、预生成、自愈、测试 zero_cache 一律不传此参数（保持 P0 保护）。
    """
    import lyrics as lyr
    key = _key_of(item)
    t0 = time.time()
    deadline = t0 + max(5.0, float(budget_sec))
    exclude = set(exclude_sources or ())

    own_ctx = False
    if task_ctx is None:
        task_ctx = tm.begin(key, kind='auto_pipeline', force_refresh=False)
        own_ctx = True
    ctx = task_ctx
    meta = dict(ctx.meta or {})
    if allow_local_asr is None:
        allow_local_asr = meta.get('allow_local_asr')
    if allow_local_asr is None:
        allow_local_asr = tm.local_auto_enabled()
    if cloud_asr_fallback is None:
        cloud_asr_fallback = meta.get('cloud_asr_fallback', False)
    asr_timeout = float(meta.get('asr_timeout', asr_timeout) or asr_timeout)

    dur = _dur_of(item)
    # W56：资源感知降级阶梯 L0 旗舰 / L1 标准16GB / L2 紧凑8GB / L3 最低（只 B站现成字幕+缓存+提示）。
    # 模型是否/用哪个由 W56-A Capability Router 决定（本包不直连模型/不独立选型）；模块缺失/关闭/异常保持原管线。
    w56_pol = _w56_policy(item, allow_local_asr=allow_local_asr,
                          manual=bool(force_refresh or manual_override or meta.get('w56_manual')),
                          force_refresh=force_refresh, meta=meta)
    w56_level = str((w56_pol or {}).get('level') or '') or None
    w56_stages = dict((w56_pol or {}).get('stages') or {})
    w56_to = dict((w56_pol or {}).get('timeouts') or {})
    if w56_pol is not None:
        try:
            budget_sec = min(float(budget_sec), float(w56_pol.get('budget_sec') or budget_sec))
            deadline = t0 + max(5.0, float(budget_sec))
            if w56_to.get('bilibili_s'):
                bilibili_timeout = min(float(bilibili_timeout), float(w56_to['bilibili_s']))
            if w56_to.get('lrc_s'):
                lrc_timeout = min(float(lrc_timeout), float(w56_to['lrc_s']))
            if w56_to.get('kuwo_s'):
                kuwo_timeout = min(float(kuwo_timeout), float(w56_to['kuwo_s']))
            if w56_to.get('retime_s'):
                retime_timeout = min(float(retime_timeout), float(w56_to['retime_s']))
            if w56_to.get('asr_s') and w56_stages.get('run_asr', True):
                asr_timeout = min(float(asr_timeout), float(w56_to['asr_s']))
        except Exception:
            pass
    # L2/L3（run_asr=False）不启动本地 ASR；上层 allow_local_asr 意图可被降级档收紧
    if w56_pol is not None and not w56_stages.get('run_asr', True):
        allow_local_asr = False
    if ctx.is_cancelled():
        return {'ok': False, 'cancelled': True, 'key': key, 'lines': [],
                'error': '任务已取消（切歌/手动打断）', 'tried': [], 'elapsed_sec': round(time.time() - t0, 2), 'smart_pending': False}
    queries = list(lyr._queries_for(item, ''))
    if ctx.is_cancelled():
        return {'ok': False, 'cancelled': True, 'key': key, 'lines': [],
                'error': '任务已取消（切歌/手动打断）', 'tried': [], 'elapsed_sec': round(time.time() - t0, 2), 'smart_pending': False}
    _ins_q = 1 if queries else 0
    for q_ex in _extra_title_queries(item):
        if q_ex not in queries:
            queries.insert(_ins_q, q_ex)
            _ins_q += 1
    # W55：识曲候选 + 识曲歌名/歌手补充检索词（解决 MMD/完整版 等脏标题平台搜不到词）
    _sid_cand, _sid_meta = _songid_auto_candidate(item, key)
    try:
        if _sid_meta:
            _st_q = ('%s %s' % (_sid_meta.get('title') or '', _sid_meta.get('artist') or '')).strip()
            _st_q2 = str(_sid_meta.get('title') or '').strip()
            for _q in (_st_q, _st_q2):
                if _q and _q not in queries:
                    queries.insert(_ins_q, _q)
                    _ins_q += 1
    except Exception:
        pass
    medley = bool(_MEDLEY_ORCH_RE.search(str(item.get('title') or ''))) or dur > 420.0
    tried = []

    def _prog(stage, pct):
        if callable(on_progress):
            try:
                on_progress(str(stage), float(pct))
            except Exception:
                pass

    def _check_cancel(stage_name):
        if ctx.is_cancelled():
            return True
        return False

    def _cancel_ret():
        return {
            'ok': False, 'cancelled': True, 'key': key, 'lines': [],
            'error': '任务已取消（切歌/手动打断）', 'tried': tried,
            'elapsed_sec': round(time.time() - t0, 2), 'smart_pending': False,
        }

    cur0 = None
    confirmed_cur = None
    if not zero_cache:
        try:
            cur0 = lyr._read_cache(key)
        except Exception:
            cur0 = None
        # P0 终态写保护（force=1 亦不可绕过）：用户固化 confirmed_by_user 与用户手动对轴 manual_aligned
        # 均视为权威缓存；force=1 仅允许刷新非锁定自动缓存，解锁须显式调用 lyrics.unmark_confirmed。
        # W53：仅显式 manual_override（用户手动点击生成）允许跳过该短路真正生成新歌词，但仍不写固化缓存。
        if isinstance(cur0, dict) and cur0.get('lines') \
                and (cur0.get('confirmed_by_user') or cur0.get('manual_aligned')):
            confirmed_cur = cur0
    if confirmed_cur is not None and respect_manual_lock and not manual_override:
        return dict(confirmed_cur, cached=True, smart_pending=False, manual_preserved=True,
                    path_id='P0_manual_cache', took=round(time.time() - t0, 2))

    # P0 宁缺勿错终态保护（force=1 亦不可绕过，优先于纯音乐守卫）：lyrics_unreliable / meme_unreliable 空行保护
    # 允许 force=1 覆盖：普通自动缓存（非锁定、无 unreliable 终态）、timeline_suspect/content_suspect 可疑缓存；
    # 绝对不可覆盖：confirmed_by_user、manual_aligned、lyrics_unreliable、meme_unreliable。
    if respect_unreliable and not zero_cache and isinstance(cur0, dict) \
            and cur0.get('ok') and cur0.get('lines') == [] \
            and str(cur0.get('source') or '') in ('lyrics_unreliable', 'meme_unreliable'):
        return dict(cur0, cached=True, smart_pending=False, path_id='P0_unreliable_preserved',
                    took=round(time.time() - t0, 2))

    # P0 纯音乐默认保护：纯音乐/无人声/器乐改编（Arrange 等）不误配曲库唱词（尤其是同歌手其它语种歌）
    if respect_instrumental and not zero_cache:
        try:
            _ev_i, _ev_s, _ev_w = lyr._instrumental_evidence(item, cur0 if isinstance(cur0, dict) else None)
        except Exception:
            _ev_i, _ev_s, _ev_w = False, '', ''
        if _ev_i:
            pm = lyr._pure_music_subtitle(item, dur, evidence=_ev_s or 'title',
                                          note=(_ev_w if 'asr_no_vocal' in (_ev_s or '') else ''))
            pm.update({'key': key, 'lyric_ver': lyr.LYRIC_CACHE_VER, 'path_id': 'P0_pure_music_guard',
                       'smart_pending': False, 'cached': False, 'tried': tried,
                       'elapsed_sec': round(time.time() - t0, 2), 'took': round(time.time() - t0, 2)})
            if write_cache and not ctx.is_cancelled() and confirmed_cur is None:
                try:
                    lyr._write_cache(key, dict(pm, cached=False))
                except Exception:
                    pass
            if ctx.is_cancelled():
                return _cancel_ret()
            return pm

    # P0: 复用用户固化/手动校对/健康缓存（force=1 仅对非锁定缓存放行）
    if not zero_cache and isinstance(cur0, dict) and cur0.get('ok') and cur0.get('lines'):
        manual_locked = bool(cur0.get('confirmed_by_user') or cur0.get('manual_aligned'))
        if manual_locked:
            if respect_manual_lock and not manual_override:
                out0 = dict(cur0, cached=True, smart_pending=False, manual_preserved=True,
                            path_id='P0_manual_cache', took=round(time.time() - t0, 2))
                return out0
        elif not force_refresh:
            # W55：已有可信识曲候选且当前非锁定缓存质量明显差（如脏标题命中 Live 乱序/大量空格的版本）
            # → 不锁死旧缓存，改用识曲候选（解决《桃源恋歌》这类自动搜不到词/缓存是坏版本的情况）
            if _sid_cand is not None:
                try:
                    _c_lines = cur0.get('lines') or []
                    _spaced = sum(1 for ln in _c_lines if isinstance(ln, (list, tuple)) and len(ln) >= 2
                                  and len(str(ln[1])) >= 8 and str(ln[1]).count(' ') >= 3)
                    _cm = str(cur0.get('match') or '')
                    _bad_live = ('Live' in _cm or 'live' in _cm) and ('Live' not in str(item.get('title') or '') and 'live' not in str(item.get('title') or ''))
                    _is_sid_src = ('识曲' in str(cur0.get('source_name') or ''))
                    if _spaced >= 2 or _bad_live or not _is_sid_src and str(cur0.get('match') or '') != str(_sid_cand.get('match') or '') and len(_c_lines) < 0.7 * max(1, len(_sid_cand.get('lines') or [])):
                        out_sid = dict(_sid_cand, cached=False, smart_pending=False, path_id='P1_5_songid_lyric',
                                       took=round(time.time() - t0, 2))
                        if write_cache and not ctx.is_cancelled():
                            try:
                                lyr._write_cache(key, dict(out_sid, cached=False))
                            except Exception:
                                pass
                        return out_sid
                except Exception:
                    pass
            # 非手动缓存：若健康（覆盖/时长合格且非可疑短版），非强制刷新直接复用
            ok_c, _ = lyr._validate_lines(cur0['lines'], dur, True, min_ratio=lyr.regular_cover_min_ratio(item, dur) if not medley else None)
            # W56：B站 AI 翻译轨兜底缓存优先级最低，不当成『健康原词』永久锁死；TTL 内复用，过期/旧缓存允许重试更高优先级原词源（不污染原词缓存）
            _w56_reuse_c = True
            if _w56_bf is not None and _w56_enabled() and _w56_bf.is_fallback_translation(cur0):
                try:
                    _w56_reuse_c = bool(_w56_bf.should_reuse_fallback_cache(cur0, w56_level, now=time.time()))
                except Exception:
                    _w56_reuse_c = True
                if not _w56_reuse_c:
                    tried.append({'stage': 'P0_bitran_recheck', 'ok': True,
                                  'reason': 'W56：译文兜底缓存已过期或为旧版缓存（无 w56-lyr-1 时间戳），重试更高优先级原词（不覆盖原词缓存）'})
            if ok_c and not cur0.get('timeline_suspect') and not cur0.get('content_suspect') and _w56_reuse_c:
                out0 = dict(cur0, cached=True, smart_pending=False, path_id='P0_cache_hit',
                            took=round(time.time() - t0, 2))
                if _w56_bf is not None:
                    try:
                        out0.setdefault('source_priority', 'fallback_translation' if _w56_bf.is_fallback_translation(cur0) else _w56_bf.source_priority_of(cur0))
                    except Exception:
                        pass
                return out0

    # P0b: 仅短期复用隔离的部分覆盖缓存（coverage=partial），到期/强制刷新自动重试，绝不当作健康正式缓存
    if not zero_cache and not force_refresh and not ctx.is_cancelled():
        try:
            import lyric_covfix as _lcf_p0
            _pc = _lcf_p0.read_partial(lyr, key)
            if isinstance(_pc, dict) and _pc.get('lines'):
                return dict(_pc, cached=True, smart_pending=False, partial_cache_hit=True,
                            path_id='P0_partial_isolated_cache', took=round(time.time() - t0, 2))
        except Exception:
            pass

    def _finish(res, path_id):
        if ctx.is_cancelled():
            return _cancel_ret()
        out = dict(res)
        out['ok'] = bool(out.get('lines') or out.get('instrumental'))
        out['key'] = key
        out['lyric_ver'] = lyr.LYRIC_CACHE_VER
        out['path_id'] = path_id
        out['smart_pending'] = False
        out['linewise_pending'] = False
        out['tried'] = tried
        out['elapsed_sec'] = round(time.time() - t0, 2)
        out['took'] = out['elapsed_sec']
        out['cached'] = False
        # W53：手动覆盖生成结果标记（固化缓存不写不覆盖；solidified_preserved 表示本次已保留原固化缓存）
        if manual_override:
            out['manual_override'] = True
            if confirmed_cur is not None:
                out['solidified_preserved'] = True
        # 新鲜生成的唱词统一剔除版权/制作名单/标题头/音符占位行（用户手动固化 P0_manual_cache 在上方已提前返回不受影响）
        try:
            _src_l = list(out.get('lines') or [])
            _old_n = len(_src_l)
            _keep, _drop = lyr._non_sing_keep_indices(_src_l, item=item)
            if _drop and len(_keep) >= 2:
                out['lines'] = [_src_l[i] for i in _keep]
                _tr0 = out.get('trans')
                if isinstance(_tr0, list):
                    if len(_tr0) == _old_n:
                        out['trans'] = [_tr0[i] for i in _keep]
                    elif _tr0:
                        out.pop('trans', None)
                out.pop('phonetics', None)
                out.pop('phon_hash', None)
            else:
                out['lines'] = lyr._clean_credit_lines(_src_l, item=item)
            if len(out['lines']) < 3:
                return out_fail_generic_too_few(out, path_id, t0, tried, key)
        except Exception:
            pass
        _lines_h_before_fill = lyr._lines_text_hash(out.get('lines') or [])
        try:
            out = lyr._fill_interior_vocal_gaps_from_cache(out, item, dur)
        except Exception:
            pass
        try:
            if (isinstance(out.get('trans'), list)
                    and lyr._lines_text_hash(out.get('lines') or []) != _lines_h_before_fill):
                out.pop('trans', None)
        except Exception:
            pass
        # W34 旁路挂接（默认 BM_LYRIC_ENGINE_V2=0 不介入；1 影子记录；2 高置信合并；异常一律回退旧链路）
        try:
            out = _v2_finish_bypass(item, out, key, cur0, confirmed_cur, dur, path_id)
        except Exception:
            pass
        out.update(lyr._lines_time_info(out, dur))
        try:
            lyr._ensure_phonetics_synced(out)
        except Exception:
            pass
        # 若本曲已有用户固化字幕，自动路径绝不覆盖该权威缓存
        can_write = bool(write_cache and out['ok'] and out.get('lines'))
        if confirmed_cur is not None:
            can_write = False
            out['confirmed_preserved'] = True
            if manual_override:
                out['solidified_preserved'] = True
        if ctx.is_cancelled():
            can_write = False
        # W-COV：部分覆盖(可疑/短版)结果绝不写正式缓存，只写带标记的隔离缓存；正式结果写入时清理旧隔离缓存
        try:
            import lyric_covfix as _lcf_fin
            if _lcf_fin.is_partial(out):
                out = _lcf_fin.mark_partial(out)
                if can_write:
                    _lcf_fin.write_partial(lyr, key, dict(out, cached=False))
                can_write = False
            elif can_write:
                _lcf_fin.clear_partial(lyr, key)
        except Exception:
            pass
        # W56：provenance（w56-lyr-1/cache_key/机器翻译/来源优先级）+ 译文兜底绝不覆盖更高优先级原词/手动锁定缓存
        if _w56_bf is not None and _w56_enabled():
            try:
                out = _w56_bf.annotate_cache_meta(out, item=item, level=w56_level)
            except Exception:
                pass
            if can_write:
                try:
                    _w56_wok, _w56_wwhy = _w56_bf.cache_write_decision(cur0, out)
                    if not _w56_wok:
                        can_write = False
                        out['cache_write_skipped'] = _w56_wwhy
                except Exception:
                    pass
        if w56_pol is not None:
            try:
                out['degrade_level'] = w56_level
                out['degrade'] = _w56_dp.policy_brief(w56_pol)
            except Exception:
                pass
        if can_write:
            try:
                # W38: v2 诊断/预览字段只走状态接口与影子日志，不写进歌词缓存，保持缓存结构不变
                _cache_out = dict(out, cached=False)
                _cache_out.pop('lyric_engine_v2', None)
                _cache_out.pop('lyric_v2_preview', None)
                lyr._write_cache(key, _cache_out)
            except Exception:
                pass
        return out

    # ---------------- P1: B站 UP 主人工 CC 字幕优先；平台 AI 字幕降为 P1b（机器转写低于官方 LRC） ----------------
    _prog('正在尝试 B 站官方/UP 字幕…', 10.0)
    t1 = time.time()
    bili_ai_cand = None
    bili_ai_sc = 0.0
    if 'bilibili' in exclude:
        tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': False, 'reason': '测试隔离/排除源'})
    else:
        try:
            r_b = None
            try:
                r_b, err_b = tm.run_daemon(lambda: _fetch_provider_direct('bilibili', item, queries),
                                          timeout=bilibili_timeout, ctx=ctx)
            except Exception as e:
                err_b = e
            if ctx.is_cancelled():
                return _cancel_ret()
            if r_b and r_b.get('lines'):
                rr_b = dict(r_b)
                sc_b, why_b = _validate_and_rank(rr_b, 'bilibili', item, queries, dur, medley=medley)
                is_ai_sub = bool(rr_b.get('ai_sub')) or str(rr_b.get('match') or '') == '平台AI原声识别'
                is_trans_cc = _cc_sub_is_translation(rr_b, item)
                rr_b['is_up_sub'] = (not is_ai_sub and not is_trans_cc and not bool(rr_b.get('loose_sub')))
                if not why_b and is_ai_sub:
                    # B站 AI 字幕属于机器转写（易有谐音错字），官方性低于官方 LRC；先暂存，若 P2 未命中再兜底
                    bili_ai_cand = rr_b
                    bili_ai_sc = sc_b
                    tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': True,
                                  'ms': round((time.time() - t1) * 1000),
                                  'reason': '命中 B 站 AI 字幕（非人工 CC），降级到 P1b 待官方 LRC 之后兜底'})
                elif not why_b and is_trans_cc:
                    # W99：翻译 CC 字幕（如中文译文配日/英/匈牙利语原唱）不得作为作者原词抢在官方 LRC 之前
                    bili_ai_cand = rr_b
                    bili_ai_sc = sc_b
                    tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': True,
                                  'ms': round((time.time() - t1) * 1000),
                                  'reason': '命中 B 站翻译 CC 字幕（非原词），降级到 P1b 待官方 LRC 之后兜底'})
                elif not why_b:
                    tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': True,
                                  'ms': round((time.time() - t1) * 1000), 'reason': '命中 UP/CC 原语种字幕'})
                    return _finish(rr_b, 'P1_bilibili_sub')
                else:
                    tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': False, 'reason': why_b,
                                  'ms': round((time.time() - t1) * 1000)})
            else:
                tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': False,
                              'reason': '无平台字幕或字幕超时' + ('（超时）' if isinstance(err_b, TimeoutError) else ''),
                              'ms': round((time.time() - t1) * 1000)})
        except Exception as e:
            tried.append({'stage': 'P1_bilibili_sub', 'source': 'bilibili', 'ok': False, 'reason': str(e)[:60]})
    if ctx.is_cancelled():
        return _cancel_ret()

    # W55：P1.5 听歌识曲歌词候选自动兜底（识曲可信且歌名与视频标题吻合时免手动确认直接采用）
    if _sid_cand is not None and not ctx.is_cancelled() and not zero_cache:
        _sid_cand.setdefault('align_note', '听歌识曲命中：自动采用识曲歌词候选（免手动确认）')
        tried.append({'stage': 'P1_5_songid_lyric', 'source': _sid_cand.get('source'), 'ok': True,
                      'reason': '识曲歌词候选 %d 行（%s）' % (len(_sid_cand.get('lines') or []), _sid_cand.get('match') or '')})
        return _finish(_sid_cand, 'P1_5_songid_lyric')

    # ---------------- P2: 多平台官方 LRC ----------------
    partial_box = {}
    _lrc_rescue_box = {'rejected': [], 'survivors': []}
    best_lrc = None
    if w56_pol is not None and not w56_stages.get('run_lrc', True):
        tried.append({'stage': 'P2_official_lrc', 'ok': False,
                      'reason': 'W56降级档 %s：仅使用 B 站现成字幕/缓存，跳过外部曲库检索' % w56_level})
    else:
        _prog('正在多平台官方曲库（网易/酷狗/咪咕/LRCLIB）检索并择优…', 32.0)
        best_lrc = _run_lrc_pool(_LRC_CORE_PIDS, item, queries, lrc_timeout, ctx, tried, exclude, dur, medley, zero_cache=zero_cache, partial_box=partial_box, rescue_box=_lrc_rescue_box)
        # W63：核心四库最优候选与本机 ASR 时间轴冲突（疑似女版/cover/不同编曲错版）时，补查酷我官方曲库，命中一致版本则改用
        if (best_lrc is not None and best_lrc.get('asr_timeline_conflict') and 'kuwo' not in exclude
                and time.time() < deadline - 3.0 and not ctx.is_cancelled()):
            _prog('核心曲库候选与本机人声时间轴冲突，补查酷我官方曲库…', 45.0)
            _kw_lrc = _run_lrc_pool(('kuwo',), item, queries, kuwo_timeout, ctx, tried, exclude, dur, medley, zero_cache=zero_cache, partial_box=partial_box, rescue_box=_lrc_rescue_box)
            if _kw_lrc is not None and not _kw_lrc.get('asr_timeline_conflict'):
                best_lrc = _kw_lrc
        if best_lrc is None and time.time() < deadline - 3.0 and not ctx.is_cancelled():
            _prog('核心四库未命中，补充检索酷我官方曲库…', 45.0)
            best_lrc = _run_lrc_pool(('kuwo',), item, queries, kuwo_timeout, ctx, tried, exclude, dur, medley, zero_cache=zero_cache, partial_box=partial_box, rescue_box=_lrc_rescue_box)
        if ctx.is_cancelled():
            return _cancel_ret()
        if best_lrc is not None:
            best_lrc.setdefault('align_note', '多平台官方曲库横向择优：歌名/版本/语种/覆盖综合最优')
            best_lrc = _try_cached_vocal_align(best_lrc, item, dur, zero_cache=zero_cache)
            if ctx.is_cancelled():
                return _cancel_ret()
            return _finish(best_lrc, 'P2_official_lrc')

    # P2 智能救援（本地 LLM 选版选行 + 人声实测子集对轴）：常规 LRC 被检索词脏/预筛硬门槛误杀而未命中时，
    # 在掉到 B站AI字幕听写/纯ASR之前尝试抢救官方原词；严格人声门槛不达标则原样回退下方 P1b/P3/P4。
    if best_lrc is None and not ctx.is_cancelled() and time.time() < deadline - 4.0:
        try:
            import lyric_llm_subset as _lls_res
            _rs_cand = _lls_res.try_rescue_lrc(
                item, dur, deadline=deadline - 2.0, queries=queries,
                rejected_pool=_lrc_rescue_box.get('rejected'), survivors=_lrc_rescue_box.get('survivors'),
                tried=tried, ctx=ctx, exclude=exclude,
                bili_ai_lines=(bili_ai_cand or {}).get('lines') if isinstance(bili_ai_cand, dict) else None)
            if _rs_cand is not None:
                return _finish(_rs_cand, 'P2_official_lrc')
        except Exception as _e_rs:
            try:
                tried.append({'stage': 'P2_llm_rescue', 'source': '', 'ok': False, 'reason': 'exc:' + repr(_e_rs)[:80]})
            except Exception:
                pass

    # P1b：官方 LRC 未命中时，使用 B 站平台字幕（人工 CC 或 AI 原声轨；有同源人声时间轴）
    # W41：仅 B站 AI 字幕与本机 ASR 文本核验（AI 字幕谐音错字多，阈值放宽）；人工 CC 已过主校验，不再二次核验；
    # 不符则不采用，继续走 ASR 路径
    try:
        if bili_ai_cand is not None and not bili_ai_cand.get('is_up_sub'):
            _ai_ok, _ai_why = _asr_corroboration_ok(bili_ai_cand, item, 'bili_ai', own_ns=0.0, min_ratio=0.15, min_avg=0.12)
        else:
            _ai_ok, _ai_why = True, ''
    except Exception:
        _ai_ok, _ai_why = True, ''
    if bili_ai_cand is not None and not _ai_ok:
        tried.append({'stage': 'P1b_bilibili_ai_sub', 'source': 'bilibili', 'ok': False, 'reason': _ai_why})
        bili_ai_cand = None
    if bili_ai_cand is not None and 'bilibili' not in exclude:
        bili_ai_cand['ai_platform_sub'] = True
        _bili_is_up = bool(bili_ai_cand.get('is_up_sub'))
        bili_ai_cand['align_note'] = ('官方曲库 LRC 未命中，采用 B 站 UP/CC 字幕（保留同源人声轴）' if _bili_is_up
                                      else '官方曲库 LRC 未命中，采用 B 站平台 AI 字幕（保留人声轴，文本可能含识别误差）')
        tried.append({'stage': 'P1b_bilibili_ai_sub', 'source': 'bilibili', 'ok': True,
                      'reason': '官方 LRC 未命中，使用 B 站 %s rank=%.1f' % ('UP/CC 字幕' if _bili_is_up else 'AI 字幕', bili_ai_sc)})
        # W56：B 站 AI 翻译轨中文译文只作为双语对照 trans 附加（不改原词 lines/来源/优先级），标明机器翻译
        # W62：attach_bilingual_translation 内部同样直连 _fetch_bili_subtitle（app.jget timeout=20s × retries=4，无硬超时），
        # 这里加阶段超时；超时/异常一律保留未附加译文的原结果，绝不把 bili_ai_cand 置空或拖死管线。
        if _w56_bf is not None and _w56_enabled() and w56_pol is not None and w56_stages.get('run_bitran_fallback', True) and not ctx.is_cancelled():
            try:
                _tx_to = max(2.0, min(8.0, (deadline + 5.0) - time.time()))
                _tx_res, _tx_err = tm.run_daemon(
                    lambda: _w56_bf.attach_bilingual_translation(bili_ai_cand, item, lyrics_mod=lyr, level=w56_level),
                    timeout=_tx_to, ctx=ctx)
                if _tx_err is None and isinstance(_tx_res, dict):
                    bili_ai_cand = _tx_res
                elif _tx_err is not None:
                    tried.append({'stage': 'P1b_bitran_bilingual', 'source': 'bitran', 'ok': False,
                                  'reason': '双语译文附加超时/失败（保留原词）：%s' % str(_tx_err)[:60]})
            except Exception:
                pass
        return _finish(bili_ai_cand, 'P1b_bilibili_ai_sub')

    # ---------------- W56: B站 AI 翻译轨轻量兜底（不做整段回译；中文译文兜底/双语；外语译文仅作检索线索） ----------------
    # W62：P2（32%）之后若曲库未命中，原实现直接在本线程调用 stage_bitran；其内部 _fetch_bili_subtitle 走 app.jget
    # （timeout=20s × retries=4 + 退避 sleep）且无硬超时，最坏可阻塞 1~3 分钟且期间不发任何进度 →
    # 前端长期停在 32%「多平台官方曲库…检索并择优…」。这里：(1) 用 tm.run_daemon 给整个 bitran 阶段加硬超时，
    # 超时只记 tried 原因并继续 P3/P4/兜底；(2) 阶段前后补发进度，保证界面始终有推进或可读原因。
    if not ctx.is_cancelled():
        _prog('多平台官方曲库检索完成，正在校验候选歌词…', 40.0)
    w56_bitran_fb = None
    if _w56_bf is not None and _w56_enabled() and w56_pol is not None and not ctx.is_cancelled():
        _w56_allow_clue = bool(w56_stages.get('run_bitran_clue', True)) if w56_pol is not None else True
        _w56_allow_fb = bool(w56_stages.get('run_bitran_fallback', True)) if w56_pol is not None else True
        if _w56_allow_clue or _w56_allow_fb:
            _w56_t0b = time.time()
            _w56_bs = float(w56_to.get('bitran_s') or (8.0 if _w56_allow_clue else 4.0))
            _w56_remain = max(0.0, (deadline + 5.0) - time.time())
            _w56_br = None
            if _w56_remain < 2.0:
                tried.append({'stage': 'P_bitran_fallback', 'source': 'bitran', 'ok': False,
                              'reason': '预算时间已用尽，跳过 B 站 AI 翻译轨阶段'})
            else:
                _w56_bto = max(2.0, min(_w56_bs + 2.0, _w56_remain))
                _prog('多平台官方曲库未命中，正在检查 B 站 AI 翻译轨/平台字幕兜底…', 42.0)
                try:
                    def _w56_ai_inv(_node, _payload, _pol=w56_pol):
                        return _w56_dp.invoke_ai_node(_node, _payload, policy=_pol)
                    def _w56_bitran_call():
                        return _w56_bf.stage_bitran(
                            item, lyrics_mod=lyr, allow_clue=_w56_allow_clue, allow_fallback=_w56_allow_fb,
                            timeout_s=_w56_bs,
                            cur=cur0, invoke_ai=(_w56_ai_inv if w56_pol is not None else None), level=w56_level)
                    _w56_br, _w56_berr = tm.run_daemon(_w56_bitran_call, timeout=_w56_bto, ctx=ctx)
                    if _w56_berr is not None:
                        raise _w56_berr
                except TimeoutError:
                    _w56_br = {'ok': False, 'reason': 'B站AI翻译轨阶段超时（>%.1fs），已跳过并继续后续阶段' % _w56_bto}
                except Exception as _e_w56b:
                    _w56_br = {'ok': False, 'reason': 'bitran_stage_error: %s' % str(_e_w56b)[:80]}
                _prog('B 站 AI 翻译轨检查完成，正在校验/汇总候选歌词…', 48.0)
            if isinstance(_w56_br, dict) and _w56_br.get('ok') and isinstance(_w56_br.get('result'), dict):
                _w56_bres = _w56_br['result']
                _w56_bkind = str(_w56_br.get('kind') or '')
                if _w56_bkind == 'clue_matched_original':
                    tried.append({'stage': 'P_bitran_orig_map', 'source': _w56_bres.get('source') or '',
                                  'ok': True, 'ms': round((time.time() - _w56_t0b) * 1000),
                                  'reason': 'B站AI翻译轨仅作检索线索，命中多源原词并已按时间重叠映射为双语（置信 %.2f）'
                                            % float(_w56_bres.get('source_confidence') or 0.0)})
                    return _finish(_w56_bres, 'P_bitran_orig_map')
                # 译文兜底先挂起：L0/L1 仍优先走程序化 P3/P4/P5（ASR 原声优于机翻）；L2/L3 随后直接兜底
                w56_bitran_fb = _w56_bres
                tried.append({'stage': 'P_bitran_pending', 'source': 'bitran', 'ok': True,
                              'reason': 'B站AI翻译轨可作兜底（%s，置信 %.2f，机器翻译），待程序化原词/ASR 均未命中时采用'
                                        % (_w56_bkind or 'fallback', float(_w56_bres.get('source_confidence') or 0.0))})
            elif isinstance(_w56_br, dict) and _w56_br.get('reason'):
                tried.append({'stage': 'P_bitran_fallback', 'source': 'bitran', 'ok': False,
                              'reason': str(_w56_br.get('reason'))[:100]})

    # ---------------- P3: 缓存内健康词重打轴 ----------------
    if w56_pol is not None and not w56_stages.get('run_retime', True):
        tried.append({'stage': 'P3_cache_retime', 'ok': False, 'reason': 'W56降级档 %s：跳过缓存重打轴（避免音频分析占资源）' % w56_level})
    elif not zero_cache and time.time() < deadline - 4.0:
        try:
            cur_p3 = cur0 if isinstance(cur0, dict) and cur0.get('lines') else lyr._read_cache(key)
        except Exception:
            cur_p3 = None
        h3 = _has_healthy_text(cur_p3, item, dur)
        # W56：B站 AI 翻译轨兜底缓存（机翻译文）不参与按本曲人声重打轴，避免把译文当原词升级为已对齐原词
        if h3 and _w56_bf is not None and _w56_enabled() and _w56_bf.is_fallback_translation(cur_p3):
            h3 = False
        if h3:
            _prog('正在对已有健康歌词文本按本曲人声重打轴…', 55.0)
            t3 = time.time()
            try:
                import lrc_retime
                r_rt, err_rt = tm.run_daemon(
                    lambda: lrc_retime.retime_lines(item, cur_p3.get('lines'), source=str(cur_p3.get('source') or ''),
                                                    match=str(cur_p3.get('match') or '')),
                    timeout=retime_timeout, ctx=ctx, forbid_local_asr=not bool(allow_local_asr))
                if ctx.is_cancelled():
                    return _cancel_ret()
                if r_rt and r_rt.get('ok') and r_rt.get('lines') and r_rt.get('manual_aligned') and not r_rt.get('retime_unanchored'):
                    r_rt['cached'] = False
                    tried.append({'stage': 'P3_cache_retime', 'source': str(cur_p3.get('source') or ''),
                                  'ok': True, 'ms': round((time.time() - t3) * 1000), 'reason': '健康缓存词重打轴成功'})
                    return _finish(r_rt, 'P3_cache_retime')
                tried.append({'stage': 'P3_cache_retime', 'source': str(cur_p3.get('source') or ''),
                              'ok': False, 'reason': '重打轴未获本曲人声锚点证据或超时'})
            except Exception as e:
                tried.append({'stage': 'P3_cache_retime', 'ok': False, 'reason': str(e)[:60]})
        else:
            tried.append({'stage': 'P3_cache_retime', 'ok': False, 'reason': '无健康缓存文本可重打（或零缓存模式）'})

    # ---------------- P4 & P5: 本地 ASR ----------------
    inst_like = False
    try:
        inst_like = bool(lyr._is_instrumental_like(item)) and not bool(lyr._is_karaoke_bgm(item))
    except Exception:
        inst_like = False
    # W41：本机已有 ASR 缓存（>=8 句）时，即使「本地 ASR 自动兜底」关闭也允许复用缓存句（不触发新 GPU 识别）
    _has_asr_cache = False
    try:
        _al_c = lyr._asr_cached_lines(item)
        _al_c = _al_c[0] if isinstance(_al_c, tuple) else _al_c
        _has_asr_cache = len(_al_c or []) >= 8
    except Exception:
        _has_asr_cache = False
    _w56_asr_block = bool(w56_pol is not None and not w56_stages.get('run_asr', True))
    # W62：预算时间已耗尽且无本机 ASR 缓存可复用时，不再新起本地 ASR（asr_timeout 最长 60s，会让整任务远超 budget 而像卡死）
    _w62_over_budget = bool(deadline and (time.time() > deadline + 5.0) and not _has_asr_cache)
    can_asr = (bool(allow_local_asr) or _has_asr_cache) and not inst_like and (not dur or dur <= float(asr_max_dur)) and not _w56_asr_block and not _w62_over_budget
    asr_res = None
    if not can_asr:
        if _w56_asr_block:
            why_a = 'W56降级档 %s：跳过本地 ASR（不跑重 ASR/人声对齐，仅 B 站字幕+曲库 LRC+翻译轨）' % w56_level
        elif _w62_over_budget:
            why_a = '已超出本次生成预算时间，跳过本地 ASR（避免整任务长期停在语音识别阶段）'
        else:
            why_a = '纯音乐/器乐候选跳过 ASR' if inst_like else ('本地 ASR 自动兜底已关闭且无本机 ASR 缓存' if not allow_local_asr else '视频超 ASR 时长上限(%.0fs)' % asr_max_dur)
        tried.append({'stage': 'P4_asr_align_lrc', 'ok': False, 'reason': why_a})
    else:
        _prog('平台原词未命中，正在进行本曲本地 AI 语音转写…', 68.0)
        t4 = time.time()
        asr_res, err_asr = None, None
        try:
            asr_res, err_asr = tm.run_daemon(
                lambda: lyr._fast_local_asr(item, lang=None, rebuild=bool(asr_rebuild or zero_cache),
                                            max_sec=asr_max_sec, manual=True),
                timeout=asr_timeout, ctx=ctx)
        except Exception as e:
            err_asr = e
        if ctx.is_cancelled():
            return _cancel_ret()
        raw_lines = (asr_res or {}).get('lines') or [] if isinstance(asr_res, dict) else []
        clean_asr = lyr._asr_lines_to_lyrics(raw_lines, dur, lang=(asr_res or {}).get('lang') if isinstance(asr_res, dict) else '')
        # 非 LLM 媒体梯度补强：混音 ASR 疑似人声被伴奏掩盖/弱识别时，按媒体预算「按需」分离人声再识别。
        # 只写独立 .sep_asr.json 与 _sep_cache 人声轨，绝不覆盖 .local_asr.json / .linewise_asr.json 或锁定的歌词缓存。
        _sep_boost_used = False
        try:
            import media_tier_policy as _mtp
            _weak_mix = _mtp.is_weak_asr(asr_res if isinstance(asr_res, dict) else None, dur) or len(clean_asr) < 4
            _ikey = str(item.get('key') or item.get('bvid') or '')
            _sep_auto_ok = False
            try:
                _sep_plan = _mtp.resolve_sep_plan(for_manual=False)
                _sep_auto_ok = bool(_sep_plan.get('auto')) and _sep_plan.get('mode') != 'off'
            except Exception:
                _sep_plan = {'device': 'cpu', 'timeout_s': 180}
            if _weak_mix and not inst_like and bool(allow_local_asr) and not ctx.is_cancelled() and (_sep_auto_ok or not _has_asr_cache):
                _cached_sep = None
                try:
                    _cached_sep = _mtp.read_cached_sep_asr(_ikey, lyrics_dir=lyr.LYRIC_DIR, asr_sig=lyr._asr_model_sig())
                except Exception:
                    _cached_sep = None
                _sep_payload = None
                if _cached_sep and _cached_sep.get('ok') and _cached_sep.get('lines'):
                    _sep_payload = _cached_sep
                    _sep_payload['from_cache'] = True
                elif _sep_auto_ok:
                    _rem = (deadline + 5.0) - time.time()
                    _min_need = 35.0 if _sep_plan.get('device') == 'cuda' else 100.0
                    if _rem >= _min_need:
                        _stage_to = max(15.0, min(float(_sep_plan.get('timeout_s') or 180) + 60.0, _rem - 6.0, 220.0))
                        _prog('混音人声偏弱，正在按媒体预算分离人声并补强识别…', 72.0)
                        try:
                            _sep_payload, _sep_err = tm.run_daemon(
                                lambda: _mtp.run_sep_asr(
                                    item, for_manual=False, lang='',
                                    max_sec=int(asr_max_sec or 0), lyrics_dir=lyr.LYRIC_DIR, key=_ikey),
                                timeout=_stage_to, ctx=ctx)
                        except Exception as _se:
                            _sep_payload, _sep_err = None, str(_se)[:100]
                        tried.append({'stage': 'P4_sep_asr_boost', 'ok': bool(isinstance(_sep_payload, dict) and _sep_payload.get('ok')),
                                      'sep_mode': (_sep_plan.get('mode') or ''),
                                      'ms': round((time.time() - t4) * 1000),
                                      'reason': (str((_sep_payload or {}).get('error') or _sep_err or '')[:80]
                                                 if not (isinstance(_sep_payload, dict) and _sep_payload.get('ok'))
                                                 else '人声分离后识别 %d 行（%s）' % (
                                                     len(_sep_payload.get('lines') or []),
                                                     '缓存' if _sep_payload.get('from_cache') else '新跑'))})
                if isinstance(_sep_payload, dict) and _sep_payload.get('ok') and _sep_payload.get('lines'):
                    _c_sep = lyr._asr_lines_to_lyrics(
                        _sep_payload['lines'], dur, lang=_sep_payload.get('lang') or '')
                    if len(_c_sep) >= 3 and (not clean_asr or len(_c_sep) >= len(clean_asr) - 1):
                        asr_res = dict(_sep_payload)
                        asr_res['sep_boost'] = True
                        clean_asr = _c_sep
                        _sep_boost_used = True
                        tried.append({'stage': 'P4_sep_asr_boost_use', 'ok': True,
                                      'reason': '采用分离人声识别 %d 行（原混音 %d 行）' % (len(_c_sep), len(raw_lines or []))})
        except Exception as _mtp_e:
            tried.append({'stage': 'P4_sep_asr_boost', 'ok': False, 'reason': '分离补强异常跳过：%s' % str(_mtp_e)[:60]})
        if not (asr_res and asr_res.get('ok')) or len(clean_asr) < 4:
            tried.append({'stage': 'P4_asr_align_lrc', 'ok': False,
                          'reason': ('本地 ASR 超时(>%.0fs)' % asr_timeout if isinstance(err_asr, TimeoutError)
                                     else '本地 ASR 无有效人声行：%s' % str((asr_res or {}).get('error') if isinstance(asr_res, dict) else err_asr)[:60]),
                          'ms': round((time.time() - t4) * 1000)})
            asr_res = None
        else:
            # 用 ASR 文本片段 + 原标题扩展查询，找原词并复用刚生成的逐字 chars 做逐句对齐（allow_run=False 不再起新子进程）
            asr_queries = list(queries[:4])
            try:
                for ln in clean_asr[:8] + clean_asr[max(0, len(clean_asr)//2):max(0, len(clean_asr)//2)+4]:
                    s = re.sub(r'[^\w\u4e00-\u9fff\u3040-\u30ff]', '', str(ln[1] or ''))
                    if 4 <= len(s) <= 24:
                        for q0 in asr_queries[:]:
                            q_new = q0 + ' ' + s
                            if q_new not in asr_queries:
                                asr_queries.append(q_new)
            except Exception:
                pass
            # 为控时，直接用原标题 query 拉多源原词（_lw_fetch_orig_lrc 内部走 _match_* 或 provider；设 12s 守护线程超时）
            orig_pool = []
            if time.time() < deadline - 2.0:
                _prog('本地转写完成，正在用真实人声对齐官方原词…', 86.0)
                try:
                    orig_pool, _ = tm.run_daemon(
                        lambda: lyr._lw_fetch_lrc_multi(item, q=''), timeout=12.0, ctx=ctx)
                except Exception:
                    orig_pool = []
            if orig_pool and len(orig_pool) > 3:
                # [recall-upstream] 原词候选池已从旧 Top3 放开到 Top BM_LRC_FETCH_K/BM_RECALL_POOL_K（零新增网络）
                try:
                    tried.append({'stage': 'P2_upstream_multi', 'source': 'lrc_multi', 'ok': True,
                                  'reason': '[recall-upstream] 原词候选池=%d（旧 Top3，零新增网络）' % len(orig_pool)})
                    _upstream_shadow('p4_orig_pool', {'n': len(orig_pool), 'key': str((item or {}).get('key') or ''),
                                                      'sources': [str((x or {}).get('source') or '') for x in list(orig_pool)[:10]]})
                except Exception:
                    pass
            aligned_best = None
            # P4 新 Skill 可选接入（BM_NEW_SKILL_MODE 默认 env：仅 BM_NEW_SKILL=1 开启，现网行为不变；
            # auto：按任务难度/质量档位/场景 + provider 能力决定，默认不改变原 linewise 路径）
            if orig_pool:
                ns_rt = _p4_new_skill_route(item, ctx)
                ns_flag1 = str(os.environ.get('BM_NEW_SKILL') or '').strip() == '1'
                if (ns_rt.get('mode') == 'auto' or ns_flag1) and not ns_rt.get('on'):
                    tried.append({'stage': 'P4_new_skill', 'ok': False,
                                  'reason': ('新 Skill 未启用：' + str(ns_rt.get('reason') or ''))[:180],
                                  'route': str(ns_rt.get('reason') or '')[:180], 'ms': 0})
                if ns_rt.get('on'):
                    ns_t0 = time.time()
                    ns_rem = (deadline + 5.0) - ns_t0
                    ns_rwhy = str(ns_rt.get('reason') or '')[:160]
                    if ns_rem < 4.0:
                        tried.append({'stage': 'P4_new_skill', 'ok': False, 'reason': '新 Skill 跳过：剩余预算不足',
                                      'route': ns_rwhy, 'ms': 0})
                    else:
                        ns_pid = str(ns_rt.get('provider_pid') or '')
                        ns_pwhy = str(ns_rt.get('provider_why') or '')
                        if not ns_pid:
                            tried.append({'stage': 'P4_new_skill', 'ok': False,
                                          'reason': ('新 Skill 跳过：%s' % ns_pwhy)[:180],
                                          'route': ns_rwhy, 'ms': round((time.time() - ns_t0) * 1000)})
                        else:
                            ns_hard = max(3.0, min(45.0, ns_rem - 1.0))
                            ns_call = max(3.0, min(30.0, ns_hard))
                            ns_pool = []
                            for ns_c in list(orig_pool)[:4]:
                                ns_src = (str(ns_c.get('source') or '') if isinstance(ns_c, dict)
                                          else (str(ns_c[1] or '') if isinstance(ns_c, (list, tuple)) and len(ns_c) > 1 else ''))
                                if ns_src and ns_src in exclude:
                                    continue
                                ns_pool.append(ns_c)
                            ns_out, ns_err = None, None
                            try:
                                ns_out, ns_err = tm.run_daemon(
                                    lambda: _p4_new_skill_try(item, clean_asr, ns_pool, dur, ns_pid, timeout=ns_call),
                                    timeout=ns_hard, ctx=ctx)
                            except Exception as ns_e:
                                ns_err = ns_e
                            if ctx.is_cancelled():
                                return _cancel_ret()
                            ns_rr, ns_entry = None, None
                            if isinstance(ns_out, tuple) and len(ns_out) == 2:
                                ns_rr, ns_entry = ns_out
                            if ns_entry is None:
                                ns_why = ('超时(>%.0fs)' % ns_hard if isinstance(ns_err, TimeoutError)
                                          else '异常：%s' % str(ns_err or '无返回')[:80])
                                ns_entry = {'stage': 'P4_new_skill', 'ok': False, 'reason': '新 Skill ' + ns_why,
                                            'ms': round((time.time() - ns_t0) * 1000)}
                            if isinstance(ns_entry, dict):
                                ns_entry['route'] = ns_rwhy
                            tried.append(ns_entry)
                            if ns_rr is not None:
                                return _finish(ns_rr, 'P4_new_skill')
            if orig_pool:
                # [recall-topk] 原词候选池从旧 Top4 扩到 Top BM_RECALL_POOL_K（默认 10，不新增网络拉取；
                # 仅扩确定性逐句对齐候选范围，仍按既有 anchor>=3 门槛择优，命中即停）。
                for cand_o in orig_pool[:max(4, _recall_pool_k(4))]:
                    if ctx.is_cancelled():
                        return _cancel_ret()
                    p_o = str(cand_o.get('source') or '')
                    if p_o in exclude:
                        continue
                    try:
                        nl, note_l, info_l = lyr._align_lines_linewise(
                            cand_o['lines'], item, dur, allow_run=False, lock_wait=1, allow_multi=False)
                    except Exception:
                        nl, note_l, info_l = None, '', {}
                    if nl and info_l.get('applied') and int(info_l.get('anchors') or 0) >= 3:
                        rr_o = dict(cand_o)
                        rr_o['lines'] = nl
                        rr_o['linewise_aligned'] = True
                        rr_o['linewise_info'] = info_l
                        rr_o['align_note'] = note_l
                        rr_o['asr_assisted'] = True
                        aligned_best = rr_o
                        tried.append({'stage': 'P4_asr_align_lrc', 'source': p_o, 'ok': True,
                                      'reason': 'ASR 人声锚点 %d 个' % int(info_l.get('anchors') or 0)})
                        break
            if aligned_best is not None:
                return _finish(aligned_best, 'P4_asr_align_lrc')
            tried.append({'stage': 'P4_asr_align_lrc', 'ok': False, 'reason': '未找到可按 ASR 人声对齐的原词，进入纯 ASR 兜底'})

    # P5 纯 ASR 原声字幕兜底（W111：ASR 已同步跑完且过了有效行校验，不再因超过 deadline+5s 把成品丢弃成 P0_none）
    if asr_res is not None:
        if ctx.is_cancelled():
            return _cancel_ret()
        p5 = lyr._asr_lyric_result(item, asr_res)
        lines5 = p5.get('lines') or []
        if len(lines5) >= 4:
            _is_sep_p5 = str(asr_res.get('tier_sep') or '').startswith('sep') or bool(asr_res.get('sep_boost'))
            p5['source_name'] = '人声分离 ASR 字幕（无匹配原词兜底）' if _is_sep_p5 else '本机 ASR 字幕（无匹配原词兜底）'
            if _is_sep_p5:
                p5['sep_asr_boost'] = True
            p5['asr_fallback'] = True
            p5['time_ok'] = True
            tried.append({'stage': 'P5_asr_fallback', 'ok': True, 'reason': '使用本曲 ASR 原句 %d 行' % len(lines5)})
            return _finish(p5, 'P5_asr_fallback')

    # W52：平台原词/缓存重打轴/本地对齐/P5 都没产出可靠歌词 → 「B站云字幕 ↔ 本地全 ASR」自动切换兜底
    # 先尝试 B站云字幕（在线必剪，不占 GPU，可异步 cloud_pending 由前端自动升级）；失败/不适用时切本地全 ASR。
    cloud_kicked = False
    try:
        import lyric_asr_autoswitch as _las_w52
        if _las_w52.enabled() and not ctx.is_cancelled() and not zero_cache:
            _sw52 = _las_w52.run_auto_switch(
                item, key=key, dur=dur, deadline=deadline, ctx=ctx,
                cloud_wait_cap=max(0.0, min(20.0, float(deadline) - time.time())),
                allow_local_asr=bool(allow_local_asr), asr_block=bool(_w56_asr_block or _w62_over_budget),
                local_tried=bool(can_asr), inst_like=bool(inst_like), exclude=exclude,
                asr_timeout=float(asr_timeout), asr_max_dur=float(asr_max_dur),
                asr_max_sec=int(asr_max_sec or 0), asr_rebuild=bool(asr_rebuild or zero_cache),
                tried=tried)
            if isinstance(_sw52, dict) and _sw52.get('res'):
                return _finish(_sw52['res'], str(_sw52.get('path_id') or 'P6_asr_autoswitch'))
            if isinstance(_sw52, dict):
                cloud_kicked = bool(_sw52.get('cloud_pending'))
    except Exception as _sw52_e:
        tried.append({'stage': 'P6_asr_autoswitch', 'ok': False,
                      'reason': '自动切换异常：%s' % str(_sw52_e)[:80]})

    # 若云端自动开启（默认关闭），允许标记后台云识别提示，但不在这里同步等待 150s
    if cloud_asr_fallback and tm.cloud_auto_enabled() and not ctx.is_cancelled():
        try:
            import cloud_asr
            st_c = cloud_asr.start(item, force=False, priority=1)
            cloud_kicked = bool(st_c.get('state') in cloud_asr.ACTIVE_STATES)
        except Exception:
            pass

    # W-COV：多源备选里只有覆盖不足的短版时，不把可疑结果当正式结果；标 coverage=partial 安全降级（隔离缓存，到期/强制可重试）
    try:
        import lyric_covfix as _lcf_pf
        _pb = _lcf_pf.best_partial(partial_box)
        if isinstance(_pb, dict) and _pb.get('lines') and not ctx.is_cancelled():
            _pb = _lcf_pf.mark_partial(_pb, '多源候选均仅覆盖本曲部分时长，已自动选用覆盖最完整的版本并标为部分覆盖（已自动重试多源）')
            _pb.setdefault('align_note', '自动匹配：仅找到部分覆盖候选，已选覆盖最完整版本并降级展示（可在歌词源手动重匹配）')
            tried.append({'stage': 'P2_partial_lrc', 'source': _pb.get('source') or '', 'ok': True,
                          'reason': '仅部分覆盖候选，降级采用 ratio=%s' % _pb.get('coverage_ratio')})
            return _finish(_pb, 'P2_partial_lrc_guarded')
    except Exception:
        pass
    # W56：程序化原词/ASR 均未命中 → 用 B 站 AI 翻译轨作最后兜底（标清来源/置信/优先级/机器翻译，不污染好原词缓存）
    # W62：进入收尾（兜底采用/失败返回）前把进度推进到 92%，避免界面一直停在 32%
    if not ctx.is_cancelled():
        _prog('正在汇总生成结果并写入歌词缓存…', 92.0)
    if w56_bitran_fb is not None and not ctx.is_cancelled():
        _w56_keep_cur = False
        if _w56_bf is not None and isinstance(cur0, dict) and cur0.get('lines'):
            try:
                _w56_keep_cur = bool(_w56_bf.should_preserve_existing_over_fallback(cur0, w56_bitran_fb))
            except Exception:
                _w56_keep_cur = False
        if _w56_keep_cur:
            tried.append({'stage': 'P_bitran_fallback', 'source': 'bitran', 'ok': False,
                          'reason': '已有更高优先级原词缓存，不用译文兜底覆盖'})
            _w56_out_keep = dict(cur0, cached=True, smart_pending=False,
                                 path_id='P0_original_cache_preserved', fallback_not_used=True,
                                 took=round(time.time() - t0, 2))
            if w56_pol is not None:
                try:
                    _w56_out_keep['degrade_level'] = w56_level
                    _w56_out_keep['degrade'] = _w56_dp.policy_brief(w56_pol)
                except Exception:
                    pass
            return _w56_out_keep
        tried.append({'stage': 'P_bitran_fallback', 'source': 'bitran', 'ok': True,
                      'reason': '使用 B 站 AI 翻译轨兜底（%s，来源=%s，置信=%.2f；机器翻译，非原唱原词）'
                                % (str((w56_bitran_fb.get('bitran_meta') or {}).get('kind') or 'fallback'),
                                   str(w56_bitran_fb.get('match') or ''),
                                   float(w56_bitran_fb.get('source_confidence') or 0.0))})
        return _finish(w56_bitran_fb, 'P_bitran_fallback')
    out_fail = {
        'ok': False, 'key': key, 'lines': [], 'phonetics': [],
        'error': '自动多路径均未找到可靠歌词（平台无字幕/原词未命中/人声识别不可用），未硬配错词',
        'tried': tried, 'elapsed_sec': round(time.time() - t0, 2),
        'path_id': 'P0_none', 'smart_pending': False, 'cloud_pending': cloud_kicked,
    }
    if w56_pol is not None:
        try:
            out_fail['degrade_level'] = w56_level
            out_fail['degrade'] = _w56_dp.policy_brief(w56_pol)
            _w56_notice_f = str(w56_pol.get('notice') or '')
            if _w56_notice_f:
                out_fail['notice'] = _w56_notice_f
                out_fail['error'] = out_fail['error'] + '（' + _w56_notice_f + '）'
        except Exception:
            pass
    return out_fail


# ============================================================================
# W24 统一歌词入口：HTTP 自动获取 / 一键生成 / 强制刷新全部收敛到这一条主流程
# 分支互斥（mashup / long_mix / 纯音乐 / 普通单曲），单 key 单任务，复用缓存优先与用户锁定保护。
# ============================================================================
_UNIFIED_JOB_LOCK = threading.RLock()
_UNIFIED_JOBS = {}          # key -> {'task_id', 'ctx', 'thread', 'started'}
_UNIFIED_GEN_SEQ = [0]

# ---- W93-B 任务2：手动生成优先级 —— 「未固化新结果」会话级暂存（仅内存，绝不写歌词缓存） ----
# 语义：手动点击任意模式的歌词生成 → 绕过 P0 锁生成新结果（ephemeral）→ 本次会话展示/使用；
# 不覆盖已有固化缓存；下次播放（未带 manual_generate/use_ephemeral 标记）仍返回原固化缓存。
# 只有用户再点「固化」（confirm_manual_ephemeral → lyrics.confirm_lyrics）才写覆盖缓存。
_MANUAL_EPHEMERAL = {}  # key -> 手动生成未固化结果 dict
_MANUAL_EPHEMERAL_TTL = 6 * 3600.0


def store_manual_ephemeral(key, res):
    """保存手动生成的未固化新结果（内存，TTL 6h；重复生成自动覆盖）。"""
    try:
        key = str(key or '').strip()
        if not key or not isinstance(res, dict):
            return False
        r = dict(res)
        r['manual_generate'] = True
        r['ephemeral'] = True
        r['ephemeral_ts'] = time.time()
        _MANUAL_EPHEMERAL[key] = r
        # 顺手清理过期项
        now = time.time()
        for k in list(_MANUAL_EPHEMERAL.keys()):
            if now - float((_MANUAL_EPHEMERAL[k] or {}).get('ephemeral_ts') or 0) > _MANUAL_EPHEMERAL_TTL:
                _MANUAL_EPHEMERAL.pop(k, None)
        return True
    except Exception:
        return False


def peek_manual_ephemeral(key):
    """读取手动生成的未固化新结果（无/过期返回 None）。"""
    try:
        key = str(key or '').strip()
        r = _MANUAL_EPHEMERAL.get(key)
        if isinstance(r, dict) and (time.time() - float(r.get('ephemeral_ts') or 0)) <= _MANUAL_EPHEMERAL_TTL:
            return dict(r, cached=False, smart_pending=False)
        _MANUAL_EPHEMERAL.pop(key, None)
    except Exception:
        pass
    return None


def clear_manual_ephemeral(key):
    return bool(_MANUAL_EPHEMERAL.pop(str(key or '').strip(), None))


def confirm_manual_ephemeral(key, item=None, source='', source_name=''):
    """把手动生成的未固化新结果固化（覆盖已有缓存）：复用 lyrics.confirm_lyrics 权威固化语义。"""
    import lyrics as lyr
    key = str(key or '').strip()
    r = peek_manual_ephemeral(key)
    if not r or not r.get('lines'):
        return {'ok': False, 'error': '当前没有可固化的手动生成结果（请先生成）'}
    res = lyr.confirm_lyrics(key, r.get('lines'), source=str(source or r.get('source') or 'manual_generate'),
                             match=str(r.get('match') or ''), item=item,
                             source_name=str(source_name or '用户固化手动生成歌词'))
    if isinstance(res, dict) and res.get('ok'):
        clear_manual_ephemeral(key)
        res['confirmed_from_manual_generate'] = True
    return res


def _guess_fill_mark(res, key, locked_had_lines):
    """给手动生成/猜词结果打上「未固化新结果」标记。"""
    out = dict(res)
    out['key'] = key
    out['manual_generate'] = True
    out['ephemeral'] = True
    out['needs_review'] = True
    if locked_had_lines:
        out['confirmed_preserved'] = True
        out.setdefault('align_note', '手动生成：本次会话使用新结果，已固化歌词未被覆盖；点「固化」后才会生效到缓存')
    return out


def _bgm_rhythm_default():
    try:
        import bgm_rhythm_lyric as _brl
        return bool(_brl.is_enabled())
    except Exception:
        return (os.environ.get('BM_ENABLE_BGM_RHYTHM_LYRIC') or '').strip().lower() in ('1', 'true', 'yes')


def _is_long_mix_branch(item):
    try:
        import long_mix_api as _lmapi
        return bool(_lmapi.is_candidate(item))
    except Exception:
        return False


def _is_mashup_branch(item):
    try:
        import mashup_lyric as _mm
        return bool(_mm.is_mashup_candidate(item) and _mm.should_take_precedence(item))
    except Exception:
        return False


def get_unified_lyrics(item, force_refresh=False, task_ctx=None, allow_local_asr=False,
                       async_asr=False, bgm_rhythm=None, bgm_rhythm_opts=None,
                       budget_sec=None, write_cache=True, exclude_sources=None,
                       asr_timeout=None, _asr_depth=0, on_progress=None, manual_override=False,
                       use_ephemeral=False):
    """统一歌词入口（普通单曲走 run_auto_pipeline；混剪/长混剪/纯音乐走各自专用且互斥的分支，绝不双跑）。

    - async_asr=True（默认 HTTP GET 播放页场景）：平台快速路径未命中且允许本地 ASR 时，不阻塞请求 60s，
      而是启动唯一后台统一任务并返回 smart_pending=True（前端沿用 smart_gen_status 轮询，全程只有一个任务在跑）。
    - bgm_rhythm_opts：仅用于离线测试/显式注入（原词 lines、onsets、beats 等），不触发任何真实网络/ASR。
    - manual_override=True（W53）：仅用户手动点击生成/选源/一键生成等手动入口显式传入——不再被 P0 固化锁短路
      返回旧固化歌词，而是真正生成新歌词返回当前会话（带 manual_override/solidified_preserved 标记）；
      但整条管线只读，绝不写/覆盖已固化缓存（下次重播仍命中原固化歌词）；仅再次显式「固化」才覆盖。
      自动/后台 force、预生成、自愈、测试一律不传此参数（保持 P0 保护）。
    - use_ephemeral=True（W93-B）：播放读取时优先返回手动生成的「未固化新结果」（本次会话生效，
      store_manual_ephemeral 暂存；无则走正常流程）；下次普通播放仍返回原固化缓存。
    """
    # W93-B：手动生成的未固化新结果优先返回（本次会话/本次播放生效；不写缓存，固化需显式确认）
    if use_ephemeral and not manual_override:
        _eph = peek_manual_ephemeral(_key_of(item))
        if isinstance(_eph, dict) and _eph.get('lines'):
            _eph = dict(_eph)
            _eph['from_ephemeral'] = True
            return _eph
    # W74：质量策略闸门（字幕服务 off / visible_only 明确不可见 / 游戏重流程延期 → 不读缓存、不启 ASR/模型/候选；
    # BM_QUALITY_POLICY_ENFORCE=0 回退旧行为；策略异常一律放行）
    try:
        item = dict(item or {})
        import lyric_auto_prod as _lap_q
        _q_gate = _lap_q._quality_gate_for_auto(item, None, force_refresh=bool(force_refresh),
                                                entry='get_unified_lyrics')
        if not isinstance(_q_gate, dict):
            _q_gate = {'skip': False}
        # W83：标题被导入成本地占位名（lv_0_xxx）时，分类器可能把带简介多曲目/置顶时间轴的串烧误判非音乐；
        # 只要长混音/简介歌单候选成立，就不得因 non_music_video 跳过，否则会回退到 B站 AI 字幕。
        try:
            if _q_gate.get('skip') and str(_q_gate.get('reason') or '') == 'non_music_video' and _is_long_mix_branch(item):
                _q_gate = {'skip': False, 'overridden': 'long_mix_tracklist'}
        except Exception:
            pass
        # W93-B：手动生成优先级高于一切 → 手动请求绕过 W74 质量闸门（manual_override=True 仅用户手动入口传入）
        try:
            if manual_override and _q_gate.get('skip'):
                _q_gate = {'skip': False, 'overridden': 'manual_generate'}
        except Exception:
            pass
    except Exception:
        item = dict(item or {})
        _q_gate = {'skip': False}
    if _q_gate.get('skip'):
        _qr_w111 = str(_q_gate.get('reason') or '')
        if _qr_w111 == 'instrumental_music':
            # W111：纯音乐原被质量闸拦成 ok=False（前端显示「没有找到歌词」）；改出纯音乐提示卡（零 ASR/零曲库检索，lines=[]）
            import lyrics as _lyr_pm
            _it_pm = dict(item or {})
            _k_pm = _key_of(_it_pm)
            pm0 = _lyr_pm._pure_music_subtitle(_it_pm, _dur_of(_it_pm), evidence=str(_q_gate.get('reason_detail') or 'title'))
            pm0.update({'key': _k_pm, 'lyric_ver': _lyr_pm.LYRIC_CACHE_VER, 'path_id': 'P0_pure_music_guard',
                        'smart_pending': False, 'cached': False, 'tried': [], 'elapsed_sec': 0.0, 'took': 0.0})
            if write_cache and _k_pm:
                try:
                    _lyr_pm._write_cache(_k_pm, dict(pm0, cached=False))
                except Exception:
                    pass
            return pm0
        _pass_nm_w111 = False
        if _qr_w111 == 'non_music_video':
            _t_qw = str((item or {}).get('title') or '')
            _tn_qw = str((item or {}).get('tname') or (item or {}).get('tname_v2') or '').strip()
            _msig_qw = bool(re.search(r'《[^》]{1,30}》|music\s*video|official\s*(mv|audio)|lyrics?\s*video|翻唱|纯音乐|演奏', _t_qw, re.I)) \
                or _tn_qw in ('MV', '翻唱', '音乐综合', '原创音乐', '音乐现场', '演奏', 'VOCALOID·UTAU', 'AI音乐')
            _pass_nm_w111 = _msig_qw
        if not _pass_nm_w111:
            return {'ok': False, 'skipped': True, 'reason': str(_q_gate.get('reason') or 'subtitle_off'),
                    'reason_detail': str(_q_gate.get('reason_detail') or ''),
                    'compute': False, 'key': _key_of(item), 'lines': [], 'smart_pending': False,
                    'cancelled': False,
                    'message': str(_q_gate.get('message') or '质量策略跳过：不启动歌词生成'),
                    'quality_decision': _q_gate.get('decision')}
    import lyrics as lyr
    item = dict(item or {})
    key = _key_of(item)
    item['key'] = key
    if not key:
        return {'ok': False, 'error': '缺少 key', 'lines': [], 'smart_pending': False}
    own_ctx = False
    if task_ctx is None:
        task_ctx = tm.begin(key, kind='unified_lyrics', force_refresh=bool(force_refresh))
        own_ctx = True
    ctx = task_ctx
    # W53：手动覆盖作用域（跨本函数内所有分支/子线程的 lyrics._write_cache 写保护，绝不改写固化缓存）
    _mo_on = False
    if manual_override and key:
        try:
            _mo_on = bool(lyr.manual_override_enter(key))
        except Exception:
            _mo_on = False
    try:
        if ctx.is_cancelled():
            return {'ok': False, 'cancelled': True, 'key': key, 'lines': [], 'smart_pending': False,
                    'error': '任务已取消（切歌/手动打断）'}

        # P0 终态写保护前置（force=1 亦不可绕过，优先级高于混剪/长混剪/纯音乐分支）
        # 绝对不可覆盖：confirmed_by_user / manual_aligned（手动对轴）/ lyrics_unreliable / meme_unreliable；
        # force=1 仅可覆盖非锁定普通缓存与可疑缓存（需解锁请显式调用 lyrics.unmark_confirmed）。
        cur = None
        try:
            cur = lyr._read_cache(key)
        except Exception:
            cur = None
        _manual_preserve = False
        if isinstance(cur, dict) and cur.get('ok'):
            if cur.get('lines') and (cur.get('confirmed_by_user') or cur.get('manual_aligned')):
                if not manual_override:
                    return dict(cur, cached=True, smart_pending=False, manual_preserved=True,
                                path_id='P0_manual_cache')
                # W53：用户手动点击生成 → 不再被固化锁短路，继续真正生成新歌词；但保留固化缓存不覆盖
                _manual_preserve = True
            if cur.get('lines') == [] and str(cur.get('source') or '') in ('lyrics_unreliable', 'meme_unreliable'):
                if not manual_override:
                    return dict(cur, cached=True, smart_pending=False, path_id='P0_unreliable_preserved')
                # W93-B：手动生成优先级高于一切 → 宁缺勿错保护也不阻塞手动生成；但同样绝不写缓存
                _manual_preserve = True
        if _manual_preserve:
            # 本次为手动覆盖且已有固化/手动对轴缓存：整条管线只读，绝不写/覆盖固化缓存文件
            write_cache = False

        def _mo_tag(res):
            """W53：给手动覆盖返回结果补 manual_override / solidified_preserved 标记（不修改原缓存对象）。
            W93-B：带有效歌词行的手动生成结果同时暂存为「未固化新结果」（仅内存，供本次会话 use_ephemeral
            读取与一键固化 confirm_manual_ephemeral；绝不写歌词缓存）。"""
            if isinstance(res, dict) and manual_override:
                res = dict(res)
                res['manual_override'] = True
                if _manual_preserve:
                    res['solidified_preserved'] = True
                if isinstance(res.get('lines'), list) and len(res.get('lines') or []) >= 2:
                    try:
                        store_manual_ephemeral(key, res)
                    except Exception:
                        pass
            return res

        # 纯音乐证据前置：强纯音乐证据下禁止 mm/lm 分支抢先拼接人声歌词，交由下方纯音乐分支统一处理
        _p0_inst, _p0_ev_s, _p0_ev_w = False, '', ''
        try:
            _p0_inst, _p0_ev_s, _p0_ev_w = lyr._instrumental_evidence(item, cur if isinstance(cur, dict) else None)
        except Exception:
            _p0_inst = False

        _mix_fallback_why = ''
        _mm_fb_w111 = False
        # 1) 混剪（短/中多首混剪）优先于长混剪与单曲；混剪失败绝不回落单曲 LRC 硬铺整片
        if not _p0_inst and _is_mashup_branch(item):
            if callable(on_progress):
                try:
                    on_progress('多歌混剪：解析来源歌并抽取原词逐句打轴…', 12.0)
                except Exception:
                    pass
            try:
                import mashup_lyric as _mm_u
                # 直接在当前统一任务 ctx 内生成（不另起 tm.begin(force_refresh=True) 子任务，避免误杀父 ctx）
                r_mm = _mm_u.generate_for_item(item, force=bool(force_refresh), write=bool(write_cache))
                if isinstance(r_mm, dict):
                    r_mm = dict(r_mm, key=key)
                    if r_mm.get('ok') and isinstance(r_mm.get('lines'), list) and r_mm.get('lines'):
                        r_mm['lines'] = [list(x) if isinstance(x, (list, tuple)) else (dict(x) if isinstance(x, dict) else x)
                                         for x in r_mm['lines']]
                        # REMIX/纯音乐/伴奏：混剪只出极少行（如 2 句噪声）时按无人声处理，不再把噪声当歌词展示
                        try:
                            _ttl = str((item or {}).get('title') or '')
                            if len(r_mm['lines']) < 4 and (_dur_of(item) >= 90) and re.search(r'(remix|re-mix|伴奏|纯音乐|instrumental|无人声|\bdj\b)', _ttl, re.I):
                                return _mo_tag({'ok': True, 'key': key, 'lines': [], 'phonetics': [], 'has_time': True, 'time_ok': True,
                                        'instrumental': True, 'source': 'instrumental', 'source_name': '纯音乐/无人声混音',
                                        'match': _ttl, 'align_note': '检测为 REMIX/纯音乐且未识别到稳定人声歌词，已按无人声处理（不再输出少量噪声句）',
                                        'path_id': 'M_mashup_instrumental', 'mashup': True, 'smart_pending': False, 'ok': True})
                        except Exception:
                            pass
                        if isinstance(r_mm.get('trans'), list) and r_mm['trans'] and len(r_mm['trans']) != len(r_mm.get('lines') or []):
                            r_mm.pop('trans', None)
                        try:
                            lyr._ensure_phonetics_synced(r_mm)
                        except Exception:
                            pass
                        try:
                            lyr._attach_cached_trans(key, r_mm)
                        except Exception:
                            pass
                        r_mm['path_id'] = 'M_mashup_unified'
                        r_mm['smart_pending'] = False
                        r_mm['ok'] = True
                        return _mo_tag(r_mm)
                    if r_mm.get('instrumental') or r_mm.get('mashup_preserved'):
                        r_mm['smart_pending'] = False
                        r_mm['path_id'] = 'M_mashup_unified'
                        return _mo_tag(r_mm)
                    _mix_fallback_why = str(r_mm.get('error') or '多歌混剪未找到可用来源原词')
                else:
                    _mix_fallback_why = '多歌混剪未返回有效结果'
                _mm_fb_w111 = True
            except Exception as e:
                _mix_fallback_why = '多歌混剪处理异常：%s' % str(e)[:80]
                _mm_fb_w111 = True
            # 混剪结果黑洞修复：时长<=900s 且混剪没给出可用句时，不再直接甩 ok=False 空结果，
            # 落回普通 run_auto_pipeline（并在返回前挂后台人声核验，防止错歌原词硬铺）
            if not (_mix_fallback_why and _dur_of(item) <= 900 and not ctx.is_cancelled()):
                return {'ok': False, 'key': key, 'lines': [], 'smart_pending': False,
                        'error': _mix_fallback_why or '多歌混剪未产出可用歌词',
                        'path_id': 'M_mashup_unified', 'mashup': True}

        # 2) 长混剪/歌单长视频：走 long_mix 专用拼接，绝不跑单曲 LRC 覆盖长混剪缓存
        if not _p0_inst and _is_long_mix_branch(item):
            try:
                import long_mix_api as _lmapi_u
                # W87：串烧分流——完整歌曲串烧走 long_mix，剪辑歌曲串烧走 mashup 多歌混剪工作流
                _item_lm = item
                try:
                    import medley_router as _mr_u
                    _cls_u = _mr_u.classify_item(item)
                    if _cls_u.get('type'):
                        _item_lm = dict(item)
                        _item_lm['medley_type'] = _cls_u['type']
                except Exception:
                    pass
                r_lm = _lmapi_u.lyrics_response(_item_lm, key, force=bool(force_refresh))
                if isinstance(r_lm, dict):
                    r_lm = dict(r_lm, key=key)
                    r_lm['lines'] = [list(x) if isinstance(x, (list, tuple)) else (dict(x) if isinstance(x, dict) else x)
                                     for x in (r_lm.get('lines') or [])] if isinstance(r_lm.get('lines'), list) else r_lm.get('lines')
                    # W63：长混剪时间轴质量闸——降级比例定位/逐段 ASR 偏移校正/标疑似偏移待确认（不伪造已对齐）
                    try:
                        r_lm = _long_mix_timeline_guard(r_lm, item, key)
                    except Exception:
                        pass
                    if isinstance(r_lm.get('trans'), list) and r_lm['trans'] and len(r_lm['trans']) != len(r_lm.get('lines') or []):
                        r_lm.pop('trans', None)
                    lyr._ensure_phonetics_synced(r_lm)
                    try:
                        lyr._attach_cached_trans(key, r_lm)
                    except Exception:
                        pass
                    r_lm.setdefault('path_id', 'C_clip_medley_unified' if str(r_lm.get('medley_workflow') or '') == 'clip_medley' else 'L_long_mix_unified')
                    # V2：长混任务已启动且仍在正常运行（未报错）时，0~3 行部分结果同样直接返回给前端轮询，
                    # 不再回落 run_auto_pipeline 用 B站字幕/单曲 LRC 覆盖屏幕并与长混后台双跑。
                    _lm_busy_u = bool(r_lm.get('long_mix')) and str(r_lm.get('long_mix_state') or '') != 'error' and (
                        r_lm.get('updating') or r_lm.get('partial') or r_lm.get('long_mix_done') is False
                    )
                    if (len(r_lm.get('lines') or []) >= 4 or r_lm.get('instrumental') or r_lm.get('mashup_preserved')
                            or _dur_of(item) > 1200 or ctx.is_cancelled() or _lm_busy_u):
                        return _mo_tag(r_lm)
                    _mix_fallback_why = str(r_lm.get('align_note') or r_lm.get('error')
                                           or '长混剪首趟尚未拼出可用句（0行空壳不再直接发给用户）')
            except Exception as _e_lm_u:
                if _dur_of(item) <= 1200 and not ctx.is_cancelled():
                    _mix_fallback_why = '长混剪异常：%s' % str(_e_lm_u)[:60]

        # 3) 纯音乐分支（手动固化/对轴歌词已在前置 P0 守卫统一保护）
        dur = _dur_of(item)
        ev_i, ev_s, ev_w = _p0_inst, _p0_ev_s, _p0_ev_w
        if ev_i:
            has_br_cache = isinstance(cur, dict) and cur.get('source') == 'bgm_rhythm_lyric' and bool(cur.get('lines'))
            # W55：借原词节奏打轴是默认关闭的实验能力；只有实验显式开启或请求显式 bgm_rhythm=True 时才复用实验缓存，
            # 否则默认仍走纯音乐保护（避免残留实验缓存把默认效果变成 79 行借词），需要实验可在界面开启或传 bgm_rhythm=1
            _br_on = bool(_bgm_rhythm_default())
            if has_br_cache and (bgm_rhythm is True or (bgm_rhythm is None and _br_on)) and not force_refresh:
                return _mo_tag(dict(cur, cached=True, smart_pending=False, path_id='BGM_rhythm_cache'))
            use_rhythm = (True if (bgm_rhythm is None and has_br_cache and _br_on) else (_br_on if bgm_rhythm is None else bool(bgm_rhythm)))
            if use_rhythm:
                try:
                    import bgm_rhythm_lyric as _brl_u
                    opts = dict(bgm_rhythm_opts or {})
                    opts.pop('enabled', None)
                    r_br = _brl_u.generate_for_item(item, enabled=True, **opts)
                    if isinstance(r_br, dict) and r_br.get('ok') and r_br.get('lines') and not ctx.is_cancelled():
                        r_br.update({'key': key, 'lyric_ver': lyr.LYRIC_CACHE_VER, 'smart_pending': False,
                                     'cached': False, 'path_id': 'BGM_rhythm_lyric'})
                        try:
                            lyr._ensure_phonetics_synced(r_br)
                        except Exception:
                            pass
                        if write_cache and not ctx.is_cancelled():
                            lyr._write_cache(key, dict(r_br, cached=False))
                        return _mo_tag(r_br)
                except Exception as e:
                    ev_w = (ev_w + '；' if ev_w else '') + '节奏打轴实验未产出：%s' % str(e)[:60]
            pm = lyr._pure_music_subtitle(item, dur, evidence=ev_s or 'title',
                                          note=(ev_w if 'asr_no_vocal' in (ev_s or '') else ''))
            pm.update({'key': key, 'lyric_ver': lyr.LYRIC_CACHE_VER, 'smart_pending': False,
                       'cached': False, 'path_id': 'P0_pure_music_guard',
                       'took': 0.0, 'elapsed_sec': 0.0})
            if write_cache and not ctx.is_cancelled():
                try:
                    lyr._write_cache(key, dict(pm, cached=False))
                except Exception:
                    pass
            if ctx.is_cancelled():
                return {'ok': False, 'cancelled': True, 'key': key, 'lines': [], 'smart_pending': False}
            return _mo_tag(pm)

        # 4) 普通单曲：统一走 run_auto_pipeline（缓存优先 → CC字幕 → 多平台官方LRC择优 → 缓存重打轴 → 可选本地ASR对齐）
        # W56：按当前资源降级档收紧 ASR/预算（L2/L3 不新起本地 ASR/后台重任务；关闭/缺失时行为不变）
        _w56_pol_u = _w56_policy(item, allow_local_asr=allow_local_asr,
                                 manual=bool(force_refresh or manual_override or (ctx.meta or {}).get('w56_manual')),
                                 force_refresh=force_refresh, meta=(ctx.meta or {}))
        if _w56_pol_u is not None:
            _w56_st_u = dict(_w56_pol_u.get('stages') or {})
            if not _w56_st_u.get('run_asr', True):
                allow_local_asr = False
            try:
                budget_sec = min(float(budget_sec or 40.0), float(_w56_pol_u.get('budget_sec') or 40.0))
            except Exception:
                pass
        if _asr_depth == 0:
            # 显式单曲路径传入 allow_local_asr=False 时严格只走纯平台/CPU 阶段
            pass
        al_asr = bool(allow_local_asr) and (_asr_depth == 0)
        _kw_rt = {'asr_timeout': float(asr_timeout)} if asr_timeout else {}
        res = run_auto_pipeline(
            item, force_refresh=bool(force_refresh), task_ctx=ctx,
            allow_local_asr=al_asr, cloud_asr_fallback=False,
            budget_sec=float(budget_sec or (75.0 if al_asr else 40.0)),
            write_cache=(False if _mm_fb_w111 else bool(write_cache)), exclude_sources=exclude_sources,
            respect_instrumental=True, respect_unreliable=True, on_progress=on_progress,
            manual_override=bool(manual_override), **_kw_rt)
        if _mm_fb_w111 and isinstance(res, dict):
            # W111：混剪失败落回单曲管线时，禁止把某一首不相关单曲 LRC 硬铺整片并写入正式缓存（实测 夜曲+WAP 配成《姐妹花》53 行）
            if res.get('ok') and res.get('path_id') in ('P2_official_lrc', 'P1_5_songid_lyric') \
                    and str(res.get('source') or '') in ('netease', 'kugou', 'migu', 'lrclib', 'kuwo'):
                res = {'ok': False, 'key': key, 'lines': [], 'phonetics': [],
                       'error': '多歌混剪未拼出可用歌词（%s）；已拦截单曲原词硬铺整片' % str(_mix_fallback_why or '')[:80],
                       'path_id': 'M_mashup_unified', 'mashup': True, 'mashup_lrc_fallback_blocked': True,
                       'smart_pending': False, 'cached': False, 'tried': res.get('tried') or []}
            elif res.get('ok') and res.get('lines') and write_cache and not ctx.is_cancelled():
                try:
                    lyr._write_cache(key, dict(res, cached=False))
                except Exception:
                    pass
        if (async_asr and allow_local_asr and _asr_depth == 0 and isinstance(res, dict)
                and not res.get('ok') and not res.get('cancelled') and not ctx.is_cancelled()):
            st_j = start_unified_smart_job(item, force=bool(force_refresh), allow_local_asr=True,
                                           bgm_rhythm=bgm_rhythm, manual_override=bool(manual_override))
            return _mo_tag({
                'ok': False, 'key': key, 'lines': [], 'phonetics': [],
                'smart_pending': True, 'running': True,
                'task_id': st_j.get('task_id') or ctx.task_id,
                'stage': '平台曲库未命中，已交给统一后台任务继续识别本曲人声（可随时切歌打断）…',
                'error': res.get('error') or '',
                'path_id': 'P_async_unified_pending',
            })
        if _mix_fallback_why and isinstance(res, dict) and res.get('ok') and res.get('lines'):
            res = dict(res)
            res['from_mix_fallback'] = True
            res['mix_fallback_note'] = ('混剪/长混剪首趟未产出可用歌词（%s），已自动转入普通歌词管线' % _mix_fallback_why)[:150]
        # 后台人声核验自纠错（仅写缓存的正式请求、非 P0、无 ASR 缓存且命中风险信号时触发）
        # W111-V6：尊重本次请求 allow_local_asr=False 与用户关闭的后台自动字幕/纠错开关，禁止后台偷跑 GPU ASR 覆盖缓存
        _bgv_allow = bool(al_asr)
        if _bgv_allow:
            try:
                import play_modes as _pm_bgv
                _bgv_allow = bool(_pm_bgv.bg_subtitle_auto_enabled())
            except Exception:
                _bgv_allow = False
        if write_cache and _asr_depth == 0 and _bgv_allow and isinstance(res, dict) and res.get('ok'):
            try:
                import lyric_llm_subset as _lls_bv
                _lls_bv.schedule_background_verify(item, res)
            except Exception:
                pass
        # W93-B 任务1：手动生成且管线结果差（失败/零行/P0_none）时 → 大模型猜词补句（llm_guess_fill）
        # 只在手动覆盖路径触发（自动播放路径绝不加 LLM 延迟）；结果为「未固化新结果」，绝不写歌词缓存。
        if manual_override and not ctx.is_cancelled() and isinstance(res, dict) \
                and not res.get('smart_pending'):
            try:
                import llm_guess_fill as _lgf
                if _lgf.result_is_poor(res):
                    _g = _lgf.guess_fill_for_result(item, res, cur_cache=(cur if isinstance(cur, dict) else None),
                                                    manual=True)
                    if isinstance(_g, dict) and _g.get('ok'):
                        _g = dict(_g, key=key)
                        _g.setdefault('align_note', 'LLM 猜词补句：读音近似+语义连贯的未固化新结果（宁补勿缺，'
                                                    '低把握行已标低置信/needs_review，请人工核对后再固化）')
                        _g['manual_override'] = True
                        if _manual_preserve:
                            _g['solidified_preserved'] = True
                        return _mo_tag(_g)
                    elif isinstance(_g, dict) and _g.get('error_code') not in (
                            'scenario_not_allowed', 'guess_fill_disabled'):
                        res = dict(res)
                        res['guess_fill_attempt'] = {'ok': False, 'error': str(_g.get('error') or '')[:120],
                                                     'scenario': str(_g.get('scenario') or '')}
            except Exception as _lgf_e:
                try:
                    tried.append({'stage': 'W93B_guess_fill', 'ok': False, 'reason': str(_lgf_e)[:80]})
                except Exception:
                    pass
        return _mo_tag(res)
    finally:
        if own_ctx:
            tm.finish_task(ctx)
        if _mo_on:
            try:
                lyr.manual_override_exit(key)
            except Exception:
                pass


def _clean_preview(lines, limit=500):
    out = []
    for x in (lines or [])[:limit]:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                out.append([round(float(x[0]), 2), str(x[1] or '')])
            except Exception:
                pass
        elif isinstance(x, dict):
            try:
                out.append([round(float(x.get('t') or 0.0), 2), str(x.get('text') or '')])
            except Exception:
                pass
    return out


def _idle_smart_status(key):
    """查不到当前生效任务时的干净就绪态：绝不携带任何模块残留的旧 error / 过期 done。"""
    return {
        'ok': True, 'key': str(key or ''), 'running': False, 'done': False, 'cancelled': False,
        'cancel_reason': '', 'error': '', 'stage': '准备就绪', 'pct': 0,
        'preview_lines': [], 'lines': [], 'lines_count': 0, 'result': None,
        'video_type': '', 'video_type_label': '', 'method_note': '',
    }


def _norm_pub_status(key, payload):
    """统一 smart_gen_status 出口归一：内部取消/让位不进 error；补齐 preview_lines 与兼容 lines/result。"""
    out = dict(payload or {})
    out['key'] = str(key or '')
    out['ok'] = True
    running_in = bool(out.get('running'))
    cancelled_in = bool(out.get('cancelled')) or str(out.get('state') or '') == 'cancelled'
    err = str(out.get('error') or '')
    if err and tm.is_internal_cancel_text(err):
        out['cancel_reason'] = str(out.get('cancel_reason') or err[:120])
        err = ''
        if not running_in:
            cancelled_in = True
    if cancelled_in and not running_in:
        out['cancelled'] = True
        out['running'] = False
        out['done'] = False
        out['result'] = None
        err = ''
        st_txt = str(out.get('stage') or '')
        if not st_txt or st_txt.startswith('生成未完成') or '失败' in st_txt:
            out['stage'] = '旧任务已让位'
    elif running_in:
        out['cancelled'] = False
        if tm.is_internal_cancel_text(err):
            err = ''
    out['error'] = err
    res = out.get('result') if isinstance(out.get('result'), dict) else None
    raw_lines = (res or {}).get('lines') or out.get('lines') or []
    pv = out.get('preview_lines') if isinstance(out.get('preview_lines'), list) and out.get('preview_lines') else raw_lines
    out['preview_lines'] = _clean_preview(pv, 500)
    if out.get('done') and not err and not out.get('cancelled'):
        if res is None and out.get('lines'):
            res = {'ok': True, 'key': out['key'], 'lines': out['lines'],
                   'source': str(out.get('source') or 'smart_gen'), 'has_time': True, 'time_ok': True}
            out['result'] = res
        top_l = (res or {}).get('lines') or out.get('lines') or []
        out['lines'] = [list(x[:2]) if isinstance(x, (list, tuple)) else x for x in top_l[:2000]]
        out['lines_count'] = len(top_l)
        out['pct'] = 100
    else:
        out['lines'] = _clean_preview(out.get('lines') or [], 500)
        out['lines_count'] = int(out.get('lines_count') or (len(raw_lines) if raw_lines else 0))
    out.setdefault('done', False)
    out['running'] = bool(out.get('running')) and not out.get('cancelled')
    out['pct'] = out.get('pct') if out.get('pct') is not None else 0
    out['stage'] = str(out.get('stage') or ('准备就绪' if not out['running'] and not out.get('done') else ''))
    out.setdefault('cancelled', False)
    out.setdefault('cancel_reason', '')
    out.setdefault('video_type', '')
    out.setdefault('video_type_label', '')
    out.setdefault('method_note', '')
    out.setdefault('result', None)
    # W38: 把 v2 引擎的「低置信」诊断提升到状态顶层与 result，供字幕面板徽标显示「低置信，仅预览」
    try:
        _res_lc = out.get('result') if isinstance(out.get('result'), dict) else None
        if _res_lc is not None:
            _v2d_lc = _res_lc.get('lyric_engine_v2') if isinstance(_res_lc.get('lyric_engine_v2'), dict) else {}
            _v2p_lc = _res_lc.get('lyric_v2_preview') if isinstance(_res_lc.get('lyric_v2_preview'), dict) else {}
            if bool(_v2d_lc.get('low_confidence')) or bool(_v2p_lc.get('low_confidence')):
                _res_lc = dict(_res_lc)
                _res_lc['low_confidence'] = True
                out['result'] = _res_lc
                out['low_confidence'] = True
                if not out.get('method_note'):
                    out['method_note'] = '新歌词引擎低置信：仅预览，不覆盖已有歌词缓存'
    except Exception:
        pass
    return out


def start_unified_smart_job(item, force=True, allow_local_asr=None, bgm_rhythm=None, on_done=None,
                            fast=False, bgm_rhythm_opts=None, manual_override=False):
    """统一「一键生成字幕」唯一主入口：单 key 单任务、进度与状态强绑定到 _UNIFIED_JOBS[task_id]。

    - 内部完成混剪/长混剪/纯音乐/普通单曲分支互斥分派（不再由 app.py 启动一套、查询另一套）；
    - force=True 只精确让位同 key 旧任务并递增/新建任务 token，不全局取消其它预生成与识曲任务；
    - 所有对外取消/让位状态均 cancelled=True、error=''，原因只写入 cancel_reason；
    - running/done 状态都带 preview_lines [[t, text], ...] 供当前曲歌词生成栏实时预览。
    - W53 manual_override=True：仅用户手动点「一键生成/生成字幕」入口传入——不再被 P0 固化锁短路，
      真正生成新歌词返回当前会话，但不覆盖固化缓存（下次重播仍命中原固化歌词）。
    """
    import lyrics as lyr
    import smart_lyric as sl
    item = dict(item or {})
    key = _key_of(item)
    if not key:
        return {'ok': False, 'key': '', 'started': False, 'already_running': False, 'error': '缺少 key 参数'}
    item['key'] = key
    if allow_local_asr is None:
        allow_local_asr = True   # 手动一键「生成字幕」默认允许人声识别兜底；平台 P1/P2 优先

    with _UNIFIED_JOB_LOCK:
        cur_j = _UNIFIED_JOBS.get(key)
        if cur_j and not cur_j.get('done') and not cur_j.get('superseded'):
            old_ctx = cur_j.get('ctx')
            if old_ctx is not None and not old_ctx.is_cancelled():
                if not force:
                    st_old = cur_j.get('status') or {}
                    return {'ok': True, 'key': key, 'started': False, 'already_running': True,
                            'running': True, 'done': False, 'error': '', 'stage': st_old.get('stage') or '正在生成中',
                            'task_id': cur_j.get('task_id'), 'unified': True}
                # force=True：作废旧统一任务代次（只置其 cancel_event，不触发全局模块取消）
                cur_j['superseded'] = True
                cur_j['done'] = True
                try:
                    old_ctx.cancel('unified_smart_gen_force')
                except Exception:
                    pass
        _UNIFIED_JOBS.pop(key, None)

    # 清理同 key 旧 smart_lyric / mashup 逻辑占用（仅限当前 key，绝不动其它 key 的预生成与识曲）
    try:
        sl.cancel_tasks(keys={key}, exclude_keys=None, reason='same_key_force_regen')
    except Exception:
        pass
    try:
        import mashup_lyric as _mm_clr
        _mm_clr.cancel_tasks(keys={key}, exclude_keys=None, reason='same_key_force_regen')
    except Exception:
        pass
    with sl._LOCK:
        sl._CANCEL_TS.pop(key, None)   # 为新任务清除旧取消时间戳，避免刚启动即被判让位
    try:
        sl.request_manual_priority(key)   # 仅请求调度让路优先级，不批量取消其它任务
    except Exception:
        pass

    ctx = tm.begin(key, kind='unified_smart_job', force_refresh=False,
                   meta={'allow_local_asr': bool(allow_local_asr), 'fast': bool(fast)})
    tok = ctx.task_id
    now0 = time.time()
    status0 = {
        'ok': True, 'key': key, 'running': True, 'done': False, 'cancelled': False,
        'cancel_reason': '', 'preempted': False, 'error': '',
        'stage': '已启动智能字幕任务，正在匹配官方原词与字幕…', 'pct': 4.0,
        'video_type': '', 'video_type_label': '', 'method_note': '', 'lines_count': 0,
        'preview_lines': [], 'lines': [], 'result': None, 'started': now0, 'finished': 0.0, 'token': tok,
        'task_id': tok, 'unified': True,
    }
    with sl._LOCK:
        sl._STATUS[key] = dict(status0)
    try:
        branch0 = ('mashup' if _is_mashup_branch(item) else ('long_mix' if _is_long_mix_branch(item) else 'regular'))
    except Exception:
        branch0 = 'regular'
    try:
        lyr._job_set(key, name=str(item.get('title') or key)[:60], stage='统一歌词管线启动', pct=4.0,
                     done=False, error='', cancelled=False)
    except Exception:
        pass

    def _is_current_job():
        with _UNIFIED_JOB_LOCK:
            jj = _UNIFIED_JOBS.get(key)
            return bool(jj and jj.get('task_id') == tok and not jj.get('superseded'))

    def _prog(stage, pct):
        try:
            if ctx.is_cancelled() or not _is_current_job():
                return
            _set_u_status(sl, key, tok, {
                'running': True, 'done': False, 'cancelled': False, 'error': '',
                'stage': str(stage or '')[:90], 'pct': max(5.0, min(95.0, float(pct or 0))),
            }, merge=True)
        except Exception:
            # W62：进度写入失败绝不允许杀掉任务线程（否则状态会永远停在 running/最后一次进度）
            pass

    def _worker():
        nonlocal branch0, force
        t_w0 = time.time()
        r = None
        err_s = ''
        _mo_w = False
        _solid_w = False
        try:
            # P0 终态写保护前置（force=1 亦不可绕过）：后台长混剪不得洗掉手动锁/不可靠保护缓存
            # W53：仅手动入口（manual_override=True）且已有固化/手动对轴缓存时跳过该重置；不可靠空行保护照旧
            try:
                _cur_sm = lyr._read_cache(key)
            except Exception:
                _cur_sm = None
            _p0_solid_w = False
            _p0_unrel_w = False
            if isinstance(_cur_sm, dict) and _cur_sm.get('ok'):
                if _cur_sm.get('lines') and (_cur_sm.get('confirmed_by_user') or _cur_sm.get('manual_aligned')):
                    _p0_solid_w = True
                elif _cur_sm.get('lines') == [] and str(_cur_sm.get('source') or '') in ('lyrics_unreliable', 'meme_unreliable'):
                    _p0_unrel_w = True
            _solid_w = bool(_p0_solid_w)
            if (_p0_solid_w and not manual_override) or _p0_unrel_w:
                force = False
                branch0 = 'regular'
            if manual_override and _p0_solid_w:
                try:
                    _mo_w = bool(lyr.manual_override_enter(key))
                except Exception:
                    _mo_w = False
            with ctx.use():
                if branch0 == 'long_mix':
                    # 长混剪专用分支：复用 long_mix runner 分段拼接，轮询直至完成并把部分行实时写入 preview_lines
                    import long_mix_api as _lm_w
                    _prog('长视频动态拼接：启动分段原词拼接…', 6.0)
                    snap0 = _lm_w.start(item, force=bool(force))
                    if isinstance(snap0, dict) and snap0.get('started') is False and snap0.get('already_running') is False and not snap0.get('ok', True):
                        r = {'ok': False, 'key': key, 'lines': [], 'error': str(snap0.get('error') or '长混剪启动失败')}
                    else:
                        dur_lm = _dur_of(item) or 1.0
                        last_lm = None
                        deadline_lm = time.time() + 900.0
                        while time.time() < deadline_lm:
                            if ctx.is_cancelled():
                                break
                            try:
                                last_lm = _lm_w.status(key, item=item)
                            except Exception:
                                last_lm = {}
                            lines_lm = (last_lm or {}).get('lines') or []
                            st_c = last_lm or {}
                            if st_c.get('cancelled'):
                                ctx.cancel(str(st_c.get('cancel_reason') or 'long_mix_cancelled'))
                                break
                            covered = float(st_c.get('covered_to') or 0.0)
                            pct_lm = float(st_c.get('pct') or 0.0) or min(92.0, covered / max(1.0, dur_lm) * 92.0)
                            _set_u_status(sl, key, tok, {
                                'running': True, 'done': False, 'cancelled': False, 'error': '',
                                'stage': str(st_c.get('stage') or '长视频分段拼接歌词中…')[:90],
                                'pct': max(5.0, min(96.0, pct_lm)),
                                'preview_lines': _clean_preview(lines_lm, 500),
                                'lines_count': len(lines_lm),
                                'video_type': 'long_mix', 'video_type_label': '长视频动态拼接歌词',
                            }, merge=True)
                            err_lm = str(st_c.get('error') or '')
                            if tm.is_internal_cancel_text(err_lm):
                                err_lm = ''
                            if st_c.get('done') and not st_c.get('updating') and st_c.get('finalized') is not False:
                                if lines_lm:
                                    r = {'ok': True, 'key': key, 'source': 'long_mix',
                                         'source_name': '长视频动态拼接歌词', 'lines': lines_lm,
                                         'has_time': True, 'time_ok': True, 'long_mix': True,
                                         'long_mix_done': True, 'smart_pending': False,
                                         'match': item.get('title') or '', 'align_note': st_c.get('method_note') or ''}
                                    _llm_r = st_c.get('result') if isinstance(st_c.get('result'), dict) else {}
                                    for _lk in ('llm_assist', 'llm_used', 'llm_segments_assisted', 'llm_model'):
                                        if _lk in _llm_r:
                                            r[_lk] = _llm_r.get(_lk)
                                else:
                                    r = {'ok': False, 'key': key, 'lines': [],
                                         'error': err_lm or '长视频拼接完成但未产出有效歌词行'}
                                break
                            if err_lm and not st_c.get('updating') and not st_c.get('running'):
                                if lines_lm:
                                    r = {'ok': True, 'key': key, 'source': 'long_mix', 'lines': lines_lm,
                                         'has_time': True, 'time_ok': True, 'partial': True, 'long_mix': True,
                                         'smart_pending': False, 'method_note': '长视频已产出部分歌词：' + err_lm[:60]}
                                else:
                                    r = {'ok': False, 'key': key, 'lines': [], 'error': err_lm}
                                break
                            ctx.cancel_event.wait(1.5)
                        else:
                            lines_to = (last_lm or {}).get('lines') or []
                            r = ({'ok': True, 'key': key, 'source': 'long_mix', 'lines': lines_to, 'has_time': True,
                                  'partial': True, 'long_mix': True, 'smart_pending': False} if lines_to else
                                 {'ok': False, 'key': key, 'lines': [], 'error': '长视频拼接超时，暂未产出完整歌词'})
                        if r is None and not ctx.is_cancelled():
                            lines_c = (last_lm or {}).get('lines') or []
                            r = ({'ok': True, 'key': key, 'source': 'long_mix', 'lines': lines_c, 'has_time': True,
                                  'partial': True, 'long_mix': True} if lines_c else
                                 {'ok': False, 'key': key, 'lines': [], 'error': '长视频拼接已中止'})
                else:
                    r = get_unified_lyrics(
                        item, force_refresh=bool(force), task_ctx=ctx,
                        allow_local_asr=bool(allow_local_asr), async_asr=False,
                        bgm_rhythm=bgm_rhythm, bgm_rhythm_opts=bgm_rhythm_opts,
                        budget_sec=(45.0 if fast and not allow_local_asr else (95.0 if allow_local_asr else 45.0)),
                        write_cache=True, on_progress=_prog, manual_override=bool(manual_override))
            if manual_override and isinstance(r, dict):
                r = dict(r)
                r['manual_override'] = True
                if _solid_w:
                    r['solidified_preserved'] = True
        except Exception as e:
            import traceback
            err_s = '统一歌词任务异常：%s' % str(e)[:120]
            try:
                import app as _app_u
                _app_u.log('unified smart job error:', traceback.format_exc()[-300:])
            except Exception:
                pass

        # W62：收尾阶段任何异常都不得让任务停在 running/最后一次 _prog 进度（例如 32%）。
        # 先把 r_out / st_upd 算出来（异常 → 可读失败终态），再在 finally 里无条件落 done/finished。
        try:
            cancelled = bool(ctx.is_cancelled() or (isinstance(r, dict) and r.get('cancelled')))
            if cancelled:
                r_out = {'ok': False, 'cancelled': True, 'skipped': True, 'key': key, 'lines': [], 'error': ''}
                st_upd = {'running': False, 'done': False, 'cancelled': True, 'cancel_reason': str(ctx.cancel_reason or 'superseded')[:120],
                          'error': '', 'result': None, 'stage': '旧任务已让位', 'pct': 100.0,
                          'lines_count': 0, 'finished': time.time()}
            else:
                msg0 = str((r or {}).get('error') if isinstance(r, dict) else '') or err_s
                if msg0 and tm.is_internal_cancel_text(msg0):
                    # 子路径返回内部让位码：按让位处理，绝不作为用户可见失败
                    cancelled = True
                    r_out = {'ok': False, 'cancelled': True, 'skipped': True, 'key': key, 'lines': [], 'error': ''}
                    st_upd = {'running': False, 'done': False, 'cancelled': True, 'cancel_reason': msg0[:120],
                              'error': '', 'result': None, 'stage': '旧任务已让位', 'pct': 100.0,
                              'lines_count': 0, 'finished': time.time()}
                elif isinstance(r, dict) and (r.get('ok') or r.get('instrumental')) and (r.get('lines') or r.get('instrumental')):
                    r_out = dict(r, key=key, smart_pending=False, error='')
                    pv_done = _clean_preview(r_out.get('lines') or [], 500)
                    st_upd = {'running': False, 'done': True, 'cancelled': False, 'error': '', 'result': r_out,
                              'lines': pv_done, 'preview_lines': pv_done,
                              'stage': ('纯音乐（无唱词）提示' if r_out.get('instrumental') else '生成完成'),
                              'pct': 100.0, 'lines_count': len(r_out.get('lines') or []), 'finished': time.time(),
                              'method_note': str(r_out.get('align_note') or r_out.get('notice') or '')[:200]}
                else:
                    r_out = r if isinstance(r, dict) else {'ok': False, 'key': key, 'lines': [], 'error': err_s or '未生成到可用歌词'}
                    msg = err_s or str(r_out.get('error') or '未生成到可用字幕')[:100]
                    st_upd = {'running': False, 'done': True, 'cancelled': False, 'error': msg, 'result': None,
                              'stage': '生成未完成：' + msg[:40], 'pct': 100.0, 'lines_count': 0, 'finished': time.time()}
        except Exception as e_fin:
            cancelled = False
            _w62_fin_msg = '生成收尾阶段异常：%s' % str(e_fin)[:100]
            r_out = {'ok': False, 'key': key, 'lines': [], 'error': _w62_fin_msg}
            st_upd = {'running': False, 'done': True, 'cancelled': False, 'error': _w62_fin_msg, 'result': None,
                      'stage': '生成未完成：' + _w62_fin_msg[:40], 'pct': 100.0, 'lines_count': 0, 'finished': time.time()}
        cur_ok = False
        try:
            cur_ok = _is_current_job()
            if cur_ok:
                _set_u_status(sl, key, tok, st_upd, merge=True)
                try:
                    lyr._job_set(key, name=str(item.get('title') or key)[:60], stage=st_upd['stage'],
                                 pct=100.0, done=(not cancelled), error=st_upd.get('error') or '',
                                 cancelled=bool(st_upd.get('cancelled')), cancel_reason=st_upd.get('cancel_reason') or '')
                except Exception:
                    pass
                if not cancelled and not st_upd.get('error') and isinstance(r_out, dict) and not r_out.get('instrumental') and branch0 != 'long_mix':
                    try:
                        import lyric_archive as _la_u
                        with ctx.use():
                            _la_u.record_result(key, _la_u.OP_LYRIC_GEN, r_out, item=item,
                                                source='manual' if force else 'auto', manual=bool(force))
                    except Exception:
                        pass
        except Exception as e_wr:
            # 写终态本身失败（极端情况）：再尝试一次最小失败终态，保证 get_unified_smart_status 不会一直 running
            try:
                _set_u_status(sl, key, tok, {
                    'running': False, 'done': True, 'cancelled': False,
                    'error': '生成收尾阶段异常：%s' % str(e_wr)[:100], 'result': None,
                    'stage': '生成未完成（收尾异常）', 'pct': 100.0, 'lines_count': 0, 'finished': time.time()}, merge=True)
            except Exception:
                pass
        finally:
            if _mo_w:
                try:
                    lyr.manual_override_exit(key)
                except Exception:
                    pass
            try:
                with _UNIFIED_JOB_LOCK:
                    jj = _UNIFIED_JOBS.get(key)
                    if jj and jj.get('task_id') == tok:
                        jj['done'] = True
                        jj['finished'] = time.time()
            except Exception:
                pass
            try:
                tm.finish_task(ctx, error=(st_upd.get('error') or '') if not cancelled else '')
            except Exception:
                pass
        if callable(on_done) and cur_ok:
            try:
                on_done(r_out)
            except Exception:
                pass

    th = threading.Thread(target=_worker, daemon=True, name='unified-lyric-' + key[:12])
    with _UNIFIED_JOB_LOCK:
        _UNIFIED_JOBS[key] = {
            'task_id': tok, 'ctx': ctx, 'thread': th, 'started': now0, 'done': False,
            'branch': branch0, 'status': dict(status0), 'superseded': False, 'source': 'unified', 'finished': 0.0,
        }
    try:
        th.start()
    except Exception as e:
        with _UNIFIED_JOB_LOCK:
            jj = _UNIFIED_JOBS.get(key)
            if jj and jj.get('task_id') == tok:
                jj['done'] = True
                jj['status'].update({'running': False, 'done': True, 'error': '后台线程启动失败：%s' % str(e)[:60]})
        return {'ok': False, 'key': key, 'started': False, 'already_running': False,
                'error': '后台线程启动失败：%s' % str(e)[:60]}
    return {'ok': True, 'key': key, 'started': True, 'already_running': False, 'running': True,
            'done': False, 'error': '', 'stage': status0['stage'], 'pct': 4.0, 'preview_lines': [],
            'task_id': tok, 'unified': True, 'allow_local_asr': bool(allow_local_asr), 'branch': branch0}


def _set_u_status(sl, key, tok, fields, merge=False):
    """同时更新统一任务私有状态表（权威）与兼容 smart_lyric._STATUS；旧 task_id 一律拒绝写入。"""
    upd = dict(fields or {})
    if 'preview_lines' not in upd:
        if isinstance(upd.get('result'), dict) and upd['result'].get('lines'):
            upd['preview_lines'] = _clean_preview(upd['result']['lines'], 500)
        elif upd.get('lines'):
            upd['preview_lines'] = _clean_preview(upd['lines'], 500)
    updated_uni = False
    with _UNIFIED_JOB_LOCK:
        jj = _UNIFIED_JOBS.get(key)
        if jj and jj.get('task_id') == tok and not jj.get('superseded'):
            st_u = jj.get('status') if isinstance(jj.get('status'), dict) else {}
            if merge:
                st_u = dict(st_u)
                st_u.update(upd)
            else:
                st_u = dict(upd)
            st_u['token'] = tok
            st_u['task_id'] = tok
            st_u['key'] = key
            st_u['unified'] = True
            if 'preview_lines' not in st_u or st_u.get('preview_lines') is None:
                st_u['preview_lines'] = []
            jj['status'] = st_u
            updated_uni = True
    if not updated_uni:
        return False
    # 同步镜像给 smart_lyric._STATUS（供 /api/lyrics 等旧读取方兼容），不反向作为查询权威
    try:
        with sl._LOCK:
            cur = sl._STATUS.get(key)
            if isinstance(cur, dict) and cur.get('token') == tok:
                if merge:
                    cur.update(upd)
                    cur['task_id'] = tok
                else:
                    d2 = dict(upd)
                    d2['token'] = tok
                    d2['task_id'] = tok
                    sl._STATUS[key] = d2
    except Exception:
        pass
    return True


def get_unified_smart_status(key):
    """GET /api/lyric/smart_gen_status 唯一状态查询入口（与 start_unified_smart_job 强绑定）。

    - 有活跃统一任务：只返回该 key 当前 task_id 的运行状态与 preview_lines；
    - 统一任务刚结束（<=120s）：返回其结果（或真实非取消错误）；超过 120s 一律回到干净就绪态；
    - 无统一任务时：仅兼容仍在运行的旧模块任务或 120s 内刚成功的完成态；任何模块残留的旧 error 一律不返回。
    """
    key = str(key or '').strip()
    now = time.time()
    job = None
    with _UNIFIED_JOB_LOCK:
        j0 = _UNIFIED_JOBS.get(key)
        if j0:
            job = {
                'task_id': j0.get('task_id'), 'ctx': j0.get('ctx'), 'done': bool(j0.get('done')),
                'started': float(j0.get('started') or 0.0), 'finished': float(j0.get('finished') or 0.0),
                'status': dict(j0.get('status') or {}), 'branch': j0.get('branch'),
                'superseded': bool(j0.get('superseded')),
            }
    if job and not job.get('superseded'):
        ctx = job.get('ctx')
        ctx_cancelled = bool(ctx is not None and ctx.is_cancelled())
        st_u = job.get('status') or {}
        # W62：status 已写终态（done=True）时不再被 running 分支覆盖，避免收尾瞬间把已完成结果吞成 running
        active = (not job.get('done')) and (not st_u.get('done')) and (not ctx_cancelled) and (now - job['started'] < 1800.0)
        # W62：看门狗——常规/混剪任务最长 300s、长混剪 960s；超过仍无终态一律收尾成可读超时错误，
        # 绝不把前端进度永远钉在最后一次 _prog（例如 32%「多平台曲库检索并择优…」）。
        _w62_started = float(job.get('started') or 0.0)
        _w62_branch = str(job.get('branch') or '')
        _w62_max_run = 960.0 if _w62_branch == 'long_mix' else 300.0
        if active and (now - _w62_started) > _w62_max_run:
            _w62_pct = float(st_u.get('pct') or 0.0)
            _w62_msg = ('智能字幕生成超时（已等待 %.0f 秒仍无结果，最后阶段：%s，进度 %.0f%%）；'
                        '可点「重试」重新生成，当前已有歌词不会被清空'
                        % (now - _w62_started, str(st_u.get('stage') or '未知阶段')[:40], _w62_pct))
            out = _idle_smart_status(key)
            out.update({'done': True, 'running': False, 'cancelled': False, 'error': _w62_msg,
                        'stage': '生成超时：' + _w62_msg[:60], 'pct': 100.0, 'timeout': True,
                        'unified': True, 'task_id': job['task_id'], 'finished': now})
            if job.get('branch'):
                out['branch'] = job['branch']
            return out
        if active:
            st_out = dict(st_u)
            st_out.update({'running': True, 'done': False, 'cancelled': False, 'error': '', 'task_id': job['task_id']})
            out = _norm_pub_status(key, st_out)
            out['unified'] = True
            out['task_id'] = job['task_id']
            if job.get('branch'):
                out['branch'] = job['branch']
            return out
        finished_ts = float(st_u.get('finished') or job.get('finished') or 0.0)
        age = (now - finished_ts) if finished_ts > 0 else (now - job['started'])
        if age <= 120.0:
            if ctx_cancelled and not st_u.get('done'):
                out = _idle_smart_status(key)
                out.update({'cancelled': True, 'stage': '旧任务已让位', 'cancel_reason': str(getattr(ctx, 'cancel_reason', '') or '')[:120]})
                return out
            out = _norm_pub_status(key, st_u)
            out['unified'] = True
            out['task_id'] = job['task_id']
            return out
        # 统一任务结果/错误已超过新鲜窗口：直接回干净就绪态（绝不返回过期 error）
        return _idle_smart_status(key)

    # ---- 兼容非统一入口启动的仍活跃旧模块任务（只读活跃态，绝不拿它们非空 dict 的旧 error/旧缓存顶包） ----
    try:
        import long_mix_api as _lm_s
        st_lm = _lm_s.status(key)
        if isinstance(st_lm, dict) and (st_lm.get('running') or st_lm.get('updating')) and not st_lm.get('error') and not st_lm.get('cancelled'):
            out = _norm_pub_status(key, _lm_s.smart_status(key) or st_lm)
            if out.get('running') or out.get('updating'):
                return out
    except Exception:
        pass
    try:
        import mashup_lyric as _mm_s
        with _mm_s._LOCK:
            st_mm_raw = dict(_mm_s._STATUS.get(key) or {})
        if st_mm_raw.get('running') and not st_mm_raw.get('cancelled'):
            mm_p = _mm_s.smart_status(key)
            if mm_p:
                return _norm_pub_status(key, mm_p)
        # 120s 内刚完成且无错的混剪结果可返回一次完成态
        if st_mm_raw.get('done') and not st_mm_raw.get('error') and not st_mm_raw.get('cancelled'):
            fin_mm = float(st_mm_raw.get('finished') or 0.0)
            if 0 < fin_mm and now - fin_mm <= 120.0:
                mm_p2 = _mm_s.smart_status(key)
                if mm_p2 and mm_p2.get('done') and (mm_p2.get('result') or mm_p2.get('lines')):
                    return _norm_pub_status(key, mm_p2)
    except Exception:
        pass
    try:
        import smart_lyric as _sl_s
        with _sl_s._LOCK:
            st_sl_raw = dict(_sl_s._STATUS.get(key) or {})
            in_run = key in _sl_s._RUNNING
        if st_sl_raw.get('running') and in_run:
            return _norm_pub_status(key, _sl_s.get_smart_status(key))
        fin_sl = float(st_sl_raw.get('finished') or 0.0)
        if (st_sl_raw.get('done') and in_run is False and not st_sl_raw.get('error') and not st_sl_raw.get('cancelled')
                and 0 < fin_sl and now - fin_sl <= 120.0 and isinstance(st_sl_raw.get('result'), dict)
                and st_sl_raw['result'].get('lines')):
            return _norm_pub_status(key, _sl_s.get_smart_status(key))
    except Exception:
        pass
    return _idle_smart_status(key)


def reset_unified_jobs_for_tests():
    """仅供离线自测清理内存任务表（不触碰磁盘文件）。"""
    with _UNIFIED_JOB_LOCK:
        for j in list(_UNIFIED_JOBS.values()):
            try:
                c = j.get('ctx')
                if c is not None and not j.get('done'):
                    c.cancel('test_reset')
            except Exception:
                pass
        _UNIFIED_JOBS.clear()
