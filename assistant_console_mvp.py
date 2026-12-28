# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.server.assistant_console_mvp"""
import importlib, sys
_m = importlib.import_module('bili_music.server.assistant_console_mvp')
sys.modules[__name__] = _m
