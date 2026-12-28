# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.server.long_mix_api"""
import importlib, sys
_m = importlib.import_module('bili_music.server.long_mix_api')
sys.modules[__name__] = _m
