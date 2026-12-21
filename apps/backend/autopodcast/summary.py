"""Compatibility alias for :mod:`autopodcast.summaries.summary`."""

import sys

from autopodcast.summaries import summary as _module

sys.modules[__name__] = _module
