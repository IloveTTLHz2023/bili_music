# -*- coding: utf-8 -*-
"""media_tier_policy.py —— 非 LLM 高耗媒体模型（语音识别 ASR / 人声分离）统一梯度预算与全自动策略。

设计目标（2026-12-27 Qoder Task G）：
1. 用户只需选一个性能预算档（auto / eco / balanced / quality），无需手动挑选模型、设备或线程数。
2. 默认 auto 按本机硬件（是否有 CUDA、空闲显存、CPU 核数、内存）自动挑选当前条件下最合适的强度与消耗：
   - ASR：Small / Medium / Large-v3-Turbo × CPU int8 / GPU float16 × beam_size × 线程数。
   - 人声分离：关闭 / GPU MDX / GPU BS-RoFormer / CPU MDX，按需自动触发，不每首强跑。
3. 缓存一致性：所有识别缓存按实际生效的 model_sig（模型目录+mtime+设备+精度+beam）隔离，
   分离人声辅助识别结果单独存 `.sep_asr.json`（含模型签名与来源标记），绝不污染混音 ASR 缓存。
4. 严格隔离 KTV：不读写 KTV 的 inst_pro_* / inst_ai_* 缓存与 sep_active.json，不修改 karaoke.py；
   分离权重仅从磁盘只读加载，分离中间产物与缓存全部放在 lyrics/_sep_cache/ 与临时目录。
5. 安全约束：
   - 绝不 import vocal_separator_pro（其模块顶层会设置 CUDA_VISIBLE_DEVICES=-1 污染主进程），
     分离统一走独立子进程 bm_sep_runner.py（sep_env），GPU 分离前进入 moni_log.gpu_slot 全局互斥槽。
   - 模块级只依赖标准库；所有项目模块延迟导入；任何探测/解析失败均安全降级，不抛异常到调用方。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

BUDGETS = ('auto', 'eco', 'balanced', 'quality')
PREF_KEY = 'bm_media_budget'
SEP_CACHE_SUBDIR = '_sep_cache'
SEP_ASR_SUFFIX = '.sep_asr.json'
SEP_ASR_CACHE_V = 1
MDX_FILENAME = 'UVR-MDX-NET-Inst_HQ_3.onnx'
ROFORMER_FILENAME = 'model_bs_roformer_ep_317_sdr_12.9755.ckpt'
NO_WIN = 0x08000000 if os.name == 'nt' else 0

MODEL_LABELS = {
    'small': 'Whisper Small',
    'medium': 'Whisper Medium',
    'turbo': 'Whisper Large-v3-Turbo',
}
SEP_LABELS = {
    'off': '关闭自动分离',
    'mdx_gpu': 'MDX-Net (GPU)',
    'roformer_gpu': 'BS-RoFormer (GPU 高精度)',
    'mdx_cpu': 'MDX-Net (CPU)',
}

_LOCK = threading.Lock()
_HW_CACHE = {'t': 0.0, 'v': None}
_CAPS_CACHE = {'t': 0.0, 'v': None}
_BUDGET_CACHE = {'t': 0.0, 'v': None}


def _base_dir():
    try:
        import paths
        return os.path.abspath(getattr(paths, 'SOURCE_DIR', '') or os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        return os.path.dirname(os.path.abspath(__file__))


def _lyrics_dir():
    try:
        import paths
        d = paths.dir('lyrics')
        if d:
            return d
    except Exception:
        pass
    return os.path.join(_base_dir(), 'lyrics')


def _safe_key(key):
    s = re.sub(r'[^0-9A-Za-z_.\-]', '_', str(key or 'key'))[:120]
    return s or 'key'


def get_budget(force=False):
    """读取用户选择的媒体算力预算档（持久化在 ui_prefs.json 的 bm_media_budget，默认 auto）。带 2s 缓存。"""
    now = time.time()
    with _LOCK:
        if not force and _BUDGET_CACHE['v'] and now - _BUDGET_CACHE['t'] < 2.0:
            return _BUDGET_CACHE['v']
    b = ''
    try:
        import portable_pack
        prefs = portable_pack.load_ui_prefs() or {}
        b = str(prefs.get(PREF_KEY) or '').strip().lower()
    except Exception:
        b = ''
    if b not in BUDGETS:
        env_b = str(os.environ.get('BM_MEDIA_BUDGET') or '').strip().lower()
        b = env_b if env_b in BUDGETS else 'auto'
    with _LOCK:
        _BUDGET_CACHE['v'] = b
        _BUDGET_CACHE['t'] = time.time()
    return b


def set_budget(budget):
    """保存用户预算档（只接受 auto/eco/balanced/quality），立即生效。"""
    b = str(budget or '').strip().lower()
    if b not in BUDGETS:
        return {'ok': False, 'error': 'invalid_budget', 'allowed': list(BUDGETS)}
    try:
        import portable_pack
        portable_pack.save_ui_prefs({PREF_KEY: b}, replace=False)
    except Exception as e:
        return {'ok': False, 'error': 'save_failed: ' + str(e)[:120]}
    with _LOCK:
        _BUDGET_CACHE['v'] = b
        _BUDGET_CACHE['t'] = time.time()
    return {'ok': True, 'budget': b}


def hw_info(force=False, override=None):
    """纯本地硬件快照（15s 缓存，不做网络探活）：has_cuda / cpu_cores / ram_gb / vram_total_mb / vram_free_mb / hw_tier。"""
    if isinstance(override, dict):
        h = {
            'has_cuda': bool(override.get('has_cuda')),
            'cpu_cores': int(override.get('cpu_cores') or 8),
            'ram_gb': float(override.get('ram_gb') or 16.0),
            'vram_total_mb': float(override.get('vram_total_mb') or (8192.0 if override.get('has_cuda') else 0.0)),
            'vram_free_mb': float(override.get('vram_free_mb') or (4096.0 if override.get('has_cuda') else 0.0)),
            'hw_tier': str(override.get('hw_tier') or ('high' if override.get('has_cuda') else 'cpu_only')),
        }
        return h
    now = time.time()
    with _LOCK:
        if not force and _HW_CACHE['v'] is not None and now - _HW_CACHE['t'] < 15.0:
            return dict(_HW_CACHE['v'])
    has_cuda = False
    cores = 8
    try:
        import hw_policy
        has_cuda = bool(hw_policy.has_cuda())
        cores = int(hw_policy.effective_cpu_count() or 8)
    except Exception:
        cores = os.cpu_count() or 8
    det = {}
    try:
        import lyric_auto_policy as lap
        det = lap.detect_hardware() or {}
    except Exception:
        det = {}
    ram_gb = float(det.get('ram_gb') or 16.0)
    vram_total = float(det.get('vram_total_mb') or 0.0)
    vram_free = float(det.get('vram_free_mb') if det.get('vram_free_mb') is not None else vram_total)
    hw_tier = str(det.get('hw_tier') or ('cpu_only' if not has_cuda else 'mid'))
    h = {
        'has_cuda': bool(has_cuda and (vram_total <= 0 or vram_total >= 1024)),
        'cpu_cores': max(2, cores),
        'ram_gb': round(ram_gb, 1),
        'vram_total_mb': round(vram_total, 0),
        'vram_free_mb': round(vram_free, 0),
        'hw_tier': hw_tier,
    }
    with _LOCK:
        _HW_CACHE['v'] = dict(h)
        _HW_CACHE['t'] = time.time()
    return h


def _valid_model_dir(d):
    try:
        p = os.path.join(str(d or ''), 'model.bin')
        return bool(d and os.path.isfile(p) and os.path.getsize(p) > 10000000)
    except Exception:
        return False


def asr_model_dir(model_id, prefer_dir=''):
    """按档位名 ('small'|'medium'|'turbo') 解析本地已安装且含 model.bin 的模型目录；找不到返回 ''。"""
    base = _base_dir()
    mid = str(model_id or '').strip().lower()
    cands = []
    if prefer_dir and _classify_dir_id(prefer_dir) == mid and _valid_model_dir(prefer_dir):
        return os.path.abspath(prefer_dir)
    try:
        import hw_policy
        if mid == 'small':
            sd = hw_policy._find_small_model_dir()
            if sd:
                cands.append(sd)
        elif mid == 'medium':
            import ai_packs
            cands.append(getattr(ai_packs, 'MEDIUM_DIR', '') or os.path.join(base, 'asr_models', 'faster-whisper-medium'))
        elif mid == 'turbo':
            import ai_packs
            cands.append(getattr(ai_packs, 'TURBO_DIR', '') or os.path.join(base, 'asr_models', 'faster-whisper-large-v3-turbo'))
    except Exception:
        pass
    name_map = {'small': 'faster-whisper-small', 'medium': 'faster-whisper-medium', 'turbo': 'faster-whisper-large-v3-turbo'}
    nm = name_map.get(mid)
    if nm:
        cands.extend([
            os.path.join(base, 'asr_models', nm),
            os.path.join(base, 'models', nm),
            os.path.join(os.path.dirname(base), 'models', nm),
        ])
    if mid == 'small':
        cands.append(os.path.join(base, 'asr_models', 'faster-whisper-small'))
        try:
            import asr_setup
            cands.append(asr_setup.model_dir())
        except Exception:
            pass
    for d in cands:
        try:
            if _valid_model_dir(d) and _classify_dir_id(d) == mid:
                return os.path.abspath(d)
        except Exception:
            continue
    # small 兜底放宽目录名分类（只要体积 < 800MB）
    if mid == 'small':
        for d in cands:
            try:
                mp = os.path.join(d, 'model.bin')
                if os.path.isfile(mp) and os.path.getsize(mp) < 800000000:
                    return os.path.abspath(d)
            except Exception:
                pass
    return ''


def _classify_dir_id(d):
    nd = str(d or '').replace('\\', '/').lower()
    if 'turbo' in nd:
        return 'turbo'
    if 'medium' in nd:
        return 'medium'
    if 'small' in nd:
        return 'small'
    try:
        sz = os.path.getsize(os.path.join(d, 'model.bin'))
        return 'turbo' if sz > 900000000 else 'small'
    except Exception:
        return ''


def _pick_asr_model_dir(model_id):
    """按优先级尝试指定档位模型，未安装则沿 turbo -> medium -> small 降级到已安装模型。"""
    order = []
    for m in ([model_id, 'medium', 'small'] if model_id != 'medium' else ['medium', 'small']):
        if m not in order:
            order.append(m)
    if model_id == 'turbo':
        order = ['turbo', 'medium', 'small']
    for m in order:
        d = asr_model_dir(m)
        if d:
            return m, d
    return '', ''


def resolve_asr_plan(budget=None, hw=None, force_cpu=False, model_override=''):
    """根据性能预算 + 本机硬件自动解析 ASR 档位（永不抛异常）。

    返回 dict: model_id / model_dir / device / compute_type / beam_size / cpu_threads / reason / label / budget_req / budget_eff
    """
    b_req = str(budget or get_budget() or 'auto').strip().lower()
    if b_req not in BUDGETS:
        b_req = 'auto'
    h = hw_info(override=hw) if isinstance(hw, dict) else hw_info()
    has_cuda = bool(h.get('has_cuda')) and not force_cpu
    vram_free = float(h.get('vram_free_mb') or 0.0)
    cores = int(h.get('cpu_cores') or 8)
    ram_gb = float(h.get('ram_gb') or 16.0)
    b_eff = b_req

    model_id = 'small'
    device = 'cpu'
    compute_type = 'int8'
    beam = 1
    threads = max(2, min(4, cores // 4))
    reason = ''

    if model_override and str(model_override).strip().lower() in MODEL_LABELS:
        model_id = str(model_override).strip().lower()

    if b_req == 'eco':
        model_id, device, compute_type, beam = model_override or 'small', 'cpu', 'int8', 1
        threads = max(2, min(4, cores // 4))
        reason = '极省档：固定使用 Small 模型 + 纯 CPU int8 低线程推理，不占用显卡显存、低功耗运行'
    elif b_req == 'balanced':
        model_id = model_override or 'small'
        if has_cuda and vram_free >= 1800:
            device, compute_type, beam = 'cuda', 'float16', 2
            reason = '均衡档：有 CUDA 且空闲显存充足，使用 Small 模型 GPU FP16 快速识别（约 1.5GB 显存）'
        else:
            device, compute_type, beam = 'cpu', 'int8', 1
            threads = max(4, min(8, cores // 3))
            reason = '均衡档：CUDA 不可用或显存偏紧，自动用 Small CPU int8 均衡线程识别'
    elif b_req == 'quality':
        if has_cuda and vram_free >= 3200:
            model_id = model_override or 'turbo'
            device, compute_type, beam = 'cuda', 'float16', 3
            reason = '质量档：独显空闲显存充足，使用 Large-v3-Turbo（或已装大模型）GPU FP16 + beam=3 提高转写准确率'
        elif has_cuda and vram_free >= 1800:
            model_id = model_override or 'small'
            device, compute_type, beam = 'cuda', 'float16', 3
            reason = '质量档：空闲显存中等，自动选 Small GPU FP16 + beam=3 兼顾显存与准确率'
        else:
            # 纯 CPU 高质量：Turbo 解码器层数少，比 Medium 更快更准（需 RAM>=16GB）；小内存机器退回 Small
            if model_override:
                model_id = model_override
            elif ram_gb >= 16.0:
                model_id = 'turbo'
            else:
                model_id = 'small'
            device, compute_type, beam = 'cpu', 'int8', 2
            threads = max(4, min(12, cores // 2))
            reason = '质量档：无可用 CUDA，使用 CPU int8 大模型高 beam 识别（线程数自动限制防止占满 CPU）'
    else:  # auto
        if has_cuda and vram_free >= 3200 and asr_model_dir('turbo'):
            model_id, device, compute_type, beam = 'turbo', 'cuda', 'float16', 2
            reason = '自动档：检测到高性能独显且空闲显存充足，自动启用 Large-v3-Turbo GPU 加速（beam=2 兼顾速度）'
        elif has_cuda and vram_free >= 1800:
            model_id = 'turbo' if asr_model_dir('turbo') and vram_free >= 2600 else 'small'
            device, compute_type, beam = 'cuda', 'float16', 2
            reason = '自动档：根据当前空闲显存自动选用 %s GPU 加速' % MODEL_LABELS.get(model_id, model_id)
        elif has_cuda and vram_free < 1800 and h.get('vram_total_mb', 0) > 0:
            model_id, device, compute_type, beam = 'small', 'cpu', 'int8', 1
            threads = max(2, min(4, cores // 4))
            reason = '自动档：显卡当前被其它程序占用（空闲显存不足），自动避让到 CPU Small 防止爆显存'
        else:
            model_id, device, compute_type, beam = 'small', 'cpu', 'int8', 1
            threads = max(2, min(6, cores // 4))
            reason = '自动档：当前无可用 CUDA 显卡，自动使用 Small CPU int8（后台识别不卡播放）'

    # 模型拉杆面板的 ASR 单选（默认 '' 不干预自动策略；用户单选后固定该 ASR 模型）
    if not model_override:
        try:
            import model_auto_tier as _mat  # noqa: WPS433
            _am_sel = str((_mat.load_state().get('asr_model') or '')).strip().lower()
        except Exception:
            _am_sel = ''
        if _am_sel in MODEL_LABELS:
            model_id = _am_sel
            model_override = _am_sel
            if _am_sel == 'turbo':
                if has_cuda and vram_free >= 2600:
                    device, compute_type, beam = 'cuda', 'float16', 2
                else:
                    device, compute_type, beam = 'cpu', 'int8', 2
            else:
                if has_cuda and vram_free >= 1800:
                    device, compute_type, beam = 'cuda', 'float16', 2
                else:
                    device, compute_type, beam = 'cpu', 'int8', 1
            reason = '模型拉杆面板单选锁定：' + MODEL_LABELS.get(model_id, model_id) + '（硬件自适应运行后端）'

    real_model, model_dir = _pick_asr_model_dir(model_id)
    if not model_dir:
        # 目录缺失时保留逻辑档位名并标记 model_dir 为空（上层 _local_asr_block_reason 会拦截提示）
        model_id = model_id or 'small'
    else:
        model_id = real_model
    # 若发生模型目录降级，补充说明
    label_model = MODEL_LABELS.get(model_id, model_id)
    dev_label = 'GPU FP16' if (device == 'cuda' and compute_type == 'float16') else ('GPU %s' % compute_type if device == 'cuda' else 'CPU %s' % compute_type)
    label = '%s · %s · beam %d' % (label_model, dev_label, beam)
    return {
        'model_id': model_id,
        'model_label': label_model,
        'model_dir': model_dir,
        'device': device,
        'compute_type': compute_type,
        'beam_size': int(beam),
        'cpu_threads': int(threads),
        'budget_req': b_req,
        'budget_eff': b_eff,
        'reason': reason,
        'label': label,
    }


def make_asr_sig(model_dir, model_id, device, compute_type, beam_size):
    """根据实际生效的模型文件与推理参数生成缓存签名（与分离来源无关；分离来源单独用 tier_sep 字段标记）。"""
    mt = 0.0
    try:
        mp = os.path.join(str(model_dir or ''), 'model.bin')
        mt = os.path.getmtime(mp)
    except Exception:
        mt = 0.0
    return 'mt1|m=%s|dir=%s|mt=%.3f|dev=%s|ct=%s|b=%d' % (
        str(model_id or ''), os.path.normcase(os.path.abspath(str(model_dir or ''))),
        float(mt or 0.0), str(device or 'cpu'), str(compute_type or 'int8'), int(beam_size or 1))


def asr_signature(budget=None):
    """当前预算与硬件下预期 ASR 模型签名（写入 lyrics._asr_model_sig 与各缓存文件比对）。"""
    p = resolve_asr_plan(budget=budget)
    return make_asr_sig(p.get('model_dir'), p.get('model_id'), p.get('device'),
                        p.get('compute_type'), p.get('beam_size'))


def plan_uses_cuda(budget=None):
    try:
        return resolve_asr_plan(budget=budget).get('device') == 'cuda'
    except Exception:
        return False


def apply_asr_env(env, asr_plan=None, sep_tag='mix', budget=None):
    """把解析好的梯度 ASR 参数写入子进程环境变量（asr_anchor.py / 队列 worker 读取）。"""
    e = dict(env or os.environ)
    try:
        p = asr_plan or resolve_asr_plan(budget=budget)
        sig = make_asr_sig(p.get('model_dir'), p.get('model_id'), p.get('device'),
                           p.get('compute_type'), p.get('beam_size'))
        e['BM_ASR_TIER_ACTIVE'] = '1'
        if p.get('model_dir'):
            e['BM_ASR_MODEL_DIR'] = str(p['model_dir'])
        e['BM_ASR_DEVICE'] = str(p.get('device') or 'cpu')
        e['BM_ASR_COMPUTE'] = str(p.get('compute_type') or 'int8')
        e['BM_ASR_BEAM'] = str(int(p.get('beam_size') or 1))
        e['BM_ASR_CPU_THREADS'] = str(int(p.get('cpu_threads') or 4))
        e['BM_ASR_TIER_SIG'] = sig
        e['BM_ASR_TIER_SEP'] = str(sep_tag or 'mix')
    except Exception:
        pass
    return e


def sep_caps(force=False):
    """探测人声分离运行时（sep_env + bm_sep_runner）与已安装分离权重（只读，30s 缓存）。"""
    now = time.time()
    with _LOCK:
        if not force and _CAPS_CACHE['v'] is not None and now - _CAPS_CACHE['t'] < 30.0:
            return dict(_CAPS_CACHE['v'])
    caps = {
        'rt_ready': False, 'python': '', 'runner_script': '', 'pythonpath': [],
        'model_dir': '', 'sep_models_dir': '', 'mdx_ok': False, 'roformer_ok': False,
        'sep_kind': '', 'error': '',
    }
    try:
        import ai_packs
        rt = ai_packs.get_sep_runtime() or {}
        mdir = str(rt.get('model_dir') or getattr(ai_packs, 'SEP_MODEL_DIR', '') or '')
        caps['model_dir'] = mdir
        caps['sep_models_dir'] = mdir
        caps['mdx_ok'] = os.path.isfile(os.path.join(mdir, MDX_FILENAME))
        try:
            caps['roformer_ok'] = bool(ai_packs._sep_model_installed('sep-roformer'))
        except Exception:
            caps['roformer_ok'] = os.path.isfile(os.path.join(mdir, ROFORMER_FILENAME))
        if rt.get('ready'):
            py = str(rt.get('python') or '')
            runner = str(rt.get('runner_script') or '')
            if py and runner and os.path.isfile(py) and os.path.isfile(runner):
                caps['rt_ready'] = True
                caps['python'] = py
                caps['runner_script'] = runner
                caps['pythonpath'] = [str(x) for x in (rt.get('pythonpath') or []) if x]
        caps['sep_kind'] = str(rt.get('mode') or '')
        caps['error'] = str(rt.get('error') or '')[:120]
    except Exception as e:
        caps['error'] = str(e)[:120]
    with _LOCK:
        _CAPS_CACHE['v'] = dict(caps)
        _CAPS_CACHE['t'] = time.time()
    return caps


def resolve_sep_plan(budget=None, hw=None, for_manual=False):
    """解析人声分离档位：off / mdx_gpu / roformer_gpu / mdx_cpu。

    auto / balanced / quality 开启「低置信按需自动分离」；eco 默认关闭自动分离（for_manual=True 时仍允许手动执行）。
    """
    b_req = str(budget or get_budget() or 'auto').strip().lower()
    if b_req not in BUDGETS:
        b_req = 'auto'
    h = hw_info(override=hw) if isinstance(hw, dict) else hw_info()
    has_cuda = bool(h.get('has_cuda'))
    vram_free = float(h.get('vram_free_mb') or 0.0)
    cores = int(h.get('cpu_cores') or 8)
    ram_gb = float(h.get('ram_gb') or 16.0)
    caps = sep_caps()

    mode = 'off'
    auto = False
    reason = ''
    if b_req == 'eco':
        mode, auto = 'off', False
        reason = '极省预算：默认关闭自动人声分离以节省算力（仍可点击按钮手动触发轻量分离）'
        if for_manual:
            if caps['rt_ready'] and caps['mdx_ok'] and has_cuda and vram_free >= 1800:
                mode = 'mdx_gpu'
                reason = '手动触发分离：极省档按需使用轻量 GPU MDX 快速分离'
            else:
                mode = 'mdx_cpu'
                reason = '手动触发分离：使用 CPU MDX 分离（较慢，请稍候）'
    elif b_req == 'balanced':
        auto = True
        if caps['rt_ready'] and caps['mdx_ok'] and has_cuda and vram_free >= 2000:
            mode = 'mdx_gpu'
            reason = '均衡档：低置信时自动用 GPU MDX 人声分离（约 15~20s），分离后对人声轨做高精度 ASR'
        else:
            mode = 'mdx_cpu'
            reason = '均衡档：GPU 不可用或显存偏紧，低置信时用 CPU MDX 分离（后台限时执行）'
    elif b_req == 'quality':
        auto = True
        if caps['rt_ready'] and caps['roformer_ok'] and has_cuda and vram_free >= 5500:
            mode = 'roformer_gpu'
            reason = '质量档：启用最高精度 BS-RoFormer 人声分离（GPU，分离最干净的纯净人声后识别）'
        elif caps['rt_ready'] and caps['mdx_ok'] and has_cuda and vram_free >= 2000:
            mode = 'mdx_gpu'
            reason = '质量档：BS-RoFormer 显存条件暂不满足，自动降级为 GPU MDX 人声分离'
        else:
            mode = 'mdx_cpu'
            reason = '质量档：无可用 GPU 分离条件，使用 CPU MDX 分离并加大超时预算'
    else:  # auto
        if caps['rt_ready'] and caps['mdx_ok'] and has_cuda and vram_free >= 2200:
            mode, auto = 'mdx_gpu', True
            reason = '自动档：显卡空闲显存充足，低置信 ASR 时自动启用 GPU MDX 人声分离补强（好歌不触发，0 额外开销）'
        elif (not has_cuda) and cores >= 12 and ram_gb >= 24.0:
            # 无独显的强 CPU 机器仅保留可手动触发，自动默认仍关闭避免耗时过长（CPU 分离约 90s+）
            mode, auto = 'off', False
            reason = '自动档：纯 CPU 机器分离耗时较长，auto 下默认不自动分离（可切均衡/质量档开启）'
        else:
            mode, auto = 'off', False
            if not caps['rt_ready']:
                reason = '自动档：AI 分离运行环境未就绪，自动跳过分离（可在 AI 引擎安装）'
            else:
                reason = '自动档：当前显存/硬件条件一般，默认不自动分离以节省资源（可切均衡/质量档开启）'

    if mode != 'off' and not caps['rt_ready']:
        # sep_env 未就绪时没有安全子进程 runner（禁止在主进程 import 污染 CUDA 的 vocal_separator_pro）
        mode, auto = 'off', False
        reason = '人声分离运行环境（sep_env）尚未就绪，本次跳过分离（不影响普通识别与歌词流程）'

    # 模型拉杆面板的分离单选（默认 '' 不干预自动策略；sep_mode=off 时关闭自动分离）
    try:
        import model_auto_tier as _mat  # noqa: WPS433
        _sm_sel = str((_mat.load_state().get('sep_mode') or '')).strip().lower()
    except Exception:
        _sm_sel = ''
    if _sm_sel in ('off', 'mdx_gpu', 'roformer_gpu'):
        if _sm_sel == 'off':
            mode, auto = 'off', False
            reason = '模型拉杆面板单选：默认关闭自动人声分离（手动按钮仍可触发）'
        elif _sm_sel == 'mdx_gpu':
            if caps['rt_ready'] and caps['mdx_ok'] and has_cuda and vram_free >= 1800:
                mode, auto = 'mdx_gpu', True
                reason = '模型拉杆面板单选锁定：MDX-Net GPU 轻快分离'
            else:
                mode, auto = 'mdx_cpu', bool(for_manual)
                reason = '单选 MDX GPU 但显存不足或环境受限，已安全回落 CPU MDX（仅手动触发）'
        elif _sm_sel == 'roformer_gpu':
            if caps['rt_ready'] and caps['roformer_ok'] and has_cuda and vram_free >= 5500:
                mode, auto = 'roformer_gpu', True
                reason = '模型拉杆面板单选锁定：BS-RoFormer 高精度分离'
            elif caps['rt_ready'] and caps['mdx_ok'] and has_cuda and vram_free >= 2000:
                mode, auto = 'mdx_gpu', True
                reason = '单选 RoFormer 但空闲显存不足 5.5GB，已安全降为 GPU MDX'
            else:
                mode, auto = 'off', False
                reason = '单选 RoFormer 但当前显存/环境不满足，安全跳过自动分离'

    model_fn = ''
    model_key = ''
    timeout_s = 180
    if mode == 'mdx_gpu':
        model_fn, model_key, timeout_s = MDX_FILENAME, 'sep-mdx', 240
    elif mode == 'roformer_gpu':
        model_fn, model_key, timeout_s = ROFORMER_FILENAME, 'sep-roformer', 360
    elif mode == 'mdx_cpu':
        model_fn, model_key, timeout_s = MDX_FILENAME, 'sep-mdx', 300
        if not (caps['rt_ready'] and caps['mdx_ok']):
            mode, auto = 'off', False
            reason = 'MDX 分离模型文件未就绪，自动跳过'

    device = 'cuda' if mode in ('mdx_gpu', 'roformer_gpu') else 'cpu'
    vram_need = {'mdx_gpu': 2000, 'roformer_gpu': 5500, 'mdx_cpu': 0, 'off': 0}.get(mode, 0)
    label = SEP_LABELS.get(mode, mode)
    return {
        'mode': mode, 'auto': bool(auto), 'device': device,
        'model_key': model_key, 'model_fn': model_fn,
        'model_dir': caps.get('model_dir') or '', 'timeout_s': int(timeout_s),
        'vram_need_mb': int(vram_need),
        'rt_ready': bool(caps['rt_ready']),
        'budget_req': b_req, 'reason': reason, 'label': label,
    }


# ------------------------- 分离人声缓存与执行 -------------------------

def _sep_cache_dir(lyrics_dir=None):
    d = os.path.join(lyrics_dir or _lyrics_dir(), SEP_CACHE_SUBDIR)
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def _vocal_cache_path(audio_path, model_fn):
    try:
        st = os.stat(audio_path)
        stamp = '%s|%d|%d|%s' % (os.path.normcase(os.path.abspath(audio_path)), int(st.st_size), int(st.st_mtime), model_fn)
    except Exception:
        stamp = '%s|0|0|%s' % (str(audio_path or ''), model_fn)
    h = hashlib.sha1(stamp.encode('utf-8')).hexdigest()[:24]
    return os.path.join(_sep_cache_dir(), 'vocals_%s.m4a' % h)


def _find_ff():
    try:
        import lyrics
        ff = lyrics.find_ffmpeg() if hasattr(lyrics, 'find_ffmpeg') else ''
        if ff and os.path.isfile(ff):
            return ff
    except Exception:
        pass
    base = _base_dir()
    for cand in (os.path.join(base, 'ffmpeg.exe'), os.path.join(base, 'bin', 'ffmpeg.exe'),
                 os.path.join(os.path.dirname(base), 'tools', 'ffmpeg.exe')):
        if os.path.isfile(cand):
            return cand
    return shutil.which('ffmpeg') or ''


def _resolve_audio_src(audio_or_item):
    """返回 (audio_path_or_url, is_local)。支持本地路径字符串或曲目 dict。"""
    if isinstance(audio_or_item, str):
        return audio_or_item, os.path.isfile(audio_or_item)
    item = audio_or_item if isinstance(audio_or_item, dict) else {}
    for k in ('local_audio', 'local_path', 'audio_path', 'file_path'):
        v = item.get(k)
        if v and os.path.isfile(str(v)):
            return str(v), True
    key = item.get('key') or item.get('bvid') or ''
    try:
        import cache_media as cm
        lp = cm.local_audio_path(key)
        if lp and os.path.isfile(lp):
            return lp, True
    except Exception:
        pass
    try:
        import sys as _s
        app_mod = _s.modules.get('app') or _s.modules.get('__main__')
        if app_mod is None:
            import app as app_mod  # type: ignore
        fu = getattr(app_mod, 'fetch_playurl', None)
        if callable(fu) and item:
            pu = fu(item)
            urls = (pu or {}).get('urls') or []
            if urls:
                return urls[0], False
    except Exception:
        pass
    return '', False


def run_separation(audio_path, sep_plan=None, budget=None, for_manual=False, progress_cb=None):
    """在独立子进程执行一次人声分离，产出人声 .m4a（缓存在 lyrics/_sep_cache/，不碰 KTV 目录与文件名）。

    全程不修改 karaoke.py / karaoke_pro_bridge.py；GPU 模式进入 moni_log.gpu_slot 与全局重 GPU 任务互斥。
    返回 {'ok', 'vocals_path', 'mode', 'device', 'model_key', 'model_fn', 'took_sec', 'from_cache', 'error'}。
    """
    t0 = time.time()
    plan = sep_plan or resolve_sep_plan(budget=budget, for_manual=for_manual)
    res = {
        'ok': False, 'vocals_path': '', 'mode': plan.get('mode') or 'off',
        'device': plan.get('device') or 'cpu', 'model_key': plan.get('model_key') or '',
        'model_fn': plan.get('model_fn') or '', 'took_sec': 0.0, 'from_cache': False, 'error': '',
    }
    if plan.get('mode') == 'off' or not plan.get('model_fn'):
        res['error'] = plan.get('reason') or '当前预算档未启用该分离引擎'
        return res
    caps = sep_caps()
    if not caps['rt_ready']:
        res['error'] = 'AI 人声分离运行环境未就绪'
        return res
    src_path, is_local = _resolve_audio_src(audio_path)
    if not src_path:
        res['error'] = '无法获取待分离音频'
        return res

    # 若输入是远程流地址，先下载/解码 wav；本地文件则先裁剪/转码到 wav（避免对超长视频整段分离耗时失控）
    ff = _find_ff()
    if not ff:
        res['error'] = '缺少 ffmpeg'
        return res

    if is_local:
        _cache_src_key = src_path
    elif isinstance(audio_path, dict) and (audio_path.get('key') or audio_path.get('bvid')):
        _cache_src_key = 'bili_item:' + str(audio_path.get('key') or audio_path.get('bvid'))
    else:
        _cache_src_key = 'url:' + str(src_path).split('?')[0]
    cache_out = _vocal_cache_path(_cache_src_key, plan['model_fn'])
    if cache_out and os.path.isfile(cache_out) and os.path.getsize(cache_out) > 20000:
        res.update({'ok': True, 'vocals_path': cache_out, 'from_cache': True,
                    'took_sec': round(time.time() - t0, 2)})
        return res

    scratch = tempfile.mkdtemp(prefix='bm_sep_', dir=_sep_cache_dir())
    try:
        in_wav = os.path.join(scratch, 'src_in.wav')
        ff_cmd = [ff, '-y', '-nostdin', '-v', 'error']
        if not is_local:
            ff_cmd += ['-user_agent', 'Mozilla/5.0', '-headers', 'Referer: https://www.bilibili.com/\r\n']
        # 最多取前 360s 做人声分离，控制单次最大时长与显存峰值
        max_sep_sec = int(os.environ.get('BM_MEDIA_SEP_MAX_SEC') or 360)
        ff_cmd += ['-t', str(max(30, min(600, max_sep_sec))), '-i', src_path,
                   '-vn', '-ar', '44100', '-ac', '2', in_wav]
        subprocess.run(ff_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=120, creationflags=NO_WIN, check=True)
        if not os.path.isfile(in_wav) or os.path.getsize(in_wav) < 20000:
            res['error'] = '音频解码为空'
            return res

        work_dir = os.path.join(scratch, 'out')
        os.makedirs(work_dir, exist_ok=True)
        cmd = [caps['python'], caps['runner_script'], plan['model_dir'], work_dir, in_wav, plan['model_fn']]
        env = dict(os.environ)
        for k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'):
            env.pop(k, None)
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '1'
        env['PATH'] = os.path.dirname(ff) + os.pathsep + env.get('PATH', '')
        env.pop('AUDIO_SEPARATOR_MODEL_DIR', None)
        env['BM_SEP_PYTHONPATH'] = ';'.join(caps.get('pythonpath') or [])
        env['BM_SEP_DEVICE'] = 'cuda' if plan['device'] == 'cuda' else 'cpu'
        if plan['device'] != 'cuda':
            env['CUDA_VISIBLE_DEVICES'] = '-1'

        if callable(progress_cb):
            try:
                progress_cb('正在用 %s 分离人声（%s）…' % (SEP_LABELS.get(plan['mode'], plan['mode']), 'GPU' if plan['device'] == 'cuda' else 'CPU'))
            except Exception:
                pass

        def _run_proc():
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 env=env, cwd=work_dir, creationflags=NO_WIN)
            try:
                out_b, _ = p.communicate(timeout=int(plan['timeout_s']))
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                    p.wait(timeout=5)
                except Exception:
                    pass
                raise RuntimeError('人声分离超时（>%ds）' % int(plan['timeout_s']))
            return p.returncode, (out_b or b'').decode('utf-8', 'replace')

        if plan['device'] == 'cuda':
            try:
                import moni_log
                with moni_log.gpu_slot('歌词人声分离 ' + str(plan.get('model_key') or ''), kind='sep',
                                       timeout=min(180, int(plan['timeout_s']))):
                    rc, tail = _run_proc()
            except AttributeError:
                rc, tail = _run_proc()
        else:
            rc, tail = _run_proc()
        if rc != 0:
            lines = [ln.strip() for ln in (tail or '').splitlines() if ln.strip()]
            res['error'] = ('分离进程退出码 %s：%s' % (rc, ' / '.join(lines[-3:])[:200])).strip()
            return res

        # 找分离输出的人声 stem（vocal 且非 instrumental / no_vocals）
        voc_files = []
        for fn in os.listdir(work_dir):
            fl = fn.lower()
            fp = os.path.join(work_dir, fn)
            if not fl.endswith(('.wav', '.flac')) or not os.path.isfile(fp):
                continue
            if 'vocal' in fl and 'no_vocals' not in fl and 'novocals' not in fl:
                voc_files.append(fp)
        if not voc_files:
            # 兼容某些模型命名（不含 vocal 字样的非伴奏输出）
            stems = []
            for fn in os.listdir(work_dir):
                fl = fn.lower()
                fp = os.path.join(work_dir, fn)
                if fl.endswith(('.wav', '.flac')) and os.path.isfile(fp) and not ('instrument' in fl or 'no_vocal' in fl):
                    stems.append(fp)
            voc_files = stems
        if not voc_files:
            res['error'] = '分离完成但未找到人声输出文件'
            return res
        voc_files.sort(key=lambda p: os.path.getsize(p), reverse=True)
        best_voc = voc_files[0]
        dst = cache_out or os.path.join(scratch, 'vocals_out.m4a')
        subprocess.run([ff, '-y', '-nostdin', '-v', 'error', '-i', best_voc, '-c:a', 'aac', '-b:a', '192k', dst],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=120, creationflags=NO_WIN, check=True)
        if not os.path.isfile(dst) or os.path.getsize(dst) < 20000:
            res['error'] = '人声编码产物为空'
            return res
        res.update({'ok': True, 'vocals_path': dst, 'took_sec': round(time.time() - t0, 2), 'from_cache': False})
        return res
    except Exception as e:
        res['error'] = ('人声分离异常：%s' % str(e)[:200])[:240]
        res['took_sec'] = round(time.time() - t0, 2)
        return res
    finally:
        # 若产物直接写到了临时目录 scratch（非持久 cache_out），复制到 _sep_cache 持久目录再清理
        try:
            shutil.rmtree(scratch, ignore_errors=True)
        except Exception:
            pass


def sep_asr_cache_path(key, lyrics_dir=None):
    return os.path.join(lyrics_dir or _lyrics_dir(), _safe_key(key) + SEP_ASR_SUFFIX)


def _current_asr_sig_from_plan(asr_plan):
    return make_asr_sig(asr_plan.get('model_dir'), asr_plan.get('model_id'), asr_plan.get('device'),
                        asr_plan.get('compute_type'), asr_plan.get('beam_size'))


def read_cached_sep_asr(key, lyrics_dir=None, asr_sig=None, ttl_sec=24 * 3600):
    """读取分离人声辅助 ASR 缓存（含空结果负缓存防止纯音乐反复分离）。返回 dict 或 None。"""
    p = sep_asr_cache_path(key, lyrics_dir)
    try:
        if not os.path.isfile(p) or time.time() - os.path.getmtime(p) > ttl_sec:
            return None
        with open(p, 'r', encoding='utf-8') as rf:
            d = json.load(rf)
        if not isinstance(d, dict) or d.get('sep_asr_v') != SEP_ASR_CACHE_V:
            return None
        cur_sig = asr_sig or asr_signature()
        if str(d.get('model_sig') or '') != cur_sig:
            return None
        return d
    except Exception:
        return None


def transcribe_audio_file(audio_path, max_sec=0, lang='', asr_plan=None, timeout_s=None, sep_tag='mix'):
    """调用项目原生 asr_anchor.py 子进程（full=True，带逐字 chars），并应用梯度 ASR 环境参数。"""
    base = _base_dir()
    out_dir = os.path.join(_sep_cache_dir(), '_runs')
    os.makedirs(out_dir, exist_ok=True)
    tmp_out = os.path.join(out_dir, 'asr_%d_%d.json' % (os.getpid(), int(time.time() * 1000)))
    cmd = []
    py_env = dict(os.environ)
    try:
        import hw_policy
        cmd = list(hw_policy.build_asr_anchor_cmd(tmp_out, str(audio_path), int(max_sec or 0), True, True, str(lang or '')) or [])
        py_env = hw_policy.asr_subprocess_env() or dict(os.environ)
    except Exception:
        cmd = []
    if not cmd:
        py_exe = sys.executable or 'python'
        if py_exe.lower().endswith('pythonw.exe'):
            cand = os.path.join(os.path.dirname(py_exe), 'python.exe')
            if os.path.isfile(cand):
                py_exe = cand
        cmd = [py_exe, os.path.join(base, 'asr_anchor.py'), tmp_out, str(audio_path),
               str(int(max_sec or 0)), '1', 'full', str(lang or '')]
    env = apply_asr_env(py_env or dict(os.environ), asr_plan=asr_plan, sep_tag=sep_tag)
    to = float(timeout_s or (180.0 if (asr_plan or {}).get('device') == 'cuda' else 420.0))
    prog_p = tmp_out + '.prog'
    try:
        def _run_child():
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, cwd=out_dir, creationflags=NO_WIN)
            try:
                so, se = proc.communicate(timeout=to)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
                raise
            return proc.returncode, so, se

        if (asr_plan or {}).get('device') == 'cuda':
            try:
                import moni_log
                with moni_log.gpu_slot('分离人声 ASR 识别', kind='asr', timeout=min(180.0, to)):
                    _rc, _so, _se = _run_child()
            except Exception as _slot_err:
                if 'Timeout' not in type(_slot_err).__name__ and '超时' not in str(_slot_err):
                    raise
                return {'ok': False, 'error': '分离人声 ASR 超时（>180s 排队或识别）'}
        else:
            _rc, _so, _se = _run_child()
        if not os.path.isfile(tmp_out):
            err = (_se or b'').decode('utf-8', 'replace')[-220:]
            return {'ok': False, 'error': 'ASR 子进程无输出：' + err}
        with open(tmp_out, 'r', encoding='utf-8') as rf:
            d = json.load(rf)
        d.pop('chars_raw', None)
        return d if isinstance(d, dict) else {'ok': False, 'error': 'ASR 结果格式异常'}
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': '分离人声 ASR 识别超时（>%ds）' % int(to)}
    except Exception as e:
        return {'ok': False, 'error': 'ASR 调用异常：%r' % e}
    finally:
        for p in (tmp_out, prog_p):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass


def run_sep_asr(audio_or_item, budget=None, for_manual=False, lang='', max_sec=0, timeout_s=None,
                lyrics_dir=None, key=None, progress_cb=None, sep_timeout_s=None):
    """完整「人声分离 -> 对人声轨做梯度 ASR」流程（供引擎 v2、HTTP API、P4 自动补强共用）。

    产出持久缓存：
      - 人声轨：lyrics/_sep_cache/vocals_<hash>.m4a（按音频文件+模型缓存复用）
      - 识别结果：lyrics/<safe_key>.sep_asr.json（带 model_sig 隔离，与混音 ASR 缓存互不污染）
    """
    t0 = time.time()
    b = budget or get_budget()
    plan_sep = resolve_sep_plan(budget=b, for_manual=for_manual)
    if sep_timeout_s and plan_sep.get('mode') != 'off':
        plan_sep = dict(plan_sep, timeout_s=max(5, min(int(plan_sep['timeout_s']), int(sep_timeout_s))))
    plan_asr = resolve_asr_plan(budget=b)
    sig = _current_asr_sig_from_plan(plan_asr)

    item_key = str(key or (audio_or_item.get('key') if isinstance(audio_or_item, dict) else '') or '').strip()
    if item_key and not for_manual:
        cached = read_cached_sep_asr(item_key, lyrics_dir=lyrics_dir, asr_sig=sig)
        if cached is not None:
            out = dict(cached)
            out['from_cache'] = True
            return out

    sep_res = run_separation(audio_or_item, sep_plan=plan_sep, budget=b, for_manual=for_manual, progress_cb=progress_cb)
    if not sep_res.get('ok'):
        out = {'ok': False, 'error': sep_res.get('error') or '人声分离失败', 'sep': sep_res, 'sep_asr_v': SEP_ASR_CACHE_V}
        return out
    if callable(progress_cb):
        try:
            progress_cb('人声分离完成，正在对纯净人声轨做 %s 识别…' % plan_asr.get('label', '本地 ASR'))
        except Exception:
            pass
    voc_path = sep_res['vocals_path']
    asr_res = transcribe_audio_file(voc_path, max_sec=max_sec, lang=lang, asr_plan=plan_asr,
                                    timeout_s=timeout_s, sep_tag=plan_sep.get('model_key') or 'sep')
    lines = asr_res.get('lines') or []
    ok = bool(asr_res.get('ok')) and bool(lines)
    payload = {
        'sep_asr_v': SEP_ASR_CACHE_V, 'ok': ok, 'lines': lines, 'chars': asr_res.get('chars') or [],
        'lang': asr_res.get('lang') or lang or '', 'langs': asr_res.get('langs') or [],
        'dur': asr_res.get('dur') or 0, 'model_sig': asr_res.get('model_sig') or sig,
        'model_id': asr_res.get('model_id') or plan_asr.get('model_id'),
        'asr_label': plan_asr.get('label'), 'device': asr_res.get('device') or plan_asr.get('device'),
        'compute': asr_res.get('compute') or plan_asr.get('compute_type'),
        'tier_sep': 'sep:' + str(plan_sep.get('model_key') or 'sep'),
        'sep_mode': plan_sep.get('mode'), 'sep_label': plan_sep.get('label'),
        'vocals_path': voc_path, 'sep_cached': sep_res.get('from_cache'),
        'took': round(time.time() - t0, 2), 'ts': time.time(),
    }
    if not ok:
        payload['empty'] = bool(asr_res.get('ok') and not lines)
        payload['error'] = str(asr_res.get('error') or ('分离后未识别人声行' if asr_res.get('ok') else '分离人声识别失败'))[:200]
    if item_key:
        try:
            p = sep_asr_cache_path(item_key, lyrics_dir)
            tmp = p + '.tmp.%d' % os.getpid()
            with open(tmp, 'w', encoding='utf-8') as wf:
                json.dump(payload, wf, ensure_ascii=False)
            os.replace(tmp, p)
        except Exception:
            pass
    payload['from_cache'] = False
    return payload


def is_weak_asr(asr_res, dur=0.0):
    """判断一次混音 ASR 是否疑似人声被伴奏掩盖/转写过弱（需要人声分离补强）。"""
    if not isinstance(asr_res, dict) or not asr_res.get('ok'):
        return True
    lines = asr_res.get('lines') or []
    if len(lines) < 4:
        return True
    cov = float(asr_res.get('dur') or 0.0)
    ref_dur = float(dur or 0.0) or cov
    # 平均每 55 秒不足 1 句人声且总句数少于 8：大概率漏识大量唱词
    if ref_dur >= 120.0 and len(lines) < max(6, int(ref_dur / 55.0)) and len(lines) < 10:
        return True
    return False


def policy_snapshot(force=False):
    """供 HTTP / MCP / UI 展示的完整媒体算力预算快照（不含任何敏感信息）。"""
    b = get_budget(force=force)
    h = hw_info(force=force)
    ap = resolve_asr_plan(budget=b, hw=h)
    sp = resolve_sep_plan(budget=b, hw=h)
    caps = sep_caps(force=force)
    return {
        'ok': True, 'budget': b, 'budgets': list(BUDGETS),
        'budget_labels': {
            'auto': '自动（按电脑硬件择优）',
            'eco': '极省（Small · 纯 CPU 低占用）',
            'balanced': '均衡（Small GPU 快速 + MDX）',
            'quality': '质量优先（Turbo GPU 高精度 + RoFormer）',
        }.get(b, b),
        'hw': h,
        'asr': ap,
        'sep': sp,
        'asr_sig': asr_signature(b),
        'caps': {
            'sep_runtime_ready': bool(caps['rt_ready']),
            'mdx_installed': bool(caps['mdx_ok']),
            'roformer_installed': bool(caps['roformer_ok']),
            'asr_models_installed': {
                'small': bool(asr_model_dir('small')),
                'medium': bool(asr_model_dir('medium')),
                'turbo': bool(asr_model_dir('turbo')),
            },
        },
        'auto_desc': '语音识别与人声分离默认全自动：无需手动选模型/线程；分离仅在混音识别弱或低置信时按需触发，缓存按模型签名自动隔离。',
        'other_models_note': '其它非 LLM 模型：Real-ESRGAN 超分（anime6b / x4plus，手动触发）、听歌识曲指纹（轻量 DSP）、短语音输入 ASR（Small CPU）；另有已下载但未接入生产链的 ForcedAligner / w2v-bert CTC / Embedding / Reranker。',
    }
