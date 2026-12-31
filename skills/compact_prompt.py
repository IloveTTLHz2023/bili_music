# -*- coding: utf-8 -*-
"""精简 prompt：静态规则前置（利 llama.cpp cache_prompt）、候选 top-K 紧凑视图、行号索引式输出。

token 估算：tokens ≈ 1.0419 * CJK字符数 + 0.3652 * 其他字符数
（用 W43 Qwen3.5-9B 对 6 首真实 cases 的 prompt_tokens 实测值做最小二乘标定，
 样本平均绝对误差约 3.8%；仅用于离线对比，实际以服务端 usage 为准）。
"""
import math
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from text_clean import clean_asr_lines, sample_even  # noqa: E402

TOKEN_EST_A_CJK = 1.0419
TOKEN_EST_B_OTHER = 0.3652

SYSTEM_COMPACT = '你是严谨的歌词版本考据员。只输出一个JSON对象；不复述输入；不创作或改写歌词。'
SYSTEM_SMALL = '你是歌词版本匹配器。只输出一个JSON对象，不要解释、不要markdown、不要复述歌词原文、不创作改词。'

# 全程不随 case 变化的静态前缀：放在 user 内容最前面，跨请求/跨歌曲共享 KV 前缀缓存
RULES_BLOCK = """【规则】
1. 从候选里选出与本视频演唱版本一致的候选，并用行号区间指出要唱的歌词。
2. 判据：歌名/歌手、视频与候选时长接近度、版本标签(DJ/Live/Remix/弹唱等)、标题引用的歌词句、ASR读音锚点；注意同名错歌、改词/恶搞版、短剪辑版、Live版。
3. 只输出一个JSON：{"c":"候选id","r":[[起,止],...],"conf":0.0-1.0,"why":"≤15字"}
4. r 为闭区间、升序、不重叠；行号用候选每行前的「序号|」。覆盖要唱的连续歌词主体(通常20~60行)，剔除署名/版权/口白；不要只挑2~5句；显示完整长词时应覆盖全词，仅显示窗口片段的候选只按其显示范围选。
5. 同底本多候选时优先选歌名规范、歌词完整且顺序与ASR一致的主流版本，不选行数明显偏少的剪辑版或改词版；候选排序仅供参考，须逐句对照ASR读音。
6. 若候选库里没有正确版本或证据不足：{"c":null,"r":[],"conf":0,"why":"无匹配"}。
示例：{"c":"C2","r":[[1,28],[31,42]],"conf":0.9,"why":"时长与首句吻合"}"""
UNCERTAIN_NOTE = ('【注意】前几名分差小/版本接近：逐句对照ASR读音，优先歌名规范、歌词完整的主流版本，'
                  '勿选改词/恶搞/短剪辑版；无把握则选 null。')


RULES_BLOCK_SMALL = """【规则】
按下面步骤做，最后只输出一个JSON对象：
步骤1 看视频信息里的歌名、歌手、时长、标签，再看ASR读音锚点，明确要唱的是哪个版本。
步骤2 逐个候选项对照：歌名/歌手是否吻合；版本标签(DJ/Live/Remix/翻唱)是否吻合；时长是否接近；候选歌词各行与ASR读音是否有明显对应。
步骤3 同名但歌手不同、改词/恶搞版、行数明显偏少的短剪辑版，一律不要选；证据不足或拿不准就输出 null。
输出格式（只输出下面这一个JSON，不要其它文字）：
{"c":"候选id","r":[[起,止],...],"conf":0.0-1.0,"why":"≤15字"}
要求：
- c 必须是候选项头方括号里的编号（如 C1、C2）；不确定时输出 {"c":null,"r":[],"conf":0,"why":"无匹配"}。
- r 用每行开头「序号|」的数字，闭区间、升序、不重叠；覆盖要唱的连续歌词主体(通常20~60行)，不要只挑2~5句。
- 标了「第X-Y行/共Z行」的候选只显示了一部分，只能选它显示范围内的行号。
示例：{"c":"C2","r":[[1,28],[31,42]],"conf":0.9,"why":"时长与首句吻合"}"""


def estimate_tokens(text):
    s = str(text or '')
    cjk = len(re.findall(r'[\u4e00-\u9fff]', s))
    other = len(s) - cjk
    return int(round(cjk * TOKEN_EST_A_CJK + other * TOKEN_EST_B_OTHER))


def _compact_meta(meta):
    title = re.sub(r'\s+', ' ', str(meta.get('title') or meta.get('part') or '')).strip()
    parts = [f'标题：{title}']
    dur = meta.get('duration')
    if dur not in (None, ''):
        parts.append(f'时长：{dur}s')
    upper = str(meta.get('upper') or '').strip()
    if upper:
        parts.append(f'UP：{upper[:20]}')
    tags = meta.get('tags') or meta.get('tname') or ''
    if isinstance(tags, (list, tuple)):
        tags = ' '.join(str(x) for x in tags)
    tags = re.sub(r'\s+', ' ', str(tags)).strip()
    if tags:
        parts.append(f'标签：{tags[:40]}')
    lines = ['【视频】' + ' | '.join(parts)]
    desc = re.sub(r'[\r\n\t]+', ' ', str(meta.get('desc') or '')).strip()
    desc = re.sub(r'\s{2,}', ' ', desc)
    if desc:
        lines.append('简介：' + (desc[:180] + ('…' if len(desc) > 180 else '')))
    return '\n'.join(lines)


