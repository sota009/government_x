"""Gov pack adapter — plug gates and instructions into any factory core pipeline."""

from .check import check
from .inject import inject

__all__ = ["inject", "check"]