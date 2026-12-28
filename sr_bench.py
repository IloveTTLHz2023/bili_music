# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.media.sr_bench"""
import importlib, sys
_m = importlib.import_module('bili_music.media.sr_bench')
sys.modules[__name__] = _m
