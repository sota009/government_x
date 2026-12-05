from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

_PKG = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = _PKG / "adapter.yaml"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_defaults() -> dict[str, Any]:
    return yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")) or {}


def load_config(path: Path | None) -> dict[str, Any]:
    defaults = load_defaults()
    if path is None:
        return defaults
    if not path.is_file():
        raise FileNotFoundError(f"adapter config not found: {path}")
    user = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(user, dict):
        raise ValueError("adapter config must be a YAML mapping")
    return _deep_merge(defaults, user)


_LOCAL_IDENTITY_KEYS = ("manifest", "logs", "accountability", "pii_scan", "preserve_globs")


def config_is_identity(cfg: dict[str, Any]) -> bool:
    """True when local disk mapping matches bundled defaults (remote section ignored)."""
    defaults = load_defaults()
    for key in _LOCAL_IDENTITY_KEYS:
        if cfg.get(key) != defaults.get(key):
            return False
    return True