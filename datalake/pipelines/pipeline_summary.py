"""Resumos de atualização para logs, arquivos locais e GitHub Actions."""
from collections import Counter
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path

from parquet_upsert import UpsertResult


log = logging.getLogger(__name__)

STATUS_LABELS = {"success": "Sucesso", "warning": "Aviso", "failure": "Falha"}
SILVER_TABLES = ("partidas", "gols", "cartoes", "estatisticas", "escalacoes")


def append_job_summary(markdown: str) -> None:
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        try:
            with Path(path).open("a", encoding="utf-8") as output:
                output.write(markdown + "\n")
        except OSError as exc:
            log.warning("Falha ao gravar o resumo do GitHub Actions: %s", exc)


@dataclass
class IngestionSummary:
    seasons: list[int]
    round: int | None
    fixtures_only: bool
    matches_processed: int = 0
    details_attempted: int = 0
    details_skipped: int = 0
    empty_rounds: list[tuple[int, int]] = field(default_factory=list)
    missing_optional_details: Counter[str] = field(default_factory=Counter)
    tables: dict[str, Counter[str]] = field(default_factory=lambda: {
        table: Counter() for table in SILVER_TABLES
    })

    def record(self, table: str, result: UpsertResult) -> None:
        counts = self.tables[table]
        for metric in ("received", "inserted", "updated", "unchanged", "removed"):
            counts[metric] += getattr(result, metric)

    def finish(
        self, *, duration: float, blocks: dict[int, int], failure: str | None, report_path: Path | None,
    ) -> None:
        status = "success"
        if failure:
            status = "failure"
        elif any(blocks.values()) or self.empty_rounds or self.missing_optional_details:
            status = "warning"

        metrics = ("received", "inserted", "updated", "unchanged", "removed")
        tables = {name: {metric: counts[metric] for metric in metrics} for name, counts in self.tables.items()}
        warnings = sum(blocks.values()) + len(self.empty_rounds) + sum(self.missing_optional_details.values())
        duration = round(duration, 3)
        data = {
            "status": status,
            "duration_seconds": duration,
            "seasons": self.seasons,
            "round": self.round,
            "fixtures_only": self.fixtures_only,
            "matches_processed": self.matches_processed,
            "details_attempted": self.details_attempted,
            "details_skipped": self.details_skipped,
            "http_blocks": blocks,
            "empty_rounds": self.empty_rounds,
            "missing_optional_details": dict(self.missing_optional_details),
            "warnings": warnings,
            "failure": failure,
            "tables": tables,
        }
        if report_path is not None:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        log.info(
            "INGESTAO_RESUMO status=%s duracao_s=%.3f partidas=%d detalhes_tentados=%d "
            "detalhes_reaproveitados=%d http_403=%d http_429=%d avisos=%d falhas=%d",
            status, duration, self.matches_processed, self.details_attempted, self.details_skipped,
            blocks[403], blocks[429], warnings, int(failure is not None),
        )
        seasons = ", ".join(map(str, self.seasons))
        round_label = f", rodada {self.round}" if self.round is not None else ""
        lines = [
            f"### Ingestão Sofascore — {seasons}{round_label}",
            "",
            f"**{STATUS_LABELS[status]}** em {duration:.3f} s. Partidas processadas: {self.matches_processed}.",
            "",
            f"Detalhes tentados: {self.details_attempted}. Detalhes reaproveitados: {self.details_skipped}.",
            f"HTTP 403: {blocks[403]}. HTTP 429: {blocks[429]}. Avisos: {warnings}. "
            f"Falhas: {int(failure is not None)}.",
            "",
            "| Tabela | Recebidas | Novas | Alteradas | Iguais | Removidas |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
            *(f"| {table} | " + " | ".join(str(counts[metric]) for metric in metrics) + " |"
              for table, counts in tables.items()),
            "",
        ]
        append_job_summary("\n".join(lines))
