# -*- coding: utf-8 -*-
"""电脑性能保护 / 性能上限锁（轻量后台采样 + 持久化配置 perf_guard.json）。

设计目标：
- 默认给其它程序保留 30% 性能（即 GPU/CPU 利用率上限 70%），避免显卡/CPU 持续满载导致死机；
- 守护线程仅在 enabled=True 时每 sample_interval_sec（默认 5s）采样一次 GPU/CPU/内存：
  GPU 用 nvidia-smi（存在才用，超时 <=2s，失败标记不可用且 20s 内不重试，绝不阻塞业务）；
  CPU 优先 psutil（当前解释器或项目 runtime_pkgs 同 ABI），否则用 ctypes GetSystemTimes 差分；
  内存优先 psutil，否则 GlobalMemoryStatusEx；
- 带滞回的状态机：连续 2 次超过上限 → hot=True 并节流写一条监控日志；
  连续 2 次低于（上限 - 10%）→ 恢复 hot=False（滞回死区内保持当前状态）；
- 对外接口：
  get_guard_state() -> dict（/api/perf/guard 返回体）
  set_guard_config(enabled=..., reserve_pct=..., sample_interval_sec=..., heavy_task_pause=...) -> dict
  is_load_hot() -> bool（当前是否处于节流态）
  block_reason(gpu_pct=None) -> str（后台重型任务是否应被性能保护挡下及原因，供热门调用）
  所有异常都被吞掉，绝不影响主服务与播放。
"""
import json
import os
import subprocess
import threading
import time

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

CONFIG_FILENAME = 'perf_guard.json'
DEFAULTS = {
    'enabled': True,            # 默认启用性能保护
    'reserve_pct': 30,          # 给其它程序保留约 30% 性能，对应 GPU/CPU 上限 70%
    'sample_interval_sec': 5,   # 采样间隔（秒），范围 2~60
    'heavy_task_pause': True,   # 负载高时暂停/排队后台 GPU 字幕、识曲、消音等重型任务
}
RESERVE_MIN, RESERVE_MAX = 0, 50
INTERVAL_MIN, INTERVAL_MAX = 2, 60
HOT_CONSECUTIVE = 2             # 连续超阈值次数 → 进入节流 hot
RECOVER_CONSECUTIVE = 2         # 连续低于（上限 - 10%）次数 → 恢复
HYSTERESIS_UNDER_MARGIN = 10.0  # 恢复滞回宽度（百分点）

_LOCK = threading.RLock()
_WAKE = threading.Event()
_STOP = threading.Event()
_THREAD = None


# ---------------------------------------------------------------------------
# 配置文件读写
# ---------------------------------------------------------------------------
def config_path():
    """配置文件绝对路径：优先环境变量 BM_PERF_GUARD_DIR（便于测试隔离），否则数据根目录。"""
    d = (os.environ.get('BM_PERF_GUARD_DIR') or '').strip()
    if d:
        return os.path.join(os.path.abspath(d), CONFIG_FILENAME)
    try:
        import paths as _paths
        return os.path.join(_paths.root_dir(), CONFIG_FILENAME)
    except Exception:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), CONFIG_FILENAME)


def _coerce_bool(v, name):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ('1', 'true', 'yes', 'on'):
            return True
        if s in ('0', 'false', 'no', 'off'):
            return False
    raise ValueError('%s 必须是布尔值（true/false）' % name)


def _coerce_reserve(v):
    if isinstance(v, bool):
        raise ValueError('reserve_pct 必须是 0~50 的数字（表示给其它程序保留的性能百分比）')
    try:
        f = float(str(v).strip())
    except Exception:
        raise ValueError('reserve_pct 必须是 0~50 的数字（表示给其它程序保留的性能百分比）')
    if f != f or f in (float('inf'), float('-inf')):
        raise ValueError('reserve_pct 必须是 0~50 的数字（表示给其它程序保留的性能百分比）')
    if f < RESERVE_MIN or f > RESERVE_MAX:
        raise ValueError('reserve_pct 需在 %d~%d 之间（表示给其它程序保留的性能百分比）' % (RESERVE_MIN, RESERVE_MAX))
    return int(round(f)) if abs(f - round(f)) < 1e-9 else round(f, 1)


