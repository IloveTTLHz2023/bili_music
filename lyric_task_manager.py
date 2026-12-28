# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.lyrics.lyric_task_manager"""
import importlib, sys
_m = importlib.import_module('bili_music.lyrics.lyric_task_manager')
sys.modules[__name__] = _m
