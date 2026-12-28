# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.platform.hw_detect"""
import importlib, sys
_m = importlib.import_module('bili_music.platform.hw_detect')
sys.modules[__name__] = _m