def _coerce_interval(v):
    if isinstance(v, bool):
        raise ValueError('sample_interval_sec 必须是 %d~%d 的数字（秒）' % (INTERVAL_MIN, INTERVAL_MAX))
    try:
        f = float(str(v).strip())
    except Exception:
        raise ValueError('sample_interval_sec 必须是 %d~%d 的数字（秒）' % (INTERVAL_MIN, INTERVAL_MAX))
    if f != f or f in (float('inf'), float('-inf')):
        raise ValueError('sample_interval_sec 必须是 %d~%d 的数字（秒）' % (INTERVAL_MIN, INTERVAL_MAX))
    if f < INTERVAL_MIN or f > INTERVAL_MAX:
        raise ValueError('sample_interval_sec 需在 %d~%d 之间（秒）' % (INTERVAL_MIN, INTERVAL_MAX))
    return int(round(f)) if abs(f - round(f)) < 1e-9 else round(f, 1)


def _safe_interval(cfg):
    try:
        v = float((cfg or {}).get('sample_interval_sec', DEFAULTS['sample_interval_sec']))
        if v != v:
            raise ValueError
        return max(float(INTERVAL_MIN), min(float(INTERVAL_MAX), v))
    except Exception:
        return float(DEFAULTS['sample_interval_sec'])


def _load_cfg():
    """从磁盘读取配置；文件不存在/损坏/字段非法时逐项回落默认值，绝不抛异常。"""
    cfg = dict(DEFAULTS)
    try:
        p = config_path()
        if not os.path.isfile(p):
            return cfg
        with open(p, 'r', encoding='utf-8') as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return cfg
        if 'enabled' in raw:
            try:
                cfg['enabled'] = _coerce_bool(raw['enabled'], 'enabled')
            except Exception:
                pass
        if 'reserve_pct' in raw:
            try:
                cfg['reserve_pct'] = _coerce_reserve(raw['reserve_pct'])
            except Exception:
                pass
        if 'sample_interval_sec' in raw:
            try:
                cfg['sample_interval_sec'] = _coerce_interval(raw['sample_interval_sec'])
            except Exception:
                pass
        if 'heavy_task_pause' in raw:
            try:
                cfg['heavy_task_pause'] = _coerce_bool(raw['heavy_task_pause'], 'heavy_task_pause')
            except Exception:
                pass
    except Exception:
        pass
    return cfg


def _save_cfg_locked(cfg):
    """原子写入配置文件（先写临时文件再 os.replace）；失败不抛异常。"""
    try:
        p = config_path()
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = p + '.tmp.%d' % os.getpid()
        data = {
            'enabled': bool(cfg.get('enabled', True)),
            'reserve_pct': cfg.get('reserve_pct', DEFAULTS['reserve_pct']),
            'sample_interval_sec': cfg.get('sample_interval_sec', DEFAULTS['sample_interval_sec']),
            'heavy_task_pause': bool(cfg.get('heavy_task_pause', True)),
        }
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 状态（受 _LOCK 保护）
# ---------------------------------------------------------------------------
_CFG = _load_cfg()
_ST = {
    'gpu_pct': None,
    'cpu_pct': None,
    'mem_pct': None,
    'gpu_available': False,
    'hot': False,
    'state': 'normal' if _CFG.get('enabled', True) else 'disabled',
    'over_count': 0,
    'under_count': 0,
    'updated_at': 0.0,
    'samples': 0,
    'hot_count': 0,
    'recover_count': 0,
}

HYSTERESIS_MARGIN = HYSTERESIS_UNDER_MARGIN  # 兼容别名