def _compact_asr(asr_lines, asr_max_items=28):
    valid = clean_asr_lines(asr_lines)
    idxs = sample_even(valid, asr_max_items)
    lines = ['【ASR读音锚点】']
    for i in idxs:
        lines.append(str(valid[i][1])[:36])
    return '\n'.join(lines)


def _compact_candidate(v, video_dur=None):
    cid = v['candidate_id']
    label = str(v.get('source_label') or v.get('source') or '')
    track = str(v.get('track_name') or '')
    artist = str(v.get('artist') or '')
    dur = v.get('duration_sec')
    dur_s = (f'{float(dur):.0f}s' if dur not in (None, '', 0) else '?s')
    dlines = v.get('display_lines')
    if dlines is None:
        raw = v.get('lines') or []
        dlines = [str(x).strip() for x in raw if str(x).strip()]
    if v.get('truncated_window') and v.get('window_total'):
        start = int(v.get('window_start') or 0) + 1
        end = start + len(dlines) - 1
        head = f'[{cid}] {label}|{track}|{artist}|{dur_s}|第{start}-{end}行/共{int(v["window_total"])}行'
    else:
        head = f'[{cid}] {label}|{track}|{artist}|{dur_s}|{len(dlines)}行'
    # W52：1B 精简档在候选头追加相对视频时长差（较视频±Ns），帮助小模型区分短片段/翻唱截取版与整首完整版
    try:
        if video_dur not in (None, '', 0) and dur not in (None, '', 0):
            head += '|较视频%+.0fs' % (float(dur) - float(video_dur))
    except Exception:
        pass
    out = [head]
    for i, ln in enumerate(dlines):
        out.append(f'{i + 1}|{ln}')
    return '\n'.join(out)


def build_messages_compact(meta, asr_lines, views, asr_max_items=28, mode='ranges', note=None, small=None):
    """构造紧凑 prompt：静态规则在前 -> 视频/ASR/候选（每行「序号|原文」）。small=None 时读 meta['_prompt_variant']=='small'。"""
    _small = bool(small) if small is not None else (str(meta.get('_prompt_variant') or '') == 'small')
    rules = RULES_BLOCK_SMALL if _small else RULES_BLOCK
    sys_txt = SYSTEM_SMALL if _small else SYSTEM_COMPACT
    user_parts = [rules, '', _compact_meta(meta), '', _compact_asr(asr_lines, asr_max_items), '']
    if note:
        user_parts.extend([note, ''])
    user_parts.append('【候选】')
    _vdur = meta.get('duration') if _small else None
    for v in views:
        user_parts.append(_compact_candidate(v, video_dur=_vdur))
        user_parts.append('')
    return [
        {'role': 'system', 'content': sys_txt},
        {'role': 'user', 'content': '\n'.join(user_parts).rstrip()},
    ]


def breakdown_messages(messages):
    """按段统计字符/token 估算，用于前后对比。"""
    sys_txt = messages[0]['content']
    u = messages[1]['content']
    marks = ['【规则】', '【视频】', '【ASR读音锚点】', '【候选】']
    pos = []
    for mk in marks:
        i = u.find(mk)
        if i >= 0:
            pos.append((mk, i))
    pos.sort(key=lambda x: x[1])
    segs = {
        'system': sys_txt,
    }
    for idx, (mk, start) in enumerate(pos):
        end = pos[idx + 1][1] if idx + 1 < len(pos) else len(u)
        segs[mk] = u[start:end]
    total_txt = sys_txt + '\n' + u
    out = {
        'total_chars': len(sys_txt) + len(u),
        'total_tokens_est': estimate_tokens(total_txt),
        'sections': {},
    }
    for k, txt in segs.items():
        out['sections'][k] = {
            'chars': len(txt),
            'tokens_est': estimate_tokens(txt),
            'share_tokens': 0.0,
        }
    for k in out['sections']:
        out['sections'][k]['share_tokens'] = round(
            out['sections'][k]['tokens_est'] / max(1, out['total_tokens_est']), 4)
    # 候选段内：元信息头 vs 歌词行
    cand_txt = segs.get('【候选】', '')
    hdr_chars = body_chars = prefix_chars = 0
    n_lines = 0
    for ln in cand_txt.splitlines():
        if ln.startswith('['):
            hdr_chars += len(ln) + 1
        elif '|' in ln and ln.split('|', 1)[0].isdigit():
            idx_part, body = ln.split('|', 1)
            prefix_chars += len(idx_part) + 1
            body_chars += len(body)
            n_lines += 1
    out['candidate_detail'] = {
        'header_chars': hdr_chars, 'line_index_prefix_chars': prefix_chars,
        'lyric_body_chars': body_chars, 'shown_lines': n_lines,
    }
    out['static_prefix_tokens_est'] = estimate_tokens(sys_txt) + estimate_tokens(RULES_BLOCK)
    out['static_prefix_chars'] = len(sys_txt) + len(RULES_BLOCK)
    return out


def adaptive_max_tokens(mode='ranges', n_visible_lines=120, expected_lines=40, attempt=0,
                        legacy_cap=2560):
    """按输出模式自适应 max_tokens，避免小模型复述 runaway 吃满 2560。"""
    if mode == 'ranges':
        return min(384, 96 + 64 * int(attempt))
    if mode == 'indices':
        return min(384, 160 + 96 * int(attempt))
    # legacy 整句复制模式：估每句约 46 token + JSON 头尾
    est = int(expected_lines * 46) + 128
    return min(int(legacy_cap), max(384, est + 256 * int(attempt)))
