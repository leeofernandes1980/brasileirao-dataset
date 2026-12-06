"""Shared Silver upsert used by the current ingestion and historical imports."""
from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
from uuid import uuid4

import pandas as pd


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class UpsertResult:
    received: int
    inserted: int
    updated: int
    unchanged: int
    removed: int
    total: int


def _compare(
    existing: pd.DataFrame, combined: pd.DataFrame, rows: pd.DataFrame, keys: list[str],
) -> UpsertResult:
    before = existing.drop_duplicates(keys, keep="last").set_index(keys)
    after = combined.drop_duplicates(keys, keep="last").set_index(keys)
    was_present = after.index.isin(before.index)
    touched = after.index.isin(rows.set_index(keys).index)
    previous = before.reindex(index=after.index[was_present & touched], columns=after.columns)
    current = after.loc[was_present & touched]
    equal = previous.eq(current) | (previous.isna() & current.isna())
    unchanged = int(equal.fillna(False).all(axis=1).sum())
    inserted = int((~was_present).sum())
    return UpsertResult(
        received=len(rows),
        inserted=inserted,
        updated=len(current) - unchanged,
        unchanged=unchanged,
        removed=len(existing) + inserted - len(combined),
        total=len(combined),
    )


def upsert_parquet(
    path: Path,
    rows: pd.DataFrame,
    keys: list[str],
    *,
    clean: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
) -> UpsertResult:
    existing = pd.read_parquet(path) if path.exists() else rows.iloc[:0]
    if rows.empty:
        return UpsertResult(0, 0, 0, 0, 0, len(existing))

    incoming = rows.drop_duplicates(subset=keys, keep="last")
    replaced = existing.set_index(keys).index.isin(incoming.set_index(keys).index)
    # Preserve records outside the batch, even when historical incident keys repeat.
    combined = pd.concat([existing.loc[~replaced], incoming], ignore_index=True)
    if clean is not None:
        combined = clean(combined)

    result = _compare(existing, combined, rows, keys)
    if result.inserted or result.updated or result.removed or not existing.columns.equals(combined.columns):
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            combined.to_parquet(temporary, index=False, engine="pyarrow")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    log.info(
        "%s total=%d recebidos=%d novos=%d alterados=%d iguais=%d removidos=%d",
        path.name, result.total, result.received, result.inserted,
        result.updated, result.unchanged, result.removed,
    )
    return result
