"""Compatibility module: the actual readonly executor now lives in core."""
import sys
from core.execution import queries as _implementation
sys.modules[__name__] = _implementation
