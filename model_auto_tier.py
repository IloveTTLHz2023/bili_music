# -*- coding: utf-8 -*-
"""model_auto_tier.py —— 高性价比模型拉杆（歌词 + MCP 双用途）一键部署与单选调度。

设计边界（严格遵守）：
- 绝不停止/重启/重复拉起 18205（Spark-1.7B）与 18206（MiniCPM5-1B）常驻服务，也绝不碰 8091 网关；
  选中这两档时若端口已监听直接复用（already_running=True）。
- 新增的非驻留档位只在独立专属端口（18341/18343/18344/18345/18346）拉起；
  “一次性只加载一个”只回收本模块自己拉起、且命令行核实为对应 llama-server 的进程，绝不 taskkill 未知进程。
- 不删除任何模型权重或用户缓存文件；备用下载只在目标文件不存在时下载到 D:\\AI\\models_matrix_new。
- 硬件不足档位在后端与前端同时锁死（滑块 max 限制 + select 时二次校验）。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional

try:
    import paths as _paths
    BASE = _paths.project_root()
except Exception:
    BASE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE, 'model_tier_state.json')
SCORES_PATH = os.path.join(BASE, 'model_tier_mcp_scores.json')
SUBSET_CFG_PATH = os.path.join(BASE, 'lyric_llm_subset_cfg.json')
# W93D 懒加载：非驻留模型闲置自动卸载配置（低频调用，默认 20 分钟闲置即回收）
LAZY_CFG_PATH = os.path.join(BASE, 'lazy_model_cfg.json')
LAZY_CFG_DEFAULTS: Dict[str, Any] = {
    'enabled': True,           # 总开关
    'idle_ttl_min': 20.0,      # 闲置多少分钟后回收非驻留 llama-server
    'check_interval_sec': 60,  # 守护线程巡检间隔
}
LLAMA_EXE = r'D:\AI\llama12974\llama-server.exe'
MODEL_DIRS = [r'D:\AI\models_small', r'D:\AI\models_matrix_new']
PROTECTED_PORTS = (18205, 18206, 8091)

_LLM_TIERS: List[Dict[str, Any]] = [
    {
        'idx': 0, 'key': 'b035', 'params': '0.35B', 'name': 'LFM2.5-350M',
        'gguf': 'LFM2.5-350M-Q4_K_M.gguf', 'pid': 'local_tier_lfm350m', 'port': 18341,
        'size_gb': 0.23, 'min_free_vram_gb': 1.2, 'min_ram_gb': 6.0, 'cpu_min_ram_gb': 5.0,
        'score_text': 'wf_small 20/29（baseline 14）', 'score_n': 20, 'workflow': 'wf_small',
        'lyric_note': '体积最小的入门兜底档：纯 CPU 约 0.7s 就能出结果；但必须配 wf_small 提示词（不配只有 14/29），原词选句能力有限，只适合临时弱机兜底。',
    },
    {
        'idx': 1, 'key': 'b1', 'params': '1B', 'name': 'MiniCPM5-1B',
        'gguf': 'MiniCPM5-1B-Q4_K_M.gguf', 'pid': 'local_minicpm5_1b_q4', 'port': 18206,
        'resident': True, 'size_gb': 0.69, 'min_free_vram_gb': 1.8, 'min_ram_gb': 8.0, 'cpu_min_ram_gb': 7.0,
        'score_text': 'baseline 27/29', 'score_n': 27, 'workflow': 'baseline',
        'lyric_note': '纯 CPU 性价比王：不用换提示词就 27/29，CPU 约 0.95s/首且 4/8/16 线程同分；复用 18206 常驻实例，切到它零额外显存。',
    },
    {
        'idx': 2, 'key': 'b17', 'params': '1.7B', 'name': 'Spark-X2.6-1.7B',
        'gguf': 'Spark-X2.6-1.7B-Q4_K_M.gguf', 'pid': 'local_spark_1_7b', 'port': 18205,
        'resident': True, 'size_gb': 1.77, 'min_free_vram_gb': 2.6, 'min_ram_gb': 10.0, 'cpu_min_ram_gb': 9.0,
        'score_text': 'baseline 27/29', 'score_n': 27, 'workflow': 'baseline',
        'lyric_note': '当前生产默认主力：找词/重排特化，baseline 27/29、GPU 约 0.39s；复用 18205 常驻实例。注意它偏科歌词，MCP 工具操作偏弱（看 MCP 评价）。',
    },
    {
        'idx': 3, 'key': 'b2', 'params': '2B', 'name': 'MiniCPM5-2B',
        'gguf': 'MiniCPM5-2B-Q4_K_M.gguf', 'pid': 'local_tier_minicpm2b_q4', 'port': 18343,
        'size_gb': 1.56, 'min_free_vram_gb': 2.8, 'min_ram_gb': 12.0, 'cpu_min_ram_gb': 11.0,
        'score_text': 'baseline 27/29', 'score_n': 27, 'workflow': 'baseline',
        'lyric_note': '均衡中坚：免调提示词 baseline 即 27/29，显存约 1.96GB、GPU 约 0.37s；适合想比 1B 稍稳又不想上 3~4B 的用户。',
    },
    {
        'idx': 4, 'key': 'b3', 'params': '3B', 'name': 'Granite-4.1-3B',
        'gguf': 'granite-4.1-3b-Q4_K_M.gguf', 'pid': 'local_tier_granite41_3b', 'port': 18344,
        'size_gb': 2.10, 'min_free_vram_gb': 3.6, 'min_ram_gb': 12.0, 'cpu_min_ram_gb': 13.0,
        'score_text': 'wf_v4 28/29（baseline 26）', 'score_n': 28, 'workflow': 'wf_v4',
        'lyric_note': '本轮新发现的性价比黑马：配 wf_v4 28/29，显存占用比 4B 更低（约 2.94GB 显存级），小预算冲 28 分首选。',
    },
    {
        'idx': 5, 'key': 'b4', 'params': '4B', 'name': 'Qwen3.5-4B',
        'gguf': 'Qwen3.5-4B-Q4_K_M.gguf', 'pid': 'local_tier_qwen35_4b', 'port': 18345,
        'size_gb': 2.74, 'min_free_vram_gb': 4.5, 'min_ram_gb': 16.0, 'cpu_min_ram_gb': 16.0,
        'score_text': 'wf_v4 28/29（baseline 26）', 'score_n': 28, 'workflow': 'wf_v4',
        'lyric_note': '12G 独显高质量档：配 wf_v4 28/29，GPU 约 0.85s；既有控制台基准 95.0 A+，兼顾歌词与 MCP 的全能主力候选。',
        'url': 'https://hf-mirror.com/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf',
        'bytes': 2740937888,
    },
    {
        'idx': 6, 'key': 'b9', 'params': '9B', 'name': 'Qwen3.5-9B',
        'gguf': 'Qwen3.5-9B-Q4_K_M.gguf', 'pid': 'local_tier_qwen35_9b', 'port': 18346,
        'size_gb': 5.68, 'min_free_vram_gb': 7.2, 'min_ram_gb': 20.0, 'cpu_min_ram_gb': 24.0,
        'score_text': '29 题新流程选词待实测', 'score_n': None, 'workflow': 'baseline',
        'lyric_note': '本地权重已在盘（5.68GB），一键部署免下载。29 题新工作流选词分未跑（标“待实测”）；早期旧口径 29-case 20 对 / F1 0.7716，控制台 95.7 A+。',
        'url': 'https://hf-mirror.com/unsloth/Qwen3.5-9B-GGUF/resolve/main/Qwen3.5-9B-Q4_K_M.gguf',
        'bytes': 5680522464,
    },
    {
        'idx': 7, 'key': 'b14', 'params': '14B', 'name': '14B 档（未实测占位）',
        'gguf': '', 'pid': 'local_tier_ph14b', 'port': 0, 'placeholder': True,
        'size_gb': 8.5, 'min_free_vram_gb': 11.0, 'min_ram_gb': 32.0, 'cpu_min_ram_gb': 36.0,
        'score_text': '未实测占位', 'score_n': None, 'workflow': '-',
        'lyric_note': '拉杆刻度预留位：尚未做选词与 MCP 实测，也未配置一键部署包；硬件不足时会直接锁死。',
    },
    {
        'idx': 8, 'key': 'b34', 'params': '34B', 'name': '34B 档（未实测占位）',
        'gguf': '', 'pid': 'local_tier_ph34b', 'port': 0, 'placeholder': True,
        'size_gb': 20.0, 'min_free_vram_gb': 24.0, 'min_ram_gb': 64.0, 'cpu_min_ram_gb': 72.0,
        'score_text': '未实测占位', 'score_n': None, 'workflow': '-',
        'lyric_note': '拉杆刻度最顶端预留位：需大显存高配机；本功能未实测也不提供 34B 权重一键下载。',
    },
]

_LOCK = threading.Lock()
_REG_DONE = False
_JOBS: Dict[str, Dict[str, Any]] = {}
_ACTIVE_JOB_BY_KEY: Dict[str, str] = {}


def _read_json(p: str, default: Any = None) -> Any:
    try:
        with open(p, encoding='utf-8') as f:
            v = json.load(f)
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


def _write_json_atomic(p: str, data: Dict[str, Any]) -> None:
    tmp = p + '.tmp_mt'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def load_state() -> Dict[str, Any]:
    s = _read_json(STATE_PATH, {}) or {}
    s.setdefault('active_llm', '')
    s.setdefault('active_pid', '')
    s.setdefault('asr_model', '')       # '' = 跟随预算自动；'small' / 'turbo' = 用户单选
    s.setdefault('sep_mode', '')        # '' = 跟随预算自动；'mdx_gpu' / 'roformer_gpu' / 'off' = 用户单选
    s.setdefault('infer_backend', '')   # '' = 自动（有可用显卡默认显卡推理：CUDA 优先、其次 ROCm；否则 CPU）；'cpu'/'cuda'/'rocm' = 用户强制
    s.setdefault('exe_overrides', {})   # 一键部署最小环境装好的 llama-server.exe 路径（按后端）
    s.setdefault('managed_pids', {})
    return s


def save_state(s: Dict[str, Any]) -> None:
    with _LOCK:
        _write_json_atomic(STATE_PATH, s)


def tier_by_key(key: str) -> Optional[Dict[str, Any]]:
    for t in _LLM_TIERS:
        if t['key'] == str(key or ''):
            return t
    return None


def tier_by_pid(pid: str) -> Optional[Dict[str, Any]]:
    for t in _LLM_TIERS:
        if t['pid'] == str(pid or ''):
            return t
    return None


def find_gguf(t: Dict[str, Any]) -> str:
    fname = str(t.get('gguf') or '')
    if not fname:
        return ''
    for d in MODEL_DIRS:
        p = os.path.join(d, fname)
        if os.path.isfile(p):
            return p
    return ''


def _tcp_open(port: int, timeout: float = 0.25) -> bool:
    if not port:
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex(('127.0.0.1', int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _health_ok(port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen('http://127.0.0.1:%d/health' % int(port), timeout=timeout) as r:
            return int(getattr(r, 'status', 200)) == 200
    except Exception:
        return False


def _hw_summary() -> Dict[str, Any]:
    import media_tier_policy as mtp
    h = mtp.hw_info(force=False)
    vt = float(h.get('vram_total_mb') or 0.0) / 1024.0
    vf = float(h.get('vram_free_mb') or 0.0) / 1024.0
    return {
        'has_cuda': bool(h.get('has_cuda')),
        'vram_total_gb': round(vt, 1), 'vram_free_gb': round(vf, 1),
        'ram_gb': round(float(h.get('ram_gb') or 0.0), 1),
        'cpu_cores': int(h.get('cpu_cores') or 0), 'hw_tier': h.get('hw_tier') or '',
    }


_BACKENDS = ('auto', 'cuda', 'rocm', 'cpu')
_BACKEND_LABELS = {
    'auto': '自动（有显卡用显卡）',
    'cuda': 'CUDA（NVIDIA 显卡）',
    'rocm': 'ROCm（AMD 显卡）',
    'cpu': 'CPU（纯处理器）',
}


def _gpu_vendors() -> Dict[str, Any]:
    """从 hw_policy 的显卡名列表判断 NVIDIA / AMD 厂商（只读，不安装任何东西）。"""
    names: List[str] = []
    try:
        import hw_policy
        info = hw_policy._gpu_base_info() or {}
        names = [str(x) for x in (info.get('gpu_names') or []) if x]
    except Exception:
        names = []
    low = [n.lower() for n in names]
    has_nv = any(('nvidia' in n or 'geforce' in n or 'quadro' in n or 'rtx' in n or 'gtx' in n) for n in low)
    has_amd = any(('amd' in n or 'radeon' in n or 'advanced micro' in n) for n in low)
    return {'names': names, 'has_nvidia': has_nv, 'has_amd': has_amd}


def _llama_exe_candidates(backend: str) -> List[str]:
    env_key = {'cuda': 'BM_LLAMA_CUDA_EXE', 'rocm': 'BM_LLAMA_ROCM_EXE', 'cpu': 'BM_LLAMA_CPU_EXE'}.get(backend, '')
    out: List[str] = []
    if env_key and os.environ.get(env_key):
        out.append(os.environ[env_key])
    if backend == 'rocm':
        out += [r'D:\AI\llama-rocm\llama-server.exe', r'D:\AI\llama12974-rocm\llama-server.exe',
                os.path.join(os.path.dirname(LLAMA_EXE), 'llama-server-rocm.exe'),
                os.path.join(os.path.dirname(LLAMA_EXE), 'llama-server-hip.exe')]
    elif backend == 'cpu':
        out += [r'D:\AI\llama-cpu\llama-server.exe', r'D:\AI\llama12974-cpu\llama-server.exe', LLAMA_EXE]
    else:
        out += [LLAMA_EXE, r'D:\AI\llama12974-cuda\llama-server.exe']
    return out


def _find_exe_for(backend: str) -> str:
    """按「最小环境部署登记过的路径 → 约定路径 → 环境变量」顺序找某后端可用的 llama-server.exe。"""
    try:
        ov = (load_state().get('exe_overrides') or {})
        p = str(ov.get(backend) or '')
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    for p in _llama_exe_candidates(backend):
        try:
            if p and os.path.isfile(p):
                return p
        except Exception:
            pass
    return ''


def _backend_avail(backend: str, vendors: Optional[Dict[str, Any]] = None,
                   hw: Optional[Dict[str, Any]] = None) -> Any:
    """返回 (available, reason)。"""
    vendors = vendors or _gpu_vendors()
    hw = hw or _hw_summary()
    if backend == 'cpu':
        exe = _find_exe_for('cpu')
        if not exe:
            return False, '未找到可用的 llama-server 运行时（可点「一键部署最小环境」自动下载安装）'
        return True, 'CPU 推理（不占用显卡）'
    if backend == 'cuda':
        if not hw.get('has_cuda'):
            return False, '未检测到可用的 NVIDIA CUDA 显卡/驱动'
        exe = _find_exe_for('cuda')
        if not exe:
            return False, '检测到 NVIDIA 显卡，但未找到 llama.cpp CUDA 运行时（可点「一键部署最小环境」自动下载）'
        return True, 'NVIDIA CUDA 加速'
    if backend == 'rocm':
        if not vendors.get('has_amd'):
            return False, '未检测到 AMD 显卡'
        exe = _find_exe_for('rocm')
        if not exe:
            return False, '检测到 AMD 显卡，但未找到 llama.cpp HIP/ROCm 运行时（需 ROCm 版 llama-server，可点「一键部署最小环境」按提示安装）'
        return True, 'AMD ROCm 加速'
    return False, '未知后端'


def resolve_backend(choice: Optional[str] = None) -> Dict[str, Any]:
    """解析推理后端：choice 为空时读 state.infer_backend；''/'auto' = 自动（CUDA→ROCm→CPU）。"""
    s = load_state()
    raw = str(s.get('infer_backend') or '') if choice is None else str(choice or '')
    raw = raw.strip().lower()
    if raw in ('', 'auto', 'gpu'):
        raw = 'auto'
    if raw not in _BACKENDS:
        raw = 'auto'
    hw = _hw_summary()
    vendors = _gpu_vendors()
    chosen = ''
    note = ''
    if raw in ('cuda', 'rocm', 'cpu'):
        ok, why = _backend_avail(raw, vendors, hw)
        if ok:
            chosen = raw
        else:
            note = '所选 %s 不可用（%s），已自动改用默认后端' % (raw.upper(), why)
            raw = 'auto'
    if not chosen:
        for b in ('cuda', 'rocm', 'cpu'):
            ok, _why = _backend_avail(b, vendors, hw)
            if ok:
                chosen = b
                break
    if not chosen:
        chosen = 'cpu'
        note = (note + '；' if note else '') + '未找到 llama-server 运行时（请先点「一键部署最小环境」）'
    exe = _find_exe_for(chosen)
    gpu = chosen in ('cuda', 'rocm')
    return {
        'choice': raw if raw != 'auto' else 'auto',
        'effective': chosen,
        'label': _BACKEND_LABELS.get(chosen, chosen),
        'exe': exe,
        'gpu': gpu,
        'ngl': 99 if gpu else 0,
        'auto_gpu': bool(raw == 'auto' and gpu),
        'note': note,
    }


def _inference_view(hw: Optional[Dict[str, Any]] = None, vendors: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """给前端「大模型推理方式」下拉框用的数据（自动 / CPU / ROCm / CUDA，含可用性与原因）。"""
    hw = hw or _hw_summary()
    vendors = vendors or _gpu_vendors()
    rb = resolve_backend()
    desc = {
        'auto': '默认：有可用显卡时自动在显卡上推理（CUDA 优先，其次 ROCm），没有显卡时自动用 CPU',
        'cuda': '强制用 NVIDIA 显卡（CUDA）推理',
        'rocm': '强制用 AMD 显卡（ROCm/HIP）推理',
        'cpu': '强制用 CPU 推理，不占用显卡',
    }
    opts = []
    for b in _BACKENDS:
        if b == 'auto':
            ok, why = True, '自动选择'
        else:
            ok, why = _backend_avail(b, vendors, hw)
        opts.append({
            'key': b, 'label': _BACKEND_LABELS[b],
            'available': bool(ok), 'reason': ('' if ok else why),
            'desc': desc[b], 'exe': ('' if b == 'auto' else _find_exe_for(b)),
        })
    has_gpu = bool(_backend_avail('cuda', vendors, hw)[0] or _backend_avail('rocm', vendors, hw)[0])
    return {
        'choice': rb['choice'],
        'effective': rb['effective'],
        'label': rb['label'],
        'gpu_default': has_gpu,
        'note': rb.get('note') or '',
        'options': opts,
        'gpus': vendors.get('names') or [],
        'has_cuda': bool(hw.get('has_cuda')),
        'has_amd_gpu': bool(vendors.get('has_amd')),
    }


def set_infer_backend(backend: Any) -> Dict[str, Any]:
    """保存用户选择的推理方式：auto / cpu / rocm / cuda。不可用的后端会被拒绝并说明原因。"""
    b = str(backend or '').strip().lower()
    if b in ('', 'auto', 'gpu'):
        b = 'auto'
    if b not in _BACKENDS:
        return {'ok': False, 'message': '未知推理方式：%s（可选：自动 / CPU / ROCm / CUDA）' % (backend or '空')}
    hw = _hw_summary()
    vendors = _gpu_vendors()
    if b in ('cuda', 'rocm'):
        ok, why = _backend_avail(b, vendors, hw)
        if not ok:
            return {'ok': False, 'message': why, 'inference': _inference_view(hw, vendors)}
    s = load_state()
    s['infer_backend'] = '' if b == 'auto' else b
    save_state(s)
    rb = resolve_backend()
    msg = '推理方式已设为「%s」，当前实际使用：%s' % (_BACKEND_LABELS.get(b, b), rb.get('label'))
    if rb.get('note'):
        msg += '（%s）' % rb['note']
    return {'ok': True, 'message': msg, 'inference': _inference_view(hw, vendors)}



def _tier_hardware(t: Dict[str, Any], hw: Dict[str, Any], gpu_ok: Optional[bool] = None) -> Any:
    """返回 (reachable, mode_label, lock_reason)。占位档一律不开放一键部署。
    gpu_ok=None 沿用 has_cuda 判断；传入 False 表示当前推理方式为 CPU（不按显存放宽）。"""
    if gpu_ok is None:
        gpu_ok = bool(hw.get('has_cuda'))
    if t.get('placeholder'):
        if (not gpu_ok or hw['vram_free_gb'] < t['min_free_vram_gb']) and hw['ram_gb'] < t['cpu_min_ram_gb']:
            return False, '硬件锁定', '硬件锁死：需空闲显存 ≥%.0fGB 或内存 ≥%dGB（当前空闲显存 %.1fGB / 内存 %.0fGB）' % (
                t['min_free_vram_gb'], t['cpu_min_ram_gb'], hw['vram_free_gb'], hw['ram_gb'])
        return False, '未实测占位', '未实测占位档：刻度保留供查看，尚未开放一键部署'
    vram_ok = bool(gpu_ok) and hw['vram_free_gb'] >= float(t['min_free_vram_gb'])
    ram_ok = hw['ram_gb'] >= float(t['min_ram_gb'])
    cpu_ok = hw['ram_gb'] >= float(t['cpu_min_ram_gb'])
    if vram_ok and ram_ok:
        return True, 'GPU 加速', ''
    if cpu_ok:
        return True, '纯 CPU 可跑（较慢）', ''
    return False, '硬件锁定', '硬件锁死：GPU 需空闲显存 ≥%.1fGB（当前 %.1fGB），纯 CPU 兜底需内存 ≥%.0fGB（当前 %.0fGB）' % (
        t['min_free_vram_gb'], hw['vram_free_gb'], t['cpu_min_ram_gb'], hw['ram_gb'])


def _register_profiles_now() -> None:
    """每次调用都可自愈：若 PROFILES / DEFAULT_LOCAL_CANDIDATES 被别的同步逻辑重建，重新补回我们的条目。"""
    import llm_lyric_bridge as br
    import lyric_auto_policy as lap
    for t in _LLM_TIERS:
        if t.get('placeholder'):
            continue
        pid = t['pid']
        prof = br.PROFILES.get(pid)
        if not isinstance(prof, dict) or prof.get('kind') != 'local':
            br.PROFILES[pid] = {
                'kind': 'local',
                'base_url': 'http://127.0.0.1:%d/v1' % int(t['port']),
                'model': 'local',
                'local_port': int(t['port']),
                'label': '本地 %s %s（模型拉杆）' % (t['name'], t['params']),
                'start_hint': '%s -m %s --host 127.0.0.1 --port %d -c 8192 -ngl 99 -t 6 -fa on --jinja --reasoning off' % (
                    LLAMA_EXE, t['gguf'], int(t['port'])),
            }
        if pid not in lap.DEFAULT_LOCAL_CANDIDATES:
            lap.DEFAULT_LOCAL_CANDIDATES = tuple(list(lap.DEFAULT_LOCAL_CANDIDATES) + [pid])


def ensure_registered() -> None:
    """幂等注册自定义本地 profile 到 bridge / lap 候选池，并包装 ensure_local_llm_loaded 支持自动拉起我们的专属端口。

    进程内执行、不写文件；不重启或触碰 18205/18206 进程。
    """
    global _REG_DONE
    try:
        _register_profiles_now()
    except Exception:
        pass
    if _REG_DONE:
        return
    with _LOCK:
        if _REG_DONE:
            return
        try:
            import ai_ability_api as ab
            _register_profiles_now()

            # 重启 8766 后若配置里仍保存着我们选中的非驻留模型，而服务恰好未起，允许现有自动加载入口拉起它
            if not getattr(ab.ensure_local_llm_loaded, '_bm_model_tier_wrapped', False):
                orig_ensure = ab.ensure_local_llm_loaded

                def _wrapped_ensure_local(prefer_id=None, wait_s=30.0, allow_fallback=True, max_candidates=3):
                    t = tier_by_pid(str(prefer_id or ''))
                    if t is not None and not t.get('resident') and not t.get('placeholder'):
                        try:
                            r = ensure_llm_running(t['key'], wait_s=min(float(wait_s or 45.0), 90.0))
                            if r.get('ok'):
                                return r
                            if not allow_fallback:
                                return r
                        except Exception:
                            pass
                    return orig_ensure(prefer_id=prefer_id, wait_s=wait_s, allow_fallback=allow_fallback,
                                       max_candidates=max_candidates)

                _wrapped_ensure_local._bm_model_tier_wrapped = True  # type: ignore[attr-defined]
                ab.ensure_local_llm_loaded = _wrapped_ensure_local

            _REG_DONE = True
        except Exception:
            # 初始化依赖异常时不把锁死置位，下次调用可重试
            raise


def ensure_llm_running(key: str, wait_s: float = 75.0, backend: Optional[str] = None,
                       allow_cpu_degrade: bool = True) -> Dict[str, Any]:
    """确保该档模型进程在监听（只拉起本档专属端口；驻留档只复用不启动）。
    推理方式：默认自动（有可用显卡则用显卡：CUDA 优先，其次 ROCm；否则 CPU），也可传 backend='cpu'/'cuda'/'rocm' 强制。
    显卡后端启动失败（驱动/运行库缺失、显存不足等）时自动降级为 CPU 重试一次（allow_cpu_degrade）。"""
    t = tier_by_key(key)
    if not t or t.get('placeholder'):
        return {'ok': False, 'error': 'invalid_or_placeholder_tier', 'key': key}
    port = int(t['port'])
    rb0 = resolve_backend(backend)
    if _tcp_open(port, 0.3):
        record_tier_usage(t['key'])
        return {'ok': True, 'id': t['pid'], 'port': port, 'already_running': True,
                'backend': rb0.get('effective') or '',
                'note': '端口 %d 已在监听，直接复用（未重复启动进程）' % port}
    if t.get('resident'):
        # 安全边界：绝不代为启动/重启 18205、18206 常驻服务
        return {'ok': False, 'error': 'resident_port_closed', 'port': port,
                'note': '常驻服务端口 %d 当前未监听；按安全约定本功能不代为启动 18205/18206' % port}
    model_path = find_gguf(t)
    if not model_path:
        return {'ok': False, 'error': 'model_missing', 'note': '未找到权重文件 %s' % t['gguf']}

    def _base_env() -> Dict[str, str]:
        try:
            import ai_ability_api as ab
            env = ab._w69_child_env()  # 子进程剥掉 CUDA_VISIBLE_DEVICES=-1，不动主进程环境
        except Exception:
            env = dict(os.environ)
            env.pop('CUDA_VISIBLE_DEVICES', None)
        return dict(env or os.environ)

    def _spawn(rb_use: Dict[str, Any], wait_use: float) -> Dict[str, Any]:
        exe = str(rb_use.get('exe') or '')
        if not exe or not os.path.isfile(exe):
            return {'ok': False, 'error': 'llama_exe_missing',
                    'note': '未找到 llama.cpp 推理运行时（%s）；请先点「一键部署最小环境」自动下载/安装' % (exe or LLAMA_EXE)}
        eff = str(rb_use.get('effective') or 'cpu')
        ngl = 99 if eff in ('cuda', 'rocm') else 0
        args = [
            exe, '-m', model_path, '--alias', '%s-%s' % (t['name'], t['params']),
            '--host', '127.0.0.1', '--port', str(port), '-c', '8192',
            '-ngl', str(ngl), '-t', '6', '-fa', 'on', '--jinja',
            '--reasoning', 'off', '--reasoning-budget', '0',
        ]
        if eff == 'cpu':
            # 强制 CPU：线程数按逻辑核收敛，并禁止 CUDA/HIP 设备
            try:
                import hw_policy as _hp
                _cores = int(_hp.effective_cpu_count() or 6)
            except Exception:
                _cores = int(os.cpu_count() or 6)
            args[args.index('-t') + 1] = str(max(2, min(8, _cores)))
        if t['key'] in ('b4', 'b9'):
            args += ['--cache-type-k', 'q8_0', '--cache-type-v', 'q8_0']

        env = _base_env()
        if eff == 'cpu':
            env['CUDA_VISIBLE_DEVICES'] = '-1'
            env['HIP_VISIBLE_DEVICES'] = '-1'

        log_path = os.path.join(tempfile.gettempdir(), 'bm_model_tier_%s_%d_%s.log' % (t['key'], port, eff))
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        try:
            with open(log_path, 'ab') as logf:
                proc = subprocess.Popen(args, cwd=os.path.dirname(exe), stdin=subprocess.DEVNULL,
                                        stdout=logf, stderr=subprocess.STDOUT, close_fds=True,
                                        creationflags=flags, env=env)
        except Exception as e:
            return {'ok': False, 'error': 'spawn_failed', 'note': str(e)[:200], 'backend': eff}

        s2 = load_state()
        s2['managed_pids'][t['key']] = int(proc.pid)
        save_state(s2)

        deadline = time.time() + float(wait_use)
        while time.time() < deadline:
            if proc.poll() is not None:
                return {'ok': False, 'error': 'process_exited_early', 'exit_code': proc.returncode,
                        'log': log_path, 'backend': eff,
                        'note': 'llama-server（%s）启动后提前退出（exit=%s），日志：%s' % (
                            rb_use.get('label') or eff, proc.returncode, log_path)}
            if _tcp_open(port, 0.3) and _health_ok(port, 1.0):
                return {'ok': True, 'id': t['pid'], 'port': port, 'pid': int(proc.pid), 'already_running': False,
                        'backend': eff,
                        'note': '已在独立端口 %d 启动并就绪（%s）' % (port, rb_use.get('label') or eff)}
            time.sleep(0.6)
        return {'ok': False, 'error': 'startup_timeout', 'log': log_path, 'backend': eff,
                'note': '等待模型就绪超时（%ds，%s）' % (int(wait_use), rb_use.get('label') or eff)}

    r = _spawn(rb0, wait_s)
    if r.get('ok'):
        record_tier_usage(key)
    if (not r.get('ok')) and allow_cpu_degrade and str(rb0.get('effective')) != 'cpu':
        cpu_exe = _find_exe_for('cpu')
        if cpu_exe:
            rb_cpu = dict(resolve_backend('cpu'))
            rb_cpu.update({'effective': 'cpu', 'exe': cpu_exe, 'gpu': False, 'ngl': 0,
                           'label': _BACKEND_LABELS.get('cpu', 'CPU')})
            r_cpu = _spawn(rb_cpu, min(float(wait_s), 90.0))
            if r_cpu.get('ok'):
                record_tier_usage(key)
                r_cpu['degraded'] = 'gpu_to_cpu'
                r_cpu['degrade_reason'] = '显卡后端（%s）启动失败：%s' % (
                    rb0.get('label') or rb0.get('effective'), (r.get('note') or r.get('error') or '')[:140])
                r_cpu['note'] = str(r_cpu.get('note') or '') + '；显卡后端启动失败，已自动降级为 CPU 推理（%s）' % (r.get('error') or '')
            return r_cpu
    return r


def _verify_llama_pid_for_port(pid: int, port: int) -> bool:
    """taskkill 前二次核实：PID 必须是 llama-server 且命令行包含指定 --port；绝不杀 18205/18206/8091。"""
    if not pid or int(port) in PROTECTED_PORTS:
        return False
    try:
        out = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             "(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % int(pid)],
            capture_output=True, timeout=8)
        cmd = (out.stdout or b'').decode('utf-8', 'ignore')
        return 'llama-server' in cmd.lower() and ('--port %d' % int(port)) in cmd and ('--port %d' % int(port)) in cmd
    except Exception:
        return False


def _stop_our_previous_servers(keep_key: str) -> List[str]:
    """只停本模块 state.managed_pids 里登记过、非驻留的旧档服务，保证新档只留一个在跑。"""
    s = load_state()
    mp = dict(s.get('managed_pids') or {})
    stopped: List[str] = []
    for k, pid in list(mp.items()):
        t = tier_by_key(k)
        if t is None or t.get('resident') or t.get('placeholder'):
            continue
        port = int(t['port'])
        if k == keep_key:
            continue
        if _tcp_open(port, 0.25) and _verify_llama_pid_for_port(int(pid or 0), port):
            try:
                subprocess.run(['taskkill', '/PID', str(int(pid)), '/F'], capture_output=True, timeout=10)
                stopped.append('%s（端口 %d）' % (t['name'], port))
            except Exception:
                pass
        mp.pop(k, None)
    s['managed_pids'] = mp
    save_state(s)
    return stopped


def _apply_routing_selection(t: Dict[str, Any]) -> None:
    """让生产歌词（裁判 override + 子集 provider_pid）与 MCP/助手默认 provider 同时指向选中的 pid。"""
    import lyric_auto_policy as lap
    import ai_ability_api as ab
    pid = t['pid']
    # 1) 歌词自适应裁判链：固定首选该模型（不可达时原有安全门自然兜底）
    lap.save_cfg({'provider_order_override': [pid], 'allow_local': True})
    # 2) LLM 子集选词：切换 provider_pid（写 lyric_llm_subset_cfg.json，保留已有其它键）
    cur_sub = _read_json(SUBSET_CFG_PATH, {}) or {}
    cur_sub['provider_pid'] = pid
    _write_json_atomic(SUBSET_CFG_PATH, cur_sub)
    # 3) MCP / 控制台 / 助手默认 resolve_provider(None)：provider_order 首位 + prefer_local + 启用该本地模型
    prefs = ab.load_prefs()
    old_po = list(prefs.get('provider_order') or [])
    prefs['provider_order'] = [pid] + [x for x in old_po if x != pid]
    prefs['prefer_local'] = True
    enl = prefs.get('enabled_local_providers')
    if isinstance(enl, list) and pid not in enl:
        prefs['enabled_local_providers'] = list(enl) + [pid]
    saved = ab.save_prefs(prefs)
    try:
        ab._apply_to_gateways(saved)
    except Exception:
        pass


class DownloadAllChannelsFailed(RuntimeError):
    """多下载渠道全部失败（携带渠道信息，供上层触发自动降级）。"""

    def __init__(self, message: str, tier: Optional[Dict[str, Any]] = None, channels: Optional[List[str]] = None):
        RuntimeError.__init__(self, message)
        self.tier = tier
        self.channels = list(channels or [])


def _tier_download_urls(t: Dict[str, Any]) -> List[str]:
    """展开某档的全部下载渠道：hf-mirror 与 huggingface 官方互为备用（保留配置顺序、去重）。"""
    raw: List[str] = []
    v = t.get('urls')
    if isinstance(v, (list, tuple)):
        raw.extend([str(x) for x in v if x])
    if t.get('url'):
        raw.append(str(t['url']))
    out: List[str] = []
    for u in raw:
        u = str(u or '').strip()
        if not u:
            continue
        if u not in out:
            out.append(u)
        if 'hf-mirror.com/' in u:
            alt = u.replace('hf-mirror.com/', 'huggingface.co/')
            if alt not in out:
                out.append(alt)
        elif 'huggingface.co/' in u:
            alt = u.replace('huggingface.co/', 'hf-mirror.com/')
            if alt not in out:
                out.append(alt)
    return out


def _download_if_needed(t: Dict[str, Any], progress_cb) -> str:
    """确保权重在盘：本地已有直接复用；缺失时按「多源轮换 → 逐渠道单源重试」下载，全部失败抛 DownloadAllChannelsFailed。"""
    p = find_gguf(t)
    if p:
        return p
    urls = _tier_download_urls(t)
    if not urls:
        raise DownloadAllChannelsFailed(
            '本机未找到权重 %s（已查 %s），且该档暂未配置已验证下载源；可手动放入权重目录后重试' % (
                t['gguf'], ' / '.join(MODEL_DIRS)), tier=t, channels=[])
    dest_dir = MODEL_DIRS[1] if os.path.isdir(MODEL_DIRS[1]) else MODEL_DIRS[0]
    try:
        os.makedirs(dest_dir, exist_ok=True)
    except Exception:
        pass
    dest = os.path.join(dest_dir, t['gguf'])
    # 严格纪律：目标已存在绝不调用下载器（下载器内部可能删旧文件），只在目标完全不存在时下载
    if os.path.exists(dest):
        return dest
    import ai_packs
    want = int(t.get('bytes') or 0)

    def _mk_cb(tag: str):
        def _cb(done, total, speed):
            if progress_cb:
                pct = int(done * 90 / total) if total else 10
                progress_cb(min(88, max(3, pct)), '正在下载权重（%s）… %.0f / %.0f MB' % (
                    tag, done / 1e6, (total or 0) / 1e6))
        return _cb

    def _stash_bad() -> None:
        """体积不符/半成品改名留存（绝不删除），让下一渠道重新落盘。"""
        try:
            if os.path.isfile(dest):
                os.replace(dest, dest + '.incomplete_%d' % int(time.time()))
        except Exception:
            pass

    def _try(spec_urls: List[str], tag: str) -> Any:
        try:
            ai_packs.download_file((t['gguf'], want, None, list(spec_urls)), dest, progress_cb=_mk_cb(tag))
        except Exception as e:
            return False, str(e)[:200]
        sz = os.path.getsize(dest) if os.path.isfile(dest) else 0
        if want and sz != want:
            _stash_bad()
            return False, '下载完成但文件大小不符（%d != %d）' % (sz, want)
        if sz <= 0:
            return False, '下载完成但文件为空'
        return True, ''

    attempt_log: List[str] = []
    # 1) 首选：把全部渠道一次交给 ai_packs（内部自带分片级多源轮换回退）
    if len(urls) > 1:
        ok, err = _try(urls, '多源轮换')
        if ok:
            return dest
        attempt_log.append('多源轮换失败：' + err)
    # 2) 逐渠道单源重试（某渠道整体不可用/限流/被劫持时换下一个）
    for u in urls:
        if os.path.isfile(dest) and (not want or os.path.getsize(dest) == want):
            return dest
        host = u.split('/')[2] if '://' in u else u[:30]
        ok, err = _try([u], '渠道 %s' % host)
        if ok:
            return dest
        attempt_log.append('%s：%s' % (host, err))
    raise DownloadAllChannelsFailed(
        '全部 %d 个下载渠道均失败（%s）；可稍后重试，或手动把 %s 放入 %s' % (
            len(urls), '；'.join(attempt_log[-3:])[:220], t['gguf'], ' / '.join(MODEL_DIRS)),
        tier=t, channels=urls)


def _pick_degrade_tier(exclude_key: str) -> Optional[Dict[str, Any]]:
    """下载/启动失败时的自动降级候选：本机已有权重或驻留端口在线、且当前硬件可达的档位里取「实测分高、优先免下载」者。"""
    hw = _hw_summary()
    rb = resolve_backend()
    gpu_ok = bool(rb.get('gpu'))
    best = None
    best_rank = -1e9
    for t in _LLM_TIERS:
        if t.get('placeholder') or t.get('key') == str(exclude_key or ''):
            continue
        try:
            reach, _m, _r = _tier_hardware(t, hw, gpu_ok)
        except Exception:
            continue
        if not reach:
            continue
        usable = bool(find_gguf(t))
        if not usable and t.get('resident') and t.get('port') and _tcp_open(int(t['port']), 0.2):
            usable = True
        if not usable:
            continue
        rank = float(t.get('score_n') or 0) * 10.0 + (5.0 if t.get('resident') else 0.0) - float(t.get('size_gb') or 0.0)
        if rank > best_rank:
            best_rank = rank
            best = t
    return best


def deploy_and_activate(key: str, progress_cb=None, auto_degrade: bool = True, _depth: int = 0) -> Dict[str, Any]:
    t = tier_by_key(key)
    if not t:
        return {'ok': False, 'error': 'unknown_tier', 'message': '未知模型档位：%s' % key}
    if t.get('placeholder'):
        return {'ok': False, 'error': 'placeholder_locked', 'message': '14B/34B 为未实测占位刻度，不开放一键部署'}
    hw = _hw_summary()
    rb = resolve_backend()
    ok_hw, mode_lbl, lock_reason = _tier_hardware(t, hw, bool(rb.get('gpu')))
    if not ok_hw:
        return {'ok': False, 'error': 'hardware_locked', 'message': lock_reason or '硬件不足，该档已锁死'}

    ensure_registered()
    if progress_cb:
        progress_cb(5, '检查本地权重与端口…')

    def _degrade(reason_code: str, detail: str, stage_txt: str) -> Optional[Dict[str, Any]]:
        if not (auto_degrade and _depth == 0):
            return None
        fb = _pick_degrade_tier(key)
        if not fb:
            return None
        if progress_cb:
            progress_cb(6, '自动降级：改用本机可用档位「%s」…' % fb['name'])
        r_fb = deploy_and_activate(fb['key'], progress_cb=progress_cb, auto_degrade=False, _depth=1)
        if not r_fb.get('ok'):
            return None
        r_fb['degraded'] = {'from': key, 'from_name': t['name'], 'to': fb['key'], 'to_name': fb['name'],
                            'reason': reason_code, 'detail': str(detail or '')[:200]}
        r_fb['message'] = '%s失败（%s），已自动降级为本机可用档位 %s。%s' % (
            stage_txt, str(detail or '')[:140], fb['name'], r_fb.get('message') or '')
        return r_fb

    try:
        _download_if_needed(t, progress_cb)
    except Exception as e:
        d_err = str(e)[:260]
        r_deg = _degrade('download_failed', d_err, '权重下载（全部渠道）')
        if r_deg:
            return r_deg
        return {'ok': False, 'error': 'download_failed', 'message': d_err,
                'channels': list(getattr(e, 'channels', []) or []),
                'hint': '已尝试全部下载渠道；可稍后重试、手动放入权重，或在推理方式里改用可用后端。'}

    if progress_cb:
        progress_cb(90, '启动/复用模型服务并等待就绪…')
    r_run = ensure_llm_running(key, wait_s=120.0)
    if not r_run.get('ok'):
        s_err = str(r_run.get('note') or r_run.get('error') or '模型服务启动失败')
        r_deg = _degrade(str(r_run.get('error') or 'ensure_failed'), s_err, '模型启动')
        if r_deg:
            return r_deg
        return {'ok': False, 'error': r_run.get('error') or 'ensure_failed',
                'message': s_err, 'detail': r_run}

    if progress_cb:
        progress_cb(96, '切换歌词与 MCP 默认模型…')
    _apply_routing_selection(t)

    stopped = []
    if not t.get('resident'):
        stopped = _stop_our_previous_servers(keep_key=key)

    s = load_state()
    s['active_llm'] = key
    s['active_pid'] = t['pid']
    save_state(s)

    msg = '已启用 %s（%s · %s）' % (t['name'], t['params'], mode_lbl)
    eff = r_run.get('backend') or rb.get('effective') or ''
    if eff:
        msg += '；推理后端：%s' % _BACKEND_LABELS.get(eff, eff)
    if r_run.get('already_running'):
        msg += '；服务已在运行直接复用'
    if t.get('resident'):
        msg += '；复用常驻端口 %d（未动进程）' % int(t['port'])
    if stopped:
        msg += '；已关闭上一个自管模型：' + '、'.join(stopped)
    if r_run.get('degraded') == 'gpu_to_cpu':
        msg += '；显卡后端启动失败，已自动降级为 CPU 推理'
    msg += '。歌词选词与 MCP 默认模型已同步切到 %s。' % t['pid']
    return {
        'ok': True, 'key': key, 'pid': t['pid'], 'port': int(t['port']),
        'mode_label': mode_lbl, 'already_running': bool(r_run.get('already_running')),
        'backend': eff, 'degraded_cpu': (r_run.get('degraded') == 'gpu_to_cpu'),
        'degrade_reason': r_run.get('degrade_reason') or '',
        'stopped_previous': stopped, 'message': msg,
        'note_workflow': '本档实测推荐提示词工作流：%s；选词基准：%s' % (t['workflow'], t['score_text']),
    }


def reset_auto_routing() -> Dict[str, Any]:
    """恢复生产默认自动选型（不杀任何进程，P0/常驻服务不动）。"""
    import lyric_auto_policy as lap
    import ai_ability_api as ab
    lap.save_cfg({'provider_order_override': []})
    cur_sub = _read_json(SUBSET_CFG_PATH, {}) or {}
    cur_sub['provider_pid'] = 'local_spark_1_7b'
    _write_json_atomic(SUBSET_CFG_PATH, cur_sub)
    prefs = ab.load_prefs()
    # 从保存顺序中去掉我们专属端口的自定义 pid，保留系统内置模型顺序
    custom_pids = {t['pid'] for t in _LLM_TIERS if not t.get('resident')}
    po = [x for x in (prefs.get('provider_order') or []) if x not in custom_pids]
    prefs['provider_order'] = po or None
    saved = ab.save_prefs(prefs)
    s = load_state()
    s['active_llm'] = ''
    s['active_pid'] = ''
    save_state(s)
    return {'ok': True, 'message': '已恢复自动选型（歌词子集回到默认 Spark-1.7B；18205/18206 常驻服务未动）'}


def set_asr_sep(asr_model: Optional[str] = None, sep_mode: Optional[str] = None) -> Dict[str, Any]:
    s = load_state()
    if asr_model is not None:
        am = str(asr_model).strip().lower()
        if am not in ('', 'small', 'turbo'):
            return {'ok': False, 'message': '非法 ASR 档位（可选 small / turbo）'}
        s['asr_model'] = am
    if sep_mode is not None:
        sm = str(sep_mode).strip().lower()
        if sm not in ('', 'off', 'mdx_gpu', 'roformer_gpu'):
            return {'ok': False, 'message': '非法人声分离档位'}
        s['sep_mode'] = sm
    save_state(s)
    import media_tier_policy as mtp
    asr_p = mtp.resolve_asr_plan()
    sep_p = mtp.resolve_sep_plan(for_manual=True)
    return {'ok': True, 'asr_plan': {'model_id': asr_p.get('model_id'), 'label': asr_p.get('label'), 'reason': asr_p.get('reason')},
            'sep_plan': {'mode': sep_p.get('mode'), 'label': sep_p.get('label'), 'auto': sep_p.get('auto')},
            'message': '已保存单选：识别 %s ｜ 分离 %s' % (asr_p.get('label'), sep_p.get('label'))}


def _load_mcp_scores() -> Dict[str, Any]:
    return _read_json(SCORES_PATH, {}) or {}


def _mcp_view(t: Dict[str, Any], sc: Dict[str, Any]) -> Dict[str, Any]:
    if t.get('placeholder'):
        return {'grade': '未测', 'score': None, 'summary': '占位档未实测；仅作滑杆刻度参考，不代表已具备 MCP 能力。', 'tested': False}
    r = sc.get(t['key']) or {}
    if not r:
        return {'grade': '未测', 'score': None, 'summary': 'MCP 实操小基准未跑/未收录，暂不编造等级。', 'tested': False}
    grade = str(r.get('grade') or 'C')
    summary = str(r.get('summary') or '')
    return {
        'grade': grade, 'score': r.get('score'), 'summary': summary,
        'tool_ok': r.get('tool_ok'), 'json_ok': r.get('json_ok'), 'safety_ok': r.get('safety_ok'),
        'violations': r.get('violations'), 'native_tools': r.get('native_tools'),
        'avg_s': r.get('avg_s'), 'tested': True, 'tested_at': r.get('tested_at'),
    }


def recommend_minimal_combo(tiers_view: List[Dict[str, Any]]) -> Dict[str, Any]:
    """推荐支持“歌词 + MCP 整套工作流”的最少（参数量最小）模型：歌词分 ≥26 且 MCP 等级 S/A/B 且本机可达。"""
    grade_rank = {'S': 4, 'A': 3, 'B': 2, 'C': 1}
    cands = [v for v in tiers_view if v.get('reachable') and not v.get('placeholder')
             and (v.get('score_n') or 0) >= 26
             and grade_rank.get((v.get('mcp') or {}).get('grade') or '', 0) >= 2]
    if not cands:
        # 兜底：退到可达且歌词分最高档
        reach = [v for v in tiers_view if v.get('reachable') and not v.get('placeholder')]
        if not reach:
            return {'key': '', 'reason': '当前硬件无可用档位'}
        best = sorted(reach, key=lambda x: x['idx'])[0]
        return {'key': best['key'], 'reason': '保守兜底选体积最小可达档（MCP 实测数据未齐）'}
    best = sorted(cands, key=lambda x: x['idx'])[0]
    return {
        'key': best['key'],
        'reason': '支持“歌词 + MCP”整套工作流的参数最小组合：%s（歌词 %s，MCP %s 级）' % (
            best['name'], best['score_text'], best['mcp']['grade']),
        'note': '默认每类只激活 1 个模型；除非你愿意加预算或降预算，否则无需再加其它模型。',
    }


def get_state() -> Dict[str, Any]:
    try:
        ensure_registered()
    except Exception:
        pass
    hw = _hw_summary()
    s = load_state()
    sc = _load_mcp_scores()
    import media_tier_policy as mtp

    rb = resolve_backend()
    gpu_ok = bool(rb.get('gpu'))
    inf_view = _inference_view(hw)

    active_key_saved = str(s.get('active_llm') or '')
    tiers_view: List[Dict[str, Any]] = []
    max_reach_idx = 0
    for t in _LLM_TIERS:
        reach, mode_lbl, lock_reason = _tier_hardware(t, hw, gpu_ok)
        if reach and not t.get('placeholder'):
            max_reach_idx = max(max_reach_idx, int(t['idx']))
        gp = find_gguf(t)
        running = bool(t['port'] and _tcp_open(int(t['port']), 0.2))
        is_active = bool(active_key_saved and active_key_saved == t['key'])
        v = dict(t)
        v.pop('url', None)
        v.pop('urls', None)
        v['downloaded'] = bool(gp)
        v['local_path'] = gp
        v['running'] = running
        v['reachable'] = bool(reach)
        v['lock_reason'] = lock_reason or ''
        v['mode_label'] = mode_lbl
        v['active'] = is_active
        v['resident'] = bool(t.get('resident'))
        v['placeholder'] = bool(t.get('placeholder'))
        v['mcp'] = _mcp_view(t, sc)
        tiers_view.append(v)

    rec = recommend_minimal_combo(tiers_view)
    try:
        asr_p = mtp.resolve_asr_plan()
    except Exception:
        asr_p = {}
    try:
        sep_p = mtp.resolve_sep_plan(for_manual=True)
    except Exception:
        sep_p = {}

    jobs_list = sorted([dict(j) for j in _JOBS.values()], key=lambda x: x.get('started_at') or 0, reverse=True)[:5]
    return {
        'ok': True,
        'hw': hw,
        'tiers': tiers_view,
        'max_reachable_idx': max_reach_idx,
        'active_llm': active_key_saved,
        'active_pid': s.get('active_pid') or '',
        'inference': inf_view,
        'env': env_status(),
        'recommend': rec,
        'asr': {
            'override': s.get('asr_model') or '',
            'current': {'model_id': asr_p.get('model_id'), 'label': asr_p.get('label'), 'reason': asr_p.get('reason')},
            'options': [
                {'key': 'small', 'label': 'Whisper Small（省资源轻快档）', 'desc': 'CPU int8 或低显存 GPU 都能跑，适合后台常驻与弱机；单选后锁定使用 Small。'},
                {'key': 'turbo', 'label': 'Whisper Large-v3-Turbo（高准度档）', 'desc': '需要约 2~3GB 空闲显存（GPU FP16）或 ≥16GB 内存；转写更准，占资源也更高。'},
            ],
        },
        'sep': {
            'override': s.get('sep_mode') or '',
            'current': {'mode': sep_p.get('mode'), 'label': sep_p.get('label'), 'auto': sep_p.get('auto')},
            'options': [
                {'key': 'mdx_gpu', 'label': 'MDX-Net GPU（轻快补强档）', 'desc': '约 15~20s/首、需约 2GB 空闲显存，低置信时自动补强。'},
                {'key': 'roformer_gpu', 'label': 'BS-RoFormer GPU（高精度档）', 'desc': '人声最干净，但首次分离约 80~120s/首、需约 5.5GB 空闲显存。'},
                {'key': 'off', 'label': '默认关闭自动分离（手动按钮仍可用）', 'desc': '省算力：好歌不跑分离，避免每首多花 1~2 分钟。'},
            ],
        },
        'jobs': jobs_list,
        'boundaries': {
            'resident_ports': [18205, 18206],
            'note': '18205 / 18206 常驻服务只复用不重启；切换非驻留档时只关闭本功能自己启动的旧模型进程。14B/34B 未实测且受硬件锁保护。',
            'mcp_scale': 'MCP 等级来自本地 10 题真实 MCP 工具小基准（工具选对/参数 JSON/权限安全），与歌词选词分分开标注。',
        },
    }


def env_status() -> Dict[str, Any]:
    """最小运行环境体检 + 手动部署指引（供前端「一键部署最小环境」与部署说明展示）。"""
    vendors = _gpu_vendors()
    hw = _hw_summary()
    rb = resolve_backend()
    exes = {b: _find_exe_for(b) for b in ('cuda', 'rocm', 'cpu')}
    model_dirs = [{'path': d, 'exists': os.path.isdir(d)} for d in MODEL_DIRS]
    ready = bool(rb.get('exe'))
    return {
        'ok': True,
        'ready': ready,
        'effective_backend': rb.get('effective'),
        'label': rb.get('label'),
        'gpu_names': vendors.get('names') or [],
        'has_cuda': bool(hw.get('has_cuda')),
        'has_amd_gpu': bool(vendors.get('has_amd')),
        'executables': exes,
        'model_dirs': model_dirs,
        'download_channels': ['hf-mirror.com', 'huggingface.co'],
        'steps': [
            '1. 确认显卡驱动：NVIDIA 显卡装好官方驱动即可（CUDA 版 llama.cpp 运行时由下一步自动下载）；AMD 显卡需要 ROCm/HIP 版 llama-server.exe（可放到 D:\\AI\\llama-rocm\\ 或设置环境变量 BM_LLAMA_ROCM_EXE 指向它）。',
            '2. 点「一键部署最小环境」：自动检查/创建模型目录，下载并解压最小 llama.cpp 推理运行时（有 NVIDIA 显卡优先 CUDA 版，失败或没有显卡则用 CPU 版）；不会动已有模型权重，也不会重启 18205/18206 常驻服务。',
            '3. 在「推理方式」下拉框选择：自动（默认，有显卡就用显卡：CUDA 优先，其次 ROCm）/ CPU / ROCm / CUDA。',
            '4. 再点模型档位的「一键部署」：缺权重时自动从 hf-mirror.com 与 huggingface.co 多通道下载；某渠道失败自动换下一个，全部失败或启动失败会自动降级到本机已有档位并在结果里注明。',
        ],
        'manual': {
            'llama_cpp': 'https://github.com/ggml-org/llama.cpp/releases',
            'llama_cpp_note': '（Windows 选 *-bin-win-cuda-* / *-bin-win-cpu-* / *-bin-win-hip-* 的 x64 zip，解压后让 llama-server.exe 位于 D:\\AI\\llama12974\\ 或 D:\\AI\\llama-cpu\\ / D:\\AI\\llama-rocm\\）',
            'models_dir': MODEL_DIRS,
            'exe_default': LLAMA_EXE,
        },
    }


def _gh_release_assets(timeout: float = 15.0) -> Any:
    """查询 llama.cpp 最新 Release 资产列表（用于「一键部署最小环境」）。"""
    url = 'https://api.github.com/repos/ggml-org/llama.cpp/releases/latest'
    req = urllib.request.Request(url, headers={'User-Agent': 'bm-model-tier/1.0', 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode('utf-8', 'replace'))
    assets = []
    for a in (data.get('assets') or []):
        assets.append({'name': str(a.get('name') or ''), 'url': str(a.get('browser_download_url') or ''),
                       'size': int(a.get('size') or 0)})
    return str(data.get('tag_name') or ''), assets


def _pick_runtime_asset(assets: List[Dict[str, Any]], effective: str) -> Optional[Dict[str, Any]]:
    pats = {
        'cuda': ('win-cuda-12', 'win-cuda-11', 'win-cuda', 'cuda-x64'),
        'rocm': ('win-hip', 'win-rocm', 'hip-x64', 'rocm-x64'),
        'cpu': ('win-cpu', 'win-vulkan', 'cpu-x64'),
    }.get(effective) or ('win-cpu',)
    for pat in pats:
        for a in assets:
            nm = str(a.get('name') or '').lower()
            if nm.endswith('.zip') and pat in nm and 'arm64' not in nm and 'x64' in nm:
                return a
    return None


def _http_download(url: str, dst: str, progress_cb=None, timeout: float = 60.0, max_s: float = 1800.0) -> int:
    req = urllib.request.Request(url, headers={'User-Agent': 'bm-model-tier/1.0'})
    t0 = time.time()
    got = 0
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dst, 'wb') as f:
        cl = r.headers.get('Content-Length')
        total = int(cl) if cl and str(cl).isdigit() else 0
        while True:
            b = r.read(256 * 1024)
            if not b:
                break
            f.write(b)
            got += len(b)
            if progress_cb:
                progress_cb(got, total or got)
            if time.time() - t0 > max_s:
                raise RuntimeError('下载超时')
    return got


def _install_min_runtime(effective: str, progress_cb=None) -> Dict[str, Any]:
    """最小 llama.cpp 运行时部署：优先复用已有 exe；缺失时从 GitHub Release 下载对应后端 zip 并解压。
    只新增文件，不删除任何已有文件；返回 {ok, exe, note/message}。"""
    existing = _find_exe_for(effective)
    if existing:
        return {'ok': True, 'skipped': True, 'exe': existing, 'note': '已找到 llama-server 运行时：%s' % existing}
    target_dir = {'cuda': r'D:\AI\llama12974', 'rocm': r'D:\AI\llama-rocm', 'cpu': r'D:\AI\llama-cpu'}.get(effective) or r'D:\AI\llama-cpu'
    try:
        tag, assets = _gh_release_assets()
    except Exception as e:
        return {'ok': False, 'error': 'release_query_failed',
                'message': '无法访问 llama.cpp Release 列表（%s）。请按「部署指引」手动下载 Windows 运行时并解压到 %s' % (str(e)[:120], target_dir)}
    a = _pick_runtime_asset(assets, effective)
    if not a and effective == 'cuda':
        a = _pick_runtime_asset(assets, 'cpu')
    if not a:
        return {'ok': False, 'error': 'asset_not_found',
                'message': 'Release %s 未找到适用于 %s 的 Windows 运行时 zip；请按「部署指引」手动下载' % (tag, effective)}
    pref = os.environ.get('BM_GH_MIRROR_PREFIX', '').rstrip('/')
    urls = [a['url']]
    if pref:
        urls.insert(0, pref + '/' + a['url'])
    tmp_zip = os.path.join(tempfile.gettempdir(), 'bm_llama_runtime_%s.zip' % re.sub(r'[^0-9A-Za-z_.-]', '_', str(a['name'])))
    last_err = ''
    for u in urls:
        try:
            def _cb(got, tot, _name=a['name']):
                if progress_cb:
                    pct = 10 + int(got * 65 / tot) if tot else 40
                    progress_cb(min(78, max(10, pct)), '正在下载 llama.cpp 运行时（%s）… %.0f / %.0f MB' % (_name, got / 1e6, (tot or 0) / 1e6))
            _http_download(u, tmp_zip, progress_cb=_cb)
            last_err = ''
            break
        except Exception as e:
            last_err = str(e)[:160]
    if last_err:
        return {'ok': False, 'error': 'download_failed',
                'message': '最小运行时下载失败（%s）；请按「部署指引」手动下载：%s' % (last_err, a['url'])}
    try:
        import zipfile
        os.makedirs(target_dir, exist_ok=True)
        if progress_cb:
            progress_cb(82, '正在解压 llama.cpp 运行时到 %s …' % target_dir)
        with zipfile.ZipFile(tmp_zip) as zf:
            for zi in zf.infolist():
                name = str(zi.filename or '').replace('\\', '/')
                if name.startswith('/') or '..' in name.split('/'):
                    continue
                zf.extract(zi, target_dir)
    except Exception as e:
        return {'ok': False, 'error': 'extract_failed', 'message': '运行时解压失败：%s' % str(e)[:160]}
    found = ''
    try:
        for root, _dirs, files in os.walk(target_dir):
            for fn in files:
                if str(fn).lower() == 'llama-server.exe':
                    found = os.path.join(root, fn)
                    break
            if found:
                break
    except Exception:
        found = ''
    if not found:
        return {'ok': False, 'error': 'exe_not_found', 'message': '解压完成但未在 %s 找到 llama-server.exe' % target_dir}
    s = load_state()
    ov = s.setdefault('exe_overrides', {})
    ov[effective] = found
    save_state(s)
    if progress_cb:
        progress_cb(95, '运行时已安装：%s' % found)
    return {'ok': True, 'exe': found, 'dir': target_dir, 'tag': tag, 'asset': a['name'],
            'note': '已安装 llama.cpp %s 运行时（%s）：%s' % (tag, a['name'], found)}


def start_env_job() -> Dict[str, Any]:
    """一键部署最小运行环境（llama.cpp 推理运行时 + 模型目录）：优先当前/自动后端，失败自动降级 CPU 版。"""
    with _LOCK:
        old_jid = _ACTIVE_JOB_BY_KEY.get('env')
        if old_jid and _JOBS.get(old_jid, {}).get('status') == 'running':
            return {'ok': True, 'job_id': old_jid, 'already_running': True}
        jid = 'env_%d' % int(time.time() * 1000)
        job = {'job_id': jid, 'key': 'env', 'status': 'running', 'pct': 1,
               'step': '检查最小运行环境…', 'started_at': time.time(), 'result': None}
        _JOBS[jid] = job
        _ACTIVE_JOB_BY_KEY['env'] = jid

    def _run():
        def _cb(pct, step):
            job['pct'] = int(pct)
            job['step'] = str(step)
        try:
            created = []
            for d in MODEL_DIRS:
                try:
                    if not os.path.isdir(d):
                        os.makedirs(d, exist_ok=True)
                        created.append(d)
                except Exception:
                    pass
            rb = resolve_backend()
            need = rb.get('effective') or 'cpu'
            r = _install_min_runtime(need, progress_cb=_cb)
            degraded = ''
            if not r.get('ok') and need != 'cpu':
                _cb(8, '主要后端运行时安装失败，自动降级尝试 CPU 版最小运行时…')
                r_cpu = _install_min_runtime('cpu', progress_cb=_cb)
                if r_cpu.get('ok'):
                    r = r_cpu
                    degraded = 'gpu_runtime_to_cpu'
            if r.get('ok'):
                rb2 = resolve_backend()
                res = {'ok': True, 'exe': r.get('exe'), 'skipped': bool(r.get('skipped')),
                       'backend': rb2.get('effective'), 'backend_label': rb2.get('label'),
                       'degraded': degraded, 'created_dirs': created,
                       'message': (r.get('note') or '最小运行环境已就绪') + (
                           '；当前推理方式：%s' % rb2.get('label') + ('（已自动降级为 CPU 运行时）' if degraded else ''))}
            else:
                res = {'ok': False, 'error': r.get('error') or 'env_deploy_failed',
                       'message': r.get('message') or '最小运行环境部署失败',
                       'guide': env_status().get('steps')}
            job['status'] = 'done' if res.get('ok') else 'error'
            job['pct'] = 100
            job['result'] = res
            job['step'] = str(res.get('message') or '')[:300]
        except Exception as e:
            job['status'] = 'error'
            job['step'] = '环境部署异常：%s' % str(e)[:200]
            job['result'] = {'ok': False, 'error': 'exception', 'message': str(e)[:200]}
        job['finished_at'] = time.time()

    th = threading.Thread(target=_run, name='bm-model-tier-env', daemon=True)
    th.start()
    return {'ok': True, 'job_id': jid, 'status': 'running'}


def start_deploy_job(key: str, asr_model: Optional[str] = None, sep_mode: Optional[str] = None) -> Dict[str, Any]:
    t = tier_by_key(key)
    if not t or t.get('placeholder'):
        return {'ok': False, 'message': '该档位为未实测占位或不存在，不能一键部署'}
    ensure_registered()
    with _LOCK:
        old_jid = _ACTIVE_JOB_BY_KEY.get(key)
        if old_jid and _JOBS.get(old_jid, {}).get('status') == 'running':
            return {'ok': True, 'job_id': old_jid, 'already_running': True}
        jid = 'mt_%d_%s' % (int(time.time() * 1000), key)
        job = {'job_id': jid, 'key': key, 'status': 'running', 'pct': 1, 'step': '已提交一键部署任务',
               'started_at': time.time(), 'result': None}
        _JOBS[jid] = job
        _ACTIVE_JOB_BY_KEY[key] = jid

    def _run():
        def _cb(pct, step):
            job['pct'] = int(pct)
            job['step'] = str(step)

        try:
            r = deploy_and_activate(key, progress_cb=_cb)
            extra_msg = ''
            if asr_model is not None or sep_mode is not None:
                r_asr = set_asr_sep(asr_model=asr_model, sep_mode=sep_mode)
                extra_msg = ' ｜ ' + str(r_asr.get('message') or '')
            job['status'] = 'done' if r.get('ok') else 'error'
            job['pct'] = 100
            job['result'] = r
            job['step'] = str(r.get('message') or '') + extra_msg
        except Exception as e:
            import traceback
            job['status'] = 'error'
            job['step'] = '部署异常：%s' % str(e)[:200]
            job['result'] = {'ok': False, 'message': str(e)[:200], 'trace': traceback.format_exc()[-400:]}
        job['finished_at'] = time.time()

    th = threading.Thread(target=_run, name='bm-model-tier-deploy-' + key, daemon=True)
    th.start()
    return {'ok': True, 'job_id': jid, 'status': 'running'}


def get_job(job_id: str = '') -> Dict[str, Any]:
    jid = str(job_id or '').strip()
    if jid:
        j = _JOBS.get(jid)
        if not j:
            return {'ok': False, 'message': 'job_not_found'}
        return {'ok': True, 'job': j}
    running = [j for j in _JOBS.values() if j.get('status') == 'running']
    running.sort(key=lambda x: x.get('started_at') or 0, reverse=True)
    if running:
        return {'ok': True, 'job': running[0]}
    recent = sorted(_JOBS.values(), key=lambda x: x.get('started_at') or 0, reverse=True)
    return {'ok': True, 'job': recent[0] if recent else None}


# ============================================================================
# W93D 懒加载：非驻留本地模型「闲置自动卸载」
# 设计边界（与模块头部一致）：
# - 只回收本模块登记过（state.managed_pids）、命令行核实为对应 llama-server 的
#   非驻留档进程；18205/18206（1B/1.7B 驻留）与 8091 永不触碰。
# - 不确定的一律不动：PID 核实失败 / 从未记录使用时间 / 模型缺失 → 跳过本巡检。
# - 可一键关闭（lazy_model_cfg.json: {"enabled": false}），行为完全可回退。
# ============================================================================

_LAZY_LOCK = threading.Lock()
_LAST_USED: Dict[str, float] = {}   # tier key -> 最后一次确认使用的 monotonic 时间
_REAPER_THREAD: Optional[threading.Thread] = None
_REAPER_STOP = threading.Event()


def _coerce_bool(v: Any, default: bool = True) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() in ('1', 'true', 'yes', 'on', 'y', '开')
    return default


def _coerce_float(v: Any, default: float, floor: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return float(default)
    return max(float(floor), f)


def _coerce_int(v: Any, default: int, floor: int) -> int:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return int(default)
    return max(int(floor), n)


def load_lazy_cfg(path: Optional[str] = None) -> Dict[str, Any]:
    """读取懒加载配置（缺失/损坏时回退默认值；字段做类型收敛与下限钳制）。"""
    p = str(path or LAZY_CFG_PATH)
    raw = _read_json(p, {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    merged = dict(LAZY_CFG_DEFAULTS)
    merged.update({k: raw[k] for k in LAZY_CFG_DEFAULTS if k in raw})
    cfg = {
        'enabled': _coerce_bool(merged.get('enabled'), True),
        'idle_ttl_min': _coerce_float(merged.get('idle_ttl_min'), LAZY_CFG_DEFAULTS['idle_ttl_min'], 1.0),
        'check_interval_sec': _coerce_int(merged.get('check_interval_sec'), LAZY_CFG_DEFAULTS['check_interval_sec'], 15),
    }
    return cfg


def save_lazy_cfg(cfg: Dict[str, Any], path: Optional[str] = None) -> Dict[str, Any]:
    """合并保存懒加载配置（只覆盖已知键），返回收敛后的配置。"""
    cur = load_lazy_cfg(path)
    for k in LAZY_CFG_DEFAULTS:
        if k in (cfg or {}):
            cur[k] = cfg[k]
    out = {
        'enabled': _coerce_bool(cur.get('enabled'), True),
        'idle_ttl_min': _coerce_float(cur.get('idle_ttl_min'), 20.0, 1.0),
        'check_interval_sec': _coerce_int(cur.get('check_interval_sec'), 60, 15),
    }
    try:
        _write_json_atomic(str(path or LAZY_CFG_PATH), out)
    except Exception:
        pass
    return out


def record_tier_usage(key: str, now: Optional[float] = None) -> None:
    """记录某档模型「刚刚被用到」；由 ensure_llm_running 成功路径与外部调用方触发。"""
    k = str(key or '')
    if not k:
        return
    with _LAZY_LOCK:
        _LAST_USED[k] = float(now if now is not None else time.time())
    try:
        s = load_state()
        lu = s.setdefault('last_used', {})
        if lu.get(k) != _LAST_USED[k]:
            lu[k] = _LAST_USED[k]
            save_state(s)
    except Exception:
        pass


def _get_last_used(key: str) -> Optional[float]:
    with _LAZY_LOCK:
        v = _LAST_USED.get(str(key))
        if v is not None:
            return float(v)
    s = load_state()
    try:
        v = (s.get('last_used') or {}).get(str(key))
        return float(v) if v else None
    except Exception:
        return None


def lazy_unload_candidates(now: Optional[float] = None, cfg: Optional[Dict[str, Any]] = None,
                           tiers: Optional[List[Dict[str, Any]]] = None,
                           last_used_map: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """纯决策函数（便于单测）：返回「端口在监听 + 已闲置超 TTL + 非驻留」的候选档位。

    决策只看数据，不做任何 IO 副作用；是否真的 kill 由 reap_once 决定。
    """
    c = cfg or load_lazy_cfg()
    now_v = float(now if now is not None else time.time())
    ttl = float(c.get('idle_ttl_min') or 20.0) * 60.0
    out: List[Dict[str, Any]] = []
    for t in (tiers if tiers is not None else _LLM_TIERS):
        if not t or t.get('resident') or t.get('placeholder'):
            continue
        port = int(t.get('port') or 0)
        if port <= 0 or int(port) in PROTECTED_PORTS:
            continue
        if last_used_map is not None:
            lu = last_used_map.get(str(t.get('key')))
        else:
            lu = _get_last_used(str(t.get('key')))
        if lu is None:
            continue  # 从未记录使用时间的一律不动（保守）
        if now_v - float(lu) > ttl:
            out.append({'key': t['key'], 'pid_id': t['pid'], 'port': port, 'name': t.get('name')})
    return out


def reap_once(now: Optional[float] = None, cfg: Optional[Dict[str, Any]] = None,
              port_probe: Optional[Any] = None, verify: Optional[Any] = None,
              kill: Optional[Any] = None, tiers: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """执行一轮闲置回收。注入点便于单测；默认使用真实 TCP 探测 / PID 核实 / taskkill。

    返回 {'enabled', 'stopped': [..], 'skipped': [..]}；任何异常都不外抛。
    """
    c = cfg or load_lazy_cfg()
    res: Dict[str, Any] = {'enabled': bool(c.get('enabled')), 'stopped': [], 'skipped': []}
    if not c.get('enabled'):
        return res
    probe = port_probe if port_probe is not None else _tcp_open
    verify_fn = verify if verify is not None else _verify_llama_pid_for_port
    kill_fn = kill if kill is not None else _kill_pid
    s = load_state()
    mp = dict(s.get('managed_pids') or {})
    cand_list = lazy_unload_candidates(now=now, cfg=c, tiers=tiers)
    cands = {str(c['key']): c for c in cand_list}
    dirty = False
    # 先无条件清理登记表里「端口已不在监听」的陈旧 PID（仅限本模块可管理的非驻留档）
    for k in list(mp.keys()):
        if str(k) in cands:
            continue
        t = tier_by_key(str(k))
        if t is None or t.get('resident') or t.get('placeholder'):
            continue
        port = int(t.get('port') or 0)
        if port <= 0 or int(port) in PROTECTED_PORTS:
            continue
        try:
            listening = bool(probe(port, 0.25))
        except Exception:
            listening = True
        if not listening:
            mp.pop(k, None)
            dirty = True
            res['skipped'].append('%s: 端口 %d 未监听，清理登记' % (k, port))
    for key, cnd in cands.items():
        port = int(cnd['port'])
        pid = int(mp.get(key) or 0)
        try:
            listening = bool(probe(port, 0.25))
        except Exception:
            listening = True  # 探测失败按“在监听”处理（保守，不误判）
        if not listening:
            if key in mp:
                mp.pop(key, None)
                dirty = True
            res['skipped'].append('%s: 端口 %d 未监听，清理登记' % (key, port))
            continue
        if not pid or not verify_fn(pid, port):
            res['skipped'].append('%s: 端口 %d 在监听但 PID 未登记/核实失败，不动' % (key, port))
            continue
        try:
            ok = bool(kill_fn(pid))
        except Exception:
            ok = False
        if ok:
            mp.pop(key, None)
            dirty = True
            with _LAZY_LOCK:
                _LAST_USED.pop(key, None)
            res['stopped'].append('%s（端口 %d，PID %d）' % (cnd.get('name') or key, port, pid))
            try:
                app_log_lazy('idle unload: %s port=%d pid=%d' % (key, port, pid))
            except Exception:
                pass
        else:
            res['skipped'].append('%s: 停止失败，保留登记' % key)
    if dirty:
        s['managed_pids'] = mp
        save_state(s)
    return res


def app_log_lazy(msg: str) -> None:
    """写一条到 server.log（复用 app.log，失败静默）。"""
    try:
        import app as _app
        _app.log('model_lazy:', msg)
    except Exception:
        pass


def _kill_pid(pid: int) -> bool:
    try:
        r = subprocess.run(['taskkill', '/PID', str(int(pid)), '/F'], capture_output=True, timeout=10)
        return int(getattr(r, 'returncode', 1) or 1) == 0
    except Exception:
        return False


def _reaper_loop(cfg_path: Optional[str]) -> None:
    while not _REAPER_STOP.wait(5.0):
        try:
            c = load_lazy_cfg(cfg_path)
        except Exception:
            continue
        try:
            reap_once(cfg=c)
        except Exception:
            pass
        # 按配置的巡检间隔睡（wait 5s 是为了快速响应 stop）
        left = float(c.get('check_interval_sec') or 60)
        while left > 0 and not _REAPER_STOP.wait(min(5.0, left)):
            left -= 5.0


def ensure_reaper_started(cfg_path: Optional[str] = None) -> Dict[str, Any]:
    """启动闲置回收守护线程（幂等；daemon，不阻塞主服务）。"""
    global _REAPER_THREAD
    with _LAZY_LOCK:
        if _REAPER_THREAD is not None and _REAPER_THREAD.is_alive():
            return {'ok': True, 'already_running': True}
        _REAPER_STOP.clear()
        _REAPER_THREAD = threading.Thread(target=_reaper_loop, args=(cfg_path,),
                                          name='bm-model-lazy-reaper', daemon=True)
        _REAPER_THREAD.start()
        return {'ok': True, 'started': True}


def stop_reaper(timeout: float = 2.0) -> None:
    """停止守护线程（测试/回退用）。"""
    _REAPER_STOP.set()
    t = _REAPER_THREAD
    if t is not None and t.is_alive():
        try:
            t.join(timeout=max(0.1, float(timeout)))
        except Exception:
            pass