def _clamp_pct(v):
    if v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if f != f or f in (float('inf'), float('-inf')):
        return None
    return round(max(0.0, min(100.0, f)), 1)


def _snapshot_locked():
    cfg = _CFG
    st = _ST
    enabled = bool(cfg.get('enabled', True))
    try:
        reserve = float(cfg.get('reserve_pct', DEFAULTS['reserve_pct']))
    except Exception:
        reserve = float(DEFAULTS['reserve_pct'])
    reserve = max(0.0, min(50.0, reserve))
    max_pct = round(100.0 - reserve, 1)
    hot = bool(st.get('hot')) if enabled else False
    state = str(st.get('state') or '')
    if not enabled:
        state = 'disabled'
    elif state == 'disabled':
        state = 'normal'
    if state not in ('disabled', 'normal', 'warn', 'hot'):
        state = 'hot' if hot else 'normal'
    if hot and enabled:
        state = 'hot'
    return {
        'ok': True,
        'enabled': enabled,
        'reserve_pct': int(reserve) if float(reserve).is_integer() else reserve,
        'max_pct': int(max_pct) if float(max_pct).is_integer() else max_pct,
        'gpu_pct': st.get('gpu_pct'),
        'cpu_pct': st.get('cpu_pct'),
        'mem_pct': st.get('mem_pct'),
        'hot': hot,
        'state': state,
        'updated_at': float(st.get('updated_at') or 0.0),
        'gpu_available': bool(st.get('gpu_available')),
        'heavy_task_pause': bool(cfg.get('heavy_task_pause', True)),
        'sample_interval_sec': cfg.get('sample_interval_sec', DEFAULTS['sample_interval_sec']),
        'over_count': int(st.get('over_count') or 0),
        'under_count': int(st.get('under_count') or 0),
    }


def get_guard_state():
    """返回只读状态快照（纯内存读取，不阻塞、不触发采样）。"""
    with _LOCK:
        return _snapshot_locked()


def is_load_hot():
    """当前是否处于性能保护节流态（启用且连续超阈值触发 hot）；供后台闸门快速判断。"""
    try:
        with _LOCK:
            if not bool(_CFG.get('enabled', True)):
                return False
            return bool(_ST.get('hot'))
    except Exception:
        return False


def block_reason(gpu_pct=None):
    """后台 GPU 重型任务是否应被性能保护挡下：挡下返回中文原因，否则返回 ''。

    规则（仅 enabled 且 heavy_task_pause 时生效）：
    - 已进入节流态 hot → 挡下；
    - 显卡利用率（本次实时值或 3 个采样周期内缓存值）超过保护上限 max_pct → 挡下。
    纯内存读取（可选传入实时 gpu_pct），绝不阻塞。
    """
    try:
        with _LOCK:
            if not bool(_CFG.get('enabled', True)):
                return ''
            if not bool(_CFG.get('heavy_task_pause', True)):
                return ''
            try:
                reserve = float(_CFG.get('reserve_pct', DEFAULTS['reserve_pct']))
            except Exception:
                reserve = float(DEFAULTS['reserve_pct'])
            reserve = max(0.0, min(50.0, reserve))
            max_pct = round(100.0 - reserve, 1)
            st = _ST
            g_now = None
            if gpu_pct is not None:
                try:
                    g_now = float(gpu_pct)
                    if g_now != g_now:
                        g_now = None
                except Exception:
                    g_now = None
            g_s = st.get('gpu_pct')
            fresh = (time.time() - float(st.get('updated_at') or 0.0)) <= max(
                15.0, _safe_interval(_CFG) * 3.0)
            cands = []
            if g_now is not None:
                cands.append(g_now)
            if fresh and g_s is not None:
                try:
                    cands.append(float(g_s))
                except Exception:
                    pass
            if bool(st.get('hot')):
                return '性能保护已节流（为其它程序保留 %s%% 性能，GPU/CPU 上限 %s%%；当前 GPU=%s%% CPU=%s%%）' % (
                    _fmt_num(reserve), _fmt_num(max_pct),
                    _fmt_num(st.get('gpu_pct')), _fmt_num(st.get('cpu_pct')))
            if cands and max(cands) > max_pct:
                return '显卡利用率 %s%% 超过性能保护上限 %s%%（为其它程序保留 %s%% 性能）' % (
                    _fmt_num(max(cands)), _fmt_num(max_pct), _fmt_num(reserve))
            return ''
    except Exception:
        return ''


