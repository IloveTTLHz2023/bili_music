# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.media.wallpaper_live"""
import importlib, sys
_m = importlib.import_module('bili_music.media.wallpaper_live')
sys.modules[__name__] = _m
