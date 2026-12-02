"""
Omnigent modules the launcher names, and loads only when asked.

Importing this module imports nothing from Omnigent, so code that only
needs a name (agy's in-VM patch script, for one) does not load
Omnigent, and checking a pipeline file works where Omnigent is not
installed. :mod:`sbx_omnigent._compat` re-exports what is here.
"""

from __future__ import annotations

import importlib
from types import ModuleType

#: The agy (Antigravity) native bridge. Public because the in-VM patch
#: script imports it by name, inside a VM this process cannot probe.
AGY_BRIDGE_MODULE = 'omnigent.harnesses.antigravity_native.bridge'


def load_agy_bridge() -> ModuleType | None:
    """
    Import the agy native-bridge module.

    :returns: The bridge module, or ``None`` when this Omnigent has
        no agy bridge at all (it is an optional harness, so absence
        is not an error).
    """
    try:
        return importlib.import_module(AGY_BRIDGE_MODULE)
    except ImportError:
        return None


def agy_bridge_module_name() -> str | None:
    """
    The importable module path of the agy bridge on this install.

    :returns: :data:`AGY_BRIDGE_MODULE` when it imports, else ``None``.
    """
    module = load_agy_bridge()
    return None if module is None else module.__name__
