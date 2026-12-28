# -*- coding: utf-8 -*-
"""Win32 前景遮挡检测：判断桌面壁纸与主播放器窗口是否被其它不透明窗口完全挡住。

只读 Win32 窗口属性，无子进程、无黑框、不置顶、不改任何窗口状态。
排除：隐藏/最小化窗口、其他虚拟桌面被 cloak 的窗口、工具窗、任务栏/桌面外壳、半透明分层窗口。
"""
import ctypes
import threading
import time
from ctypes import wintypes

_u32 = ctypes.windll.user32
_dwm = ctypes.windll.dwmapi

# 物理像素坐标，与壁纸/主界面客户区一致
try:
    _u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

_WNDENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.c_ssize_t)
_u32.EnumWindows.argtypes = [_WNDENUM, ctypes.c_ssize_t]
_u32.EnumWindows.restype = wintypes.BOOL
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsWindowVisible.restype = wintypes.BOOL
_u32.IsIconic.argtypes = [wintypes.HWND]
_u32.IsIconic.restype = wintypes.BOOL
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.GetWindowRect.restype = wintypes.BOOL
_u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.GetWindowLongW.restype = ctypes.c_long
_u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetClassNameW.restype = ctypes.c_int
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowTextW.restype = ctypes.c_int
_u32.GetLayeredWindowAttributes.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(wintypes.BYTE), ctypes.c_void_p]
_u32.GetLayeredWindowAttributes.restype = wintypes.BOOL
_u32.GetSystemMetrics.argtypes = [ctypes.c_int]
_u32.GetSystemMetrics.restype = ctypes.c_int
_dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
_dwm.DwmGetWindowAttribute.restype = ctypes.c_long

_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_LAYERED = 0x00080000
_DWMWA_CLOAKED = 14
_DWMWA_EXTENDED_FRAME_BOUNDS = 9

_SKIP_CLASS = {'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'ForegroundStaging',
               'NotifyIconOverflowWindow', 'WindowsDashboardWindow'}

_LOCK = threading.RLock()
_CACHE = {'ts': 0.0, 'data': None}


def _win_info(hwnd, z_idx):
    if not _u32.IsWindowVisible(hwnd) or _u32.IsIconic(hwnd):
        return None
    r = wintypes.RECT()
    # 使用 DWM 实际可见边框（去掉四周透明隐形拉伸边框）
    hr = _dwm.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), 16)
    if hr != 0:
        if not _u32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    x0, y0, x1, y1 = int(r.left), int(r.top), int(r.right), int(r.bottom)
    w, h = x1 - x0, y1 - y0
    if w < 60 or h < 60:
        return None
    # 不在屏幕范围内的离屏窗口（含测试移出屏幕的窗口）跳过
    sw, sh = _u32.GetSystemMetrics(0), _u32.GetSystemMetrics(1)
    if x1 <= 0 or y1 <= 0 or x0 >= sw or y0 >= sh:
        return None

    # 被系统 cloak 的窗口（在其他虚拟桌面/后台 UWP）视为不在前台
    cloaked = wintypes.DWORD(0)
    try:
        _dwm.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return None
    except Exception:
        pass

    cls_buf = ctypes.create_unicode_buffer(128)
    _u32.GetClassNameW(hwnd, cls_buf, 128)
    cls = cls_buf.value or ''
    if cls in _SKIP_CLASS or cls.startswith('Windows.UI.Core.CoreWindow'):
        # CoreWindow 有很多系统覆盖层，保守排除掉不属于浏览器的主窗口分类
        if cls in _SKIP_CLASS:
            return None

    ex = int(_u32.GetWindowLongW(hwnd, _GWL_EXSTYLE) or 0)
    # 穿透型小挂件/HUD 覆盖层不算完全遮挡（NOACTIVATE + TRANSPARENT 且非普通应用大窗口）
    if (ex & _WS_EX_TOOLWINDOW) and not (w >= sw * 0.85 and h >= sh * 0.85):
        return None
    if (ex & _WS_EX_TRANSPARENT) and (ex & _WS_EX_NOACTIVATE):
        return None

    # 半透明分层窗口：用户明确要求“没有半透明效果”才算完全挡住
    if ex & _WS_EX_LAYERED:
        alpha = wintypes.BYTE(255)
        ok = _u32.GetLayeredWindowAttributes(hwnd, None, ctypes.byref(alpha), None)
        if ok and alpha.value < 245:
            return None

    tbuf = ctypes.create_unicode_buffer(256)
    _u32.GetWindowTextW(hwnd, tbuf, 256)
    title = tbuf.value or ''
    # 排除我们自己的壁纸宿主窗口标题（壁纸宿主是子窗口本就不在顶层枚举里，双保险）
    if title == 'bm_wp_host_static' or title.startswith('屏保桌面渲染窗'):
        return None

    is_browser_player = ('Chrome_WidgetWin_1' in cls and ('弹幕唱K社' in title or 'B站音乐' in title or '播放器' in title))
    return {'rect': (x0, y0, x1, y1), 'z': z_idx, 'title': title[:60], 'cls': cls, 'is_player': is_browser_player}


