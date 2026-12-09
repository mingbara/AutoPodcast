"""Compatibility alias for :mod:`autopodcast.summaries.map_reduce`."""

import sys

from autopodcast.summaries import map_reduce as _module

sys.modules[__name__] = _module
