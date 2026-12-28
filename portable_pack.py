# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.platform.portable_pack"""
import importlib, sys
_m = importlib.import_module('bili_music.platform.portable_pack')
sys.modules[__name__] = _m
