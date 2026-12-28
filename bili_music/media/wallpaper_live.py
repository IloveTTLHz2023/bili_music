# -*- coding: utf-8 -*-
"""把播放器全屏舞台画面铺到电脑桌面图标下面（Windows 动态桌面壁纸）。

结构：纯 Win32 宿主容器（挂进 Progman/WorkerW 图标层下方，WS_CHILD，无标题栏/边框/缩放/最小化最大化按钮）
  └── Edge 渲染子窗口（?wp=1，铺满宿主，复用播放器真正的全屏舞台）
鼠标穿透：宿主 WM_NCHITTEST 返回 HTTRANSPARENT，宿主与 Edge 均带 WS_EX_TRANSPARENT | WS_EX_NOACTIVATE，
点击直接落到桌面图标层，绝不会激活壁纸到前台；WM_CLOSE / WM_SYSCOMMAND 在非内部关闭时一律忽略。
绝不修改 Windows 原始壁纸文件；关闭后宿主与 Edge 进程全部销毁，桌面恢复原样。
"""
import atexit
import ctypes
import os
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
dwmapi = ctypes.windll.dwmapi
try:
    dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
except Exception:
    pass

LPARAM_T = ctypes.c_ssize_t
WPARAM_T = ctypes.c_size_t
LRESULT_T = ctypes.c_ssize_t
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, LPARAM_T)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT_T, wintypes.HWND, wintypes.UINT, WPARAM_T, LPARAM_T)

# 尽量让本进程按物理像素计算坐标（高分屏 200% 缩放下尺寸才准确）
try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

