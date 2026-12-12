"""Compatibility alias for :mod:`autopodcast.commands.summary_cli`."""

import sys

from autopodcast.commands import summary_cli as _module

sys.modules[__name__] = _module
