"""Cutscript Engine: lossless, word-accurate cutting of MP4/MOV/M4A and WAV, in pure Python.

No re-encoding: compressed frames are copied as they are, and an MP4 edit list tells the
player exactly which moments to show, so a cut can land between any two words even when
the nearest keyframe is seconds away.
"""
from .smartcut import Unsupported, can_cut, cut  # noqa: F401
from . import studio  # noqa: F401,E402  (Studio Sound: noise removal + voice enhancement)
