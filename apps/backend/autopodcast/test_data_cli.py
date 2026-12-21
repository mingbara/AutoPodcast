"""Compatibility alias for :mod:`autopodcast.commands.test_data_cli`."""

import sys

from autopodcast.commands import test_data_cli as _module

sys.modules[__name__] = _module
