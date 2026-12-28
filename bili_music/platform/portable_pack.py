# -*- coding: utf-8 -*-
"""外观配置本地落盘持久化（ui_prefs.json）与一键打包转移（portable folder + zip）。

不依赖第三方库；被 app.py 直接 import，PyInstaller 打包自动收录。
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

import paths

_PREFS_LOCK = threading.RLock()
_JOB_LOCK = threading.RLock()
_JOB = {
    'running': False, 'done': False, 'pct': 0, 'stage': '', 'error': '',
    'done_files': 0, 'total_files': 0, 'done_mb': 0.0, 'total_mb': 0.0,
    'dir': '', 'zip': '', 'zip_mb': 0.0, 'warnings': 0, 'ts': 0, 'app_version': '',
}

TEXT_EXTS = {'.json', '.txt', '.html', '.js', '.css', '.md', '.csv', '.lrc', '.xml', '.py', '.ini', '.cfg', '.log'}

LEGACY_ROOT_WHITELIST = {
    'config': ['cookie.txt', 'ui_prefs.json', 'local_playlists.json', 'port.txt', 'netease_cookie.txt', 'asr_config.json'],
    'library': ['library.json'],
    'db': ['play_history.db'],
}


def _clean_prefs_map(raw):
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if not isinstance(k, str) or not k.startswith('bm_') or len(k) > 200:
            continue
        if not isinstance(v, str) or len(v) > 30000:
            continue
        out[k] = v
        if len(out) >= 800:
            break
    return out


def ui_prefs_path():
    d = paths.dir('config')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, 'ui_prefs.json')


def load_ui_prefs():
    with _PREFS_LOCK:
        try:
            with open(ui_prefs_path(), 'r', encoding='utf-8') as f:
                d = json.load(f)
            return _clean_prefs_map(d)
        except Exception:
            return {}


def save_ui_prefs(prefs, replace=False):
    clean = _clean_prefs_map(prefs)
    with _PREFS_LOCK:
        merged = {} if replace else load_ui_prefs()
        merged.update(clean)
        p = ui_prefs_path()
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(merged, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, p)
        return merged


def get_status():
    with _JOB_LOCK:
        s = dict(_JOB)
        s['warnings'] = list(_JOB.get('warnings_list') or [])[:5] if isinstance(_JOB.get('warnings_list'), list) else int(_JOB.get('warnings') or 0)
        if isinstance(_JOB.get('warnings_list'), list):
            s['warn_count'] = len(_JOB['warnings_list'])
        else:
            s['warn_count'] = 0
            s['warnings'] = []
        return s


def _set_job(**kw):
    with _JOB_LOCK:
        _JOB.update(kw)


def _warn(msg):
    with _JOB_LOCK:
        wl = _JOB.get('warnings_list')
        if not isinstance(wl, list):
            wl = []
            _JOB['warnings_list'] = wl
        wl.append(str(msg)[:120])
        _JOB['warnings'] = len(wl)


def _desktop_dir():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as k:
            val, _ = winreg.QueryValueEx(k, 'Desktop')
        p = os.path.expandvars(val)
        if os.path.isdir(p):
            return p
    except Exception:
        pass
    cand = os.path.join(os.path.expanduser('~'), 'Desktop')
    if os.path.isdir(cand):
        return cand
    return paths.PROGRAM_DIR


def _find_exe_for_package():
    if paths.IS_FROZEN:
        return sys.executable if os.path.isfile(sys.executable) else ''
    dist_dir = os.path.join(paths.PROGRAM_DIR, 'dist')
    cands = []
    if os.path.isdir(dist_dir):
        for name in os.listdir(dist_dir):
            if name.endswith('.exe') and ('弹幕唱K社' in name or name == 'BiliMusicPlayer.exe'):
                p = os.path.join(dist_dir, name)
                try:
                    cands.append((os.path.getmtime(p), p))
                except Exception:
                    pass
    if cands:
        cands.sort(reverse=True)
        return cands[0][1]
    return ''


def _checkpoint_db():
    try:
        db = paths.db_path()
        if os.path.isfile(db):
            conn = sqlite3.connect(db, timeout=3)
            try:
                conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            finally:
                conn.close()
    except Exception:
        pass


def _should_skip_file(name):
    if name.endswith(('.tmp', '.lock', '.part', '.db-wal', '.db-shm', '-wal', '-shm', '-journal')):
        return True
    return False


def _collect_files(include_media, include_cookies):
    _checkpoint_db()
    keys = ['config', 'library', 'db', 'lyrics', 'danmaku_cache', 'comments_cache']
    if include_media:
        keys += ['downloads', 'media_cache', 'karaoke']
    root_norm = os.path.normcase(os.path.abspath(paths.PROGRAM_DIR))
    items = []  # (abs_src, rel_to_data_root)
    seen = set()
    for k in keys:
        src_dir = paths.dir(k)
        sub = paths._SUBDIR_MAP.get(k, k)
        src_norm = os.path.normcase(os.path.abspath(src_dir))
        if src_norm == root_norm:
            # 旧源码布局：配置/曲库/db 直接散落在程序根目录，按白名单挑，绝不把整个项目目录拷走
            names = list(LEGACY_ROOT_WHITELIST.get(k, []))
            for fn in names:
                if fn == 'cookie.txt' and not include_cookies:
                    continue
                if fn == 'ui_prefs.json':
                    continue  # 稍后统一写最新版本
                fp = os.path.join(src_dir, fn)
                if os.path.isfile(fp):
                    items.append((fp, os.path.join(sub, fn)))
            if k == 'library':
                pdir = paths.profiles_dir()
                if os.path.isdir(pdir):
                    for fn in os.listdir(pdir):
                        fp = os.path.join(pdir, fn)
                        if os.path.isfile(fp) and fn.endswith('.json') and not _should_skip_file(fn):
                            items.append((fp, os.path.join(sub, 'profiles', fn)))
            continue
        if not os.path.isdir(src_dir):
            continue
        for base, dirs, files in os.walk(src_dir):
            dirs[:] = [d for d in dirs if d != '__pycache__']
            for fn in files:
                if _should_skip_file(fn):
                    continue
                if k == 'config' and fn == 'cookie.txt' and not include_cookies:
                    continue
                if k == 'config' and fn == 'ui_prefs.json':
                    continue
                fp = os.path.join(base, fn)
                if not os.path.isfile(fp):
                    continue
                rel_in_src = os.path.relpath(fp, src_dir)
                items.append((fp, os.path.join(sub, rel_in_src)))
    # 去重（按目标相对路径）
    uniq = []
    for s, r in items:
        key = os.path.normcase(r)
        if key in seen:
            continue
        seen.add(key)
        uniq.append((s, r))
    return uniq


def _copy_one(src, dst, stage_label=''):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + '.copying'
    total = os.path.getsize(src)
    with open(src, 'rb') as fsrc, open(tmp, 'wb') as fdst:
        while True:
            chunk = fsrc.read(4 * 1024 * 1024)
            if not chunk:
                break
            fdst.write(chunk)
    os.replace(tmp, dst)
    return total


def start_export(opts=None):
    opts = opts or {}
    with _JOB_LOCK:
        if _JOB.get('running'):
            return {'ok': True, 'running': True}
        _JOB.clear()
        _JOB.update({
            'running': True, 'done': False, 'pct': 0, 'stage': '正在准备打包…', 'error': '',
            'done_files': 0, 'total_files': 0, 'done_mb': 0.0, 'total_mb': 0.0,
            'dir': '', 'zip': '', 'zip_mb': 0.0, 'warnings': 0, 'warnings_list': [], 'ts': time.time(),
            'app_version': str(opts.get('app_version') or ''),
        })
    include_media = opts.get('include_media', True) is not False
    include_cookies = opts.get('include_cookies', True) is not False
    dest_dir = str(opts.get('dest_dir') or '').strip()
    t = threading.Thread(target=_worker, args=(include_media, include_cookies, dest_dir), daemon=True)
    t.start()
    return {'ok': True, 'started': True}


def _worker(include_media, include_cookies, dest_dir):
    pkg_dir = None
    try:
        parent = dest_dir if dest_dir and os.path.isdir(dest_dir) else _desktop_dir()
        os.makedirs(parent, exist_ok=True)
        stamp = time.strftime('%Y%m%d_%H%M%S')
        pkg_name = '弹幕唱K社_转移包_' + stamp
        pkg_dir = os.path.join(parent, pkg_name)
        n = 2
        while os.path.exists(pkg_dir):
            pkg_dir = os.path.join(parent, '%s_%d' % (pkg_name, n))
            n += 1
        data_root = os.path.join(pkg_dir, 'bili_music_data')
        os.makedirs(data_root, exist_ok=True)
        _set_job(dir=pkg_dir, stage='正在扫描外观、设置与缓存文件…', pct=2)

        files = _collect_files(include_media, include_cookies)
        # 配置文件清单（便携相对布局：EXE 旁边的 bili_music_data，不记录旧电脑绝对路径）
        with open(os.path.join(pkg_dir, 'bm_paths.json'), 'w', encoding='utf-8') as f:
            json.dump({'root': '', 'overrides': {}, 'server': paths.get_server_cfg(),
                       'perf': paths.get_perf_cfg()}, f, ensure_ascii=False, indent=2)

        # 外观/界面设置：强制写入最新快照
        prefs = load_ui_prefs()
        cfg_out_dir = os.path.join(data_root, 'config')
        os.makedirs(cfg_out_dir, exist_ok=True)
        with open(os.path.join(cfg_out_dir, 'ui_prefs.json'), 'w', encoding='utf-8') as f:
            json.dump(prefs, f, ensure_ascii=False, indent=2)

        # 找到可执行程序放入包根目录
        exe_dst = ''
        exe_src = _find_exe_for_package()
        if exe_src and os.path.isfile(exe_src):
            exe_dst = os.path.join(pkg_dir, os.path.basename(exe_src))
            files.append((exe_src, '@EXE@/' + os.path.basename(exe_src)))

        sizes = []
        for s, r in files:
            try:
                sizes.append(os.path.getsize(s))
            except Exception:
                sizes.append(0)
        total_bytes = sum(sizes)
        total_mb = round(total_bytes / 1048576.0, 1)
        _set_job(total_files=len(files), total_mb=total_mb, stage='正在复制数据与缓存…')

        copied_bytes = 0
        done_n = 0
        for (src, rel), sz in zip(files, sizes):
            if rel.startswith('@EXE@/'):
                dst = exe_dst
            else:
                dst = os.path.join(data_root, rel)
            try:
                _copy_one(src, dst)
                copied_bytes += sz
                done_n += 1
            except Exception as e:
                _warn('跳过暂时无法读取的文件 %s：%s' % (os.path.basename(src), str(e)[:40]))
                done_n += 1
                copied_bytes += sz
            if done_n % 5 == 0 or done_n == len(files):
                pct = min(70, 5 + int(65 * (copied_bytes / total_bytes if total_bytes else 1)))
                _set_job(pct=pct, done_files=done_n, done_mb=round(copied_bytes / 1048576.0, 1),
                         stage='正在复制数据与缓存…')

        # 傻瓜说明
        exe_name = os.path.basename(exe_dst) if exe_dst else '（请把播放器 EXE 放到本文件夹根目录）'
        guide = (
            '弹幕唱K社播放器 · 换电脑转移包使用说明（傻瓜三步）\n'
            '====================================================\n\n'
            '第一步：把整个文件夹（或解压 zip 后得到的这一个文件夹）完整拷到另一台电脑。\n'
            '        位置建议放在桌面或 D 盘根目录这类普通位置，不要放进 C:\\Program Files 等系统保护目录。\n'
            '第二步：双击文件夹里的「%s」。\n'
            '第三步：直接开用！不用重新调设置、不用重新导歌单、不用重新下载已缓存的内容。\n\n'
            '本包里已经替你装好了什么：\n'
            '  - 程序本体：%s\n'
            '  - 外观与界面设置（主题、颜色、字体、歌词样式、外圈与背景特效等 %d 项）\n'
            '  - 启动参数（端口、自动换端口、局域网开关，见 bm_paths.json）\n'
            '  - 曲库缓存与本地歌单、听歌记录数据库\n'
            '  - 歌词 / 弹幕 / 评论缓存%s\n'
            '  - 登录状态：%s\n\n'
            '重要提醒（只有两条）：\n'
            '  1. EXE、bm_paths.json、bili_music_data 这三样必须在同一个文件夹里，千万不要只单独拷一个 EXE 出去。\n'
            '  2. 如果首次打开弹出 Windows 防火墙提示，勾选「专用网络」后允许（方便局域网/手机访问）。\n\n'
            '数据目录结构：全部数据都在本文件夹下的 bili_music_data 里，与 EXE 同级。\n'
            '导出时间：%s\n'
        ) % (
            exe_name, exe_name, len(prefs),
            '、音视频/伴奏等媒体缓存已包含' if include_media else '（本次未勾选大媒体缓存，媒体到新机按需自动重新拉取）',
            '已包含（换机免重新扫码）' if include_cookies else '本次未包含（需重新扫码登录）',
            time.strftime('%Y-%m-%d %H:%M:%S'),
        )
        with open(os.path.join(pkg_dir, '使用说明.txt'), 'w', encoding='utf-8') as f:
            f.write(guide)

        # 打成 zip（放在外层目录，包内第一层就是这个完整文件夹）
        _set_job(stage='正在压缩打包为 zip…', pct=75)
        zip_final = pkg_dir + '.zip'
        zip_tmp = zip_final + '.part'
        all_pkg_files = []
        for base, _dirs, fnames in os.walk(pkg_dir):
            for fn in fnames:
                fp = os.path.join(base, fn)
                if os.path.isfile(fp):
                    all_pkg_files.append(fp)
        zip_total = sum(os.path.getsize(p) for p in all_pkg_files if os.path.exists(p)) or 1
        zip_done = 0
        with zipfile.ZipFile(zip_tmp, 'w', allowZip64=True) as zf:
            for idx, fp in enumerate(all_pkg_files):
                rel = os.path.relpath(fp, os.path.dirname(pkg_dir)).replace('\\', '/')
                ext = os.path.splitext(fp)[1].lower()
                ctype = zipfile.ZIP_STORED if (ext not in TEXT_EXTS) else zipfile.ZIP_DEFLATED
                try:
                    if ctype == zipfile.ZIP_DEFLATED:
                        zf.write(fp, rel, compress_type=ctype, compresslevel=1)
                    else:
                        zf.write(fp, rel, compress_type=ctype)
                    zip_done += os.path.getsize(fp)
                    zp = 75 + int(23 * (zip_done / zip_total))
                    if idx % 10 == 0 or idx == len(all_pkg_files) - 1:
                        _set_job(pct=min(99, zp))
                except Exception as e:
                    _warn('压缩跳过 %s：%s' % (os.path.basename(fp), str(e)[:40]))
        os.replace(zip_tmp, zip_final)
        zip_mb = round(os.path.getsize(zip_final) / 1048576.0, 1)
        _set_job(running=False, done=True, pct=100, stage='打包完成！',
                 zip=zip_final, zip_mb=zip_mb, dir=pkg_dir)
    except Exception as e:
        import traceback
        traceback.print_exc()
        _set_job(running=False, done=False, pct=0, stage='打包失败', error=str(e)[:200])


def open_export(which='dir'):
    st = get_status()
    if which == 'zip' and st.get('zip') and os.path.isfile(st['zip']):
        subprocess.Popen(['explorer.exe', '/select,' + st['zip']])
        return {'ok': True}
    d = st.get('dir') or ''
    if d and os.path.isdir(d):
        os.startfile(d)
        return {'ok': True}
    return {'ok': False, 'error': '还没有生成转移包'}
