# -*- coding: utf-8 -*-
"""统一可写存储路径管理。

- 单文件 EXE 下，只读资源（player.html、词典、ffmpeg 等）在 sys._MEIPASS 临时解压目录；
  所有可写数据默认固化在 EXE 同目录的 bili_music_data/ 分类子文件夹里。
- 总目录 bm_paths.json 放在程序目录（EXEs 旁边），用来记录总数据根目录与每一类自定义位置。
- 源码运行时（未打包）默认沿用原目录布局，保证现有开发/听歌进程数据位置完全不变。
"""
import os
import sys
import json
import tempfile
import threading

IS_FROZEN = bool(getattr(sys, 'frozen', False))
SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
RESOURCE_DIR = getattr(sys, '_MEIPASS', None) if IS_FROZEN else SOURCE_DIR
if not RESOURCE_DIR:
    RESOURCE_DIR = SOURCE_DIR
PROGRAM_DIR = os.path.dirname(os.path.abspath(sys.executable)) if IS_FROZEN else SOURCE_DIR

_LOCK = threading.RLock()

# (key, 界面显示名称, 说明)
CATEGORIES = [
    ('downloads', '音乐与视频下载', '手动下载的歌曲、MV 与打包文件'),
    ('media_cache', '播放自动缓存', '听过的歌自动落盘，再次播放秒开'),
    ('lyrics', '歌词缓存', '在线歌词与本机识别歌词缓存'),
    ('danmaku_cache', '弹幕缓存', 'K 歌弹幕缓存'),
    ('comments_cache', '评论缓存', '评论区数据缓存'),
    ('karaoke', '伴奏与消音缓存', '生成的伴奏与消音音频'),
    ('asr', '本机识别缓存', '歌词识别的任务队列与临时音频'),
    ('db', '听歌足迹数据库', '年度听歌记录与重播统计数据库'),
    ('library', '曲库与多账号数据', '收藏夹曲库缓存与各账号曲库'),
    ('config', '登录与设置', '登录凭据、本地歌单、推荐与缓存设置'),
    ('login_profile', '登录浏览器配置', '扫码/浏览器登录的临时浏览器配置目录'),
]
CAT_KEYS = [c[0] for c in CATEGORIES]
CAT_LABELS = {c[0]: c[1] for c in CATEGORIES}

_SUBDIR_MAP = {
    'downloads': 'downloads',
    'media_cache': 'media_cache',
    'lyrics': 'lyrics',
    'danmaku_cache': 'danmaku_cache',
    'comments_cache': 'comments_cache',
    'karaoke': 'karaoke',
    'asr': 'asr',
    'db': 'db',
    'library': 'library',
    'config': 'config',
    'login_profile': 'login_profile',
}


def _writable_dir(d):
    try:
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.bm_wtest_', dir=d)
        os.close(fd)
        os.remove(tmp)
        return True
    except Exception:
        return False


def _default_root():
    if IS_FROZEN:
        base = PROGRAM_DIR if _writable_dir(PROGRAM_DIR) else os.path.join(
            os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'BiliMusic')
        return os.path.join(base, 'bili_music_data')
    return PROGRAM_DIR


DEFAULT_ROOT = _default_root()
LOCAL_FALLBACK_DIR = os.path.join(
    os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'BiliMusic')


def _pick_boot_file():
    if _writable_dir(PROGRAM_DIR):
        return os.path.join(PROGRAM_DIR, 'bm_paths.json')
    os.makedirs(LOCAL_FALLBACK_DIR, exist_ok=True)
    return os.path.join(LOCAL_FALLBACK_DIR, 'bm_paths.json')


BOOT_FILE = _pick_boot_file()


def _load_boot():
    try:
        with open(BOOT_FILE, 'r', encoding='utf-8') as f:
            j = json.load(f)
        if isinstance(j, dict):
            root = str(j.get('root') or '').strip()
            ov = j.get('overrides') if isinstance(j.get('overrides'), dict) else {}
            ov = {k: str(v).strip() for k, v in ov.items() if k in CAT_KEYS and str(v or '').strip()}
            sv = j.get('server') if isinstance(j.get('server'), dict) else {}
            return {'root': root, 'overrides': ov, 'server': sv}
    except Exception:
        pass
    return {'root': '', 'overrides': {}, 'server': {}}


