# -*- coding: utf-8 -*-
"""Compatibility shim; real module: bili_music.media.vis_watch"""
import importlib, sys
_m = importlib.import_module('bili_music.media.vis_watch')
sys.modules[__name__] = _m
