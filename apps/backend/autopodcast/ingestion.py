"""Compatibility alias for :mod:`autopodcast.media.ingestion`."""

import sys

from autopodcast.media import ingestion as _module

sys.modules[__name__] = _module
