# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.lyrics.lyric_text_fix"""
import importlib, sys
_m = importlib.import_module('bili_music.lyrics.lyric_text_fix')
sys.modules[__name__] = _m