for _fn, _args, _res in [
    ('FindWindowW', [wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND),
    ('FindWindowExW', [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND),
    ('GetParent', [wintypes.HWND], wintypes.HWND),
    ('GetWindow', [wintypes.HWND, wintypes.UINT], wintypes.HWND),
    ('IsWindow', [wintypes.HWND], wintypes.BOOL),
    ('IsWindowVisible', [wintypes.HWND], wintypes.BOOL),
    ('GetClassNameW', [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
    ('GetWindowTextW', [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
    ('GetWindowRect', [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
    ('GetClientRect', [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
    ('ScreenToClient', [wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
    ('ClientToScreen', [wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
    ('SetParent', [wintypes.HWND, wintypes.HWND], wintypes.HWND),
    ('SetWindowPos', [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
    ('SetWindowLongPtrW', [wintypes.HWND, ctypes.c_int, ctypes.c_longlong], ctypes.c_longlong),
    ('GetWindowLongPtrW', [wintypes.HWND, ctypes.c_int], ctypes.c_longlong),
    ('SendMessageTimeoutW', [wintypes.HWND, wintypes.UINT, WPARAM_T, LPARAM_T, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)], LRESULT_T),
    ('PostMessageW', [wintypes.HWND, wintypes.UINT, WPARAM_T, LPARAM_T], wintypes.BOOL),
    ('PostThreadMessageW', [wintypes.DWORD, wintypes.UINT, WPARAM_T, LPARAM_T], wintypes.BOOL),
    ('ShowWindow', [wintypes.HWND, ctypes.c_int], wintypes.BOOL),
    ('UpdateWindow', [wintypes.HWND], wintypes.BOOL),
    ('DestroyWindow', [wintypes.HWND], wintypes.BOOL),
    ('PostQuitMessage', [ctypes.c_int], None),
    ('DefWindowProcW', [wintypes.HWND, wintypes.UINT, WPARAM_T, LPARAM_T], LRESULT_T),
    ('GetSystemMetrics', [ctypes.c_int], ctypes.c_int),
    ('GetWindowThreadProcessId', [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
    ('CreateWindowExW', [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID], wintypes.HWND),
    ('LoadCursorW', [wintypes.HINSTANCE, wintypes.LPCWSTR], wintypes.HANDLE),
]:
    _f = getattr(user32, _fn)
    _f.argtypes = _args
    _f.restype = _res

user32.EnumWindows.argtypes = [WNDENUMPROC, LPARAM_T]
user32.EnumWindows.restype = wintypes.BOOL
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.restype = wintypes.ATOM if hasattr(wintypes, 'ATOM') else ctypes.c_ushort
user32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.c_void_p]
user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

WIN_TITLE_MARK = '屏保桌面渲染窗'
HOST_CLS = 'BM_LiveWpHostClsV2'

_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_WS_POPUP = 0x80000000
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000
_FRAME_BITS = (_WS_POPUP | _WS_CAPTION | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX
               | _WS_SYSMENU | 0x00800000 | 0x00400000 | 0x20000000 | 0x01000000)
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_APPWINDOW = 0x00040000
_WS_EX_WINDOWEDGE = 0x00000100
_WS_EX_CLIENTEDGE = 0x00000200

_CHILD_STYLE = _WS_CHILD | _WS_VISIBLE
_CHILD_EXSTYLE = _WS_EX_NOACTIVATE | _WS_EX_TRANSPARENT | _WS_EX_TOOLWINDOW

_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_WM_CLOSE = 0x0010
_WM_DESTROY = 0x0002
_WM_QUIT = 0x0012
_WM_NCHITTEST = 0x0084
_WM_MOUSEACTIVATE = 0x0021
_WM_SYSCOMMAND = 0x0112
_WM_SETFOCUS = 0x0007
_HTTRANSPARENT = -1
_MA_NOACTIVATE = 3
_GW_HWNDNEXT = 2
_GW_HWNDPREV = 3
_GW_CHILD = 5


class _WNDCLASS(ctypes.Structure):
    _fields_ = [
        ('style', wintypes.UINT), ('lpfnWndProc', WNDPROC),
        ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
        ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HANDLE),
        ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HANDLE),
        ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR),
    ]


_POINT = wintypes.POINT


class _MSG(ctypes.Structure):
    _fields_ = [('hwnd', wintypes.HWND), ('message', wintypes.UINT),
                ('wParam', wintypes.WPARAM), ('lParam', wintypes.LPARAM),
                ('time', wintypes.DWORD), ('pt', _POINT)]


def _style(hwnd):
    return user32.GetWindowLongPtrW(hwnd, _GWL_STYLE) & 0xFFFFFFFF


def _exstyle(hwnd):
    return user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE) & 0xFFFFFFFF


def _set_style(hwnd, st, ex):
    user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, ctypes.c_longlong(st).value)
    user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ctypes.c_longlong(ex).value)


def _apply_no_frame(hwnd):
    """关闭 DWM 非客户区渲染、圆角和 Win11 边框线，彻底消除窗口边框/缩放边条。"""
    if not hwnd or not dwmapi:
        return
    try:
        for attr, val in (
            (2, ctypes.c_int(1)),                 # DWMWA_NCRENDERING_POLICY = DWMNCRP_DISABLED
            (33, ctypes.c_int(1)),                # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_DONOTROUND
            (34, ctypes.c_uint32(0xFFFFFFFE)),    # DWMWA_BORDER_COLOR = DWMWA_COLOR_NONE
        ):
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), 4)
    except Exception:
        pass


def _style_clean(hwnd, need_transparent=True):
    st = _style(hwnd)
    ex = _exstyle(hwnd)
    # Chromium 子窗会自行改写 WS_EX_NOREDIRECTIONBITMAP 等扩展位；只要父宿主带 WS_EX_TRANSPARENT，整棵子树就点击穿透
    if need_transparent:
        if st != _CHILD_STYLE or not (ex & _WS_EX_TRANSPARENT):
            return False
        if ex & (_WS_EX_APPWINDOW | _WS_EX_WINDOWEDGE | _WS_EX_CLIENTEDGE):
            return False
        return True
    # 渲染子窗只约束无边框子窗口形态，不纠结 Chromium 自己的扩展位
    if not (st & _WS_CHILD) or (st & _FRAME_BITS) or st & 0x20000000:
        return False
    if ex & (_WS_EX_APPWINDOW | _WS_EX_WINDOWEDGE | _WS_EX_CLIENTEDGE):
        return False
    return True


def _cls(hwnd):
    b = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, b, 256)
    return b.value


def _title(hwnd):
    b = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, b, 256)
    return b.value


def _enum_top():
    out = []

    def cb(hwnd, lp):
        out.append(int(hwnd))
        return True
    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def _find_wallpaper_windows():
    return [h for h in _enum_top()
            if _title(h).startswith(WIN_TITLE_MARK) and _cls(h) == 'Chrome_WidgetWin_1']


def _find_edge_for_pid(pid):
    wins = _find_wallpaper_windows()
    if wins:
        return wins[0]
    for h in _enum_top():
        if _cls(h) == 'Chrome_WidgetWin_1' and user32.IsWindowVisible(h):
            p = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == int(pid):
                return h
    return 0


def _find_workerw():
    progman = user32.FindWindowW('Progman', None)
    if progman:
        res = ctypes.c_size_t(0)
        user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0, 1000, ctypes.byref(res))
        user32.SendMessageTimeoutW(progman, 0x052C, 0xD, 1, 0, 1000, ctypes.byref(res))
    shell_top = None
    for h in _enum_top():
        if user32.FindWindowExW(h, None, 'SHELLDLL_DefView', None):
            shell_top = h
            break
    scr_w = user32.GetSystemMetrics(0)
    if shell_top:
        w = user32.GetWindow(shell_top, _GW_HWNDNEXT)
        while w:
            if _cls(w) == 'WorkerW':
                r = wintypes.RECT()
                user32.GetWindowRect(w, ctypes.byref(r))
                if (r.right - r.left) >= scr_w * 0.8:
                    return int(w)
            w = user32.GetWindow(w, _GW_HWNDNEXT)
    if progman:
        return int(progman)
    if shell_top:
        return int(shell_top)
    return 0


def _find_defview():
    progman = user32.FindWindowW('Progman', None)
    if progman:
        dv = user32.FindWindowExW(progman, None, 'SHELLDLL_DefView', None)
        if dv:
            return int(dv)
    for h in _enum_top():
        if _cls(h) in ('Progman', 'WorkerW'):
            dv = user32.FindWindowExW(h, None, 'SHELLDLL_DefView', None)
            if dv:
                return int(dv)
    return 0


def _icons_above_us(parent, hwnd):
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    def_view = _find_defview()
    if def_view and int(user32.GetWindow(hwnd, _GW_HWNDPREV) or 0) == int(def_view):
        return True
    if not parent:
        return False
    cur = int(user32.GetWindow(parent, _GW_CHILD) or 0)
    seen_def = not def_view
    for _ in range(800):
        if not cur:
            break
        if def_view and cur == int(def_view):
            seen_def = True
        elif seen_def:
            r = wintypes.RECT()
            user32.GetWindowRect(cur, ctypes.byref(r))
            full = (r.right - r.left) > 200 and (r.bottom - r.top) > 200
            if cur == int(hwnd):
                return True
            if full and _cls(cur) in ('WorkerW', 'Chrome_WidgetWin_1'):
                return False
        cur = int(user32.GetWindow(cur, _GW_HWNDNEXT) or 0)
    return False


def _edge_path():
    for p in (
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    ):
        if os.path.isfile(p):
            return p
    raise RuntimeError('没找到 Microsoft Edge 浏览器程序，无法开启桌面壁纸')


_proc = None
_hwnd = 0            # Edge 渲染子窗口
_host_hwnd = 0       # Win32 宿主容器
_host_tid = 0
_scope = 'main'
_port = 0
_closing = False
_host_stop = threading.Event()
_host_ready = threading.Event()
_watch_stop = threading.Event()
_host_thread = None
_watch_thread = None
_wndproc_ref = None
_lock = threading.RLock()


def _host_thread_main(scope):
    """纯系统原生 Static 子窗口作为宿主容器：不挂 Python WndProc 回调（杜绝 ctypes 回调原生崩溃），
    靠 WS_EX_TRANSPARENT + WS_EX_NOACTIVATE 让鼠标直接落到桌面图标层、键盘绝不激活。"""
    global _host_hwnd, _host_tid
    hh = 0
    try:
        _host_tid = int(kernel32.GetCurrentThreadId())
        hmod = kernel32.GetModuleHandleW(None)
        parent, x, y, w, h, _ins, _dv = _host_parent_and_rect(scope)
        hh = user32.CreateWindowExW(
            _CHILD_EXSTYLE, 'Static', 'bm_wp_host_static', _CHILD_STYLE,
            int(x), int(y), max(50, int(w)), max(50, int(h)),
            wintypes.HWND(int(parent)) if parent else None, None, hmod, None)
        _host_hwnd = int(hh or 0)
        if _host_hwnd:
            _apply_no_frame(_host_hwnd)
            _set_style(_host_hwnd, _CHILD_STYLE, _CHILD_EXSTYLE)
            user32.ShowWindow(_host_hwnd, 5)
            user32.UpdateWindow(_host_hwnd)
        _host_ready.set()
        msg = wintypes.MSG()
        while True:
            rc = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if rc <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        pass
    finally:
        if hh and user32.IsWindow(hh):
            try:
                user32.DestroyWindow(hh)
            except Exception:
                pass


def _host_parent_and_rect(scope):
    dv = _find_defview()
    workerw = _find_workerw()
    if dv and user32.GetParent(dv):
        parent = int(user32.GetParent(dv))
    else:
        parent = int(workerw or 0)
    if not parent:
        return 0, 0, 0, 0, 0, 0, 0
    if scope == 'all':
        sx, sy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        sw, sh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    else:
        r = wintypes.RECT()
        if dv and user32.GetWindowRect(dv, ctypes.byref(r)) and (r.right - r.left) > 200:
            sx, sy = int(r.left), int(r.top)
            sw, sh = int(r.right - r.left), int(r.bottom - r.top)
        else:
            sx, sy = 0, 0
            sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    pt = _POINT(int(sx), int(sy))
    user32.ScreenToClient(parent, ctypes.byref(pt))
    insert_after = int(dv) if dv and int(user32.GetParent(dv) or 0) == int(parent) else 0
    return parent, int(pt.x), int(pt.y), int(sw), int(sh), insert_after, int(dv or 0)


def _place_all():
    if not _host_hwnd or not user32.IsWindow(_host_hwnd):
        return False
    parent, x, y, w, h, insert_after, dv = _host_parent_and_rect(_scope)
    if not parent or w < 50 or h < 50:
        return False
    if int(user32.GetParent(_host_hwnd) or 0) != int(parent):
        user32.SetParent(_host_hwnd, parent)
    _apply_no_frame(_host_hwnd)
    if _style(_host_hwnd) != _CHILD_STYLE or _exstyle(_host_hwnd) != _CHILD_EXSTYLE:
        _set_style(_host_hwnd, _CHILD_STYLE, _CHILD_EXSTYLE)
    below_ok = _icons_above_us(parent, _host_hwnd)
    flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW | _SWP_FRAMECHANGED
    if below_ok:
        user32.SetWindowPos(_host_hwnd, 0, x, y, w, h, flags | _SWP_NOZORDER)
    else:
        ins = insert_after or 1  # 0 在 SetWindowPos 里代表 HWND_TOP，绝不能误传；找不到图标层时用 HWND_BOTTOM=1
        user32.SetWindowPos(_host_hwnd, ins, x, y, w, h, flags)
    user32.ShowWindow(_host_hwnd, 5)

    if _hwnd and user32.IsWindow(_hwnd):
        if int(user32.GetParent(_hwnd) or 0) != int(_host_hwnd):
            user32.SetParent(_hwnd, _host_hwnd)
        _apply_no_frame(_hwnd)
        if not _style_clean(_hwnd, False):
            st0 = _style(_hwnd)
            ex0 = _exstyle(_hwnd)
            _set_style(_hwnd, (st0 & ~_FRAME_BITS & ~0x20000000) | _WS_CHILD | _WS_VISIBLE,
                       (ex0 | _WS_EX_NOACTIVATE) & ~_WS_EX_APPWINDOW)
        cr = wintypes.RECT()
        user32.GetClientRect(_host_hwnd, ctypes.byref(cr))
        cw, ch = int(cr.right - cr.left) or w, int(cr.bottom - cr.top) or h
        # 按客户区屏幕原点对齐（补偿 Chromium 自带的左右/底部非客户区内边距，确保画面真正 0,0 铺满）
        hpt = wintypes.POINT(0, 0)
        user32.ClientToScreen(_host_hwnd, ctypes.byref(hpt))
        ert = wintypes.RECT()
        user32.GetWindowRect(_hwnd, ctypes.byref(ert))
        ecr = wintypes.RECT()
        user32.GetClientRect(_hwnd, ctypes.byref(ecr))
        ep = wintypes.POINT(0, 0)
        user32.ClientToScreen(_hwnd, ctypes.byref(ep))
        non_w = max(0, (ert.right - ert.left) - (ecr.right - ecr.left))
        non_h = max(0, (ert.bottom - ert.top) - (ecr.bottom - ecr.top))
        cur_wx = int(ert.left - hpt.x)
        cur_wy = int(ert.top - hpt.y)
        dx = int(hpt.x - ep.x)
        dy = int(hpt.y - ep.y)
        user32.SetWindowPos(_hwnd, 0, cur_wx + dx, cur_wy + dy, cw + non_w, ch + non_h,
                           _SWP_NOACTIVATE | _SWP_SHOWWINDOW | _SWP_FRAMECHANGED)
        user32.ShowWindow(_hwnd, 4)  # SW_SHOWNOACTIVATE
    return True


def _watch_loop():
    while not _watch_stop.is_set():
        try:
            if not _host_hwnd or not user32.IsWindow(_host_hwnd):
                break
            par = int(user32.GetParent(_host_hwnd) or 0)
            edge_ok = bool(_hwnd and user32.IsWindow(_hwnd)
                           and int(user32.GetParent(_hwnd) or 0) == int(_host_hwnd)
                           and _style_clean(_hwnd, False))
            if (par not in (int(user32.FindWindowW('Progman', None) or 0),)
                    and _cls(par) not in ('WorkerW', 'Progman')):
                _place_all()
            elif (not edge_ok or _style(_host_hwnd) != _CHILD_STYLE
                  or _exstyle(_host_hwnd) != _CHILD_EXSTYLE
                  or not _icons_above_us(par, _host_hwnd)):
                _place_all()
            else:
                # 即使样式正常也校准一次尺寸，防止 DPI 变化或系统消息改了大小
                cr = wintypes.RECT()
                user32.GetClientRect(_host_hwnd, ctypes.byref(cr))
                cw, ch = int(cr.right - cr.left), int(cr.bottom - cr.top)
                er = wintypes.RECT()
                user32.GetClientRect(_hwnd, ctypes.byref(er))
                if abs((er.right - er.left) - cw) > 2 or abs((er.bottom - er.top) - ch) > 2:
                    _place_all()
        except Exception:
            pass
        _watch_stop.wait(1.0)


def status():
    host_alive = bool(_host_hwnd and user32.IsWindow(_host_hwnd))
    edge_alive = bool(_hwnd and user32.IsWindow(_hwnd))
    ok_below = False
    par = 0
    if host_alive:
        par = int(user32.GetParent(_host_hwnd) or 0)
        ok_below = bool(par and _cls(par) in ('WorkerW', 'Progman')
                        and _icons_above_us(par, _host_hwnd)
                        and _style_clean(_host_hwnd)
                        and user32.IsWindowVisible(_host_hwnd))
    edge_ok = bool(edge_alive and int(user32.GetParent(_hwnd) or 0) == int(_host_hwnd) and _style_clean(_hwnd, False))
    active = bool(host_alive and edge_alive and ok_below and edge_ok)
    return {
        'ok': True,
        'active': active,
        'scope': _scope if active else None,
        'hwnd': int(_host_hwnd) if active else 0,
        'hostHwnd': int(_host_hwnd) if host_alive else 0,
        'edgeHwnd': int(_hwnd) if edge_alive else 0,
        'diag': {
            'hostParentCls': _cls(par) if par else '',
            'hostIconsAbove': _icons_above_us(par, _host_hwnd) if host_alive and par else False,
            'hostStyleClean': _style_clean(_host_hwnd) if host_alive else False,
            'edgeStyleClean': _style_clean(_hwnd, False) if edge_alive else False,
            'hostVisible': bool(host_alive and user32.IsWindowVisible(_host_hwnd)),
            'hostSt': hex(_style(_host_hwnd)) if host_alive else '',
            'edgeSt': hex(_style(_hwnd)) if edge_alive else '',
            'hostEx': hex(_exstyle(_host_hwnd)) if host_alive else '',
            'edgeEx': hex(_exstyle(_hwnd)) if edge_alive else '',
            'edgeParentIsHost': bool(edge_alive and host_alive and int(user32.GetParent(_hwnd) or 0) == int(_host_hwnd)),
        },
    }


def start(port, scope='main'):
    global _proc, _hwnd, _scope, _port, _host_thread, _watch_thread, _closing
    scope = 'all' if scope == 'all' else 'main'
    port = int(port)
    with _lock:
        st = status()
        if st['active'] and _scope == scope and _port == port:
            return {'ok': True, 'active': True, 'already': True}

        stop()
        _closing = False
        _host_stop.clear()
        _watch_stop.clear()
        _host_ready.clear()
        _scope = scope
        _port = port

        _host_thread = threading.Thread(target=_host_thread_main, args=(scope,), name='bm_wp_host', daemon=True)
        _host_thread.start()
        if not _host_ready.wait(5.0) or not _host_hwnd:
            stop()
            return {'ok': False, 'active': False, 'error': '桌面宿主窗口创建失败'}

        edge = _edge_path()
        profile = os.path.join(tempfile.gettempdir(), 'bm_live_wallpaper_profile')
        os.makedirs(profile, exist_ok=True)
        url = 'http://127.0.0.1:%d/?wp=1' % port
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        args = [
            edge,
            '--user-data-dir=' + profile,
            '--no-first-run', '--no-default-browser-check',
            '--disable-background-timer-throttling',
            '--disable-renderer-backgrounding',
            '--disable-backgrounding-occluded-windows',
            '--disable-features=msEdgeSidebarV2',
            '--autoplay-policy=no-user-gesture-required',
            '--noerrdialogs', '--disable-infobars',
            # 先在屏幕外 -32000,-32000 启动，挂进桌面图标层正下方后再移入屏幕：
            # 杜绝启动瞬间顶层 kiosk 窗口闪一下盖住用户屏幕、或抢走当前输入焦点
            '--window-position=-32000,-32000', '--window-size=%d,%d' % (sw, sh),
            '--kiosk', url,
        ]
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, 'STARTF_USESHOWWINDOW', 1)
        si.wShowWindow = 4  # SW_SHOWNOACTIVATE
        _proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 startupinfo=si)

        edge_hwnd = 0
        deadline = time.time() + 35
        while time.time() < deadline:
            edge_hwnd = _find_edge_for_pid(_proc.pid)
            if edge_hwnd:
                break
            time.sleep(0.25)

        if not edge_hwnd or not user32.IsWindow(edge_hwnd):
            stop()
            return {'ok': False, 'active': False, 'error': '首次开启渲染窗口较慢，请再点一次试试'}

        _hwnd = edge_hwnd
        # 立刻藏进桌面图标下方并设为不激活，再轮询等舞台样式稳定
        try:
            _place_all()
            time.sleep(1.0)
            ok_below = False
            for _ in range(8):
                _place_all()
                time.sleep(0.35)
                if status()['active']:
                    ok_below = True
                    break
            if not ok_below:
                last_diag = status().get('diag')
                stop()
                return {'ok': False, 'active': False, 'diag': last_diag,
                        'error': '桌面层级切换未完成，请再点一次试试'}

            _watch_thread = threading.Thread(target=_watch_loop, name='bm_wp_watch', daemon=True)
            _watch_thread.start()
            r = wintypes.RECT()
            user32.GetClientRect(_host_hwnd, ctypes.byref(r))
            return {'ok': True, 'active': True, 'hwnd': int(_host_hwnd), 'edgeHwnd': int(_hwnd),
                    'rect': [0, 0, int(r.right - r.left), int(r.bottom - r.top)],
                    'parentHwnd': int(user32.GetParent(_host_hwnd) or 0), 'iconsAbove': True}
        except Exception as e:
            stop()
            return {'ok': False, 'active': False, 'error': '桌面壁纸排版异常：' + str(e)[:80]}


def stop():
    global _proc, _hwnd, _host_hwnd, _host_thread
    with _lock:
        global _closing
        _closing = True
        _watch_stop.set()
        _host_stop.set()

        wins = _find_wallpaper_windows()
        if _hwnd and _hwnd not in wins and user32.IsWindow(_hwnd):
            wins.append(_hwnd)
        for h in wins:
            user32.PostMessageW(h, _WM_CLOSE, 0, 0)

        need_clean = bool(_hwnd or (_proc is not None and _proc.poll() is None) or wins)
        if need_clean:
            try:
                ps_clean = (
                    "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                    "Where-Object { $_.CommandLine -and $_.CommandLine.Contains('bm_live_wallpaper_profile') -and -not $_.CommandLine.Contains('--type=') } | "
                    "ForEach-Object { & taskkill.exe /PID $_.ProcessId /T /F 2>&1 | Out-Null }"
                )
                subprocess.run(['powershell', '-NoProfile', '-Command', ps_clean],
                               capture_output=True, timeout=10)
            except Exception:
                pass

        # 只给宿主线程发 WM_QUIT，由它在自己线程上下文里 DestroyWindow，绝不跨线程强销窗口
        if _host_tid:
            user32.PostThreadMessageW(_host_tid, _WM_QUIT, 0, 0)
        if _host_thread and _host_thread.is_alive():
            _host_thread.join(timeout=3.0)
            if _host_thread.is_alive() and _host_tid:
                user32.PostThreadMessageW(_host_tid, _WM_QUIT, 0, 0)
                _host_thread.join(timeout=1.5)

        _proc = None
        _hwnd = 0
        _host_hwnd = 0
        _host_thread = None
        _closing = False
        return {'ok': True, 'active': False}


atexit.register(stop)


# 主播放器实时推送的屏保帧状态（跨浏览器配置目录同步用，纯内存）
FRAME = {'ts': 0.0, 'data': {}}
