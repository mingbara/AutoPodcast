"""Compatibility alias for :mod:`autopodcast.speech.transcript`."""

import sys

from autopodcast.speech import transcript as _module

sys.modules[__name__] = _module
