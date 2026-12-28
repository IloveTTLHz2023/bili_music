# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.lyrics.lyric_quality_policy"""
import importlib, sys
_m = importlib.import_module('bili_music.lyrics.lyric_quality_policy')
sys.modules[__name__] = _m