_BOOT = _load_boot()


def _save_boot():
    try:
        os.makedirs(os.path.dirname(BOOT_FILE), exist_ok=True)
        tmp = BOOT_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(_BOOT, f, ensure_ascii=False, indent=2)
        os.replace(tmp, BOOT_FILE)
        return True
    except Exception:
        return False


def resource_path(name):
    return os.path.join(RESOURCE_DIR, name)


def project_root():
    """程序根目录（源码运行时为源码目录，冻结时为程序所在目录）。

    供各模块替代 __file__ 手写根路径计算；可写数据根目录请用 root_dir()。
    """
    return PROGRAM_DIR if IS_FROZEN else SOURCE_DIR


def resource_root():
    """只读资源根目录（冻结时为 _MEIPASS 解压目录，否则为源码目录）。"""
    return RESOURCE_DIR


def _install_no_window_guard():
    """全局禁止子进程弹出 CMD/PowerShell/ffmpeg 黑框闪烁（app、lyrics、asr、ffmpeg 调用全覆盖）。

    例外：显式要求 CREATE_NEW_CONSOLE 或 DETACHED_PROCESS 的调用保持原样，GUI 程序（如 msedge）不受影响。
    """
    if os.name != 'nt' or getattr(_install_no_window_guard, '_done', False):
        return
    _install_no_window_guard._done = True
    try:
        import subprocess
        _orig_init = subprocess.Popen.__init__

        def _safe_init(self, args, *a, **kw):
            try:
                flags = kw.get('creationflags', 0) or 0
                if not (flags & (0x10 | 0x8)):  # 非 CREATE_NEW_CONSOLE / DETACHED_PROCESS
                    kw['creationflags'] = flags | 0x08000000  # CREATE_NO_WINDOW
                    si = kw.get('startupinfo')
                    if si is None:
                        try:
                            si = subprocess.STARTUPINFO()
                            kw['startupinfo'] = si
                        except Exception:
                            si = None
                    if si is not None:
                        try:
                            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                            si.wShowWindow = 0  # SW_HIDE
                        except Exception:
                            pass
            except Exception:
                pass
            return _orig_init(self, args, *a, **kw)

        subprocess.Popen.__init__ = _safe_init

        def _safe_system(cmd):
            try:
                r = subprocess.run(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=0x08000000)
                return int(r.returncode or 0)
            except Exception:
                return 1

        os.system = _safe_system
    except Exception:
        pass


_install_no_window_guard()


def _drive_exists(p):
    try:
        drv = os.path.splitdrive(os.path.abspath(p))[0]
        return bool(not drv or os.path.exists(drv + os.sep))
    except Exception:
        return True


def root_dir():
    r = (os.environ.get('BM_DATA_ROOT') or '').strip() or (_BOOT.get('root') or '').strip()
    # 跨电脑迁移自愈：旧电脑绝对盘符在本机不存在时回落到本机默认数据根目录
    p = os.path.abspath(r) if (r and _drive_exists(r)) else os.path.abspath(DEFAULT_ROOT)
    return _long_path(p)


def _is_legacy_layout():
    return (not IS_FROZEN) and os.path.normcase(os.path.abspath(root_dir())) == os.path.normcase(os.path.abspath(PROGRAM_DIR))


def default_dir(key):
    r = root_dir()
    if _is_legacy_layout():
        if key in ('config', 'library', 'db', 'asr'):
            return _long_path(PROGRAM_DIR)
        if key == 'login_profile':
            return _long_path(os.path.join(PROGRAM_DIR, '_login_profile'))
        return _long_path(os.path.join(PROGRAM_DIR, _SUBDIR_MAP.get(key, key)))
    return _long_path(os.path.join(r, _SUBDIR_MAP.get(key, key)))