def _fmt_num(v):
    if v is None:
        return '-'
    try:
        f = float(v)
        return '%d' % int(round(f)) if abs(f - round(f)) < 1e-9 else ('%.1f' % f)
    except Exception:
        return '-'


def _log_transition(evt, snap):
    """节流写一条监控日志（只写原因，绝不阻塞；moni_log 不可用时静默跳过）。"""
    try:
        import moni_log as _ml
        if evt == 'hot':
            _ml.log_throttled(
                'sys', '性能保护已节流', 'perf_guard_hot', min_interval=30.0,
                detail='连续 %d 次超过上限 %s%%（为其它程序保留 %s%% 性能）；当前 GPU=%s%% CPU=%s%% 内存=%s%%；后台 GPU 字幕/识曲/消音任务自动排队暂缓' % (
                    HOT_CONSECUTIVE, _fmt_num(snap.get('max_pct')), _fmt_num(snap.get('reserve_pct')),
                    _fmt_num(snap.get('gpu_pct')), _fmt_num(snap.get('cpu_pct')), _fmt_num(snap.get('mem_pct'))),
                status='info')
        elif evt == 'recover':
            _ml.log_throttled(
                'sys', '性能保护已恢复', 'perf_guard_recover', min_interval=30.0,
                detail='连续 %d 次回落到上限-%.0f%% 以下，解除节流并恢复后台任务放行；当前 GPU=%s%% CPU=%s%%' % (
                    RECOVER_CONSECUTIVE, HYSTERESIS_UNDER_MARGIN,
                    _fmt_num(snap.get('gpu_pct')), _fmt_num(snap.get('cpu_pct'))),
                status='info')
    except Exception:
        pass


def feed_sample(gpu_pct, cpu_pct, mem_pct=None, gpu_available=None, now=None):
    """把一次采样送入带滞回的状态机（线程安全；后台线程与离线单测共用）。返回最新状态快照。

    - 连续 HOT_CONSECUTIVE(2) 次任一指标 > 上限 → hot=True（记录节流日志）；
    - 连续 RECOVER_CONSECUTIVE(2) 次所有可用指标 < 上限 - 10 → hot=False（记录恢复日志）；
    - 处于死区（上限-10 ~ 上限之间）时保持当前 hot 状态并清零连续计数。
    """
    g = _clamp_pct(gpu_pct)
    c = _clamp_pct(cpu_pct)
    m = _clamp_pct(mem_pct)
    try:
        now_v = float(now) if now is not None else time.time()
    except Exception:
        now_v = time.time()
    if gpu_available is None:
        gpu_available = g is not None
    transition = ''
    with _LOCK:
        cfg = _CFG
        st = _ST
        st['gpu_pct'] = g
        st['cpu_pct'] = c
        st['mem_pct'] = m
        st['gpu_available'] = bool(gpu_available)
        st['updated_at'] = now_v
        st['samples'] = int(st.get('samples') or 0) + 1
        if not bool(cfg.get('enabled', True)):
            st['hot'] = False
            st['over_count'] = 0
            st['under_count'] = 0
            st['state'] = 'disabled'
        else:
            max_pct = 100.0 - float(cfg.get('reserve_pct', DEFAULTS['reserve_pct']) or 0.0)
            vals = [v for v in (g, c) if v is not None]
            if not vals:
                st['state'] = 'hot' if st.get('hot') else 'normal'
            else:
                is_over = any(v > max_pct for v in vals)
                is_under = all(v < (max_pct - HYSTERESIS_UNDER_MARGIN) for v in vals)
                if is_over:
                    st['over_count'] = int(st.get('over_count') or 0) + 1
                    st['under_count'] = 0
                    if (not st.get('hot')) and st['over_count'] >= HOT_CONSECUTIVE:
                        st['hot'] = True
                        st['hot_count'] = int(st.get('hot_count') or 0) + 1
                        transition = 'hot'
                elif is_under:
                    st['under_count'] = int(st.get('under_count') or 0) + 1
                    st['over_count'] = 0
                    if st.get('hot') and st['under_count'] >= RECOVER_CONSECUTIVE:
                        st['hot'] = False
                        st['recover_count'] = int(st.get('recover_count') or 0) + 1
                        transition = 'recover'
                else:
                    # 滞回死区：保持当前 hot 状态，但清零连续计数，避免缓慢累积误触发/误恢复
                    st['over_count'] = 0
                    st['under_count'] = 0
                st['state'] = 'hot' if st.get('hot') else ('warn' if is_over else 'normal')
        snap = _snapshot_locked()
    if transition:
        _log_transition(transition, snap)
    return snap