def _collect_blockers():
    wins = []
    counter = [0]

    def cb(hwnd, _):
        z = counter[0]
        counter[0] += 1
        try:
            info = _win_info(hwnd, z)
            if info:
                wins.append(info)
        except Exception:
            pass
        return True

    _u32.EnumWindows(_WNDENUM(cb), 0)
    return wins


def uncovered_ratio(target, blockers):
    """target=(x0,y0,x1,y1)，统计未被 blockers 覆盖的面积占比（32x18 采样网格）"""
    tx0, ty0, tx1, ty1 = target
    tw, th = tx1 - tx0, ty1 - ty0
    if tw <= 0 or th <= 0:
        return 0.0
    rects = [b['rect'] for b in blockers]
    if not rects:
        return 1.0
    nx, ny = 32, 18
    covered = 0
    for iy in range(ny):
        py = ty0 + (iy + 0.5) * th / ny
        for ix in range(nx):
            px = tx0 + (ix + 0.5) * tw / nx
            hit = False
            for bx0, by0, bx1, by1 in rects:
                if bx0 <= px <= bx1 and by0 <= py <= by1:
                    hit = True
                    break
            if hit:
                covered += 1
    return max(0.0, 1.0 - covered / float(nx * ny))


def _compute():
    wins = _collect_blockers()
    sw, sh = _u32.GetSystemMetrics(0), _u32.GetSystemMetrics(1)
    # 桌面壁纸：所有普通顶层不透明窗口都在壁纸上层，谁挡住都算
    wp_uncov = uncovered_ratio((0, 0, sw, sh), wins)
    wp_vis = wp_uncov > 0.15

    # 主播放器窗口：只被 Z 序在它上面的窗口遮挡才算被挡
    main_cands = [w for w in wins if w['is_player']]
    main_uncov = None
    main_vis = None
    if main_cands:
        # 取面积最大的播放器窗口
        mw = max(main_cands, key=lambda w: (w['rect'][2] - w['rect'][0]) * (w['rect'][3] - w['rect'][1]))
        above = [w for w in wins if w['z'] < mw['z']]
        main_uncov = uncovered_ratio(mw['rect'], above)
        main_vis = main_uncov > 0.25

    return {
        'ok': True, 'ts': round(time.time(), 3),
        'wp_visible': wp_vis, 'wp_uncovered': round(wp_uncov, 3),
        'main_visible': main_vis, 'main_uncovered': (round(main_uncov, 3) if main_uncov is not None else None),
    }


def get_visibility():
    now = time.time()
    with _LOCK:
        if _CACHE['data'] and now - _CACHE['ts'] < 0.8:
            return _CACHE['data']
        try:
            data = _compute()
        except Exception as e:
            data = {'ok': False, 'error': str(e)[:100], 'wp_visible': True, 'main_visible': True}
        _CACHE.update(ts=now, data=data)
        return data
