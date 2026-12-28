# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.asr.asr_setup"""
import importlib, sys
_m = importlib.import_module('bili_music.asr.asr_setup')
sys.modules[__name__] = _m
