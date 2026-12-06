"""
Ingere o Brasileirão via Sofascore, fonte oficial deste pipeline.

Uso:
    python ingest_sofascore.py --seasons 2024          # 1 temporada
    python ingest_sofascore.py --seasons 2024 2025 2026
    python ingest_sofascore.py --fixtures-only         # só resultados
    python ingest_sofascore.py --seasons 2026 --round 5  # rodada específica
"""
import argparse
import logging
from pathlib import Path
from time import perf_counter
import pandas as pd
from tqdm import tqdm
import api_sofascore as sf
from config import SILVER_DIR, NEW_SEASONS, TEAMS_PER_SEASON
from parquet_upsert import upsert_parquet
from pipeline_summary import IngestionSummary

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger(__name__)
SILVER_DIR.mkdir(parents=True, exist_ok=True)


def _drop_superseded_postponed(df: pd.DataFrame) -> pd.DataFrame:
    """Remove placeholders "postponed" de partidas remarcadas.

    Quando a CBF remarca uma partida adiada, o Sofascore emite um novo
    partida_id pro confronto reagendado — o placeholder antigo (sem placar)
    nunca é atualizado nem some sozinho, então ficaria duplicado para sempre
    junto do jogo real. Aqui identificamos o par pela mesma
    (temporada, rodada, mandante, visitante) e descartamos a linha
    "postponed" quando já existe outra linha não-"postponed" pro mesmo jogo.
    """
    fixture_keys = ["temporada", "rodada", "mandante", "visitante"]
    postponed = df["status"].eq("postponed").fillna(False)
    tem_substituto = (~postponed).groupby(
        [df[k] for k in fixture_keys]
    ).transform("any")
    stale = postponed & tem_substituto.fillna(False)
    if stale.any():
        log.info("partidas.parquet: removendo %d placeholder(s) 'postponed' já remarcado(s)", int(stale.sum()))
    return df.loc[~stale]


# ── ingestão de partidas (results) ───────────────────────────────────────────

def fetch_season_fixtures(
    season: int, only_round: int | None, summary: IngestionSummary,
) -> list[tuple[dict, int, int]]:
    """Busca os eventos antes de gravar a camada Silver."""
    rounds = [only_round] if only_round is not None else sf.get_rounds(season)
    all_events = []

    log.info("Temporada %d — %d rodadas a processar", season, len(rounds))
    for rd in tqdm(rounds, desc=f"{season} fixtures", disable=None):
        events = sf.get_matches(season, rd)
        if not events:
            summary.empty_rounds.append((season, rd))
            log.warning("Sofascore sem partidas para a temporada %d, rodada %d", season, rd)
        summary.matches_processed += len(events)
        all_events.extend((ev, season, rd) for ev in events)
    if not all_events:
        scope = f", rodada {only_round}" if only_round is not None else ""
        raise sf.SofascoreRequestError(f"sem partidas para a temporada {season}{scope}")
    return all_events


def _match_frame(events: list[tuple[dict, int, int]]) -> pd.DataFrame:
    df = pd.DataFrame(sf.parse_match(ev, season, rd) for ev, season, rd in events)
    df["data"] = pd.to_datetime(df["data"], errors="coerce")
    for column in ("partida_id", "gols_mandante", "gols_visitante"):
        df[column] = pd.to_numeric(df[column], errors="coerce").astype("Int64")
    return df


# ── detalhe por partida ───────────────────────────────────────────────────────

