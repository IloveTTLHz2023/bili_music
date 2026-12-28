# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.lyrics.force_ai_engine"""
import importlib, sys
_m = importlib.import_module('bili_music.lyrics.force_ai_engine')
sys.modules[__name__] = _m
