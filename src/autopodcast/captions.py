"""Compatibility alias for :mod:`autopodcast.speech.captions`."""

import sys

from autopodcast.speech import captions as _module

sys.modules[__name__] = _module
