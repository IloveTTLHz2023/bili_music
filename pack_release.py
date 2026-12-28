#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B站音乐播放器分发打包脚本（纯标准库）

默认打包「干净可分发版」：
- 只收运行必需的 Python 模块（自动沿 import 闭包追踪 + 子进程脚本）、_vendor、player.html、运行时词典数据与启动脚本；
- 绝不打包 cookie.txt（B站登录凭据，严禁外发）；
- 不打包 _login_profile / _edge_profile / 媒体缓存 / ASR 模型 / karaoke 缓存 / __pycache__ / 日志 / 开发备份；
- 默认不含个人曲库数据（library.json、local_playlists.json、profiles 等），加 --with-data 才会附带（仍不含 cookie.txt）。

用法：
    python pack_release.py                  # 输出到 dist/bili_music_YYYYMMDD_HHMM.zip
    python pack_release.py --with-data      # 附带曲库缓存与本地歌单（方便换机迁移）
    python pack_release.py --out D:\\xxx.zip
"""
import os
import re
import sys
import time
import argparse
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))

# 核心源码与运行时数据（白名单，杜绝误把 cookie.txt 或临时文件带进去）
CORE_FILES = [
    'app.py', 'player.html', 'playlog.py', 'music_detect.py', 'wallpaper_live.py', 'wallpaper_live.html', 'pack_release.py',
    'asr_worker.py', 'asr_watch.py', 'daily_job.py', 'dm_server.py',
    'hw_cache.json', 'cache_cfg.json', 'bm_paths.json', 'build_exe.py',
    's2t.json', 'phonetics_cmudict.txt.gz',
    '启动B站音乐播放器.bat', '每日推荐_定时任务.bat',
]
VENDOR_DIRS = ['_vendor']
DATA_ITEMS = ['library.json', 'recommend.json', 'profiles', 'lyrics', 'danmaku_cache', 'comments_cache', '_asrpkgs']
# 用户本地歌单可独立迁移；即使在 --with-data 下也不打包 cookie.txt
LOCAL_PL_ITEM = 'local_playlists.json'

# 包内附带的启动说明（不往仓库里额外写说明文件）
README_TXT = """B站收藏夹音乐播放器 —— 本地运行版
==================================

【启动方法】
1. 安装 Python 3.10 及以上（Windows，勾选加入 PATH）。
2. 双击「启动B站音乐播放器.bat」，或运行：python app.py
3. 浏览器自动打开 http://127.0.0.1:8766/ 。首次使用点页面登录按钮扫码登录 B 站。

【功能入口】
- 顶部大搜索框：支持 B 站全站 / 本地收藏曲库切换（联想词、UP 主投稿列表、一键整批加歌）。
- 左侧「推荐」：每日推荐 + 28 类主题推荐歌单（右侧「☰ 分类」可勾选显示哪些种类）。
  点主题名立即播放已预生成的歌单；鼠标移到该行右侧点 ↻ 单独刷新这一张（新歌不重样、不打断当前曲），
  点 ☆ 可一键收藏为新本地歌单或追加进已有本地歌单。
- 底部右侧「列表 N」：打开播放列表管理（当前队列洗牌/去重/逆序/调序/插播/单曲存歌单/搜索加歌，
  以及本地歌单的新建、重命名、复制、删除、调序、洗牌、并入队列、JSON 导入导出）。
- 右上角四个外观/系统按钮：画面图层（8 项独立图层）、主题背景、字体歌词、缓存识别。
- 全屏舞台：顶部横条只管画面（MV背景、封面样式、背景特效+款式、外圈特效+款式+换一款、歌词设置、弹幕、转场）；
  底部悬浮条只管播放（切歌、播放暂停、随机、循环、音量、歌词开关、搜索、列表）。静置 3 秒自动隐藏。

