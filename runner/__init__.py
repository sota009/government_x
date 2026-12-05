"""Local Issue -> PR runner (controller side).

The controller (this package) is the only component that holds GitHub
permissions, touches git, or writes files. The model is invoked without
tools and its output is treated as untrusted data.
"""

__version__ = "0.1.0"