def _long_path(p):
    """Windows 下把 TEMP 等环境变量里的 8.3 短路径展开成完整长路径，界面显示更干净"""
    if os.name != 'nt':
        return p
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetLongPathNameW(str(p), buf, 1024)
        if n and n < 1024:
            return buf.value
    except Exception:
        pass
    return p


def dir(key):
    """返回某类数据当前生效的目录（只读查询，不强制建目录）"""
    env_ov = os.environ.get('BM_ASR_DIR') if key == 'asr' else (os.environ.get('BM_LYRICS_DIR') if key == 'lyrics' else '')
    if env_ov:
        return _long_path(os.path.abspath(env_ov))
    ov = (_BOOT.get('overrides') or {}).get(key)
    p = ov if (ov and _drive_exists(ov)) else default_dir(key)
    return _long_path(os.path.abspath(p))


def _ensure(key):
    d = dir(key)
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def profiles_dir():
    return os.path.join(_ensure('library'), 'profiles')


def db_path():
    return os.path.join(_ensure('db'), 'play_history.db')


def asr_jobs_dir():
    return os.path.join(_ensure('asr'), 'asr_jobs' if _is_legacy_layout() else 'jobs')


def asr_queue_dir():
    return os.path.join(_ensure('asr'), 'asr_queue' if _is_legacy_layout() else 'queue')


def ne_login_profile_dir():
    custom = (_BOOT.get('overrides') or {}).get('login_profile')
    if custom:
        return os.path.join(os.path.abspath(custom), 'netease')
    if _is_legacy_layout():
        return os.path.join(PROGRAM_DIR, '_login_profile_ne')
    return os.path.join(_ensure('login_profile'), 'netease')


def logs_dir():
    if _is_legacy_layout():
        return PROGRAM_DIR
    d = os.path.join(root_dir(), 'logs')
    os.makedirs(d, exist_ok=True)
    return d


def snapshot():
    """给前端的完整快照（含总目录、每类当前路径、默认路径与说明）"""
    notes = {c[0]: c[2] for c in CATEGORIES}
    with _LOCK:
        return {
            'ok': True,
            'frozen': IS_FROZEN,
            'program_dir': _long_path(PROGRAM_DIR),
            'boot_file': _long_path(BOOT_FILE),
            'root': root_dir(),
            'default_root': _long_path(DEFAULT_ROOT),
            'items': [{
                'key': k,
                'label': CAT_LABELS[k],
                'note': notes.get(k, ''),
                'path': dir(k),
                'default_path': default_dir(k),
                'custom': bool((_BOOT.get('overrides') or {}).get(k)),
            } for k in CAT_KEYS],
        }