def set_guard_config(enabled=None, reserve_pct=None, sample_interval_sec=None, heavy_task_pause=None, **extra):
    """校验并持久化性能保护配置（只更新传入项；非法值抛 ValueError），返回最新状态快照。

    说明：不改变播放模式 / 字幕自动生成开关，只影响性能保护自身与后台重型任务放行策略。
    """
    # 兼容直接传 dict：set_guard_config({'reserve_pct': 20})
    if isinstance(enabled, dict):
        d = dict(enabled)
        enabled = d.pop('enabled', None)
        if reserve_pct is None:
            reserve_pct = d.pop('reserve_pct', None)
        if sample_interval_sec is None:
            sample_interval_sec = d.pop('sample_interval_sec', None)
        if heavy_task_pause is None:
            heavy_task_pause = d.pop('heavy_task_pause', None)
    new = {}
    if enabled is not None:
        new['enabled'] = _coerce_bool(enabled, 'enabled')
    if reserve_pct is not None:
        new['reserve_pct'] = _coerce_reserve(reserve_pct)
    if sample_interval_sec is not None:
        new['sample_interval_sec'] = _coerce_interval(sample_interval_sec)
    if heavy_task_pause is not None:
        new['heavy_task_pause'] = _coerce_bool(heavy_task_pause, 'heavy_task_pause')

    with _LOCK:
        was_enabled = bool(_CFG.get('enabled', True))
        cfg = dict(DEFAULTS)
        cfg.update(_CFG)
        cfg.update(new)
        now_enabled = bool(cfg.get('enabled', True))
        st = _ST
        if not now_enabled:
            st.update({'hot': False, 'over_count': 0, 'under_count': 0, 'state': 'disabled'})
        elif not was_enabled:
            st.update({'hot': False, 'over_count': 0, 'under_count': 0, 'state': 'normal'})
        elif 'reserve_pct' in new:
            # 阈值变化：清零滞回计数，按新上限重新累积（已节流则保持到连续回落再恢复）
            st['over_count'] = 0
            st['under_count'] = 0
            st['state'] = 'hot' if st.get('hot') else 'normal'
        _CFG.clear()
        _CFG.update(cfg)
        _save_cfg_locked(cfg)
        snap = _snapshot_locked()
    _WAKE.set()
    if cfg.get('enabled', True):
        try:
            ensure_started()
        except Exception:
            pass
    return snap


# ---------------------------------------------------------------------------
# 轻量采样：GPU(nvidia-smi 超时<=2s) / CPU(psutil 优先，否则 GetSystemTimes) / 内存
# ---------------------------------------------------------------------------
_SMI = {'exe': None, 'checked': False, 'retry_after': 0.0}
_PS = {'tried': False, 'mod': None, 'primed': False}
_CPU = {'init': False, 'idle': 0, 'total': 0, 'last_pct': None}


