"""Canonical club names and exact, auditable alias normalization."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import json
from pathlib import Path


DEFAULT_ALIASES_PATH = Path(__file__).parent.parent / "config" / "club_aliases.json"
_alias_usage: Counter[tuple[str, str]] = Counter()


@lru_cache(maxsize=None)
def load_club_names(path: str | Path = DEFAULT_ALIASES_PATH) -> tuple[frozenset[str], dict[str, str]]:
    """Load and validate the versioned club-name registry."""
    config_path = Path(path)
    data = json.loads(config_path.read_text(encoding="utf-8"))
    canonical = frozenset(data.get("canonical_names", []))
    aliases = dict(data.get("aliases", {}))

    if not canonical:
        raise ValueError(f"Tabela de nomes canonicos vazia: {config_path}")

    invalid_targets = sorted({target for target in aliases.values() if target not in canonical})
    if invalid_targets:
        raise ValueError(
            "Aliases apontam para nomes nao canonicos: " + ", ".join(invalid_targets)
        )
    return canonical, aliases


def canonicalize_club_name(
    name: str | None,
    *,
    aliases_path: str | Path = DEFAULT_ALIASES_PATH,
    track: bool = False,
) -> str | None:
    """Apply an exact alias, without fuzzy or silent name guessing."""
    if name is None:
        return None
    canonical, aliases = load_club_names(aliases_path)
    normalized = aliases.get(name, name)
    if track and normalized != name:
        _alias_usage[(name, normalized)] += 1
    # Unknown values are intentionally returned unchanged for validation.
    return normalized if normalized in canonical or normalized == name else name


def classify_club_name(
    name: str | None,
    *,
    aliases_path: str | Path = DEFAULT_ALIASES_PATH,
) -> tuple[str, str | None]:
    """Return (canonical|alias|unknown|missing, canonical_value)."""
    if name is None or not str(name).strip():
        return "missing", None
    canonical, aliases = load_club_names(aliases_path)
    if name in canonical:
        return "canonical", name
    if name in aliases:
        return "alias", aliases[name]
    return "unknown", None


def alias_usage(*, reset: bool = False) -> dict[tuple[str, str], int]:
    """Return aliases applied during this process, for ingestion summaries."""
    result = dict(_alias_usage)
    if reset:
        _alias_usage.clear()
    return result
