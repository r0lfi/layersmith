"""Where the air-gap scripts live, and the probe loaded as a module (its verdict logic is shared)."""

from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path

ASSETS = Path(__file__).with_name("assets")
VALIDATE = ASSETS / "airgap-validate"
PROBE = ASSETS / "airgap-probe.py"


@lru_cache(maxsize=1)
def probe_module():
    spec = importlib.util.spec_from_file_location("layersmith_airgap_probe", PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
