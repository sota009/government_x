"""Gov pack adapter — plug gates and instructions into any factory core pipeline."""

from .check import check
from .inject import inject
from .promote import promote_check

__all__ = ["inject", "check", "promote_check"]