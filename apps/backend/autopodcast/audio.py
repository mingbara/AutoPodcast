"""Compatibility alias for :mod:`autopodcast.media.audio`."""

import sys

from autopodcast.media import audio as _module

sys.modules[__name__] = _module
