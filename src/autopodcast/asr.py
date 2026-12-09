"""Compatibility alias for :mod:`autopodcast.speech.asr`."""

import sys

from autopodcast.speech import asr as _module

sys.modules[__name__] = _module
