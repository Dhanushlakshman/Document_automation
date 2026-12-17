"""Loader for config/fields.yaml (the field dictionary)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

PATH = Path(__file__).resolve().parent.parent / "config" / "fields.yaml"


@lru_cache(maxsize=1)
def load() -> dict:
    with open(PATH, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    for name, f in cfg["fields"].items():
        unknown = set(f["docs"]) - set(cfg["documents"])
        if unknown:
            raise ValueError(f"fields.yaml: {name} lists unknown documents {unknown}")
    return cfg


def fields() -> dict[str, dict]:
    return load()["fields"]


def doc_types() -> list[str]:
    return list(load()["documents"])


def fields_for(doc_type: str) -> list[str]:
    """Field names carried by one document type, in dictionary order."""
    return [n for n, f in fields().items() if doc_type in f["docs"]]


def documents_using(field: str) -> list[str]:
    """Documents affected when `field` changes (drives the amendment list)."""
    return list(fields()[field]["docs"])


def is_optional(field: str) -> bool:
    return bool(fields()[field].get("optional", False))