def ingest_match_details(all_events: list[tuple[dict, int, int]], summary: IngestionSummary) -> None:
    stats_rows, gol_rows, cartao_rows, lineup_rows = [], [], [], []

    finished = [
        (ev, s, rd) for ev, s, rd in all_events
        if ev.get("status", {}).get("type") == "finished"
    ]

    stats_path = SILVER_DIR / "estatisticas.parquet"
    if stats_path.exists():
        done_ids = set(pd.read_parquet(stats_path, columns=["partida_id"])["partida_id"].tolist())
        before = len(finished)
        finished = [(ev, s, rd) for ev, s, rd in finished if ev["id"] not in done_ids]
        skipped = before - len(finished)
        summary.details_skipped += skipped
        if skipped:
            log.info("  %d partidas já com detalhes salvos — pulando", skipped)

    log.info("Buscando detalhes de %d partidas concluídas...", len(finished))

    for ev, season, rd in tqdm(finished, desc="Detalhes", disable=None):
        summary.details_attempted += 1
        mid  = ev["id"]
        home = sf._norm(ev.get("homeTeam", {}).get("name", ""))
        away = sf._norm(ev.get("awayTeam", {}).get("name", ""))

        # estatísticas
        raw_stats = sf.get_statistics(mid)
        if not raw_stats:
            summary.missing_optional_details["estatisticas"] += 1
        for row in sf.parse_statistics(mid, raw_stats, home, away):
            row.update({"temporada": season, "rodada": rd})
            stats_rows.append(row)

        # gols + cartões
        incidents = sf.get_incidents(mid)
        gols, cartoes = sf.parse_incidents(mid, incidents, home, away)
        for g in gols:
            g.update({"temporada": season, "rodada": rd})
        for c in cartoes:
            c.update({"temporada": season, "rodada": rd})
        gol_rows.extend(gols)
        cartao_rows.extend(cartoes)

        # escalações
        lineups = sf.get_lineups(mid)
        if not lineups:
            summary.missing_optional_details["escalacoes"] += 1
        for row in sf.parse_lineups(mid, lineups, home, away):
            row.update({"temporada": season, "rodada": rd})
            lineup_rows.append(row)

    # Estatísticas são o marcador de conclusão. Grave-as depois dos outros
    # detalhes para que uma falha de escrita permita repetir a coleta.
    for table, rows, keys in (
        ("gols", gol_rows, ["partida_id", "atleta", "minuto"]),
        ("cartoes", cartao_rows, ["partida_id", "atleta", "minuto"]),
        ("escalacoes", lineup_rows, ["partida_id", "clube", "atleta"]),
        ("estatisticas", stats_rows, ["partida_id", "clube"]),
    ):
        if rows:
            frame = pd.DataFrame(rows)
            if "num_camisa" in frame:
                frame["num_camisa"] = frame["num_camisa"].astype("string")
            if "minuto" in frame:
                frame["minuto"] = frame["minuto"].astype("Int64")
            summary.record(table, upsert_parquet(SILVER_DIR / f"{table}.parquet", frame, keys))


# ── CLI ───────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Atualização incremental via Sofascore")
    parser.add_argument("--seasons", nargs="+", type=int, choices=sf.SEASON_IDS, default=NEW_SEASONS)
    parser.add_argument("--round", type=int, default=None,
                        help="Buscar apenas esta rodada")
    parser.add_argument("--fixtures-only", action="store_true",
                        help="Buscar apenas partidas e placares")
    parser.add_argument("--report", type=Path, help="Gravar resumo da ingestão em JSON")
    args = parser.parse_args(argv)
    if args.round is not None:
        for season in args.seasons:
            last_round = 2 * (TEAMS_PER_SEASON[season] - 1)
            if not 1 <= args.round <= last_round:
                parser.error(f"--round deve estar entre 1 e {last_round} para {season}")

    log.info("=== Ingestão Sofascore iniciada ===")
    started = perf_counter()
    summary = IngestionSummary(args.seasons, args.round, args.fixtures_only)
    sf.get_alias_usage(reset=True)
    sf.get_block_counts(reset=True)
    failure = None

    try:
        for season in args.seasons:
            phase = "coleta de partidas"
            events = fetch_season_fixtures(season, args.round, summary)
            matches = _match_frame(events)
            if not args.fixtures_only:
                phase = "coleta e gravação dos detalhes"
                ingest_match_details(events, summary)
            phase = "gravação das partidas"
            summary.record("partidas", upsert_parquet(
                SILVER_DIR / "partidas.parquet", matches, ["partida_id"],
                clean=_drop_superseded_postponed,
            ))
    except sf.SofascoreRequestError as exc:
        failure = str(exc)
        log.error("Ingestão Sofascore falhou: %s", failure)
    except Exception as exc:
        failure = f"{phase}: {type(exc).__name__}"
        log.error("Ingestão Sofascore falhou na temporada %d (%s)", season, failure)

    aliases = sf.get_alias_usage(reset=True)
    if aliases:
        total = sum(aliases.values())
        details = ", ".join(
            f"{source!r}->{target!r} ({count})"
            for (source, target), count in sorted(aliases.items())
        )
        log.info("Aliases de clubes aplicados: total=%d; %s", total, details)

    try:
        summary.finish(
            duration=perf_counter() - started, blocks=sf.get_block_counts(reset=True),
            failure=failure, report_path=args.report,
        )
    except OSError as exc:
        log.error("Falha ao gravar o resumo da ingestão: %s", exc)
        return 1
    return int(failure is not None)


if __name__ == "__main__":
    raise SystemExit(main())
