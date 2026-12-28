#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日推荐 + 情绪歌单（纯本地、无大模型）

数据来源：
  - B 站「最近播放」历史（/x/web-interface/history/cursor）
  - 网易云「最近播放」（可选，需在网易云登录窗口中登录一次）
  - 自己的 B 站收藏夹曲库
做法：
  1. 从最近播放里统计「风格词 / 歌名 / 歌手&UP」得到最近的听歌画像（关键词 + 权重）
  2. 用画像拼出搜索词，去 B 站搜索「新歌」候选（AI 翻唱、混响、慢摇 …）
  3. 用关键词、分区、UP 亲和度给候选和曲库打分，挑出今日 40 首（新歌 + 曲库混排）
  4. 用情绪词典把曲库 + 今日候选分到 8 个情绪歌单
每天首次运行/启动时自动生成一次，也可以用 Windows 计划任务在固定时间触发。
"""
import os
import re
import time
import json
import math
import random
import hashlib
import shutil
import socket
import urllib.request
import urllib.parse
import threading
import traceback
import subprocess

import app
import paths

REC_PATH = os.path.join(paths.dir('config'), 'recommend.json')
NE_COOKIE_PATH = os.path.join(paths.dir('config'), 'netease_cookie.txt')
NE_PROFILE_DIR = paths.ne_login_profile_dir()

REC_LOCK = threading.RLock()
GEN_LOCK = threading.Lock()
NE_LOCK = threading.RLock()

REC = {
    'date': '', 'generated': 0, 'pending': False, 'error': '',
    'profile': {}, 'daily': [], 'moods': [], 'extra': {},
    'days': [], 'netease': {},
}

# 每日推荐失败/重试状态（带退避，避免跨天后失败一次就整天不再重试，也避免网络异常时狂刷）
_ENSURE = {'last_attempt': 0.0, 'last_fail': 0.0, 'fails': 0, 'last_error': ''}
_ENSURE_ASYNC = {'last_kick': 0.0, 'kicking': False}

NE_STATE = {'status': 'idle', 'msg': '', 'error': '', 'port': 0, 'proc': None, 'uname': '', 'uid': 0}


# ----------------------------------------------------------------------------
# 词典
# ----------------------------------------------------------------------------
STYLE_DEFS = [
    ('AI翻唱', r'AI\s*翻唱|AI音乐|AI孙燕姿|AI歌手|ai\s*cover|suno|udio|声音克隆|声线克隆|ai翻|ai重制|ai\s*版|ai\s*声线|AI翻'),
    ('翻唱/改编', r'翻唱|cover|翻自|改编|重制|remix|mashup|混剪|串烧|缝合|司凤版|活司凤|升调|降调'),
    ('混响/空灵', r'混响|回声|空灵|氛围|slow\s*reverb|reverb|space|太空|dream|仙音|神性|slowed|0\.8x|8d|环绕|立体声|脑内|颅内'),
    ('慢摇/电音', r'慢摇|dj|电音|edm|remix|蹦迪|舞曲|phonk|disco|club|bass|drop|nightcore|hardstyle|techno|house|车载'),
    ('高燃/战歌', r'高燃|超燃|燃向|战歌|热血|战斗|史诗|epic|燃曲|觉醒|逆战|运动会|燃爆|战歌起'),
    ('鬼畜/音MAD', r'鬼畜|音mad|mad|活字印刷|人力|utau|抽象|牢|笑传|全弹幕|答辩'),
    ('纯音乐/演奏', r'纯音乐|钢琴|吉他|指弹|小提琴|大提琴|演奏|伴奏|轻音乐|bgm|ost|原声|lofi|八音盒|古筝|二胡|笛子|架子鼓'),
    ('二次元', r'vocaloid|初音|洛天依|巡音|镜音|东方|番剧|二次元|galgame|op\b|ed\b|原神|明日方舟|崩坏|蔚蓝档案|星穹|动漫'),
    ('古风/国风', r'古风|国风|戏腔|中国风|汉服|长安|江湖|侠'),
    ('伤感/治愈', r'伤感|emo|治愈|心碎|遗憾|孤独|失眠|网抑云|安静|温暖|温柔|晚安|回忆|错过|释怀'),
    ('甜/恋爱', r'甜|可爱|元气|恋爱|心动|少女|萌|情歌|告白'),
]
STYLE_RX = {n: re.compile(rx, re.I) for n, rx in STYLE_DEFS}
STYLE_ORDER = [n for n, _ in STYLE_DEFS]

STEER_QUERIES = {
    'AI翻唱': ['AI翻唱', 'AI翻唱 混响', 'ai翻唱 女声'],
    '翻唱/改编': ['翻唱 混响', '神级翻唱', '改编 翻唱'],
    '混响/空灵': ['混响 翻唱', 'slow reverb 翻唱', '空灵 混响'],
    '慢摇/电音': ['慢摇 女声', 'dj 慢摇', '电音 车载'],
    '高燃/战歌': ['高燃 战歌', '超燃 BGM', '燃向 神曲'],
    '鬼畜/音MAD': ['鬼畜 音乐', '音mad'],
    '纯音乐/演奏': ['纯音乐 治愈', '钢琴 纯音乐', '吉他 指弹'],
    '二次元': ['二次元 燃曲', 'vocaloid 原创'],
    '古风/国风': ['古风 戏腔', '国风 燃曲'],
    '伤感/治愈': ['深夜 emo 翻唱', '治愈 女声'],
    '甜/恋爱': ['甜歌 翻唱', '恋爱 翻唱'],
}
DEFAULT_QUERIES = ['AI翻唱', '混响 翻唱', '神级翻唱', '慢摇 女声', '超燃 战歌', '高音质 翻唱']

MOOD_DEFS = [
    ('night', '深夜 · emo', '🌙', '适合深夜独处、放空，或者一点点 emo',
     ['深夜', '失眠', 'emo', '伤感', '孤独', '遗憾', '心碎', '网抑云', '晚安', '错过', '释怀', '泪', '慢', '安静', '空灵', '治愈', '回忆', '想你', '爱', '痛', '慢摇', '钢琴']),
    ('chill', '空灵 · 混响', '✨', '空灵、混响、氛围感拉满',
     ['混响', '空灵', '氛围', 'ambient', 'slow', 'reverb', 'slowed', '回响', '升华', '仙', '神性', 'dream', '太空', 'space', 'loop', '8d', '环绕', '梦境', '空谷', '空境']),
    ('hype', '高燃 · 战歌', '🔥', '燃向、热血、战斗 BGM，一听就上头',
     ['燃', '高燃', '超燃', '热血', '战斗', '战歌', '史诗', 'epic', '炸', '燃向', '觉醒', '逆战', '运动', 'op', '爆燃', '燃曲', 'phonk', 'hardstyle', '电音', '摇滚']),
    ('sweet', '甜 · 元气', '🍬', '甜歌、恋爱、元气满满',
     ['甜', '可爱', '元气', '恋爱', '心动', '少女', '萌', '欢快', '快乐', '开心', '小甜歌', 'love', '情歌', '告白', '喜欢你', '草莓']),
    ('nostalgia', '怀旧 · 回忆杀', '📼', '老歌、经典、童年回忆',
     ['怀旧', '经典', '回忆', '童年', '老歌', '年代', '90年代', '00年代', '青春', '校园', '古早', '金曲', '重制', '遗珠', '梦回', '当年', '翻红']),
    ('groove', '律动 · 抖腿', '🎧', 'DJ、慢摇、卡点、节奏感',
     ['dj', 'remix', '慢摇', '蹦迪', '节奏', '卡点', '舞曲', 'disco', 'funk', 'groove', '律动', 'phonk', 'club', '车载', '鼓点', 'bass', '电音']),
    ('anime', '二次元 · 燃萌', '🎮', '动漫、VOCALOID、游戏音乐',
     ['二次元', '动漫', '动画', 'vocaloid', '初音', '洛天依', '东方', '鬼畜', '音mad', '番剧', 'galgame', '原神', '明日方舟', '崩坏', '星穹', '蔚蓝档案', '游戏', 'op', 'ed']),
    ('folk', '温柔 · 原声', '🎹', '钢琴、吉他、古风、轻音乐',
     ['古风', '国风', '戏腔', '民谣', '吉他', '钢琴', '指弹', '纯音乐', '轻音乐', '治愈', '温柔', '安静', 'lofi', '八音盒', '古筝', '二胡', '笛', '原声', 'ost']),
]
MOOD_MAP = {m[0]: {'id': m[0], 'name': m[1], 'emoji': m[2], 'desc': m[3], 'kw': m[4]} for m in MOOD_DEFS}

ARTIST_STOP = {'未知', '官方', '音乐', '音乐人', '翻唱', '纯音乐', 'MV', 'Live', '现场', 'B站', 'bilibili'}


# ----------------------------------------------------------------------------
# 持久化
# ----------------------------------------------------------------------------


def _listening_allowed(it):
    """听歌内容筛选 gate（默认开；BM_LISTENING_FILTER=0 可整体关闭；异常一律放行）。"""
    if str(os.environ.get('BM_LISTENING_FILTER', '1')).strip().lower() in ('0', 'false', 'off', 'no'):
        return True
    try:
        import listening_suitability as _ls
        return bool(_ls.is_allowed(it, scene='normal_listen'))
    except Exception:
        return True


def save_rec():
    with REC_LOCK:
        data = {k: REC[k] for k in ('date', 'generated', 'profile', 'daily', 'moods', 'extra', 'days', 'netease')}
    tmp = REC_PATH + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, REC_PATH)
    except Exception:
        app.log('save_rec failed:', traceback.format_exc()[-300:])


def load_rec():
    try:
        with open(REC_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception:
        return
    with REC_LOCK:
        for k in ('date', 'generated', 'profile', 'daily', 'moods', 'extra', 'days', 'netease'):
            if k in data:
                REC[k] = data[k]


def public_rec():
    with REC_LOCK:
        return {
            'date': REC['date'], 'generated': REC['generated'],
            'pending': REC['pending'], 'error': REC['error'],
            'profile': REC['profile'], 'daily': REC['daily'], 'moods': REC['moods'],
            'extra': REC['extra'], 'days': REC['days'][-14:], 'netease': REC['netease'],
        }


def find_extra(key):
    with REC_LOCK:
        it = REC['extra'].get(key)
        return dict(it) if it else None


def today_str():
    """本地时区的今天（与用户系统日期/计划任务一致）"""
    return time.strftime('%Y-%m-%d')


def _generated_day(ts=None):
    try:
        ts = int(ts if ts is not None else REC.get('generated') or 0)
    except Exception:
        ts = 0
    if ts <= 0:
        return ''
    return time.strftime('%Y-%m-%d', time.localtime(ts))


def rec_is_fresh(today=None):
    """今日推荐是否真的可用：date==今天、daily 非空、且 generated 也是今天。
    同时校验 date 与 generated 可防止「生成半途失败后 date 已被写成今天、daily 仍是昨日旧列表」被误判为已生成。"""
    today = today or today_str()
    with REC_LOCK:
        d = REC.get('date') or ''
        daily = REC.get('daily') or []
        gday = _generated_day(REC.get('generated'))
    return d == today and bool(daily) and gday == today


def _cooldown_remaining():
    with REC_LOCK:
        fails = int(_ENSURE.get('fails') or 0)
        last_fail = float(_ENSURE.get('last_fail') or 0)
    if fails <= 0:
        return 0.0
    cd = min(1800.0, 60.0 * (2 ** min(fails - 1, 5)))
    return max(0.0, cd - (time.time() - last_fail))


def _note_ensure_result(res):
    with REC_LOCK:
        if res.get('ok'):
            _ENSURE.update(last_fail=0.0, fails=0, last_error='')
        elif not res.get('busy') and not res.get('throttled'):
            _ENSURE.update(last_fail=time.time(), fails=int(_ENSURE.get('fails') or 0) + 1,
                           last_error=str(res.get('error') or 'unknown')[:200])


# ----------------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------------
def clean_title(t):
    t = re.sub(r'<[^>]+>', '', t or '')
    t = (t.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
         .replace('&quot;', '"').replace('&#39;', "'").replace('&nbsp;', ' '))
    return re.sub(r'\s+', ' ', t).strip()


def parse_duration(d):
    if isinstance(d, (int, float)):
        return int(d)
    s = str(d or '').strip()
    if ':' in s:
        try:
            parts = [int(x) for x in s.split(':')]
            if len(parts) == 2:
                return parts[0] * 60 + parts[1]
            if len(parts) == 3:
                return parts[0] * 3600 + parts[1] * 60 + parts[2]
        except Exception:
            return 0
    try:
        return int(float(s))
    except Exception:
        return 0


def style_hits(text):
    out = {}
    t = text or ''
    for n in STYLE_ORDER:
        c = len(STYLE_RX[n].findall(t))
        if c:
            out[n] = c
    return out


def _hash01(s):
    return (int(hashlib.md5(str(s).encode('utf-8')).hexdigest()[:8], 16) % 10000) / 10000.0


def _doc_text(it):
    return ' '.join(x for x in (it.get('title') or '', it.get('tname') or '', it.get('upper') or '',
                                it.get('tag') or '') if x)


# ----------------------------------------------------------------------------
# 信号：B 站最近播放 / 网易云最近播放
# ----------------------------------------------------------------------------
def fetch_bili_history(limit=180):
    op, _jar = app.build_opener(app.full_cookie())
    items, maxv, view_at = [], 0, 0
    for _page in range(8):
        u = ('https://api.bilibili.com/x/web-interface/history/cursor?max=%d&view_at=%d'
             '&business=archive&ps=30' % (maxv, view_at))
        j = app.jget(op, u, retries=2)
        if j.get('code') != 0:
            break
        d = j.get('data') or {}
        lst = d.get('list') or []
        if not lst:
            break
        for it in lst:
            h = it.get('history') or {}
            items.append({
                'bvid': h.get('bvid') or it.get('bvid') or '',
                'title': clean_title(it.get('title') or ''),
                'author': (it.get('author_name') or '').strip(),
                'tag': (it.get('tag_name') or '').strip(),
                'view_at': it.get('view_at') or 0,
                'duration': it.get('duration') or 0,
                'progress': it.get('progress') or 0,
            })
        cur = d.get('cursor') or {}
        nm, nv = cur.get('max') or 0, cur.get('view_at') or 0
        if (not nm and not nv) or (nm == maxv and nv == view_at):
            break
        maxv, view_at = nm, nv
        if len(items) >= limit:
            break
        time.sleep(0.12)
    return items[:limit]


def ne_load_cookie():
    try:
        with open(NE_COOKIE_PATH, 'r', encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return ''


def ne_save_cookie(ck):
    with open(NE_COOKIE_PATH, 'w', encoding='utf-8') as f:
        f.write(ck)


def _ne_get_json(url, cookie, timeout=15):
    req = urllib.request.Request(url, headers={
        'User-Agent': app.UA, 'Referer': 'https://music.163.com/',
        'Accept': 'application/json, text/plain, */*', 'Cookie': cookie,
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode('utf-8', 'replace')
    return json.loads(raw)


def ne_get_account(cookie):
    j = _ne_get_json('https://music.163.com/api/nuser/account/get', cookie)
    prof = j.get('profile') or {}
    return {'uid': prof.get('userId') or 0, 'uname': prof.get('nickname') or ''}


def ne_fetch_recent(cookie=None, limit=100):
    ck = cookie or ne_load_cookie()
    if not ck or 'MUSIC_U=' not in ck:
        return None
    acct = ne_get_account(ck)
    uid = acct.get('uid')
    if not uid:
        return None
    url = ('https://music.163.com/api/v1/play/record?uid=%s&type=1&limit=%d&offset=0' % (uid, limit))
    j = _ne_get_json(url, ck)
    data = j.get('data') or j
    rows = data.get('allData') or data.get('weekData') or []
    songs, artists = [], []
    for r in rows:
        si = r.get('songInfo') or r.get('song') or {}
        name = (si.get('name') or '').strip()
        if name:
            songs.append(name)
        for ar in (si.get('ar') or si.get('artists') or []):
            an = (ar.get('name') or '').strip()
            if an:
                artists.append(an)
    return {'uid': uid, 'uname': acct.get('uname') or '', 'songs': songs, 'artists': artists}


# ---- 网易云登录窗口（Edge 独立窗口 + CDP 取 Cookie） ----
def _ne_set(**kw):
    with NE_LOCK:
        NE_STATE.update(kw)


def ne_status():
    with NE_LOCK:
        proc = NE_STATE.get('proc')
        alive = proc is not None and proc.poll() is None
        return {'status': NE_STATE['status'], 'msg': NE_STATE['msg'], 'error': NE_STATE['error'],
                'uname': NE_STATE['uname'], 'running': bool(alive and NE_STATE['status'] in ('starting', 'waiting'))}


def _ne_watch(port, proc):
    t0 = time.time()
    ready = False
    while time.time() - t0 < 25:
        if proc.poll() is not None:
            break
        try:
            if app.cdp_targets(port):
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.35)
    if not ready:
        _ne_set(status='error', error='网易云登录窗口没有正常启动', msg='登录窗口启动失败')
        app._browser_close(port, proc)
        return
    _ne_set(status='waiting', msg='请在弹出的网易云页面点击右上角「登录」，用网易云 App 扫码或手机号登录；登录后会自动关闭窗口')
    base = ''
    time.sleep(1.0)
    while time.time() - t0 < 480:
        if proc.poll() is not None:
            break
        try:
            cook, _urls = app.cdp_fetch_cookies(port, domain='music.163.com')
        except Exception:
            time.sleep(0.7)
            continue
        mu = cook.get('MUSIC_U') or ''
        if mu:
            if not base:
                # 第一次读到说明已登录（可能是 profile 里旧登录）
                ck = app.cookie_from_dict(cook)
                try:
                    acct = ne_get_account(ck)
                except Exception:
                    acct = {}
                if acct.get('uid'):
                    ne_save_cookie(ck)
                    _ne_set(status='ok', uname=acct.get('uname') or '',
                            msg='网易云已登录：%s' % (acct.get('uname') or ''), error='')
                    app._browser_close(port, proc)
                    trigger_generate(force=False)
                    return
            else:
                ck = app.cookie_from_dict(cook)
                try:
                    acct = ne_get_account(ck)
                except Exception:
                    acct = {}
                if acct.get('uid'):
                    ne_save_cookie(ck)
                    _ne_set(status='ok', uname=acct.get('uname') or '',
                            msg='网易云已登录：%s' % (acct.get('uname') or ''), error='')
                    app._browser_close(port, proc)
                    trigger_generate(force=False)
                    return
        time.sleep(1.0)
    app._browser_close(port, proc)
    with NE_LOCK:
        if NE_STATE['status'] in ('starting', 'waiting'):
            NE_STATE.update(status='closed', msg='网易云登录窗口已关闭，未检测到登录')


def ne_login_start():
    with NE_LOCK:
        proc = NE_STATE.get('proc')
        if proc is not None and proc.poll() is None and NE_STATE['status'] in ('starting', 'waiting'):
            return {'ok': True, 'running': True, 'status': NE_STATE['status'], 'msg': NE_STATE['msg']}
    edge = app.find_edge()
    if not edge:
        return {'ok': False, 'error': '没有找到 Edge 浏览器'}
    try:
        os.makedirs(NE_PROFILE_DIR, exist_ok=True)
    except Exception:
        pass
    port = 0
    for cand in range(9400, 9480):
        s = socket.socket()
        try:
            s.settimeout(0.12)
            if s.connect_ex(('127.0.0.1', cand)) != 0:
                port = cand
                break
        finally:
            s.close()
    if not port:
        return {'ok': False, 'error': '找不到可用端口'}
    args = [edge, '--remote-debugging-port=%d' % port, '--user-data-dir=' + NE_PROFILE_DIR,
            '--no-first-run', '--no-default-browser-check', '--disable-sync',
            '--disable-background-networking', '--disable-features=msEdgeFirstRunExperience,msEdgeSidebarV2',
            '--window-size=1080,800', '--app=https://music.163.com/']
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        return {'ok': False, 'error': '启动浏览器窗口失败：%s' % e}
    _ne_set(status='starting', msg='正在打开网易云音乐…', error='', port=port, proc=proc, uname='', uid=0)
    threading.Thread(target=_ne_watch, args=(port, proc), daemon=True).start()
    return {'ok': True, 'running': True, 'status': 'starting'}


# ----------------------------------------------------------------------------
# 听歌画像
# ----------------------------------------------------------------------------
def build_profile(history, ne):
    styles, songs, artists = {}, {}, {}
    n = 0
    for i, h in enumerate(history or []):
        title = h.get('title') or ''
        # 只把「像音乐」的最近播放计入画像（音乐相关分区/标题）
        tag = h.get('tag') or ''
        is_musicish = (h.get('cat') == 'music' or re.search(r'(MMD|GMV|AMV|MAD|手书)', tag + ' ' + title, re.I)
                       or '音乐' in tag or '翻唱' in tag or '演奏' in tag or 'MV' in tag
                       or STYLE_RX['混响/空灵'].search(title) or STYLE_RX['AI翻唱'].search(title)
                       or STYLE_RX['翻唱/改编'].search(title) or STYLE_RX['慢摇/电音'].search(title)
                       or re.search(r'[《「【][^》」】]{1,30}[》」】]', title))
        if not is_musicish:
            continue
        w = 1.0 if i < 40 else 0.55
        dur = h.get('duration') or 0
        if dur and dur < 45:
            w *= 0.4  # 太短的大概率不是歌
        if h.get('progress') and dur and h['progress'] / max(1, dur) > 0.6:
            w *= 1.25  # 听完的权重更高
        n += 1
        for s, c in style_hits(title).items():
            styles[s] = styles.get(s, 0) + c * w
        for m in re.findall(r'[《「【]([^《》「」【】]{1,24})[》」】]', title):
            m = m.strip(' 　')
            if 1 <= len(m) <= 24 and not re.search(r'合集|教程|教学|直播|录播|工具|软件', m):
                songs[m] = songs.get(m, 0) + w * 1.2
        au = (h.get('author') or '').strip()
        if au and au not in ARTIST_STOP:
            artists[au] = artists.get(au, 0) + w * 0.8
    if ne:
        for sname in ne.get('songs') or []:
            if sname:
                songs[sname] = songs.get(sname, 0) + 0.9
        for an in ne.get('artists') or []:
            if an:
                artists[an] = artists.get(an, 0) + 0.9
    def top(d, k):
        return [[a, round(b, 2)] for a, b in sorted(d.items(), key=lambda x: -x[1])[:k]]
    prof = {
        'styles': top(styles, 8),
        'songs': top(songs, 10),
        'artists': top(artists, 8),
        'sources': {'bili_recent_music': n, 'netease_recent': len((ne or {}).get('songs') or [])},
    }
    # 主情绪猜测
    mood_scores = {}
    sample_text = ' '.join((h.get('title') or '') for h in (history or [])[:60])
    for mid, meta in MOOD_MAP.items():
        sc = sum(1 for kw in meta['kw'] if kw.lower() in sample_text.lower())
        mood_scores[mid] = sc
    prof['mood'] = max(mood_scores, key=mood_scores.get) if mood_scores and max(mood_scores.values()) > 0 else ''
    parts = []
    for s, w in prof['styles'][:4]:
        parts.append('%s ×%d' % (s, max(1, round(w))))
    if prof['artists']:
        parts.append('常听：' + '、'.join(a for a, _ in prof['artists'][:3]))
    prof['summary'] = '最近在听：' + ' · '.join(parts) if parts else '还没有足够的最近播放数据，先按你的音乐收藏推荐'
    return prof


def build_queries(prof, seed):
    rnd = random.Random(seed)
    styles = [s for s, _w in (prof.get('styles') or [])]
    songs = [s for s, _w in (prof.get('songs') or [])]
    artists = [a for a, _w in (prof.get('artists') or [])]
    core = []
    if not styles or 'AI翻唱' in styles or '翻唱/改编' in styles:
        core.append('AI翻唱')
    if songs:
        core.append(songs[0] + ' 翻唱')
    if artists:
        core.append(artists[0])
    style_q = []
    for st in styles[:5]:
        for q in STEER_QUERIES.get(st, [])[:2]:
            if q not in core and q not in style_q:
                style_q.append(q)
    rnd.shuffle(style_q)
    defaults = list(DEFAULT_QUERIES)
    rnd.shuffle(defaults)
    out = []
    for q in core + style_q + defaults:
        q = (q or '').strip()
        if q and q not in out:
            out.append(q)
        if len(out) >= 6:
            break
    return out or ['AI翻唱', '混响 翻唱', '神级翻唱', '高燃 战歌']


# ----------------------------------------------------------------------------
# 候选打分
# ----------------------------------------------------------------------------
def _match_score(text, prof, base=1.0):
    """文本与听歌画像的匹配分"""
    s = 0.0
    t = text or ''
    max_style = max([w for _n, w in (prof.get('styles') or [])] or [1.0])
    for name, w in (prof.get('styles') or []):
        if name in STYLE_RX and STYLE_RX[name].search(t):
            s += base * 2.2 * (w / max_style)
    for song, w in (prof.get('songs') or [])[:12]:
        if song and len(song) >= 2 and song.lower() in t.lower():
            s += base * 2.6
    for ar, w in (prof.get('artists') or [])[:10]:
        if ar and len(ar) >= 2 and ar.lower() in t.lower():
            s += base * 2.0
    return s


def search_candidates(queries, prof, known_bvids, recent_bvids):
    op, _jar = app.build_opener(app.full_cookie())
    cands = {}
    # 在原有查询之外补充拓展曲源搜索：MMD 歌曲、GMV/游戏音乐混剪、手书/AMV 歌曲
    all_qs = list(queries or [])
    _seen_q = set(x.lower() for x in all_qs)
    for _eq in ('MMD 歌曲 完整版', 'GMV 高燃 歌曲 混剪', '手书 AMV 歌曲'):
        if _eq.lower() not in _seen_q:
            all_qs.append(_eq)
            _seen_q.add(_eq.lower())
    for qi, q in enumerate(all_qs):
        u = ('https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword=%s&page=1'
             % urllib.parse.quote(q))
        j = app.jget(op, u, retries=2)
        if j.get('code') != 0:
            continue
        for it in ((j.get('data') or {}).get('result') or []):
            bvid = (it.get('bvid') or '').strip()
            if not bvid or bvid in recent_bvids:
                continue
            title = clean_title(it.get('title') or '')
            dur = parse_duration(it.get('duration'))
            if dur < 45 or dur > 900:
                continue
            try:
                tid = int(it.get('typeid') or 0)
            except Exception:
                tid = 0
            tname = (it.get('typename') or app.TID_NAME.get(tid) or '').strip()
            tag = it.get('tag') or ''
            text = title + ' ' + tname + ' ' + tag
            st = style_hits(text)
            try:
                import music_detect as md
                mres = md.score_music({'tid': tid, 'tname': tname, 'title': title, 'tag': tag, 'duration': dur}, core_tids=app.MUSIC_TIDS)
            except Exception:
                mres = {'is_music': tid in app.MUSIC_TIDS or '音乐' in tname, 'is_likely': False, 'ext': False, 'kind': tname, 'score': 0}
            is_music = bool(mres['is_music'])
            if not (is_music or mres['is_likely'] or st):
                continue
            if re.search(r'教程|教学|如何|怎么|测评|盘点|合集|搬运|直播回放|音乐会|整活|挑战', title) and not st.get('AI翻唱'):
                continue
            score = _match_score(text, prof)
            score += 1.6 if is_music else 0.0
            if is_music and mres.get('ext'):
                score += 0.35
            if '翻唱' in tname or '翻唱' in tag or 'AI' in tag:
                score += 0.8
            try:
                play = int(it.get('play') or 0)
            except Exception:
                play = 0
            score += min(1.2, math.log10(play + 1) * 0.25)
            pub = it.get('pubdate') or 0
            if pub and time.time() - pub < 180 * 86400:
                score += 0.6  # 近半年内的新歌加分
            score += 1.6 * _hash01(bvid + REC.get('date', ''))
            if bvid in known_bvids:
                score -= 2.2
            pic = it.get('pic') or ''
            if pic.startswith('//'):
                pic = 'https:' + pic
            cand = {
                'key': bvid, 'bvid': bvid, 'avid': 0, 'type': 2, 'valid': True,
                'title': title, 'cover': pic, 'duration': dur, 'upper': (it.get('author') or '').strip(),
                'page': 1, 'fav_time': 0, 'folder_id': 0, 'folder_name': '每日推荐',
                'folders': [], 'folder_names': ['每日推荐'],
                'cat': ('music' if is_music else ('likely' if mres.get('is_likely') else 'other')),
                'cat_ext': bool(is_music and mres.get('ext')), 'music_kind': mres.get('kind') or tname,
                'tname': tname, 'tname_v2': '', 'tid': tid, 'cid': 0, 'enriched': True,
                'play': play, 'pubdate': pub, 'tag': tag, 'source': 'search', '_score': score,
                '_q': q,
            }
            if not _listening_allowed(cand):
                continue
            old = cands.get(bvid)
            if old is None or cand['_score'] > old['_score']:
                cands[bvid] = cand
        time.sleep(2.3)
    out = list(cands.values())
    out.sort(key=lambda x: -x['_score'])
    return out


def build_moods(pool_items):
    """把曲库 + 今日候选分到 8 个情绪歌单"""
    moods = []
    pool = [it for it in pool_items if it.get('bvid') and it.get('title')]
    for mid, meta in MOOD_MAP.items():
        scored = []
        for it in pool:
            text = _doc_text(it)
            tl = (it.get('title') or '').lower()
            sc = 0.0
            for kw in meta['kw']:
                k = kw.lower()
                if k in tl:
                    sc += 3.0
                elif k in text.lower():
                    sc += 1.0
            if sc > 0:
                scored.append((sc + 1.1 * _hash01(it['bvid'] + mid + REC.get('date', '')), it))
        scored.sort(key=lambda x: -x[0])
        picked = []
        seen = set()
        for _sc, it in scored[:30]:
            if it['key'] not in seen:
                seen.add(it['key'])
                picked.append(it)
            if len(picked) >= 24:
                break
        if len(picked) < 14:
            rest = sorted(pool, key=lambda x: -_hash01(x['bvid'] + mid + REC.get('date', '')))
            for it in rest:
                if it['key'] not in seen:
                    seen.add(it['key'])
                    picked.append(it)
                if len(picked) >= 14:
                    break
        if picked:
            moods.append({'id': mid, 'name': meta['name'], 'emoji': meta['emoji'], 'desc': meta['desc'],
                          'items': [it['key'] for it in picked]})
    return moods


def _reason_for(it, prof):
    t = _doc_text(it)
    tags = []
    for name, _w in (prof.get('styles') or []):
        if name in STYLE_RX and STYLE_RX[name].search(t):
            tags.append(name)
    if not tags:
        tags = [k for k in style_hits(t).keys()][:2]
    why = ''
    for song, _w in (prof.get('songs') or [])[:12]:
        if song and song.lower() in t.lower():
            why = '最近常听「%s」' % song
            break
    for ar, _w in (prof.get('artists') or [])[:10]:
        if not why and ar and ar.lower() in t.lower():
            why = '常听 UP/歌手「%s」' % ar
            break
    if not why:
        why = '符合你最近的口味' if tags else '曲库随机采样'
    return {'reason': why, 'tags': tags[:3]}


# ----------------------------------------------------------------------------
# 生成今日歌单
# ----------------------------------------------------------------------------
def generate_daily(force=False):
    today = today_str()
    if not force and rec_is_fresh(today):
        return {'ok': True, 'skipped': True, 'date': today}
    if not GEN_LOCK.acquire(blocking=False):
        return {'ok': False, 'busy': True}
    with REC_LOCK:
        prev_date = REC.get('date') or ''
        prev_generated = REC.get('generated') or 0
        REC['pending'] = True
        REC['error'] = ''
    try:
        cookie = app.load_cookie()
        if not cookie:
            raise RuntimeError('还没有登录 B 站')
        # 1. 信号（在线历史 + 本地资料架已存的播放历史与稍后再看）
        hist = fetch_bili_history(180)
        wl_extra = []
        try:
            import profiles as pfmod
            saved_hist, wl_extra = pfmod.rec_extra_signals(app.STATE.get('mid'))
            if not hist and saved_hist:
                hist = list(saved_hist)[:180]
            elif saved_hist:
                have = set(h.get('bvid') for h in hist if h.get('bvid'))
                hist = hist + [h for h in saved_hist if h.get('bvid') and h['bvid'] not in have][:80]
        except Exception:
            pass
        ne = None
        try:
            ne = ne_fetch_recent()
        except Exception:
            ne = None
        prof = build_profile(hist, ne)
        with REC_LOCK:
            REC['date'] = today  # 供打分里的每日随机种子使用
        queries = build_queries(prof, today)
        # 2. 曲库
        with app.LOCK:
            lib = list(app.STATE['items'])
        lib_pool = [it for it in lib if app.is_valid(it) and it.get('cat') in ('music', 'likely')]
        pool_bvids = set(it.get('bvid') for it in lib_pool if it.get('bvid'))
        for w in wl_extra:
            if w.get('bvid') and w['bvid'] not in pool_bvids:
                lib_pool.append(w)
                pool_bvids.add(w['bvid'])
        # 听歌内容筛选：默认只允许音乐音频（含 MAD/GMV/MMD/手书/音MAD/鬼畜调教 等音乐向）；
        # 播客/电台/杂谈/教程/未知默认不进入每日推荐与歌单池。
        lib_pool = [it for it in lib_pool if _listening_allowed(it)]
        known = set(it.get('bvid') for it in lib if it.get('bvid'))
        recent_bvids = set(h.get('bvid') for h in hist if h.get('bvid'))
        # 3. 发现新歌
        cands = search_candidates(queries, prof, known, recent_bvids)
        new_pick = []
        up_count = {}
        for it in cands:
            up = it.get('upper') or ''
            if up and up_count.get(up, 0) >= 2:
                continue
            sc = it.get('_score') or 0
            if sc < 1.0 and len(new_pick) >= 8:
                continue
            new_pick.append(it)
            if up:
                up_count[up] = up_count.get(up, 0) + 1
            if len(new_pick) >= 16:
                break
        # 4. 曲库采样
        lib_scored = []
        for it in lib_pool:
            if it.get('bvid') in recent_bvids:
                continue  # 最近刚听过的不放
            text = _doc_text(it)
            sc = _match_score(text, prof)
            sc += 1.8 * _hash01(it.get('bvid') + today)
            if it.get('cat') == 'music':
                sc += 0.8
            lib_scored.append((sc, it))
        lib_scored.sort(key=lambda x: -x[0])
        old_pick, up_count2 = [], {}
        for sc, it in lib_scored:
            up = it.get('upper') or ''
            if up and up_count2.get(up, 0) >= 2:
                continue
            old_pick.append(it)
            if up:
                up_count2[up] = up_count2.get(up, 0) + 1
            if len(old_pick) >= 22:
                break
        # 5. 混排
        daily_items, reasons = [], {}
        extra = {}
        ri = oi = 0
        while len(daily_items) < 40 and (ri < len(new_pick) or oi < len(old_pick)):
            for _ in range(2):
                if ri < len(new_pick) and len(daily_items) < 40:
                    it = new_pick[ri]; ri += 1
                    it2 = {k: v for k, v in it.items() if not k.startswith('_')}
                    it2['rec_new'] = True
                    reasons[it2['key']] = _reason_for(it2, prof)
                    extra[it2['key']] = it2
                    daily_items.append(it2['key'])
                if oi < len(old_pick) and len(daily_items) < 40:
                    it = old_pick[oi]; oi += 1
                    reasons[it['key']] = _reason_for(it, prof)
                    daily_items.append(it['key'])
        # 6. 情绪歌单
        pool = lib_pool + list(extra.values())
        moods = build_moods(pool)
        if not daily_items:
            raise RuntimeError('今日推荐为空（曲库与搜索候选都没有可用曲目），保留原歌单待重试')
        # 7. 保存
        with REC_LOCK:
            REC['date'] = today
            REC['profile'] = prof
            REC['daily'] = [{'key': k, **reasons.get(k, {})} for k in daily_items]
            REC['moods'] = moods
            REC['extra'] = extra
            REC['generated'] = int(time.time())
            REC['pending'] = False
            REC['error'] = ''
            days = [d for d in (REC.get('days') or []) if d.get('date') != today]
            days.append({'date': today, 'count': len(daily_items), 'new': len(extra),
                         'profile': prof.get('summary', '')})
            REC['days'] = days[-30:]
            if ne:
                REC['netease'] = {'ok': True, 'uname': ne.get('uname', ''), 'uid': ne.get('uid', 0),
                                  'fetched': int(time.time()), 'songs': len(ne.get('songs') or [])}
            elif ne_load_cookie():
                REC['netease'] = REC.get('netease') or {}
            REC['queries'] = queries
        save_rec()
        app.log('daily rec done: %d tracks (%d new, lib_pool=%d), %d moods, queries=%s'
                % (len(daily_items), len(extra), len(lib_pool), len(moods), ','.join(queries)))
        return {'ok': True, 'date': today, 'count': len(daily_items), 'new': len(extra),
                'moods': len(moods), 'summary': prof.get('summary', '')}
    except Exception as e:
        app.log('generate_daily error (%s):' % today, traceback.format_exc()[-900:])
        with REC_LOCK:
            # 关键：失败时必须回滚 date/generated，否则 ensure_today 会把「date=今天 + 旧 daily」误判为已生成而整天跳过重算
            REC['date'] = prev_date
            REC['generated'] = prev_generated
            REC['pending'] = False
            REC['error'] = str(e)
        return {'ok': False, 'error': str(e)}
    finally:
        try:
            GEN_LOCK.release()
        except Exception:
            pass
        with REC_LOCK:
            REC['pending'] = False


def trigger_generate(force=True):
    """后台触发生成，不阻塞请求（手动点「重新生成」走这里）"""
    with REC_LOCK:
        if REC.get('pending') or GEN_LOCK.locked():
            return {'ok': True, 'started': False, 'pending': True}
        REC['pending'] = True
    def _run():
        try:
            generate_daily(force=True)
        except Exception:
            app.log('trigger_generate error:', traceback.format_exc()[-400:])
        finally:
            # 无论 generate_daily 是否因 busy 提前返回，都在这里兜底清掉 pending，避免永久卡在「生成中」
            with REC_LOCK:
                REC['pending'] = False
    threading.Thread(target=_run, daemon=True).start()
    return {'ok': True, 'started': True}


def ensure_today(force=False):
    """确保今天推荐可用。force=True 时即使处于失败退避期也立刻重试（供 /api/rec/ensure 定时任务调用）。"""
    today = today_str()
    if rec_is_fresh(today):
        return {'ok': True, 'skipped': True, 'date': today, 'count': len(REC.get('daily') or [])}
    if not app.load_cookie():
        return {'ok': False, 'error': '还没有登录 B 站'}
    with REC_LOCK:
        if REC.get('pending') or GEN_LOCK.locked():
            return {'ok': True, 'pending': True, 'date': today}
        cd = 0.0 if force else _cooldown_remaining()
        if cd > 0:
            return {'ok': False, 'throttled': True, 'retry_after': int(cd), 'date': today,
                    'error': REC.get('error') or '上次生成失败，等待重试'}
        _ENSURE['last_attempt'] = time.time()
        cached = (REC.get('date') or '', _generated_day(REC.get('generated')), len(REC.get('daily') or []))
    app.log('ensure_today: need regenerate today=%s cached_date=%s generated_day=%s daily=%d (force=%s)'
            % (today, cached[0], cached[1], cached[2], bool(force)))
    res = generate_daily(force=False)
    _note_ensure_result(res)
    if not res.get('busy'):
        app.log('ensure_today result: ok=%s skipped=%s date=%s count=%s error=%s'
                % (res.get('ok'), res.get('skipped', False), res.get('date') or '', res.get('count', ''),
                   str(res.get('error') or '')[:160]))
    return res


def ensure_today_async(reason='request', min_interval=60.0):
    """请求路径/前端刷新时的轻量兜底：发现今日推荐陈旧时在后台补齐（不阻塞、带冷却，不狂刷网络）。
    返回 started/pending/fresh 状态，调用方可据此让前端在 pending 期间轮询。"""
    today = today_str()
    if rec_is_fresh(today):
        return {'ok': True, 'fresh': True}
    if not app.load_cookie():
        return {'ok': False, 'error': '还没有登录 B 站'}
    now = time.time()
    with REC_LOCK:
        if REC.get('pending') or GEN_LOCK.locked():
            return {'ok': True, 'pending': True}
        if now - float(_ENSURE_ASYNC.get('last_kick') or 0) < float(min_interval):
            return {'ok': True, 'throttled': True}
        if _cooldown_remaining() > 0:
            return {'ok': False, 'throttled': True, 'error': REC.get('error') or ''}
        _ENSURE_ASYNC['last_kick'] = now
        _ENSURE_ASYNC['kicking'] = True
        REC['pending'] = True  # 本次 /api/library 立即返回 pending，前端会轮询到生成完成
        cached = (REC.get('date') or '', _generated_day(REC.get('generated')), len(REC.get('daily') or []))
    def _bg():
        res = {'ok': False, 'error': 'unknown'}
        try:
            res = generate_daily(force=False)
        except Exception:
            app.log('ensure_async(%s) error:' % reason, traceback.format_exc()[-400:])
        finally:
            with REC_LOCK:
                _ENSURE_ASYNC['kicking'] = False
                REC['pending'] = False
            _note_ensure_result(res)
        if not res.get('busy') and not res.get('skipped'):
            app.log('ensure_async(%s) result: ok=%s date=%s count=%s error=%s'
                    % (reason, res.get('ok'), res.get('date') or '', res.get('count', ''),
                       str(res.get('error') or '')[:160]))
    threading.Thread(target=_bg, daemon=True).start()
    app.log('ensure_async(%s): stale today=%s cached_date=%s generated_day=%s daily=%d -> regenerate in background'
            % (reason, today, cached[0], cached[1], cached[2]))
    return {'ok': True, 'started': True}


def start_scheduler():
    load_rec()
    def _run():
        time.sleep(8)
        last_sig = None
        while True:
            try:
                today = today_str()
                if not rec_is_fresh(today):
                    with REC_LOCK:
                        pending = bool(REC.get('pending'))
                        cached = (REC.get('date') or '', _generated_day(REC.get('generated')), len(REC.get('daily') or []))
                    if not pending:
                        res = ensure_today()
                        if not res.get('skipped'):
                            sig = (today, cached, res.get('ok'), res.get('pending'), res.get('throttled'),
                                   str(res.get('error') or '')[:100], int(_ENSURE.get('fails') or 0))
                            if sig != last_sig:
                                app.log('rec scheduler: today=%s stale(cached_date=%s generated_day=%s daily=%d) -> '
                                        'ok=%s date=%s count=%s pending=%s throttled=%s error=%s'
                                        % (today, cached[0], cached[1], cached[2], res.get('ok'),
                                           res.get('date') or '', res.get('count', ''), res.get('pending', False),
                                           res.get('throttled', False), str(res.get('error') or '')[:120]))
                                last_sig = sig
                else:
                    last_sig = None
            except Exception:
                app.log('rec scheduler error:', traceback.format_exc()[-400:])
            time.sleep(600)
    threading.Thread(target=_run, daemon=True).start()