def _sim_no_gpu():
    try:
        return (os.environ.get('BM_SIM_NO_GPU') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    except Exception:
        return False


def _find_nvidia_smi():
    now = time.time()
    if _SMI['checked']:
        if _SMI['exe']:
            return _SMI['exe']
        if now < float(_SMI.get('retry_after') or 0.0):
            return ''
    exe = ''
    try:
        import shutil
        cands = [
            shutil.which('nvidia-smi'),
            os.path.join(os.environ.get('ProgramFiles') or r'C:\Program Files',
                         'NVIDIA Corporation', 'NVSMI', 'nvidia-smi.exe'),
            os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'System32', 'nvidia-smi.exe'),
        ]
        for c in cands:
            try:
                if c and os.path.isfile(c):
                    exe = c
                    break
            except Exception:
                continue
    except Exception:
        exe = ''
    _SMI['exe'] = exe
    _SMI['checked'] = True
    _SMI['retry_after'] = 0.0 if exe else (now + 60.0)
    return exe


def _sample_gpu_pct():
    """返回 (gpu_pct or None, gpu_available)。nvidia-smi 不存在/超时/失败时快速返回不可用，绝不阻塞。"""
    if _sim_no_gpu():
        return None, False
    exe = _find_nvidia_smi()
    if not exe:
        return None, False
    now = time.time()
    if now < float(_SMI.get('retry_after') or 0.0):
        return None, False
    try:
        r = subprocess.run(
            [exe, '--query-gpu=utilization.gpu', '--format=csv,noheader,nounits'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=2, creationflags=NO_WIN,
        )
        if r.returncode != 0 or not r.stdout:
            _SMI['retry_after'] = now + 20.0
            return None, False
        vals = []
        for ln in r.stdout.decode('utf-8', 'replace').splitlines():
            t = (ln.strip().split(',')[0].strip() if ln.strip() else '')
            if not t:
                continue
            try:
                v = float(t)
                if v == v:
                    vals.append(max(0.0, min(100.0, v)))
            except Exception:
                continue
        if not vals:
            _SMI['retry_after'] = now + 20.0
            return None, False
        _SMI['retry_after'] = 0.0
        return round(max(vals), 1), True
    except Exception:
        _SMI['retry_after'] = now + 20.0
        return None, False


def _get_psutil():
    if _PS['tried']:
        return _PS['mod']
    _PS['tried'] = True
    try:
        import sys
        d = os.path.dirname(os.path.abspath(__file__))
        cands = [os.path.join(d, 'runtime_pkgs')]
        try:
            import paths as _paths
            cands.insert(0, os.path.join(_paths.dir('asr'), 'runtime_pkgs'))
        except Exception:
            pass
        for pkgs in cands:
            try:
                if pkgs and os.path.isdir(os.path.join(pkgs, 'psutil')) and pkgs not in sys.path:
                    sys.path.append(pkgs)
            except Exception:
                pass
        import psutil as _pmod
        try:
            _pmod.cpu_percent(interval=None)
        except Exception:
            pass
        _PS['mod'] = _pmod
    except Exception:
        _PS['mod'] = None
    return _PS['mod']


def _win_cpu_pct():
    """Windows GetSystemTimes 差分计算 CPU 利用率（psutil 不可用时回退）。"""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetSystemTimes.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)] * 3
        k32.GetSystemTimes.restype = ctypes.c_int

        def _snap():
            idle = ctypes.c_ulonglong(0)
            kernel = ctypes.c_ulonglong(0)
            user = ctypes.c_ulonglong(0)
            if not k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            return (int(idle.value), int(kernel.value) + int(user.value))

        cur = _snap()
        if cur is None:
            return None
        if not _CPU['init']:
            _CPU.update({'init': True, 'idle': cur[0], 'total': cur[1]})
            # 首次采样短睡眠 0.12s 取差分，避免返回 None
            time.sleep(0.12)
            cur2 = _snap()
            if cur2 is None:
                return None
            cur = cur2
        d_idle = cur[0] - int(_CPU['idle'])
        d_tot = cur[1] - int(_CPU['total'])
        _CPU['idle'] = cur[0]
        _CPU['total'] = cur[1]
        if d_tot <= 0:
            return _CPU.get('last_pct')
        pct = max(0.0, min(100.0, (d_tot - d_idle) * 100.0 / d_tot))
        _CPU['last_pct'] = round(pct, 1)
        return _CPU['last_pct']
    except Exception:
        return None


