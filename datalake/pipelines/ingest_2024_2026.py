"""
Legacy option for ingesting Brasileirão data from API-Football.
Use ingest_sofascore.py for the current production source.

For each season it fetches:
  - All fixtures (partidas)
  - Per-fixture: statistics, events (goals + cards), lineups

Results are appended to the existing silver Parquet files.

Free-tier quota: 100 req/day.
  • 1 req  → fixture list per season    (~3 seasons = 3 req)
  • 1 req  → standings per season       (~3 req)
  • 3 req  per match (stats + events + lineups)
  → full 3-season fetch ≈ 3 + 3 + 3×380×3 = ~3.4k requests (needs paid tier)
  → use --fixtures-only to fetch only match results (6 req total, free-tier safe)
"""
import argparse
import logging
import pandas as pd
from tqdm import tqdm
import api_football as af
from config import SILVER_DIR, NEW_SEASONS
from parquet_upsert import upsert_parquet

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger(__name__)

SILVER_DIR.mkdir(parents=True, exist_ok=True)


# ── partidas ──────────────────────────────────────────────────────────────────

def ingest_partidas(seasons: list[int]) -> dict[int, list[dict]]:
    """Fetch fixtures and update silver/partidas.parquet. Returns fixture list per season."""
    all_fixtures: dict[int, list[dict]] = {}

    for season in seasons:
        log.info("Buscando partidas — temporada %d", season)
        raw = af.get_fixtures(season)
        if not raw:
            raise RuntimeError(f"API-Football não retornou partidas para {season}")

        rows = [af.parse_fixture(f) for f in raw]
        for r in rows:
            r["temporada"] = season
            r["fonte"]     = "api_football"
            # Rename fixture_id → partida_id for consistency with existing schema
            r["partida_id"] = r.pop("fixture_id")

        all_fixtures[season] = raw   # keep originals for detail fetches
        df = pd.DataFrame(rows)
        upsert_parquet(SILVER_DIR / "partidas.parquet", df, ["partida_id"])

    return all_fixtures


# ── standings ─────────────────────────────────────────────────────────────────

def ingest_standings(seasons: list[int]) -> None:
    rows = []
    for season in seasons:
        log.info("Buscando classificação — temporada %d", season)
        raw = af.get_standings(season)
        rows.extend(af.parse_standings(season, raw))

    if not rows:
        return

    df = pd.DataFrame(rows)
    df["fonte"] = "api_football"
    upsert_parquet(SILVER_DIR / "classificacao.parquet", df, ["temporada", "clube"])


# ── per-fixture detail (stats, events, lineups) ───────────────────────────────

def ingest_fixture_details(raw_fixtures: dict[int, list[dict]]) -> None:
    """Fetch stats, events, and lineups for each completed fixture."""
    all_stats, all_gols, all_cartoes, all_escalacoes = [], [], [], []

    all_raw = [(season, f) for season, fixtures in raw_fixtures.items() for f in fixtures]
    finished = [
        (season, f) for season, f in all_raw
        if f.get("fixture", {}).get("status", {}).get("short") == "FT"
    ]

    log.info("Buscando detalhes de %d partidas concluídas...", len(finished))

    for season, fixture in tqdm(finished, desc="Detalhes"):
        fid    = fixture["fixture"]["id"]
        parsed = af.parse_fixture(fixture)

        stats   = af.get_fixture_statistics(fid)
        events  = af.get_fixture_events(fid)
        lineups = af.get_fixture_lineups(fid)

        for row in af.parse_statistics(fid, stats):
            row.update({"temporada": season, "rodada": parsed["rodada"],
                        "partida_id": fid, "fonte": "api_football"})
            all_stats.append(row)

        gols, cartoes = af.parse_events(fid, events)
        for row in gols:
            row.update({"temporada": season, "rodada": parsed["rodada"],
                        "partida_id": fid, "fonte": "api_football"})
            all_gols.append(row)
        for row in cartoes:
            row.update({"temporada": season, "rodada": parsed["rodada"],
                        "partida_id": fid, "fonte": "api_football"})
            all_cartoes.append(row)

        for row in af.parse_lineups(fid, lineups):
            row.update({"temporada": season, "rodada": parsed["rodada"],
                        "partida_id": fid, "fonte": "api_football"})
            all_escalacoes.append(row)

    for table, rows, keys in (
        ("estatisticas", all_stats, ["partida_id", "clube"]),
        ("gols", all_gols, ["partida_id", "atleta", "minuto"]),
        ("cartoes", all_cartoes, ["partida_id", "atleta", "minuto"]),
        ("escalacoes", all_escalacoes, ["partida_id", "clube", "atleta"]),
    ):
        if rows:
            upsert_parquet(SILVER_DIR / f"{table}.parquet", pd.DataFrame(rows), keys)


# ── CLI ───────────────────────────────────────────────────────────────────────

def ingest_seasons(seasons: list[int], *, fixtures_only: bool = False) -> None:
    log.info("=== Ingestão legada API-Football iniciada ===")
    raw_fixtures = ingest_partidas(seasons)
    ingest_standings(seasons)
    if not fixtures_only:
        ingest_fixture_details(raw_fixtures)
    else:
        log.info("--fixtures-only: detalhes por partida ignorados")
    log.info("=== Ingestão legada API-Football concluída ===")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingestão legada via API-Football")
    parser.add_argument(
        "--seasons", nargs="+", type=int, default=NEW_SEASONS,
        help="Temporadas a buscar (padrão: 2024 2025 2026)",
    )
    parser.add_argument(
        "--fixtures-only", action="store_true",
        help="Busca apenas resultados (seguro para cota gratuita de 100 req/dia)",
    )
    args = parser.parse_args()

    ingest_seasons(args.seasons, fixtures_only=args.fixtures_only)


if __name__ == "__main__":
    main()
