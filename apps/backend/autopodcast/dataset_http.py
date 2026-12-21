"""Compatibility alias for :mod:`autopodcast.datasets.dataset_http`."""

import sys

from autopodcast.datasets import dataset_http as _module

sys.modules[__name__] = _module
