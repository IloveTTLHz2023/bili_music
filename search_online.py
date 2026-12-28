# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.media.search_online"""
import importlib, sys
_m = importlib.import_module('bili_music.media.search_online')
sys.modules[__name__] = _m
