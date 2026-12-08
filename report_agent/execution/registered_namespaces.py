"""Compatibility module for the core-owned registered namespace gate."""
import sys
from core.execution import namespaces as _implementation
sys.modules[__name__] = _implementation
