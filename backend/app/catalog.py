from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from .settings import get_settings


def _read_yaml(name: str) -> dict[str, Any]:
    settings = get_settings()
    path = Path(settings.config_dir) / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def benchmarks() -> list[dict[str, Any]]:
    return deepcopy(_read_yaml("benchmarks.yaml")["benchmarks"])


def profiles() -> list[dict[str, Any]]:
    return deepcopy(_read_yaml("profiles.yaml")["profiles"])


def benchmark_by_id(benchmark_id: str) -> dict[str, Any]:
    for item in benchmarks():
        if item["id"] == benchmark_id:
            return item
    raise KeyError(benchmark_id)


def profile_by_id(profile_id: str) -> dict[str, Any]:
    for item in profiles():
        if item["id"] == profile_id:
            return item
    raise KeyError(profile_id)

