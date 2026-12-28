# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.platform.moni_log"""
import importlib, sys
_m = importlib.import_module('bili_music.platform.moni_log')
sys.modules[__name__] = _m