def _sample_cpu_pct():
    p = _get_psutil()
    if p is not None:
        try:
            if not _PS['primed']:
                _PS['primed'] = True
                time.sleep(0.12)
            return _clamp_pct(float(p.cpu_percent(interval=None)))
        except Exception:
            pass
    return _clamp_pct(_win_cpu_pct())


def _sample_mem_pct():
    p = _get_psutil()
    if p is not None:
        try:
            return _clamp_pct(float(p.virtual_memory().percent))
        except Exception:
            pass
    if os.name != 'nt':
        return None
    try:
        import ctypes

        class _MEMSTATUS(ctypes.Structure):
            _fields_ = [
                ('dwLength', ctypes.c_ulong),
                ('dwMemoryLoad', ctypes.c_ulong),
                ('ullTotalPhys', ctypes.c_ulonglong),
                ('ullAvailPhys', ctypes.c_ulonglong),
                ('ullTotalPageFile', ctypes.c_ulonglong),
                ('ullAvailPageFile', ctypes.c_ulonglong),
                ('ullTotalVirtual', ctypes.c_ulonglong),
                ('ullAvailVirtual', ctypes.c_ulonglong),
                ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
            ]

        m = _MEMSTATUS()
        m.dwLength = ctypes.sizeof(_MEMSTATUS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) and m.ullTotalPhys > 0:
            return round((m.ullTotalPhys - m.ullAvailPhys) * 100.0 / m.ullTotalPhys, 1)
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# 后台守护采样线程（仅 enabled 时每 sample_interval_sec 采样一次）
# ---------------------------------------------------------------------------
def _loop():
    while not _STOP.is_set():
        interval = float(DEFAULTS['sample_interval_sec'])
        try:
            with _LOCK:
                cfg = dict(_CFG)
                enabled = bool(cfg.get('enabled', True))
                interval = _safe_interval(cfg)
            if enabled:
                gpu, gpu_av = _sample_gpu_pct()
                cpu = _sample_cpu_pct()
                mem = _sample_mem_pct()
                feed_sample(gpu, cpu, mem, gpu_available=gpu_av)
            else:
                with _LOCK:
                    _ST.update({'hot': False, 'over_count': 0, 'under_count': 0, 'state': 'disabled'})
        except Exception:
            pass
        _WAKE.wait(interval)
        _WAKE.clear()


def ensure_started():
    """懒启动守护采样线程（幂等；已存活则直接返回）。"""
    global _THREAD
    with _LOCK:
        try:
            if _THREAD is not None and _THREAD.is_alive():
                return _THREAD
        except Exception:
            pass
        _STOP.clear()
        t = threading.Thread(target=_loop, name='bm-perf-guard', daemon=True)
        _THREAD = t
    try:
        t.start()
    except Exception:
        pass
    return t


def stop_monitor(timeout=1.5):
    """停止后台采样线程（供离线单测清理；主服务不需要调用）。"""
    global _THREAD
    _STOP.set()
    _WAKE.set()
    t = _THREAD
    if t is not None:
        try:
            t.join(timeout=timeout)
        except Exception:
            pass
    _THREAD = None
