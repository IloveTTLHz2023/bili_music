# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.lyrics.lyric_task_manager

W110：修复并发/循环导入窗口期问题——原实现先放占位 shim 进 sys.modules、再 import 真身、最后替换，
窗口期内其他线程拿到的 `import lyric_task_manager as tm` 引用会永久指向空壳 shim（报 no attribute 'begin'）。
此处提供模块级 __getattr__（PEP 562）：即使调用方持有半初始化阶段的 shim 模块引用，
运行期访问 begin/run_daemon 等属性时也会实时解析到真身模块；正常导入结束后仍替换 sys.modules。
"""
import importlib
import sys

_TARGET = 'bili_music.lyrics.lyric_task_manager'


def _real():
    m = sys.modules.get(_TARGET)
    if m is not None and hasattr(m, 'begin'):
        return m
    return importlib.import_module(_TARGET)


def __getattr__(name):
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    return getattr(_real(), name)


def __dir__():
    return sorted(set(globals()) | set(dir(_real())))


_m = _real()
for _k in dir(_m):
    if not _k.startswith('__'):
        globals()[_k] = getattr(_m, _k)
sys.modules[__name__] = _m