def apply_to_modules():
    """把最新路径同步到已加载模块的全局路径常量，实现免重启生效"""
    def _m(name):
        return sys.modules.get(name)

    m = _m('app')
    if m is not None:
        m.BASE = RESOURCE_DIR if IS_FROZEN else SOURCE_DIR
        m.LIB_PATH = os.path.join(_ensure('library'), 'library.json')
        m.COOKIE_PATH = os.path.join(_ensure('config'), 'cookie.txt')
        m.LOG_PATH = os.path.join(logs_dir(), 'server.log')
        m.PORT_FILE = os.path.join(_ensure('config'), 'port.txt')
        m.LOCAL_PLAYLISTS_PATH = os.path.join(_ensure('config'), 'local_playlists.json')
        m.LOGIN_PROFILE_DIR = _ensure('login_profile')

    cm = _m('cache_media')
    if cm is not None:
        cm.BASE = RESOURCE_DIR if IS_FROZEN else SOURCE_DIR
        cm.MEDIA_CACHE = _ensure('media_cache')
        cm.DOWNLOADS = _ensure('downloads')
        cm.CFG_FILE = os.path.join(_ensure('config'), 'cache_cfg.json')
        cm._KARAOKE_DIR = _ensure('karaoke')
        cm._ASR_JOBS_DIR = asr_jobs_dir()

    for name in ('comments', 'danmaku'):
        x = _m(name)
        if x is not None:
            x.CACHE_DIR = _ensure(name + '_cache')
            try:
                os.makedirs(x.CACHE_DIR, exist_ok=True)
            except Exception:
                pass

    x = _m('lyrics')
    if x is not None:
        x.BASE = RESOURCE_DIR if IS_FROZEN else SOURCE_DIR
        x.LYRIC_DIR = _ensure('lyrics')

    x = _m('profiles')
    if x is not None:
        x.BASE = RESOURCE_DIR if IS_FROZEN else SOURCE_DIR
        x.PROFILES_DIR = profiles_dir()

    x = _m('playlog')
    if x is not None:
        x.BASE = _ensure('db')
        x.DB_PATH = db_path()

    x = _m('rec')
    if x is not None:
        cfg_d = _ensure('config')
        x.REC_PATH = os.path.join(cfg_d, 'recommend.json')
        x.NE_COOKIE_PATH = os.path.join(cfg_d, 'netease_cookie.txt')
        x.NE_PROFILE_DIR = ne_login_profile_dir()
        try:
            os.makedirs(x.NE_PROFILE_DIR, exist_ok=True)
        except Exception:
            pass

    x = _m('karaoke')
    if x is not None:
        x.BASE = RESOURCE_DIR if IS_FROZEN else SOURCE_DIR
        x.KDIR = _ensure('karaoke')
        try:
            x.FFMPEG_CACHE = x.FFMPEG_CACHE if (x.FFMPEG_CACHE and os.path.exists(x.FFMPEG_CACHE)) else None
        except Exception:
            pass

    x = _m('dl_pack')
    if x is not None and cm is not None:
        x.BASE = RESOURCE_DIR if IS_FROZEN else SOURCE_DIR
        x.DOWNLOADS = cm.DOWNLOADS

    x = _m('asr')
    if x is not None:
        x.LYRIC_DIR = _ensure('lyrics')
        x.QUEUE_DIR = asr_queue_dir()
        x.JOBS_DIR = asr_jobs_dir()
        x.BEAT_FILE = os.path.join(x.JOBS_DIR, '_worker.json')
        x.WORKER = resource_path('asr_worker.py')
        x.WATCH = resource_path('asr_watch.py')


def set_paths(root=None, updates=None, reset_keys=None, do_reset_root=False):
    """更新总目录或分类目录。分类值为空字符串表示恢复该项默认。返回最新快照。"""
    with _LOCK:
        if do_reset_root:
            _BOOT['root'] = ''
        elif isinstance(root, str) and root.strip():
            rp = os.path.abspath(os.path.normpath(root.strip()))
            os.makedirs(rp, exist_ok=True)
            _BOOT['root'] = rp
        for k in (reset_keys or []):
            if k in CAT_KEYS:
                _BOOT['overrides'].pop(k, None)
        for k, v in (updates or {}).items():
            if k not in CAT_KEYS:
                continue
            v = str(v or '').strip()
            if v:
                vp = os.path.abspath(os.path.normpath(v))
                os.makedirs(vp, exist_ok=True)
                _BOOT['overrides'][k] = vp
            else:
                _BOOT['overrides'].pop(k, None)
        _save_boot()
        apply_to_modules()
        return snapshot()


def reset_root():
    with _LOCK:
        _BOOT['root'] = ''
        _save_boot()
        apply_to_modules()
        return snapshot()


DEFAULT_SERVER_CFG = {
    'port': 8766,            # 监听端口（默认 8766）
    'auto_free_port': True,  # 端口被占用时自动换空闲端口
    'lan_enabled': True,     # 允许手机/局域网访问（False 时只绑定 127.0.0.1）
    'open_browser': True,    # 启动时自动打开浏览器
}


def get_server_cfg():
    with _LOCK:
        raw = _BOOT.get('server') if isinstance(_BOOT.get('server'), dict) else {}
        cfg = dict(DEFAULT_SERVER_CFG)
        for k in ('auto_free_port', 'lan_enabled', 'open_browser'):
            if k in raw:
                cfg[k] = bool(raw[k])
        try:
            p = int(raw.get('port'))
            if 1 <= p <= 65535:
                cfg['port'] = p
        except Exception:
            pass
        return cfg


