"""Load the pure modules of the integration without Home Assistant.

The package __init__ imports Home Assistant, so the package is registered
here as a bare namespace and only detect.py and plan.py are imported.
"""

from __future__ import annotations

from pathlib import Path
import sys
import types

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "statistics_guard"

if "statistics_guard" not in sys.modules:
    package = types.ModuleType("statistics_guard")
    package.__path__ = [str(PACKAGE_DIR)]
    sys.modules["statistics_guard"] = package
