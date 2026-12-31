# -*- coding: utf-8 -*-
"""打包单文件测试版 EXE（不打包任何个人 cookie / 曲库 / 播放记录 / 登录配置）。

用法：python build_exe.py
输出：dist/弹幕唱K社播放器_测试版_v0.2.0-beta14.exe
"""
import os
import sys
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def make_icon(path):
    from PIL import Image, ImageDraw
    size = 256
    im = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    grad = Image.new('RGBA', (size, size))
    gpx = grad.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2.0 * size)
            c0, c1 = (251, 114, 153), (35, 173, 229)
            gpx[x, y] = tuple(int(c0[i] + (c1[i] - c0[i]) * t) for i in range(3)) + (255,)
    mask = Image.new('L', (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((22, 22, 234, 234), radius=48, fill=255)
    im.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(im)
    # 简洁白色音符（八分音符）
    d.ellipse((74, 162, 126, 206), fill=(255, 255, 255, 245))
    d.ellipse((146, 142, 196, 184), fill=(255, 255, 255, 245))
    d.rectangle((114, 70, 128, 180), fill=(255, 255, 255, 245))
    d.rectangle((184, 58, 198, 160), fill=(255, 255, 255, 245))
    d.polygon([(114, 70), (198, 54), (198, 84), (114, 100)], fill=(255, 255, 255, 245))
    im.save(path, format='ICO', sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])


def main():
    icon_path = os.path.join(tempfile.gettempdir(), 'bm_app_icon.ico')
    make_icon(icon_path)
    ffmpeg_src = os.path.normpath(os.path.join(HERE, '..', 'tools', 'ffmpeg.exe'))
    if not os.path.isfile(ffmpeg_src):
        raise SystemExit('缺少 ffmpeg.exe：' + ffmpeg_src)
    # 支持通过环境变量自定义输出目录与文件名后缀，默认行为保持原样（避免覆盖正在运行的 EXE）
    dist_dir = (os.environ.get('BM_BUILD_OUT_DIR') or '').strip() or os.path.join(HERE, 'dist')
    if not os.path.isabs(dist_dir):
        dist_dir = os.path.abspath(dist_dir)
    os.makedirs(dist_dir, exist_ok=True)
    build_tag = (os.environ.get('BM_BUILD_TAG') or '').strip()
    tag_safe = ''.join(ch if ch.isalnum() or ch in ('-', '_', '.') else '_' for ch in build_tag).strip('._')
    tag_sfx = ('_' + tag_safe) if tag_safe else ''
    work_dir = os.path.join(tempfile.gettempdir(), 'bm_pyinstaller_build' + tag_sfx)
    spec_dir = os.path.join(tempfile.gettempdir(), 'bm_pyinstaller_spec' + tag_sfx)
    os.makedirs(work_dir, exist_ok=True)
    os.makedirs(spec_dir, exist_ok=True)

    hidden = [
        'paths', 'profiles', 'music_detect', 'segno', 'rec', 'cache_media', 'karaoke',
        'wallpaper_live', 'playlog', 'asr', 'asr_sub', 'asr_worker', 'asr_setup', 'cloud_asr', 'comments', 'danmaku', 'interact',
        'search_online', 'dl_pack', 'lyrics', 'phonetics', 'portable_pack', 'hw_detect', 'sr_bench', 'vis_watch', 'rtx_video',
        'song_id', 'smart_lyric',
        'ai_packs', 'perf_tasks', 'ai_pack_ui', 'asr_anchor', 'hw_policy',
        # 主代理收尾：F 的 sr_live.py 就绪后，在此追加 'sr_live' 再统一打包
    ]
    # 本地离线识别模型（483MB）与 faster-whisper/ctranslate2/av/onnxruntime 运行库不再打进 EXE，
    # 改为客户首次使用本地字幕时从网络源按需下载部署到数据目录（见 asr_setup.py）。
    datas = [
        ('player.html', '.'), ('wallpaper_live.html', '.'), ('s2t.json', '.'),
        ('static/player', 'static/player'),
        ('phonetics_cmudict.txt.gz', '.'), ('paths.py', '.'), ('hw_detect.py', '.'),
        ('asr_worker.py', '.'), ('asr_watch.py', '.'), ('asr_sub.py', '.'), ('asr_setup.py', '.'),
        ('asr_anchor.py', '.'), ('hw_policy.py', '.'),
        (ffmpeg_src, '.'),
    ]
    extra_bins = []
    # Shazam 音频指纹核心（.pyd 原生扩展，约 1MB）：打进只读资源目录，识曲开箱即用
    _sc_pkg_dir = os.path.join(HERE, 'runtime_pkgs', 'shazamio_core')
    if os.path.isdir(_sc_pkg_dir):
        datas.append((_sc_pkg_dir, 'shazamio_core'))

    version_file = os.path.join(tempfile.gettempdir(), 'bm_version_info.txt')
    with open(version_file, 'w', encoding='utf-8') as vf:
        vf.write('''VSVersionInfo(
  ffi=FixedFileInfo(filevers=(0, 2, 0, 14), prodvers=(0, 2, 0, 14), mask=0x3f, flags=0x2, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([
      StringTable('080404b0', [
        StringStruct('CompanyName', '弹幕唱K社'),
        StringStruct('FileDescription', '弹幕唱K社播放器（测试版 v0.2.0-beta14）'),
        StringStruct('FileVersion', '0.2.0-beta14'),
        StringStruct('InternalName', 'BiliMusicPlayer'),
        StringStruct('OriginalFilename', '弹幕唱K社播放器_测试版_v0.2.0-beta14.exe'),
        StringStruct('ProductName', '弹幕唱K社播放器'),
        StringStruct('ProductVersion', '0.2.0-beta14')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)''')

    norm_datas = []
    for s, d in datas:
        norm_datas.append((os.path.join(HERE, s) if not os.path.isabs(s) else s, d))
    excludes = ['matplotlib', 'tkinter', 'torch', 'pytest', 'unittest', 'sklearn', 'tensorflow', 'pandas', 'pyarrow', 'transformers', 'scipy', 'IPython',
                'faster_whisper', 'ctranslate2', 'tokenizers', 'onnxruntime', 'av', 'huggingface_hub']
    pathex = [HERE]
    spec_path = os.path.join(spec_dir, 'BiliMusicPlayer_full.spec')
    spec_txt = '''# -*- mode: python ; coding: utf-8 -*-
import sys, os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

base_datas = (list(%(datas)r) + list(collect_data_files('pykakasi')))
extra_bins = list(%(bins)r)
hiddenimports = (list(%(hidden)r)
                 + ['pykakasi', 'jaconv', 'deprecated', 'wrapt', 'pykakasi.kanji', 'pykakasi.kakasi', 'pykakasi.properties'])

_seen_d, datas_out = set(), []
for a, b in base_datas:
    k = (os.path.normcase(os.path.abspath(a)), b)
    if k not in _seen_d:
        _seen_d.add(k); datas_out.append((a, b))
_seen_b, bins_out = set(), []
for a, b in extra_bins:
    k = (os.path.normcase(os.path.abspath(a)), b)
    if k not in _seen_b:
        _seen_b.add(k); bins_out.append((a, b))

a = Analysis(
    [%(apppy)r],
    pathex=%(pathex)r,
    binaries=bins_out,
    datas=datas_out,
    hiddenimports=list(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=%(excl)r,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='BiliMusicPlayer', debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, upx_exclude=[], runtime_tmpdir=None, console=True,
    disable_windowed_traceback=False, argv_emulation=False, target_arch=None,
    codesign_identity=None, entitlements_file=None,
    version=%(verfile)r, icon=[%(icon)r],
)
''' % {
        'datas': norm_datas, 'bins': extra_bins, 'hidden': hidden,
        'apppy': os.path.join(HERE, 'app.py'), 'pathex': pathex, 'excl': excludes,
        'verfile': version_file, 'icon': icon_path,
    }
    with open(spec_path, 'w', encoding='utf-8') as sf:
        sf.write(spec_txt)

    cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
           '--distpath', dist_dir, '--workpath', work_dir, spec_path]
    print('RUN SPEC BUILD:', spec_path, flush=True)
    subprocess.run(cmd, cwd=HERE, check=True)
    built = os.path.join(dist_dir, 'BiliMusicPlayer.exe')
    final = os.path.join(dist_dir, '弹幕唱K社播放器_测试版_v0.2.0-beta14%s.exe' % tag_sfx)
    if os.path.exists(final):
        try:
            os.remove(final)
        except PermissionError:
            stem, ext = os.path.splitext(final)
            n = 2
            while os.path.exists('%s_r%d%s' % (stem, n, ext)):
                n += 1
            final = '%s_r%d%s' % (stem, n, ext)
            print('目标 EXE 正在运行无法覆盖，本次输出改为:', final, flush=True)
    os.replace(built, final)
    print('BUILT:', final, '%.1f MB' % (os.path.getsize(final) / 1048576), flush=True)


if __name__ == '__main__':
    main()