def set_server_cfg(updates):
    updates = updates or {}
    with _LOCK:
        cur = get_server_cfg()
        if 'port' in updates:
            try:
                p = int(updates['port'])
            except Exception:
                raise ValueError('端口号必须是 1-65535 的整数')
            if not (1 <= p <= 65535):
                raise ValueError('端口号必须在 1-65535 之间')
            cur['port'] = p
        for k in ('auto_free_port', 'lan_enabled', 'open_browser'):
            if k in updates:
                cur[k] = bool(updates[k])
        _BOOT['server'] = cur
        _save_boot()
        return cur


DEFAULT_PERF_CFG = {
    'fx_mode': 'auto',        # auto / eco / balanced / high
    'decode_mode': 'auto',    # auto / hw / sw（auto 按硬件驱动实测优先硬解，失败回退软解）
    'asr_mode': 'auto',       # auto(省电低优先级) / balanced / fast
    'asr_max_minutes': 15,    # 超过此时长的超长视频/合集跳过自动字幕识别，防止后台长时间吃满 CPU
}


def get_perf_cfg():
    with _LOCK:
        raw = _BOOT.get('perf') if isinstance(_BOOT.get('perf'), dict) else {}
        cfg = dict(DEFAULT_PERF_CFG)
        if raw.get('fx_mode') in ('auto', 'eco', 'balanced', 'high'):
            cfg['fx_mode'] = raw['fx_mode']
        if raw.get('decode_mode') in ('auto', 'hw', 'sw'):
            cfg['decode_mode'] = raw['decode_mode']
        if raw.get('asr_mode') in ('auto', 'balanced', 'fast'):
            cfg['asr_mode'] = raw['asr_mode']
        try:
            m = float(raw.get('asr_max_minutes'))
            if 1 <= m <= 120:
                cfg['asr_max_minutes'] = m if m != int(m) else int(m)
        except Exception:
            pass
        if raw.get('asr_threads_override'):
            try:
                cfg['asr_threads_override'] = max(1, min(32, int(raw['asr_threads_override'])))
            except Exception:
                pass
        return cfg


def set_perf_cfg(updates):
    updates = updates or {}
    with _LOCK:
        cur = get_perf_cfg()
        if 'fx_mode' in updates:
            if updates['fx_mode'] not in ('auto', 'eco', 'balanced', 'high'):
                raise ValueError('fx_mode 仅支持 auto/eco/balanced/high')
            cur['fx_mode'] = updates['fx_mode']
        if 'decode_mode' in updates:
            if updates['decode_mode'] not in ('auto', 'hw', 'sw'):
                raise ValueError('decode_mode 仅支持 auto/hw/sw')
            cur['decode_mode'] = updates['decode_mode']
        if 'asr_mode' in updates:
            if updates['asr_mode'] not in ('auto', 'balanced', 'fast'):
                raise ValueError('asr_mode 仅支持 auto/balanced/fast')
            cur['asr_mode'] = updates['asr_mode']
        if 'asr_max_minutes' in updates:
            m = float(updates['asr_max_minutes'])
            if not (1 <= m <= 120):
                raise ValueError('识别时长上限需在 1-120 分钟之间')
            cur['asr_max_minutes'] = m if m != int(m) else int(m)
        if 'asr_threads_override' in updates:
            v = int(updates['asr_threads_override'] or 0)
            if v > 0:
                cur['asr_threads_override'] = max(1, min(32, v))
            else:
                cur.pop('asr_threads_override', None)
        _BOOT['perf'] = cur
        _save_boot()
        return cur


apply_to_modules()

# 打包版启动即把 11 个分类子文件夹全部建好，用户打开数据总目录就能一目了然
if IS_FROZEN:
    for _k in CAT_KEYS:
        try:
            _ensure(_k)
        except Exception:
            pass