【数据与隐私说明】
- 本压缩包不包含 cookie.txt（登录凭据）。登录后会在程序目录生成自己的 cookie.txt 与 profiles/。
- 本地歌单保存在 local_playlists.json（同时做浏览器 localStorage 备份），不同端口共享同一文件。
- 「本机识别歌词」需要本机另有 Python 3.11 + faster-whisper（用环境变量 BM_ASR_PY 指定其 python.exe），不装不影响听歌。
"""


def collect_python_modules():
    """从 app.py 出发做 import + 引用的 .py 文件名闭包追踪，避免漏掉子进程模块"""
    modules = {'app'}
    queue = ['app']
    pat = re.compile(r'\b(?:import|from)\s+([a-zA-Z_][a-zA-Z0-9_]*)')
    file_pat = re.compile(r'[\w-]+\.py')
    while queue:
        mod = queue.pop(0)
        path = os.path.join(BASE, mod + '.py')
        if not os.path.isfile(path):
            continue
        txt = open(path, encoding='utf-8').read()
        found = pat.findall(txt) + [m[:-3] for m in file_pat.findall(txt)]
        for m in found:
            if os.path.isfile(os.path.join(BASE, m + '.py')) and m not in modules:
                modules.add(m)
                queue.append(m)
    return modules


def main():
    ap = argparse.ArgumentParser(description='打包干净的 B 站音乐播放器分发压缩包')
    ap.add_argument('--out', default='', help='输出 zip 路径（默认项目目录 dist/ 下）')
    ap.add_argument('--with-data', action='store_true', help='附带曲库缓存、推荐缓存与本地歌单（方便换机迁移）')
    args = ap.parse_args()

    out = args.out or os.path.join(BASE, 'dist', 'bili_music_%s.zip' % time.strftime('%Y%m%d_%H%M'))
    if not out.lower().endswith('.zip'):
        out += '.zip'
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    py_mods = collect_python_modules()
    files = []  # (abs_path, arcname)
    seen_arc = set()

    def add_file(p, arc):
        arc = arc.replace('\\', '/')
        if arc in seen_arc:
            return
        # 硬红线：任何情况下都禁止把登录 cookie 打进包
        if os.path.basename(arc).lower() == 'cookie.txt' or arc.startswith(('_login_profile/', '_edge_profile/')):
            raise RuntimeError('安全红线拦截：试图打包敏感文件 ' + arc)
        seen_arc.add(arc)
        files.append((p, arc))

    for f in CORE_FILES:
        p = os.path.join(BASE, f)
        if os.path.isfile(p):
            add_file(p, f)
    for m in sorted(py_mods):
        add_file(os.path.join(BASE, m + '.py'), m + '.py')

    for d in VENDOR_DIRS:
        root = os.path.join(BASE, d)
        if not os.path.isdir(root):
            continue
        for r, ds, fs in os.walk(root):
            ds[:] = [x for x in ds if x != '__pycache__']
            for fn in fs:
                if fn.endswith('.pyc') or fn.endswith('.tmp'):
                    continue
                p = os.path.join(r, fn)
                add_file(p, os.path.relpath(p, BASE))

    if args.with_data:
        for it in DATA_ITEMS + [LOCAL_PL_ITEM]:
            p = os.path.join(BASE, it)
            if not os.path.exists(p):
                continue
            if os.path.isfile(p):
                add_file(p, it)
            else:
                for r, ds, fs in os.walk(p):
                    ds[:] = [x for x in ds if x != '__pycache__']
                    for fn in fs:
                        if fn.endswith('.tmp') or fn.lower() == 'cookie.txt':
                            continue
                        fp = os.path.join(r, fn)
                        add_file(fp, os.path.relpath(fp, BASE))

    # 写出 zip
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p, arc in files:
            zf.write(p, arc)
        zf.writestr('启动说明.txt', README_TXT.encode('utf-8'))

    # 打包后自检：无敏感文件、核心文件齐全、所有 .py 语法可编译、zip 完整性通过
    with zipfile.ZipFile(out, 'r') as zf:
        names = zf.namelist()
        assert 'cookie.txt' not in names, 'cookie.txt 泄漏进压缩包！'
        assert not any(n.startswith(('_login_profile', '_edge_profile', '__pycache__')) for n in names), '测试/登录配置目录混入！'
        for must in ['app.py', 'player.html', 'search_online.py', 'profiles.py', 'rec.py', 'karaoke.py',
                     'asr_worker.py', 'asr_watch.py', 'cache_media.py', 's2t.json', 'phonetics_cmudict.txt.gz', '启动说明.txt']:
            assert must in names, '缺少核心文件：' + must
        for n in names:
            if n.endswith('.py'):
                compile(zf.read(n).decode('utf-8'), n, 'exec')
        bad = zf.testzip()
        assert bad is None, 'zip CRC 校验失败：%s' % bad

    size_mb = os.path.getsize(out) / 1048576.0
    print('打包完成：%s' % out)
    print('文件数：%d（含 Python 模块 %d 个），压缩后大小：%.2f MB' % (len(names), sum(1 for n in names if n.endswith('.py')), size_mb))
    print('已确认：不含 cookie.txt、登录浏览器配置、测试缓存与个人媒体缓存。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
