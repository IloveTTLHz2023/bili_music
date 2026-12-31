# -*- coding: utf-8 -*-
"""qianwen_web_bridge.py — 千问网页端（qianwen.com）OpenAI 兼容浏览器自动化桥。

定位
----
把用户**自己登录**的千问网页端接到本机 OpenAI 兼容接口：``http://127.0.0.1:18300/v1``
（模型 ``qwen-web``），供本项目「AI 能力 → 自定义 OpenAI 兼容 API（custom_qianwen_web）」、
监控台 AI 助手（/api/assistant/chat）与歌词找词桥接（llm_lyric_bridge.run_for_item）调用。

启动方式
--------
    python -X utf8 qianwen_web_bridge.py --serve --ensure-browser     # 启动 HTTP 服务 + 可见 Edge 登录窗
    python -X utf8 qianwen_web_bridge.py --action login              # 仅要求打开登录窗（桥未起则自动拉起）
    python -X utf8 qianwen_web_bridge.py --action status|test|start|stop
  也可由软件后端 ``POST /api/web_llm/qianwen_bridge {action:start|stop|status|login|test}``
  调用本模块的 :func:`bridge_action`（app.py 补丁，见 patches.json）。

HTTP 合约（只绑定 127.0.0.1）
---------------------------
    GET  /health               桥/浏览器/登录状态（不含任何 Cookie/Token）
    GET  /login_status         同上精简：{state, logged_in, detail, browser, hints}
    POST /open_login           启动可见专用 Edge 窗口到千问首页，供用户手动登录/过验证
    GET  /v1/models            OpenAI 模型表（只含 qwen-web；ai_ability_api 的「测试连接」只做此只读 GET）
    POST /v1/chat/completions  {model, messages, stream?...} → 非流式 chat.completion
    POST /shutdown             {close_browser:true} 关闭桥（可选关闭专用 Edge；profile 保留登录态）

登录引导 / 安全边界
------------------
- 专用持久化 profile（默认 ``<工作区>/qianwen_profile``，``QWEN_WEB_PROFILE`` 可覆盖）；**不碰用户日常 Edge 资料**。
- 桥只负责打开可见窗口并把页面定位到千问首页；**登录（手机号/扫码）与滑块验证码必须由用户本人在窗口里完成**
  —— 本模块不代填账号、不自动拖滑块、不识别/绕过验证码。检测到滑块即返回 ``captcha_or_risk_control``，
  未登录返回 ``need_manual_login``。
- 默认要求已登录（未登录时直接返回 ``need_manual_login``，不消耗匿名机会、避免触发滑块）；
  仅诊断时用 ``--allow-anon`` / ``QWEN_WEB_ALLOW_ANON=1`` 放开匿名（匿名通道实测第 2 条即滑块）。
- 不打印/不落盘 Cookie、Authorization、localStorage；日志只记方法/路径/耗时/错误码。
- 依赖：Python 3.11 标准库 + 已安装的 ``websockets``（裸 CDP，无需 playwright）；无其它第三方依赖。

页面自动化流程（选择器基于 2026-12-26 实测 DOM，页面改版会失效）
--------------------------------------------------------------
1. 就绪探测 ``QW_PROBE_JS``：输入框 ``div[contenteditable="true"][role="textbox"]``（data-placeholder="向千问提问"）、
   发送按钮（innerText/aria-label/title 含「发送消息」）、登录信号（「登录」按钮 / 「登录可同步历史对话」/ 登录页）、
   验证码信号（「拖动下方滑块」「完成验证」「请按住滑块」…）。
2. 新对话：若 URL 已进入 ``/chat/<id>`` → ``Page.navigate`` 回首页，等输入框就绪（避免历史串话）。
3. 输入：鼠标点击输入框 → 选中全部内容 → ``Input.insertText``（实测对 ProseMirror contenteditable 有效）→ 校验已写入。
4. 发送：优先 JS 点击发送按钮（「发送消息」），否则 Enter；6s 内未出现新提问/回答节点则补发 Enter 并标 send_failed。
5. 等回答：0.6s 轮询 ``QW_EXTRACT_JS``（``.chat-answers-card-wrap .answer-common-card`` 最后一个；流式标记
   ``answer-receiving-card``；停止按钮；验证码）。完成判据：文本非空 + 无流式标记/停止按钮 + 连续稳定 2.5s；
   兜底：文本稳定 6s（流式标记可能残留时）；总超时默认 100s。每轮都检查验证码，命中立即失败返回。
6. 返回 OpenAI JSON；usage 用字符数/2 粗估（网页端拿不到真实 token 用量）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

VERSION = "qwweb-1.0.0"
SERVICE = "qianwen-web-bridge"
HOST = "127.0.0.1"
DEFAULT_PORT = 18300
DEFAULT_CDP_PORT = 19233
SITE_URL = "https://www.qianwen.com/"
MODEL_ID = "qwen-web"
MAX_BODY = 2 * 1024 * 1024
MAX_CONCURRENT = 1

try:
    import paths as _paths
    _HERE = _paths.project_root()
except Exception:
    _HERE = os.path.dirname(os.path.abspath(__file__))
_PROD_PREFS = r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music\ai_ability_prefs.json"

GUIDE_STEPS = [
    "在软件「设置 → AI 能力 → 模型接入」点「🌐 千问网页端」卡片里的「打开登录窗口」（或双击 work\\qianwen_web\\start_qianwen_bridge.ps1）。",
    "在弹出的专用 Edge 窗口（profile 与日常 Edge 隔离）里，点左下角「登录」，用手机号验证码或扫码登录你自己的千问账号。",
    "若窗口里出现滑块/安全验证：请本人手动拖动完成（桥不会绕过验证码）；完成后回到软件点「刷新状态」。",
    "登录成功后卡片会显示「已登录」并自动接入为 custom_qianwen_web（模型 qwen-web，Base URL http://127.0.0.1:18300/v1）。",
    "保持该 Edge 窗口开着（可最小化）；登录态保存在专用 profile，下次启动桥免登录。",
]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _log(msg: str) -> None:
    try:
        line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(msg)[:500])
        print(line, flush=True)
    except Exception:
        pass


def _env_int(name: str, default: int, lo: int = 1, hi: int = 65535) -> int:
    try:
        v = int(str(os.environ.get(name) or "").strip() or default)
    except Exception:
        v = default
    return max(lo, min(hi, v))


def _env_float(name: str, default: float, lo: float = 1.0, hi: float = 600.0) -> float:
    try:
        v = float(str(os.environ.get(name) or "").strip() or default)
    except Exception:
        v = default
    return max(lo, min(hi, v))


def _env_bool(name: str, default: bool = False) -> bool:
    v = str(os.environ.get(name) or "").strip().lower()
    if not v:
        return bool(default)
    return v in ("1", "true", "yes", "on")


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _pick_free_port(start: int, span: int = 30) -> int:
    for p in range(int(start), int(start) + int(span)):
        if not _port_open(HOST, p, 0.2):
            return p
    raise BridgeError("no_free_port", "找不到空闲的 CDP 调试端口（%d–%d）" % (start, start + span), 503)


def default_profile_dir() -> str:
    """专用持久化 profile 目录（绝不使用用户日常 Edge 的 User Data）。"""
    p = str(os.environ.get("QWEN_WEB_PROFILE") or "").strip()
    if p:
        return os.path.abspath(p)
    cand = r"C:\Users\user\Documents\Trae-CN\temp_20261226_01\qianwen_profile"
    if os.path.isdir(os.path.dirname(cand)):
        return cand
    return os.path.join(_HERE, "qianwen_profile")


def runtime_dir() -> str:
    p = str(os.environ.get("QWEN_WEB_RUNTIME") or "").strip()
    if p:
        return os.path.abspath(p)
    parent = os.path.dirname(_HERE)
    if os.path.basename(parent).lower() == "qianwen_web":
        return os.path.join(parent, "_runtime")
    return os.path.join(_HERE, "_qianwen_runtime")


def edge_exe() -> str:
    for c in (os.environ.get("BM_EDGE_EXE"),
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if c and os.path.isfile(c):
            return c
    return ""


def prefs_path() -> str:
    envp = str(os.environ.get("BM_AI_ABILITY_PREFS") or "").strip()
    if envp:
        return envp
    local = os.path.join(_HERE, "ai_ability_prefs.json")
    if os.path.isfile(local):
        return local
    return _PROD_PREFS


def custom_registered() -> bool:
    """只读检查 ai_ability_prefs.json 里是否已有启用的 custom_qianwen_web（不返回 Key）。"""
    try:
        with open(prefs_path(), "r", encoding="utf-8") as f:
            p = json.load(f)
        for c in (p.get("custom_apis") or []):
            if isinstance(c, dict) and str(c.get("id") or "") == "custom_qianwen_web" and c.get("enabled", True):
                return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------
class BridgeError(Exception):
    def __init__(self, code: str, message: str, http: int = 502):
        super().__init__(message)
        self.code = str(code or "bridge_error")
        self.message = str(message or code)
        self.http = int(http or 502)


# ---------------------------------------------------------------------------
# 页面 JS（探测 / 提取 / 输入 / 发送）
# ---------------------------------------------------------------------------
QW_PROBE_JS = r"""
(() => {
  try {
    const vis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); if (r.width < 3 || r.height < 3) return false; const st = getComputedStyle(el); return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0.05; };
    const bodyText = document.body ? String(document.body.innerText || '') : '';
    const href = String(location.href || '');
    const host = String(location.hostname || '');
    const path = String(location.pathname || '');
    const ce = document.querySelector('[contenteditable="true"][role="textbox"]') || document.querySelector('[data-placeholder="向千问提问"][contenteditable="true"]') || document.querySelector('div[contenteditable="true"], textarea');
    const editorVisible = vis(ce);
    let rect = null;
    if (ce) { const r = ce.getBoundingClientRect(); rect = {x: r.left + r.width / 2, y: r.top + Math.min(22, Math.max(8, r.height / 2)), w: Math.round(r.width), h: Math.round(r.height)}; }
    const editorText = ce ? String(ce.innerText || ce.value || '').replace(/[\ufeff]/g, '').replace(/向千问提问/g, '').trim() : '';
    const sendCands = Array.from(document.querySelectorAll('button, [role="button"]')).filter(b => { if (!vis(b)) return false; const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')).toLowerCase(); return /发送消息|发送|send|submit/.test(t); });
    const sendBtn = sendCands.length ? sendCands[0] : null;
    const sendTok = sendBtn ? (((sendBtn.innerText || '') + '|' + (sendBtn.getAttribute('aria-label') || '') + '|' + (sendBtn.getAttribute('title') || '')).trim().slice(0, 40)) : '';
    const loginCands = Array.from(document.querySelectorAll('button, a, [role="button"], [class*="login" i], [class*="Login"]')).filter(el => {
      if (!vis(el)) return false;
      const r = el.getBoundingClientRect();
      if (!(r.left < 360 || r.top < 90)) return false;
      const t = String(el.innerText || '').replace(/\s+/g, '');
      return /^(登录|立即登录|登录\/注册|登录注册|注册\/登录|去登录|Sign in|Sign in\/Sign up|Log in)$/i.test(t);
    });
    const capPhrase = /(拖动下方滑块|请按住滑块|拖动到最右|完成验证|通过验证以确保正常访问|请完成安全验证|滑块验证|人机验证|行为验证)/;
    let capTok = '';
    let cm = bodyText.match(capPhrase);
    if (cm) capTok = cm[0];
    if (!capTok) { try { const all = String(document.documentElement ? (document.documentElement.textContent || '') : ''); const m2 = all.match(capPhrase); if (m2) capTok = m2[0]; } catch (e1) {} }
    if (!capTok) {
      try {
        const frames = Array.from(document.querySelectorAll('iframe'));
        for (const f of frames) {
          const src = String(f.src || '');
          const r = f.getBoundingClientRect();
          if (r.width < 40 || r.height < 30) continue;
          if (/baxia|captcha|punish|slide|verify|geetest|nc\./i.test(src)) { capTok = 'iframe:' + src.slice(0, 60); break; }
          try { const d = f.contentDocument; if (d && d.body) { const m3 = String(d.body.innerText || '').match(capPhrase); if (m3) { capTok = m3[0]; break; } } } catch (e2) {}
        }
      } catch (e3) {}
    }
    if (!capTok) {
      try {
        const hits = Array.from(document.querySelectorAll('[class], [id]')).filter(el => {
          const r = el.getBoundingClientRect(); if (r.width < 60 || r.height < 40) return false;
          const st = getComputedStyle(el); if (st.display === 'none' || st.visibility === 'hidden') return false;
          const c = String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || '')) + ' ' + String(el.id || '');
          return /(baxia|nc_wrapper|nc-container|slide-verify|slideVerify|captcha|geetest|punish|verify-slider|slider-verify)/i.test(c);
        });
        if (hits.length) capTok = 'dom:' + String(hits[0].className || hits[0].id || '').slice(0, 48);
      } catch (e4) {}
    }
    const syncM = bodyText.match(/(登录可同步历史对话|登录后同步|登录可查看|登录解锁|立即登录可)/);
    const stopBtns = Array.from(document.querySelectorAll('button, [role="button"]')).filter(b => { if (!vis(b)) return false; const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')).trim(); return /^(停止生成|停止回答|停止输出|停止|stop|stop generating)$/i.test(t); });
    return {
      ok: true, href: href, host: host, path: path, title: document.title || '',
      on_site: /(^|\.)(qianwen\.com|tongyi\.com)$/i.test(host),
      editor_found: !!ce, editor_visible: editorVisible, editor_tag: ce ? ce.tagName.toLowerCase() : '',
      editor_text_len: editorText.trim().length, editor_rect: rect,
      send_found: !!sendBtn, send_disabled: sendBtn ? (!!sendBtn.disabled || sendBtn.getAttribute('aria-disabled') === 'true') : true, send_token: sendTok,
      login_button: loginCands.length > 0,
      login_texts: loginCands.slice(0, 3).map(e => String(e.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 16)),
      login_prompt: !!syncM, login_prompt_token: syncM ? syncM[0] : '',
      login_page: /(^|\/)(login|signin|sign_in|passport)(\/|$)/i.test(path) || !!document.querySelector('input[type="password"]'),
      captcha: !!capTok, captcha_token: capTok,
      stop_button: stopBtns.length > 0,
      body_len: bodyText.length,
      body_tail: bodyText.replace(/\s+/g, ' ').slice(-160)
    };
  } catch (e) { return {ok: false, error: String(e && e.message || e).slice(0, 160)}; }
})()
"""

QW_EXTRACT_JS = r"""
(() => {
  try {
    const clean = (s) => String(s || '').replace(/\r/g, '').split('\n').map(x => x.replace(/\s+$/g, '')).join('\n').replace(/\n{3,}/g, '\n\n').trim();
    const drop = (s) => { const lines = String(s || '').split('\n'); const out = []; for (const ln of lines) { const t = ln.trim(); if (!t) { out.push(''); continue; } if (/^(内容由AI生成|内容由 AI 生成|可能不准确|请注意核实)/.test(t) && t.length < 40) continue; out.push(ln); } return clean(out.join('\n')); };
    const answers = Array.from(document.querySelectorAll('.chat-answers-card-wrap .answer-common-card, .answer-common-card'));
    const last = answers.length ? answers[answers.length - 1] : null;
    let text = '', receiving = false;
    if (last) { receiving = /answer-receiving-card/.test(String(last.className || '')); text = drop(clean(last.innerText)); }
    if (!text) { const wraps = Array.from(document.querySelectorAll('.chat-answers-card-wrap')); const w = wraps.length ? wraps[wraps.length - 1] : null; if (w) { receiving = receiving || !!w.querySelector('.answer-receiving-card') || /answer-receiving-card/.test(String(w.className || '')); text = drop(clean(w.innerText)); } }
    const rounds = document.querySelectorAll('.chat-round').length;
    const qs = document.querySelectorAll('.message-card-wrap.question, .question-text-card').length;
    const ce = document.querySelector('[contenteditable="true"][role="textbox"]') || document.querySelector('div[contenteditable="true"], textarea');
    const editorText = ce ? String(ce.innerText || ce.value || '').replace(/[\ufeff]/g, '').replace(/向千问提问/g, '').trim() : '';
    const stopBtns = Array.from(document.querySelectorAll('button, [role="button"]')).filter(b => { const r = b.getBoundingClientRect(); if (r.width < 3 || r.height < 3) return false; const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')).trim(); return /^(停止生成|停止回答|停止输出|停止|stop|stop generating)$/i.test(t); });
    const bodyText = document.body ? String(document.body.innerText || '') : '';
    const capPhrase = /(拖动下方滑块|请按住滑块|拖动到最右|完成验证|通过验证以确保正常访问|请完成安全验证|滑块验证|人机验证|行为验证)/;
    let capTok = '';
    let cm = bodyText.match(capPhrase);
    if (cm) capTok = cm[0];
    if (!capTok) { try { const all = String(document.documentElement ? (document.documentElement.textContent || '') : ''); const m2 = all.match(capPhrase); if (m2) capTok = m2[0]; } catch (e1) {} }
    if (!capTok) {
      try {
        const frames = Array.from(document.querySelectorAll('iframe'));
        for (const f of frames) {
          const src = String(f.src || '');
          const r = f.getBoundingClientRect();
          if (r.width < 40 || r.height < 30) continue;
          if (/baxia|captcha|punish|slide|verify|geetest|nc\./i.test(src)) { capTok = 'iframe:' + src.slice(0, 60); break; }
          try { const d = f.contentDocument; if (d && d.body) { const m3 = String(d.body.innerText || '').match(capPhrase); if (m3) { capTok = m3[0]; break; } } } catch (e2) {}
        }
      } catch (e3) {}
    }
    if (!capTok) {
      try {
        const hits = Array.from(document.querySelectorAll('[class], [id]')).filter(el => {
          const r = el.getBoundingClientRect(); if (r.width < 60 || r.height < 40) return false;
          const st = getComputedStyle(el); if (st.display === 'none' || st.visibility === 'hidden') return false;
          const c = String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || '')) + ' ' + String(el.id || '');
          return /(baxia|nc_wrapper|nc-container|slide-verify|slideVerify|captcha|geetest|punish|verify-slider|slider-verify)/i.test(c);
        });
        if (hits.length) capTok = 'dom:' + String(hits[0].className || hits[0].id || '').slice(0, 48);
      } catch (e4) {}
    }
    return {ok: true, answer_count: answers.length, rounds: rounds, questions: qs, text: text, receiving: receiving, stop: stopBtns.length > 0, editor_text_len: editorText.length, captcha: !!capTok, captcha_token: capTok, href: String(location.href || ''), body_tail: bodyText.replace(/\s+/g, ' ').slice(-200)};
  } catch (e) { return {ok: false, error: String(e && e.message || e).slice(0, 160)}; }
})()
"""

QW_FOCUS_JS = r"""
(() => {
  try {
    const ce = document.querySelector('[contenteditable="true"][role="textbox"]') || document.querySelector('[data-placeholder="向千问提问"][contenteditable="true"]') || document.querySelector('div[contenteditable="true"], textarea');
    if (!ce) return {ok: false};
    try { ce.scrollIntoView({block: 'center'}); } catch (e) {}
    try { ce.focus(); } catch (e) {}
    const r = ce.getBoundingClientRect();
    return {ok: true, tag: ce.tagName.toLowerCase(), x: r.left + r.width / 2, y: r.top + Math.min(24, Math.max(8, r.height / 2))};
  } catch (e) { return {ok: false, error: String(e && e.message || e).slice(0, 120)}; }
})()
"""

QW_SELECT_ALL_JS = r"""
(() => {
  try {
    const ce = document.querySelector('[contenteditable="true"][role="textbox"]') || document.querySelector('[data-placeholder="向千问提问"][contenteditable="true"]') || document.querySelector('div[contenteditable="true"]');
    if (!ce) return false;
    try { ce.focus(); } catch (e) {}
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(ce);
    sel.removeAllRanges();
    sel.addRange(range);
    return true;
  } catch (e) { return false; }
})()
"""

QW_EDITOR_TEXT_JS = r"""
(() => {
  const ce = document.querySelector('[contenteditable="true"][role="textbox"]') || document.querySelector('[data-placeholder="向千问提问"][contenteditable="true"]') || document.querySelector('div[contenteditable="true"], textarea');
  if (!ce) return '';
  let t = String(ce.innerText || ce.value || '');
  if (ce.getAttribute && ce.getAttribute('data-placeholder') === '向千问提问') t = t.replace(/向千问提问/g, '');
  return t.replace(/[\ufeff]/g, '').trim();
})()
"""

QW_SEND_JS = r"""
(() => {
  try {
    const vis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); if (r.width < 3 || r.height < 3) return false; const st = getComputedStyle(el); return st.display !== 'none' && st.visibility !== 'hidden'; };
    const cands = Array.from(document.querySelectorAll('button, [role="button"]')).filter(b => {
      if (!vis(b)) return false;
      if (b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
      const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')).toLowerCase();
      return /发送消息|发送|send|submit/.test(t);
    });
    const score = (b) => { const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')); return /发送消息/.test(t) ? 3 : (/发送/.test(t) ? 2 : 1); };
    cands.sort((a, b) => score(b) - score(a));
    if (!cands.length) return {clicked: false, token: ''};
    const b = cands[0];
    const tok = (((b.innerText || '') + '|' + (b.getAttribute('aria-label') || '') + '|' + (b.getAttribute('title') || '')).trim().slice(0, 40));
    b.click();
    return {clicked: true, token: tok};
  } catch (e) { return {clicked: false, token: '', error: String(e && e.message || e).slice(0, 120)}; }
})()
"""


# ---------------------------------------------------------------------------
# 提示词构造 / 状态判定 / usage 估算
# ---------------------------------------------------------------------------
def build_prompt(messages: Any, max_chars: int = 8000) -> str:
    """OpenAI messages → 单段网页提示词。system 拼在最前；多轮则转写为对话记录；超长保留头尾。"""
    sys_parts: List[str] = []
    turns: List[Tuple[str, str]] = []
    for m in (messages or []):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").strip().lower()
        content = m.get("content")
        if isinstance(content, list):
            content = "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
        content = str(content or "").strip()
        if not content:
            continue
        if role == "system":
            sys_parts.append(content)
        else:
            turns.append((role if role in ("user", "assistant") else "user", content))
    if not turns:
        prompt = "\n\n".join(sys_parts)
    elif len(turns) == 1:
        prompt = "\n\n".join(sys_parts + [turns[0][1]])
    else:
        lines: List[str] = []
        if sys_parts:
            lines.append("[系统指令]\n" + "\n\n".join(sys_parts))
        for r, c in turns:
            lines.append(("[用户]\n" if r == "user" else "[助手]\n") + c)
        lines.append("[请只回复最后一条用户消息]")
        prompt = "\n\n".join(lines)
    prompt = prompt.strip()
    if len(prompt) > int(max_chars):
        head = int(max_chars * 0.62)
        tail = max(200, int(max_chars) - head - 28)
        prompt = prompt[:head] + "\n…（中间内容过长已截断）…\n" + prompt[-tail:]
    return prompt


def classify(snap: Optional[Dict[str, Any]], allow_anon: bool = False) -> Tuple[str, str]:
    """页面探测快照 → (state, detail)。state ∈ logged_in | anonymous_ok | need_manual_login | captcha_or_risk_control | loading | error。"""
    if not isinstance(snap, dict) or snap.get("ok") is False:
        return "error", "页面探测失败：%s" % ((snap or {}).get("error") or "no_snapshot")
    if snap.get("captcha"):
        return "captcha_or_risk_control", "检测到滑块/验证码（%s）：请在专用 Edge 窗口里本人手动完成验证，之后点「刷新状态」重试（桥不绕过验证码）。" % (snap.get("captcha_token") or "安全验证")
    if snap.get("login_page") or not snap.get("on_site"):
        return "need_manual_login", "当前不在千问对话页（可能在登录页/其它页面）：请点「打开登录窗口」，在专用 Edge 窗口里用手机号或扫码登录。"
    editor_ready = bool(snap.get("editor_found") and snap.get("editor_visible"))
    if (snap.get("login_button") or snap.get("login_prompt")) and not allow_anon:
        return "need_manual_login", "千问尚未登录（页面显示「登录」/「登录可同步历史对话」）。请点「打开登录窗口」，在专用 Edge 窗口里登录一次（会话保存在专用 profile，下次免登）。"
    if not editor_ready:
        return "loading", "千问输入框尚未就绪（页面加载中，或页面改版导致选择器失效）。"
    if snap.get("login_button") or snap.get("login_prompt"):
        return "anonymous_ok", "未登录（匿名诊断模式：仅首条可答，第 2 条极可能弹滑块；请登录后使用）。"
    return "logged_in", "已登录：输入框就绪，可调用千问网页端。"


def estimate_usage(prompt: str, answer: str) -> Dict[str, int]:
    """网页端无真实 token 用量：字符数/2 粗估。"""
    pt = max(0, int(round(len(str(prompt or "")) / 2.0)))
    ct = max(0, int(round(len(str(answer or "")) / 2.0)))
    return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct, "estimated": True}


# ---------------------------------------------------------------------------
# 浏览器会话（单个 asyncio loop 线程内运行；HTTP 线程通过 submit 调用）
# ---------------------------------------------------------------------------
class QwenBrowser:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self.cdp_port = int(cfg["cdp_port"])
        self.proc: Optional[subprocess.Popen] = None
        self.owns_browser = False
        self.ws = None
        self._reader: Optional[asyncio.Task] = None
        self._pending: Dict[int, asyncio.Future] = {}
        self._seq = 0
        self.session_id: Optional[str] = None
        self.target_id: Optional[str] = None
        self.snapshot: Optional[Dict[str, Any]] = None
        self.snapshot_at: float = 0.0
        self.last_error: str = ""
        self.chat_lock = asyncio.Lock()
        self._state: Dict[str, Any] = {"state": "browser_not_started", "detail": "千问专用 Edge 未启动（点「打开登录窗口」启动）", "logged_in": False, "probed_at": 0.0, "url_path": "", "captcha_token": ""}
        self.browser_ver: str = ""
        self._settle_until: float = 0.0

    # ---- CDP HTTP 端点 ----
    def _http_json(self, path: str, timeout: float = 1.5) -> Dict[str, Any]:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.cdp_port, path), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def browser_alive(self) -> Tuple[bool, str]:
        try:
            v = self._http_json("/json/version", timeout=1.2)
            return bool(v.get("webSocketDebuggerUrl")), str(v.get("Browser") or "")
        except Exception:
            return False, ""

    def _state_path(self) -> str:
        return os.path.join(runtime_dir(), "cdp.json")

    def _save_cdp_state(self) -> None:
        try:
            os.makedirs(runtime_dir(), exist_ok=True)
            with open(self._state_path(), "w", encoding="utf-8") as f:
                json.dump({"cdp_port": self.cdp_port, "profile_dir": self.cfg["profile_dir"], "pid": os.getpid()}, f)
        except Exception:
            pass

    def _adopt_previous_cdp(self) -> bool:
        """若上次桥启动的专用 Edge 仍在跑（cdp.json 记录的端口可连）→ 复用，不重复启动。"""
        try:
            with open(self._state_path(), "r", encoding="utf-8") as f:
                d = json.load(f)
            p = int(d.get("cdp_port") or 0)
            if p and p != self.cdp_port and _port_open(HOST, p, 0.25):
                old = self.cdp_port
                self.cdp_port = p
                alive, ver = self.browser_alive()
                if alive:
                    self.browser_ver = ver
                    return True
                self.cdp_port = old
        except Exception:
            pass
        return False

    # ---- 启动 Edge（专用 profile） ----
    def _launch_sync(self) -> str:
        alive, ver = self.browser_alive()
        if alive:
            self.browser_ver = ver
            return ver
        if self._adopt_previous_cdp():
            alive, ver = self.browser_alive()
            if alive:
                return ver
        exe = edge_exe()
        if not exe:
            raise BridgeError("browser_launch_failed", "未找到 msedge.exe（可用 BM_EDGE_EXE 指定路径）", 503)
        profile = self.cfg["profile_dir"]
        os.makedirs(profile, exist_ok=True)
        os.makedirs(runtime_dir(), exist_ok=True)
        if _port_open(HOST, self.cdp_port, 0.25):
            self.cdp_port = _pick_free_port(self.cfg["cdp_port_base"], 30)
            self.cfg["cdp_port"] = self.cdp_port
        args = [
            exe,
            "--remote-debugging-port=%d" % self.cdp_port,
            "--user-data-dir=" + profile,
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=msEdgeFirstRunExperience,msEdgeSidebarV2,msUndersideButton",
            "--disable-sync", "--disable-background-networking", "--disable-component-update",
            "--mute-audio", "--window-size=1280,940", "--window-position=60,40", "--lang=zh-CN",
            "--remote-allow-origins=*",
        ]
        if self.cfg.get("headless"):
            args.insert(1, "--headless=new")
        args.append(self.cfg["site_url"])
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=flags)
        except Exception as e:
            raise BridgeError("browser_launch_failed", "启动 Edge 失败：%s: %s" % (e.__class__.__name__, str(e)[:120]), 503)
        t0 = time.time()
        while time.time() - t0 < 32:
            if self.proc.poll() is not None:
                time.sleep(0.6)
                alive, ver = self.browser_alive()
                if alive:
                    self.browser_ver = ver
                    self.owns_browser = True
                    self._save_cdp_state()
                    return ver
                raise BridgeError("profile_in_use", "专用 Edge 启动后立即退出：该专用 profile 可能已被另一个千问窗口占用（请关闭旧的千问专用 Edge 窗口后重试；不影响你日常 Edge）。", 503)
            try:
                v = self._http_json("/json/version", 1.2)
                if v.get("webSocketDebuggerUrl"):
                    self.browser_ver = str(v.get("Browser") or "")
                    self.owns_browser = True
                    self._save_cdp_state()
                    _log("edge launched pid=%s cdp=%d profile=%s" % (getattr(self.proc, "pid", "?"), self.cdp_port, profile))
                    return self.browser_ver
            except Exception:
                time.sleep(0.4)
        raise BridgeError("browser_launch_failed", "Edge 调试端口 32s 内未就绪", 503)

    # ---- websocket / CDP ----
    async def _exec(self, fn, *a):
        return await asyncio.get_event_loop().run_in_executor(None, fn, *a)

    async def connect(self) -> None:
        if self.ws is not None and self.session_id:
            return
        alive, ver = await self._exec(self.browser_alive)
        if not alive:
            await self._exec(self._launch_sync)
        v = await self._exec(lambda: self._http_json("/json/version", 2.0))
        ws_url = str(v.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            raise BridgeError("browser_launch_failed", "CDP /json/version 未返回 webSocketDebuggerUrl", 503)
        import websockets  # 延迟导入：只有真正驱动浏览器时才需要
        self.ws = await websockets.connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=15, ping_interval=25, ping_timeout=25)
        self._pending = {}
        self._reader = asyncio.ensure_future(self._read_loop())
        targets = await self.send("Target.getTargets", {}, timeout=15)
        page = None
        for t in (targets.get("targetInfos") or []):
            if t.get("type") == "page" and ("qianwen.com" in str(t.get("url") or "") or "tongyi.com" in str(t.get("url") or "")):
                page = t
                break
        if page is None:
            for t in (targets.get("targetInfos") or []):
                if t.get("type") == "page":
                    page = t
                    break
        if page is None:
            r = await self.send("Target.createTarget", {"url": self.cfg["site_url"]}, timeout=20)
            self.target_id = str(r.get("targetId") or "")
            await asyncio.sleep(0.5)
        else:
            self.target_id = str(page.get("targetId") or "")
        a = await self.send("Target.attachToTarget", {"targetId": self.target_id, "flatten": True}, timeout=15)
        self.session_id = str(a.get("sessionId") or "")
        await self.send("Page.enable", {}, session=self.session_id, timeout=15)
        await self.send("Runtime.enable", {}, session=self.session_id, timeout=15)
        if page is None or "qianwen.com" not in str(page.get("url") or ""):
            await self.navigate(self.cfg["site_url"])
        else:
            self._settle_until = time.time() + 2.0

    async def _read_loop(self) -> None:
        ws = self.ws
        try:
            async for raw in ws:
                try:
                    data = json.loads(raw)
                except Exception:
                    continue
                mid = data.get("id")
                if mid is not None and mid in self._pending:
                    fut = self._pending.get(mid)
                    if fut is None or fut.done():
                        continue
                    if "error" in data:
                        fut.set_exception(BridgeError("cdp_error", "CDP 错误：%s" % str(data.get("error"))[:200], 502))
                    else:
                        fut.set_result(data.get("result") or {})
                elif "method" in data:
                    pass  # 事件不缓存（避免占内存）；需要时按需订阅
        except Exception as e:
            self.last_error = "ws_reader: %s" % str(e)[:120]
        finally:
            for fut in list(self._pending.values()):
                if fut is not None and not fut.done():
                    fut.set_exception(BridgeError("browser_disconnected", "CDP 连接已断开（专用 Edge 可能被关闭）", 503))
            self._pending.clear()
            if self.ws is ws:
                self.ws = None
            self.session_id = None
            self.target_id = None

    async def send(self, method: str, params: Optional[Dict[str, Any]] = None, session: Optional[str] = None, timeout: float = 20.0) -> Dict[str, Any]:
        if self.ws is None:
            raise BridgeError("browser_not_started", "浏览器未连接", 503)
        self._seq += 1
        mid = self._seq
        msg: Dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        fut = asyncio.get_event_loop().create_future()
        self._pending[mid] = fut
        try:
            await self.ws.send(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout=float(timeout))
        except asyncio.TimeoutError:
            raise BridgeError("cdp_timeout", "CDP 调用超时：%s" % method, 504)
        finally:
            self._pending.pop(mid, None)

    async def evaluate(self, expr: str, timeout: float = 12.0, await_promise: bool = False) -> Any:
        if self.session_id is None:
            raise BridgeError("browser_not_started", "未连接千问页面", 503)
        r = await self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": bool(await_promise), "userGesture": True}, session=self.session_id, timeout=timeout)
        if r.get("exceptionDetails"):
            raise BridgeError("js_error", "页面 JS 异常：%s" % str(r.get("exceptionDetails"))[:200], 502)
        return (r.get("result") or {}).get("value")

    async def navigate(self, url: str) -> None:
        self._settle_until = time.time() + 2.5
        await self.send("Page.navigate", {"url": url}, session=self.session_id, timeout=20)

    # ---- 状态 ----
    async def probe(self, timeout: float = 5.0) -> Dict[str, Any]:
        snap = await self.evaluate(QW_PROBE_JS, timeout=timeout)
        if isinstance(snap, dict):
            snap["probed_at"] = time.time()
            self.snapshot = snap
            self.snapshot_at = time.time()
        return snap if isinstance(snap, dict) else {"ok": False, "error": "bad_probe_result"}

    async def refresh_state(self, launch: bool = False) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        if self.session_id is None:
            alive, _v = await self._exec(self.browser_alive)
            if not alive and not launch:
                self._state = {"state": "browser_not_started", "detail": "千问专用 Edge 未启动（点「打开登录窗口」启动）", "logged_in": False, "probed_at": 0.0, "url_path": "", "captcha_token": ""}
                return self._state, None
            await self.connect()
        try:
            snap = await self.probe(timeout=5.0)
        except BridgeError as e:
            if e.code == "browser_disconnected" or self.session_id is None:
                await self.connect()
                snap = await self.probe(timeout=5.0)
            else:
                raise
        state, detail = classify(snap, bool(self.cfg.get("allow_anon")))
        # 页面刚加载/刚导航时 DOM 可能还是旧页或未渲染完（登录按钮/输入框尚未出现）→ 稳定期内一律按「加载中」处理，
        # 避免把加载中误判为「已登录」或「未登录」
        if time.time() < self._settle_until:
            state, detail = "loading", "页面加载中，等待登录态判定稳定…"
        self._state = {
            "state": state, "detail": detail, "logged_in": bool(state == "logged_in"),
            "probed_at": time.time(), "url_path": str((snap or {}).get("path") or ""),
            "captcha_token": str((snap or {}).get("captcha_token") or ""),
            "on_site": bool((snap or {}).get("on_site")),
            "editor_ready": bool((snap or {}).get("editor_found") and (snap or {}).get("editor_visible")),
            "allow_anon": bool(self.cfg.get("allow_anon")),
        }
        return self._state, snap

    # ---- 键盘 / 输入 ----
    async def _press_enter(self) -> None:
        for typ in ("keyDown", "keyUp"):
            await self.send("Input.dispatchKeyEvent", {"type": typ, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}, session=self.session_id, timeout=10)
        await asyncio.sleep(0.2)

    async def _press_ctrl_a_backspace(self) -> None:
        for typ in ("keyDown", "keyUp"):
            await self.send("Input.dispatchKeyEvent", {"type": typ, "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65, "modifiers": 2}, session=self.session_id, timeout=10)
        for typ in ("keyDown", "keyUp"):
            await self.send("Input.dispatchKeyEvent", {"type": typ, "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}, session=self.session_id, timeout=10)
        await asyncio.sleep(0.25)

    async def _type_prompt(self, text: str) -> None:
        norm = lambda s: re.sub(r"\s+", "", str(s or ""))
        want = norm(text)
        for attempt in range(2):
            info = await self.evaluate(QW_FOCUS_JS, timeout=10) or {}
            if not isinstance(info, dict) or not info.get("ok"):
                raise BridgeError("qianwen_web_dom_changed", "找不到千问输入框（页面可能改版）；请查看专用 Edge 窗口页面状态。", 502)
            if info.get("tag") != "textarea":
                for typ in ("mousePressed", "mouseReleased"):
                    await self.send("Input.dispatchMouseEvent", {"type": typ, "x": float(info.get("x") or 0), "y": float(info.get("y") or 0), "button": "left", "clickCount": 1}, session=self.session_id, timeout=10)
                await asyncio.sleep(0.2)
                await self.evaluate(QW_SELECT_ALL_JS, timeout=8)
            else:
                await self.evaluate("(()=>{const t=document.querySelector('textarea'); if(t){t.focus(); t.select();} return true;})()", timeout=8)
            await asyncio.sleep(0.12)
            await self.send("Input.insertText", {"text": text}, session=self.session_id, timeout=40)
            await asyncio.sleep(0.45)
            cur = str(await self.evaluate(QW_EDITOR_TEXT_JS, timeout=10) or "")
            if not want or want[:24] in norm(cur) or norm(cur) == want:
                return
            await self._press_ctrl_a_backspace()
        raise BridgeError("qianwen_web_type_failed", "无法把内容写入千问输入框（页面可能改版或有草稿残留）。", 502)

    async def _wait_editor(self, timeout: float = 25.0, need_empty: bool = True) -> Dict[str, Any]:
        deadline = time.time() + float(timeout)
        last: Optional[Dict[str, Any]] = None
        while time.time() < deadline:
            try:
                snap = await self.probe(timeout=5.0)
                last = snap
            except BridgeError as e:
                if e.code == "browser_disconnected":
                    raise
                snap = None
            if isinstance(snap, dict) and snap.get("ok"):
                if snap.get("captcha"):
                    raise BridgeError("captcha_or_risk_control", "检测到滑块/验证码（%s）：请在专用 Edge 窗口里本人手动完成验证后重试。" % (snap.get("captcha_token") or "安全验证"), 429)
                if snap.get("editor_found") and snap.get("editor_visible"):
                    if (not need_empty) or int(snap.get("editor_text_len") or 0) == 0:
                        return snap
            await asyncio.sleep(0.8)
        state, detail = classify(last, bool(self.cfg.get("allow_anon")))
        if state == "captcha_or_risk_control":
            raise BridgeError("captcha_or_risk_control", detail, 429)
        if state == "need_manual_login":
            raise BridgeError("need_manual_login", detail, 401)
        raise BridgeError("qianwen_web_not_ready", "千问页面未在 %.0fs 内就绪（%s）" % (timeout, detail), 503)

    async def _ensure_fresh_home(self) -> None:
        snap: Optional[Dict[str, Any]] = None
        if self.snapshot:
            snap = self.snapshot
        path = str((snap or {}).get("path") or "")
        need_nav = (not snap) or (not snap.get("on_site")) or ("/chat/" in path) or (not (snap.get("editor_found") and snap.get("editor_visible")))
        if need_nav:
            await self.navigate(self.cfg["site_url"])
            await asyncio.sleep(1.0)
        await self._wait_editor(timeout=28.0, need_empty=True)

    async def _wait_ready(self, allow_anon: bool, timeout: float = 25.0) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        deadline = time.time() + float(timeout)
        last_state: Dict[str, Any] = {}
        snap: Optional[Dict[str, Any]] = None
        while True:
            st, snap = await self.refresh_state(launch=True)
            last_state = st
            s = str(st.get("state") or "")
            if s == "logged_in":
                return st, snap
            if s == "anonymous_ok" and allow_anon:
                return st, snap
            if s == "captcha_or_risk_control":
                raise BridgeError("captcha_or_risk_control", str(st.get("detail") or "检测到滑块/验证码"), 429)
            if s == "need_manual_login":
                raise BridgeError("need_manual_login", str(st.get("detail") or "需要登录"), 401)
            if s == "error":
                raise BridgeError("qianwen_web_dom_changed", str(st.get("detail") or "页面探测失败"), 502)
            if time.time() >= deadline:
                if s == "loading":
                    raise BridgeError("qianwen_web_not_ready", "千问页面未在 %.0fs 内就绪（%s）" % (timeout, st.get("detail") or ""), 503)
                raise BridgeError("need_manual_login", str(st.get("detail") or "需要登录"), 401)
            await asyncio.sleep(1.0)

    # ---- 单次对话（全局串行） ----
    async def chat(self, prompt: str, timeout: Optional[float] = None, fresh: Optional[bool] = None, allow_anon: Optional[bool] = None) -> Dict[str, Any]:
        timeout = float(timeout if timeout is not None else self.cfg["timeout"])
        fresh = bool(self.cfg.get("fresh_chat") if fresh is None else fresh)
        allow_anon = bool(self.cfg.get("allow_anon") if allow_anon is None else allow_anon)
        try:
            await asyncio.wait_for(self.chat_lock.acquire(), timeout=float(self.cfg.get("lock_wait") or 30.0))
        except asyncio.TimeoutError:
            raise BridgeError("web_busy", "千问网页端正忙（同一时间只处理 1 个请求），请稍后重试。", 503)
        try:
            st, _snap = await self._wait_ready(allow_anon=allow_anon, timeout=25.0)
            mode = "logged_in" if st.get("state") == "logged_in" else "anonymous"
            if fresh:
                await self._ensure_fresh_home()
            else:
                await self._wait_editor(timeout=15.0, need_empty=False)
            before = await self.evaluate(QW_EXTRACT_JS, timeout=12) or {}
            if not isinstance(before, dict) or before.get("ok") is False:
                before = {}
            before_q = int(before.get("questions") or 0)
            before_rounds = int(before.get("rounds") or 0)
            before_ans = int(before.get("answer_count") or 0)
            await self._type_prompt(prompt)
            t_send = time.time()
            clk = await self.evaluate(QW_SEND_JS, timeout=10) or {}
            sent_via = "button" if isinstance(clk, dict) and clk.get("clicked") else "enter"
            if sent_via == "enter":
                await self._press_enter()
            # 确认发送成功（新提问/新回答节点出现，或输入框清空）
            confirm_deadline = time.time() + 6.0
            confirmed = False
            enter_retry = False
            ex: Dict[str, Any] = {}
            while time.time() < confirm_deadline:
                await asyncio.sleep(0.45)
                ex = await self.evaluate(QW_EXTRACT_JS, timeout=12) or {}
                if isinstance(ex, dict) and ex.get("captcha"):
                    raise BridgeError("captcha_or_risk_control", "发送后触发滑块/验证码（%s）：请在专用 Edge 窗口里本人手动完成验证后重试。" % (ex.get("captcha_token") or "安全验证"), 429)
                if not isinstance(ex, dict):
                    continue
                grew = (int(ex.get("questions") or 0) > before_q or int(ex.get("rounds") or 0) > before_rounds
                        or int(ex.get("answer_count") or 0) > before_ans)
                if grew or (int(ex.get("editor_text_len") or 0) == 0 and str(ex.get("text") or "")):
                    confirmed = True
                    break
                if not enter_retry and sent_via == "button" and time.time() > t_send + 2.6:
                    enter_retry = True
                    await self._press_enter()
            # 等回答完成
            t_first: Optional[float] = None
            last_text = ""
            last_change = time.time()
            stable_ok = False
            deadline = t_send + timeout
            while time.time() < deadline:
                await asyncio.sleep(0.6)
                ex = await self.evaluate(QW_EXTRACT_JS, timeout=12) or {}
                if not isinstance(ex, dict):
                    continue
                if ex.get("captcha"):
                    raise BridgeError("captcha_or_risk_control", "回答过程中触发滑块/验证码（%s）：请在专用 Edge 窗口里本人手动完成验证后重试。" % (ex.get("captcha_token") or "安全验证"), 429)
                text = str(ex.get("text") or "")
                if text != last_text:
                    if text and t_first is None:
                        t_first = time.time() - t_send
                    last_text = text
                    last_change = time.time()
                    if not confirmed and text:
                        confirmed = True
                    continue
                if not text:
                    continue
                stable = time.time() - last_change
                stopping = bool(ex.get("stop"))
                receiving = bool(ex.get("receiving"))
                if stopping:
                    continue
                if (not receiving and stable >= float(self.cfg["stable_sec"])) or stable >= float(self.cfg["stable_sec_fallback"]):
                    stable_ok = True
                    break
            t_end = time.time()
            if not stable_ok:
                diag = "已发送=%s；当前 提问节点=%s 回答节点=%s 停止按钮=%s 输入框字数=%s" % (
                    "是" if confirmed else "否", ex.get("questions"), ex.get("answer_count"), ex.get("stop"), ex.get("editor_text_len"))
                tail = str((self.snapshot or {}).get("body_tail") or "")[:90]
                if not last_text:
                    if not confirmed:
                        raise BridgeError("qianwen_web_send_failed", "消息未发出或千问未响应（%.0fs）；%s。请查看专用 Edge 窗口（可能有弹窗/改版/需手动操作）。" % (timeout, diag), 504)
                    raise BridgeError("qianwen_web_timeout", "等待千问回答超时（%.0fs，未收到文本）；%s；页面尾：%s" % (timeout, diag, tail), 504)
                raise BridgeError("qianwen_web_timeout", "等待千问回答完成超时（%.0fs，已收到 %d 字，可能仍在生成/被风控）。" % (timeout, len(last_text)), 504)
            self._state = dict(self._state or {})
            self._state.update({"state": ("logged_in" if mode == "logged_in" else "anonymous_ok"), "logged_in": mode == "logged_in", "probed_at": time.time()})
            return {
                "text": last_text,
                "elapsed_s": round(t_end - t_send, 2),
                "total_s": round(t_end - (t_send - 1.0), 2),
                "first_reply_s": round(t_first, 2) if t_first is not None else None,
                "send_confirmed": bool(confirmed),
                "send_via": ("button" if (sent_via == "button" and not enter_retry) else "enter"),
                "mode": mode,
            }
        finally:
            try:
                self.chat_lock.release()
            except Exception:
                pass

    # ---- 打开登录窗 ----
    async def open_login(self) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        st, snap = await self.refresh_state(launch=True)
        path = str((snap or {}).get("path") or "")
        if (not snap) or (not snap.get("on_site")) or snap.get("login_page") or ("/chat/" in path):
            await self.navigate(self.cfg["site_url"])
            await asyncio.sleep(1.2)
        try:
            await self.send("Page.bringToFront", {}, session=self.session_id, timeout=5)
        except Exception:
            pass
        # 等页面稳定并给出最终状态（最多 ~22s）；返回的状态用于告知用户「请在窗口里登录」或「已登录」
        deadline = time.time() + 22.0
        while True:
            st, snap = await self.refresh_state(launch=False)
            s = str(st.get("state") or "")
            if s not in ("loading", "browser_not_started") or time.time() >= deadline:
                return st, snap
            await asyncio.sleep(0.9)

    async def close_browser(self) -> None:
        """只关闭本桥使用的专用 Edge（通过 CDP Browser.close）；不碰用户其它 Edge 窗口。"""
        try:
            if self.ws is None:
                alive, _ = await self._exec(self.browser_alive)
                if not alive:
                    return
                v = await self._exec(lambda: self._http_json("/json/version", 2.0))
                ws_url = str(v.get("webSocketDebuggerUrl") or "")
                if not ws_url:
                    return
                import websockets
                self.ws = await websockets.connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=8)
                self._pending = {}
                self._reader = asyncio.ensure_future(self._read_loop())
            try:
                await self.send("Browser.close", {}, timeout=4)
            except BridgeError:
                pass
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 服务（loop 线程 + HTTP 线程）
# ---------------------------------------------------------------------------
class BridgeService:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self.loop = asyncio.new_event_loop()
        self.browser = QwenBrowser(cfg)
        self.started = time.time()
        self.closed = False
        self._monitor_task = None
        self.thread = threading.Thread(target=self._run, name="qwen-cdp-loop", daemon=True)

    def _run(self) -> None:
        try:
            asyncio.set_event_loop(self.loop)
        except Exception:
            pass
        self.loop.run_forever()

    def start(self) -> None:
        self.thread.start()
        asyncio.run_coroutine_threadsafe(self._boot(), self.loop)

    async def _boot(self) -> None:
        self._monitor_task = asyncio.ensure_future(self._monitor())

    async def _monitor(self) -> None:
        while not self.closed:
            try:
                await asyncio.sleep(float(self.cfg["poll_sec"]))
                b = self.browser
                if b.session_id is not None:
                    await b.refresh_state(launch=False)
                else:
                    alive, _v = await b._exec(b.browser_alive)
                    if alive:
                        await b.refresh_state(launch=False)
                    elif b._state.get("state") != "browser_not_started":
                        b._state = {"state": "browser_not_started", "detail": "千问专用 Edge 未启动（点「打开登录窗口」启动）", "logged_in": False, "probed_at": 0.0, "url_path": "", "captcha_token": ""}
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.browser.last_error = "%s: %s" % (e.__class__.__name__, str(e)[:160])
                try:
                    await asyncio.sleep(1.0)
                except Exception:
                    break

    def submit(self, coro, timeout: float):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout=float(timeout))

    def ensure_browser_bg(self) -> None:
        def _go():
            try:
                st, _snap = self.submit(self.browser.refresh_state(launch=True), timeout=50.0)
                _log("ensure_browser state=%s" % st.get("state"))
            except Exception as e:
                self.browser.last_error = "%s: %s" % (e.__class__.__name__, str(e)[:160])
                _log("ensure_browser failed: %s" % self.browser.last_error)
        threading.Thread(target=_go, name="qwen-ensure-browser", daemon=True).start()

    def status_payload(self, live: bool = True) -> Dict[str, Any]:
        b = self.browser
        if live:
            try:
                self.submit(b.refresh_state(launch=False), timeout=3.2)
            except Exception as e:
                if "Timeout" not in e.__class__.__name__ and not isinstance(e, TimeoutError):
                    b.last_error = "%s: %s" % (e.__class__.__name__, str(e)[:140])
        alive, ver = b.browser_alive()
        st = b._state or {}
        state = str(st.get("state") or ("browser_not_started" if not alive else "loading"))
        return {
            "ok": True, "service": SERVICE, "version": VERSION, "time": time.time(),
            "state": state, "logged_in": bool(st.get("logged_in")), "detail": str(st.get("detail") or ""),
            "url_path": str(st.get("url_path") or ""), "captcha_token": str(st.get("captcha_token") or ""),
            "browser": {
                "running": bool(alive), "engine": ver or b.browser_ver, "cdp_port": b.cdp_port,
                "headless": bool(self.cfg.get("headless")), "profile_dir": str(self.cfg["profile_dir"]),
                "owned_by_bridge": bool(b.owns_browser),
                "page_url_path": str((b.snapshot or {}).get("path") or ""),
                "page_title": str((b.snapshot or {}).get("title") or "")[:60],
            },
            "mode": {"allow_anon": bool(self.cfg.get("allow_anon")), "fresh_chat": bool(self.cfg.get("fresh_chat")),
                     "timeout_s": float(self.cfg["timeout"]), "max_prompt_chars": int(self.cfg["max_prompt"]),
                     "concurrency": MAX_CONCURRENT},
            "model": MODEL_ID, "busy": bool(b.chat_lock.locked()),
            "last_error": str(b.last_error or ""), "started_at": self.started,
            "uptime_s": round(time.time() - self.started, 1),
            "hints": GUIDE_STEPS,
        }

    def open_login_sync(self) -> Dict[str, Any]:
        st, snap = self.submit(self.browser.open_login(), timeout=50.0)
        payload = self.status_payload(live=False)
        return {
            "ok": True, "action": "open_login", "opened": True, "state": payload.get("state"),
            "logged_in": bool(payload.get("logged_in")), "detail": payload.get("detail"),
            "browser": payload.get("browser"), "hints": GUIDE_STEPS,
            "note": ("已打开千问登录窗口：请在弹出的专用 Edge 窗口里登录；当前状态：" + self._state_label(payload.get("state"))),
        }

    @staticmethod
    def _state_label(s: Any) -> str:
        return {
            "not_started": "桥未启动", "browser_not_started": "浏览器未启动", "loading": "页面加载中",
            "need_manual_login": "等你登录", "captcha_or_risk_control": "需要你手动完成滑块验证",
            "logged_in": "已登录", "anonymous_ok": "未登录（匿名诊断）", "error": "异常",
        }.get(str(s or ""), str(s or "未知"))

    def chat_sync(self, prompt: str, timeout: Optional[float] = None) -> Dict[str, Any]:
        to = float(timeout if timeout is not None else self.cfg["timeout"])
        return self.submit(self.browser.chat(prompt, timeout=to), timeout=to + 30.0)

    def shutdown(self, close_browser: bool = True) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self._monitor_task is not None:
                self.loop.call_soon_threadsafe(self._monitor_task.cancel)
        except Exception:
            pass
        if close_browser:
            try:
                self.submit(self.browser.close_browser(), timeout=10.0)
            except Exception:
                pass
        try:
            self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------
def _read_pidfile() -> Dict[str, Any]:
    try:
        with open(os.path.join(runtime_dir(), "bridge.pid"), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _write_pidfile(cfg: Dict[str, Any]) -> None:
    try:
        os.makedirs(runtime_dir(), exist_ok=True)
        with open(os.path.join(runtime_dir(), "bridge.pid"), "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "port": cfg["port"], "cdp_port": cfg["cdp_port"], "profile_dir": cfg["profile_dir"], "started_at": time.time()}, f)
    except Exception:
        pass


def _remove_pidfile() -> None:
    try:
        p = os.path.join(runtime_dir(), "bridge.pid")
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if int(d.get("pid") or 0) == os.getpid():
                os.remove(p)
    except Exception:
        pass


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "QwenWebBridge/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # 静默默认 stderr 访问日志（只走 _log 摘要）
        return

    # ---- helpers ----
    def _send_json(self, obj: Dict[str, Any], status: int = 200) -> None:
        try:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        except Exception:
            data = b'{"ok":false,"error":"json_encode_failed"}'
            status = 500
        try:
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Qwen-Web-Bridge", VERSION)
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass

    def _read_body(self) -> Optional[bytes]:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n <= 0:
            return b""
        if n > MAX_BODY:
            return None
        try:
            return self.rfile.read(n)
        except Exception:
            return b""

    def _loopback_only(self) -> bool:
        try:
            host = str(self.headers.get("Host") or "").split(":")[0].strip().lower()
            if host and host not in ("127.0.0.1", "localhost", "[::1]", "::1"):
                self._send_json({"error": {"message": "forbidden host", "code": "forbidden_host"}}, 403)
                return False
        except Exception:
            pass
        return True

    # ---- GET ----
    def do_GET(self) -> None:
        try:
            if not self._loopback_only():
                return
            svc: BridgeService = self.server.service  # type: ignore[attr-defined]
            path = (urllib.parse.urlsplit(self.path).path.rstrip("/") or "/")
            if path in ("/health", "/login_status", "/status"):
                payload = svc.status_payload(live=True)
                if path == "/login_status":
                    payload = {k: payload.get(k) for k in ("ok", "service", "version", "state", "logged_in", "detail", "captcha_token", "browser", "busy", "last_error", "hints")}
                self._send_json(payload)
                return
            if path == "/v1/models":
                st = svc.browser._state or {}
                self._send_json({
                    "object": "list",
                    "data": [{"id": MODEL_ID, "object": "model", "created": 1798300000, "owned_by": "qianwen-web-bridge",
                              "x_state": str(st.get("state") or "browser_not_started"), "x_logged_in": bool(st.get("logged_in"))}],
                    "x_bridge": {"service": SERVICE, "version": VERSION, "state": str(st.get("state") or "browser_not_started"), "logged_in": bool(st.get("logged_in"))},
                })
                return
            if path == "/":
                self._send_json({"ok": True, "service": SERVICE, "version": VERSION, "docs": "GET /health /login_status /v1/models · POST /open_login /v1/chat/completions /shutdown"})
                return
            self._send_json({"error": {"message": "not found: %s" % path, "code": "not_found"}}, 404)
        except Exception as e:
            _log("GET err %s" % traceback.format_exc()[-300:])
            self._send_json({"error": {"message": "internal error: %s" % str(e)[:120], "code": "internal_error"}}, 500)

    # ---- POST ----
    def do_POST(self) -> None:
        try:
            if not self._loopback_only():
                return
            svc: BridgeService = self.server.service  # type: ignore[attr-defined]
            path = (urllib.parse.urlsplit(self.path).path.rstrip("/") or "/")
            raw = self._read_body()
            if raw is None:
                self._send_json({"error": {"message": "请求体过大（>2MB）", "code": "payload_too_large"}}, 413)
                return
            try:
                body = json.loads(raw.decode("utf-8", "replace") or "{}") if raw else {}
            except Exception:
                self._send_json({"error": {"message": "请求体不是合法 JSON", "type": "invalid_request_error", "code": "bad_json"}}, 400)
                return
            if not isinstance(body, dict):
                body = {}
            if path == "/v1/chat/completions":
                self._handle_chat(svc, body)
                return
            if path == "/open_login":
                try:
                    self._send_json(svc.open_login_sync())
                except BridgeError as e:
                    self._send_json({"ok": False, "error": e.code, "note": e.message, "hints": GUIDE_STEPS}, e.http)
                return
            if path in ("/health", "/login_status", "/status"):
                self._send_json(svc.status_payload(live=True))
                return
            if path == "/shutdown":
                close_browser = body.get("close_browser", True) is not False
                self._send_json({"ok": True, "action": "shutdown", "closing": True, "close_browser": bool(close_browser)})

                def _bye() -> None:
                    time.sleep(0.35)
                    try:
                        svc.shutdown(close_browser=close_browser)
                    except Exception:
                        pass
                    try:
                        _remove_pidfile()
                    except Exception:
                        pass
                    time.sleep(0.25)
                    os._exit(0)

                threading.Thread(target=_bye, name="qwen-shutdown", daemon=True).start()
                return
            self._send_json({"error": {"message": "not found: %s" % path, "code": "not_found"}}, 404)
        except Exception as e:
            _log("POST err %s" % traceback.format_exc()[-300:])
            try:
                self._send_json({"error": {"message": "internal error: %s" % str(e)[:120], "code": "internal_error"}}, 500)
            except Exception:
                pass

    def _handle_chat(self, svc: BridgeService, body: Dict[str, Any]) -> None:
        t0 = time.time()
        msgs = body.get("messages")
        if not isinstance(msgs, list) or not msgs:
            self._send_json({"error": {"message": "缺少 messages 数组", "type": "invalid_request_error", "code": "bad_request"}}, 400)
            return
        prompt = build_prompt(msgs, int(svc.cfg["max_prompt"]))
        if not prompt:
            self._send_json({"error": {"message": "messages 中没有可发送的文本", "type": "invalid_request_error", "code": "bad_request"}}, 400)
            return
        # 忽略 model / stream / temperature / max_tokens / reasoning_effort / response_format / cache_prompt 等字段
        try:
            r = svc.chat_sync(prompt, timeout=None)
        except BridgeError as e:
            _log("chat fail code=%s http=%d elapsed=%.1fs" % (e.code, e.http, time.time() - t0))
            self._send_json({"error": {"message": e.message, "type": "qianwen_web_error", "code": e.code, "param": None,
                                       "bridge": {"state": str((svc.browser._state or {}).get("state") or ""), "guide": GUIDE_STEPS}}}, e.http)
            return
        except Exception as e:
            _log("chat internal err %s" % traceback.format_exc()[-400:])
            self._send_json({"error": {"message": "桥内部错误：%s: %s" % (e.__class__.__name__, str(e)[:120]), "type": "server_error", "code": "internal_error"}}, 500)
            return
        text = str(r.get("text") or "")
        usage = estimate_usage(prompt, text)
        resp = {
            "id": "chatcmpl-qw-%d" % int(time.time() * 1000),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": MODEL_ID,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": usage,
            "x_qianwen_web": {"elapsed_s": r.get("elapsed_s"), "first_reply_s": r.get("first_reply_s"),
                              "send_confirmed": r.get("send_confirmed"), "send_via": r.get("send_via"), "mode": r.get("mode")},
        }
        _log("chat ok chars=%d elapsed=%.1fs mode=%s" % (len(text), float(r.get("elapsed_s") or 0.0), r.get("mode")))
        self._send_json(resp)


def _make_cfg(args: argparse.Namespace) -> Dict[str, Any]:
    port = int(args.port or _env_int("QWEN_WEB_BRIDGE_PORT", DEFAULT_PORT, 1024, 65535))
    cdp_base = int(args.cdp_port or _env_int("QWEN_WEB_CDP_PORT", DEFAULT_CDP_PORT, 1024, 65535))
    profile = os.path.abspath(args.profile or default_profile_dir())
    return {
        "port": port,
        "cdp_port": cdp_base,
        "cdp_port_base": cdp_base,
        "profile": profile,
        "profile_dir": profile,
        "site_url": SITE_URL,
        "headless": bool(args.headless or (not args.visible and _env_bool("QWEN_WEB_HEADLESS", False))),
        "allow_anon": bool(args.allow_anon or _env_bool("QWEN_WEB_ALLOW_ANON", False)),
        "fresh_chat": bool(not args.no_fresh_chat),
        "timeout": float(args.timeout or _env_float("QWEN_WEB_TIMEOUT", 100.0, 10.0, 300.0)),
        "lock_wait": _env_float("QWEN_WEB_LOCK_WAIT", 30.0, 1.0, 280.0),
        "stable_sec": _env_float("QWEN_WEB_STABLE_SEC", 2.5, 0.8, 20.0),
        "stable_sec_fallback": _env_float("QWEN_WEB_STABLE_SEC_FALLBACK", 6.0, 1.5, 30.0),
        "poll_sec": _env_float("QWEN_WEB_POLL_SEC", 2.5, 0.8, 20.0),
        "max_prompt": int(args.max_prompt or _env_int("QWEN_WEB_MAX_PROMPT", 8000, 500, 60000)),
        "ensure_browser": bool(args.ensure_browser),
        "close_browser_on_exit": not bool(args.keep_browser),
    }


def serve(args: argparse.Namespace) -> int:
    cfg = _make_cfg(args)
    port = int(cfg["port"])
    if _port_open(HOST, port, 0.3):
        _log("端口 %d 已在监听：桥可能已在运行（不重复启动）。可用 --action status 查看。" % port)
        return 2
    os.makedirs(runtime_dir(), exist_ok=True)
    os.makedirs(cfg["profile_dir"], exist_ok=True)
    try:
        httpd = ThreadingHTTPServer((HOST, port), BridgeHandler)
    except Exception as e:
        _log("HTTP 绑定 %s:%d 失败：%s" % (HOST, port, e))
        return 3
    httpd.daemon_threads = True
    svc = BridgeService(cfg)
    httpd.service = svc  # type: ignore[attr-defined]
    _write_pidfile(cfg)
    svc.start()
    _log("%s v%s listening on http://%s:%d  profile=%s  headless=%s allow_anon=%s timeout=%ss" % (
        SERVICE, VERSION, HOST, port, cfg["profile_dir"], cfg["headless"], cfg["allow_anon"], cfg["timeout"]))
    if cfg["ensure_browser"]:
        svc.ensure_browser_bg()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        _log("KeyboardInterrupt → shutdown")
    finally:
        try:
            svc.shutdown(close_browser=cfg["close_browser_on_exit"])
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
        _remove_pidfile()
    return 0


# ---------------------------------------------------------------------------
# 桥控制客户端（供 app.py /api/web_llm/qianwen_bridge 与 CLI --action 调用）
# ---------------------------------------------------------------------------
def _bridge_base() -> str:
    port = _env_int("QWEN_WEB_BRIDGE_PORT", DEFAULT_PORT, 1024, 65535)
    return "http://127.0.0.1:%d" % port


def _http_call(method: str, url: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 6.0) -> Tuple[int, Dict[str, Any]]:
    data = None
    headers = {"Accept": "application/json", "User-Agent": "bm-qwenweb/%s" % VERSION}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as r:
            raw = r.read(524288)
            try:
                return int(getattr(r, "status", 200) or 200), json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                return int(getattr(r, "status", 200) or 200), {"ok": False, "error": "bad_json_from_bridge"}
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            body = {"ok": False, "error": {"message": "HTTP %s" % getattr(e, "code", "?")}}
        return int(getattr(e, "code", 0) or 0), body if isinstance(body, dict) else {"ok": False, "raw": body}
    except Exception as e:
        return 0, {"ok": False, "error": {"message": "%s: %s" % (e.__class__.__name__, str(e)[:140]), "code": "bridge_unreachable"}}


def bridge_alive(timeout: float = 2.0) -> Tuple[bool, Dict[str, Any]]:
    code, data = _http_call("GET", _bridge_base() + "/health", None, timeout)
    return bool(code == 200 and isinstance(data, dict) and data.get("ok")), (data if isinstance(data, dict) else {})


def _python_has_websockets(exe: str) -> bool:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        r = subprocess.run([exe, "-c", "import websockets"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=15, creationflags=flags)
        return int(r.returncode) == 0
    except Exception:
        return False


def find_python_for_bridge() -> str:
    """找一个带 websockets 的 Python（后端 8766 可能是 pythonw 3.13 且没装 websockets）。"""
    cands: List[str] = []
    envp = str(os.environ.get("BM_QIANWEN_PYTHON") or "").strip()
    if envp:
        cands.append(envp)
    cands += [
        r"C:\Users\user\.pyenv\pyenv-win\versions\3.11.9\python.exe",
        r"C:\Users\user\.pyenv\pyenv-win\versions\3.11.9\pythonw.exe",
    ]
    w = shutil.which("python")
    if w:
        cands.append(w)
    exe = str(sys.executable or "")
    if exe:
        cands.append(exe)
        cands.append(os.path.join(os.path.dirname(exe), "python.exe"))
        cands.append(os.path.join(os.path.dirname(exe), "pythonw.exe"))
    seen = set()
    for c in cands:
        if not c or c in seen:
            continue
        seen.add(c)
        if not os.path.isfile(c):
            continue
        if _python_has_websockets(c):
            return c
    return ""


def _spawn_bridge(wait_s: float = 18.0) -> Dict[str, Any]:
    py = find_python_for_bridge()
    if not py:
        return {"ok": False, "action": "start", "error": "no_python_with_websockets",
                "note": "未找到带 websockets 的 Python 3.11 解释器（可用环境变量 BM_QIANWEN_PYTHON 指定）。"}
    script = os.path.abspath(__file__)   # 白名单脚本：本模块自身
    rd = runtime_dir()
    os.makedirs(rd, exist_ok=True)
    log_path = os.path.join(rd, "bridge_stdout.log")
    try:
        logf = open(log_path, "ab")
    except Exception:
        logf = None
    args = [py, "-X", "utf8", script, "--serve", "--ensure-browser"]
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        p = subprocess.Popen(args, stdout=logf or subprocess.DEVNULL, stderr=logf or subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, creationflags=flags, cwd=rd)
    except Exception as e:
        return {"ok": False, "action": "start", "error": "spawn_failed", "note": "%s: %s" % (e.__class__.__name__, str(e)[:140])}
    finally:
        try:
            if logf:
                logf.close()
        except Exception:
            pass
    t0 = time.time()
    while time.time() - t0 < float(wait_s):
        alive, data = bridge_alive(1.2)
        if alive:
            return {"ok": True, "action": "start", "running": True, "already": False, "pid": int(p.pid),
                    "python": py, "bridge": data, "note": "桥接已启动（PID %d，Python %s）" % (p.pid, os.path.basename(py))}
        if p.poll() is not None:
            break
        time.sleep(0.5)
    alive, data = bridge_alive(1.0)
    if alive:
        return {"ok": True, "action": "start", "running": True, "pid": int(p.pid), "python": py, "bridge": data}
    return {"ok": False, "action": "start", "error": "bridge_start_timeout", "pid": int(p.pid),
            "note": "桥接 %.0fs 内未就绪；详见 %s 与 %s" % (float(wait_s), log_path, os.path.join(rd, "bridge.log"))}


def _err_msg(data: Any) -> str:
    if isinstance(data, dict):
        e = data.get("error")
        if isinstance(e, dict):
            return str(e.get("message") or e.get("code") or "")
        if isinstance(e, str):
            return e
        if data.get("note"):
            return str(data.get("note"))
    return ""


def bridge_action(action: Any = "status", **kw: Any) -> Dict[str, Any]:
    """统一动作入口（app.py POST /api/web_llm/qianwen_bridge 与 CLI --action 共用）。

    action: status | start | stop | login | test（别名 refresh→status, open_login→login）
    只操作本机 127.0.0.1:18300 与白名单脚本（本模块自身）；不杀未知进程；不读写 Cookie。
    """
    act = str(action or "status").strip().lower()
    if act in ("refresh", "health", "login_status"):
        act = "status"
    if act == "open_login":
        act = "login"
    base = _bridge_base()
    port = int(urllib.parse.urlsplit(base).port or DEFAULT_PORT)
    if act == "status":
        alive, data = bridge_alive(3.0)
        registered = custom_registered()
        if alive:
            return {"ok": True, "action": "status", "running": True, "bridge": data, "registered": registered,
                    "custom_id": "custom_qianwen_web", "model": MODEL_ID, "base_url": base + "/v1"}
        return {"ok": True, "action": "status", "running": False, "state": "not_started", "registered": registered,
                "bridge": {"state": "not_started", "logged_in": False, "detail": "千问网页端桥未启动（127.0.0.1:%d 未监听）；点「打开登录窗口」会自动启动专用 Edge 并拉起桥。" % port},
                "custom_id": "custom_qianwen_web", "model": MODEL_ID, "base_url": base + "/v1",
                "hint": "启动：python -X utf8 qianwen_web_bridge.py --serve --ensure-browser"}
    if act == "login":
        alive, _data = bridge_alive(2.0)
        if not alive:
            st = _spawn_bridge()
            if not st.get("ok"):
                return {"ok": False, "action": "login", "error": st.get("error"), "note": st.get("note")}
        code, data = _http_call("POST", base + "/open_login", {}, timeout=55.0)
        if code == 200 and isinstance(data, dict) and data.get("ok"):
            out = dict(data)
            out["action"] = "login"
            out["registered"] = custom_registered()
            return out
        return {"ok": False, "action": "login", "error": _err_msg(data) or ("HTTP %s" % code),
                "note": "打开登录窗口失败：%s" % (_err_msg(data) or ("HTTP %s" % code))}
    if act == "start":
        alive, data = bridge_alive(2.0)
        if alive:
            return {"ok": True, "action": "start", "running": True, "already": True, "bridge": data,
                    "registered": custom_registered(), "note": "桥接已在运行（127.0.0.1:%d）" % port}
        st = _spawn_bridge()
        st["registered"] = custom_registered()
        return st
    if act == "stop":
        alive, _data = bridge_alive(2.0)
        if not alive:
            return {"ok": True, "action": "stop", "running": False, "already_stopped": True,
                    "note": "桥接未在运行（无需停止；专用 Edge 若由你手动开着请自行关闭）。"}
        code, _r = _http_call("POST", base + "/shutdown", {"close_browser": True}, timeout=12.0)
        t0 = time.time()
        still = True
        while time.time() - t0 < 8.0:
            still, _d = bridge_alive(0.7)
            if not still:
                break
            time.sleep(0.3)
        return {"ok": not still, "action": "stop", "running": bool(still), "stopped": not still,
                "note": ("桥接已停止；专用 Edge 登录窗口已关闭，登录态保留在专用 profile。" if not still else "桥接未在 8s 内退出（可查看 _runtime/bridge_stdout.log）")}
    if act == "test":
        alive, data = bridge_alive(2.0)
        if not alive:
            return {"ok": False, "action": "test", "running": False, "error": "bridge_not_running",
                    "note": "千问网页端桥未启动：请先点「打开登录窗口」。"}
        code, models = _http_call("GET", base + "/v1/models", None, timeout=4.0)
        ids = [str(m.get("id") or "") for m in ((models.get("data") if isinstance(models, dict) else None) or []) if isinstance(m, dict)]
        okm = bool(code == 200 and ids)
        state = str(data.get("state") or "")
        logged = bool(data.get("logged_in"))
        note = ("桥接可达：/v1/models HTTP %s，模型 %s；千问状态：%s%s" % (
            code, ",".join(ids) or "—", state, "（已登录，可对话）" if logged else "（未登录：请先在专用窗口登录）"))
        return {"ok": bool(okm), "action": "test", "running": True, "http_status": code, "models": ids,
                "state": state, "logged_in": logged, "note": note,
                "bridge": {k: data.get(k) for k in ("state", "logged_in", "detail", "browser", "last_error")}}
    return {"ok": False, "action": act, "error": "bad_action", "note": "action 只支持 start / stop / status / login / test"}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _cli(argv: Optional[List[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="千问网页端 OpenAI 兼容桥（qianwen_web_bridge）")
    ap.add_argument("--serve", action="store_true", help="启动 HTTP 服务（默认动作）")
    ap.add_argument("--action", default="", choices=["", "status", "start", "stop", "login", "open_login", "test", "refresh"], help="客户端动作（不启动服务，调用/拉起本机桥）")
    ap.add_argument("--port", type=int, default=0, help="HTTP 端口（默认 18300 / QWEN_WEB_BRIDGE_PORT）")
    ap.add_argument("--cdp-port", type=int, default=0, help="Edge 调试端口（默认 19233 / QWEN_WEB_CDP_PORT）")
    ap.add_argument("--profile", default="", help="专用 Edge profile 目录（默认 <工作区>/qianwen_profile）")
    ap.add_argument("--headless", action="store_true", help="无头 Edge（仅诊断/自动化实验；登录请用可见窗口）")
    ap.add_argument("--visible", action="store_true", help="强制可见窗口（忽略 QWEN_WEB_HEADLESS）")
    ap.add_argument("--allow-anon", action="store_true", help="允许未登录匿名发送（诊断用；匿名第 2 条即滑块，勿用于日常）")
    ap.add_argument("--no-fresh-chat", action="store_true", help="不自动新开对话（默认每次回到首页新会话）")
    ap.add_argument("--ensure-browser", action="store_true", help="服务启动后立即拉起专用 Edge 并打开千问首页")
    ap.add_argument("--keep-browser", action="store_true", help="桥退出时不关闭专用 Edge")
    ap.add_argument("--timeout", type=float, default=0.0, help="单次对话等待上限秒（默认 100）")
    ap.add_argument("--max-prompt", type=int, default=0, help="单次提示词上限字符（默认 8000）")
    ap.add_argument("--json", action="store_true", help="--action 输出 JSON")
    args = ap.parse_args(argv)
    if args.action:
        res = bridge_action(args.action)
        print(json.dumps(res, ensure_ascii=False, indent=1 if not args.json else None))
        return 0 if res.get("ok") else 1
    return serve(args)


if __name__ == "__main__":
    sys.exit(_cli())
