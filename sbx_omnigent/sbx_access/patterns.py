"""
What a value in a request to the sbx service may look like.

Each pattern keeps a value something sbx can only read as what it is:
never a flag, never two words.
"""

from __future__ import annotations

#: A sandbox name.
SANDBOX = r'^[a-z0-9][a-z0-9-]{0,63}$'

#: An image reference.
IMAGE = r'^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$'

#: A memory size in sbx's notation, e.g. ``8g``.
MEMORY = r'^[0-9]{1,9}[kmgtKMGT]$'

#: The most CPUs a sandbox the service makes may ask for.
MAX_CPUS = 256
