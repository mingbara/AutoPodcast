"""Compatibility alias for :mod:`autopodcast.codex.codex_provider`."""

import sys

from autopodcast.codex import codex_provider as _module

sys.modules[__name__] = _module
