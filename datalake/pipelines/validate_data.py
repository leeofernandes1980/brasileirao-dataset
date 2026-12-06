"""Validate Silver and Gold Parquet data without mutating source artifacts.

The validator distinguishes blocking errors from documented warnings. Expected
legacy gaps live in ``datalake/config/validation_rules.json`` so exceptions are
reviewable instead of being hidden in code.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
import json
import logging
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable

import pandas as pd
from pandas.api import types as ptypes

from club_names import DEFAULT_ALIASES_PATH, canonicalize_club_name, classify_club_name
from config import CURRENT_SEASON, DATALAKE_DIR, TEAMS_PER_SEASON
from pipeline_summary import STATUS_LABELS, append_job_summary


logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger(__name__)

DEFAULT_RULES_PATH = DATALAKE_DIR / "config" / "validation_rules.json"


SILVER_SCHEMAS: dict[str, dict[str, str]] = {
    "partidas": {
        "partida_id": "integer", "temporada": "integer", "rodada": "integer",
        "data": "date", "hora": "string", "mandante": "string",
        "visitante": "string", "vencedor": "string", "arena": "string",
        "gols_mandante": "integer", "gols_visitante": "integer", "fonte": "string",
    },
    "estatisticas": {
        "partida_id": "integer", "temporada": "integer", "rodada": "integer",
        "clube": "string", "chutes": "numeric", "chutes_no_alvo": "numeric",
        "posse_de_bola": "numeric", "passes": "numeric", "precisao_passes": "numeric",
        "faltas": "numeric", "cartao_amarelo": "numeric", "cartao_vermelho": "numeric",
        "impedimentos": "numeric", "escanteios": "numeric", "fonte": "string",
    },
    "gols": {
        "partida_id": "integer", "temporada": "integer", "rodada": "integer",
        "clube": "string", "atleta": "string", "minuto": "integer",
        "tipo_de_gol": "string", "fonte": "string",
    },
    "cartoes": {
        "partida_id": "integer", "temporada": "integer", "rodada": "integer",
        "clube": "string", "cartao": "string", "atleta": "string",
        "num_camisa": "string", "posicao": "string", "minuto": "integer",
        "fonte": "string",
    },
    "escalacoes": {
        "partida_id": "integer", "temporada": "integer", "rodada": "integer",
        "clube": "string", "atleta": "string", "titular": "boolean", "fonte": "string",
    },
    "classificacao": {
        "temporada": "integer", "posicao": "integer", "clube": "string",
        "pontos": "numeric", "jogos": "numeric", "vitorias": "numeric",
        "empates": "numeric", "derrotas": "numeric", "gols_pro": "numeric",
        "gols_contra": "numeric", "saldo_gols": "numeric", "fonte": "string",
    },
}

GOLD_SCHEMAS: dict[str, dict[str, str]] = {
    "campeonato_historico": {
        "partida_id": "integer", "temporada": "integer", "rodada": "integer",
        "data": "date", "mandante": "string", "visitante": "string",
        "gols_mandante": "numeric", "gols_visitante": "numeric",
        "resultado": "string", "total_gols": "numeric", "fonte": "string",
    },
    "artilharia_historica": {
        "temporada": "integer", "atleta": "string", "clube": "string",
        "total_gols": "integer", "penaltis": "integer", "gols_contra": "integer",
    },
    "desempenho_clubes": {
        "temporada": "integer", "clube": "string", "jogos": "numeric",
        "vitorias": "numeric", "empates": "numeric", "derrotas": "numeric",
        "pontos": "numeric", "gols_pro": "numeric", "gols_contra": "numeric",
        "saldo_gols": "numeric", "aproveitamento_pct": "numeric",
    },
    "fair_play": {
        "temporada": "integer", "clube": "string", "amarelos": "integer",
        "vermelhos": "integer", "pontos_fair_play": "integer",
        "partidas_com_cartao": "integer",
    },
    "classificacao_historica": {
        "temporada": "integer", "clube": "string", "jogos": "numeric",
        "vitorias": "numeric", "empates": "numeric", "derrotas": "numeric",
        "pontos": "numeric", "gols_pro": "numeric", "gols_contra": "numeric",
        "saldo_gols": "numeric", "posicao": "integer",
    },
    "rebaixamento_acesso": {
        "temporada": "integer", "clube": "string", "posicao": "integer",
        "pontos": "numeric", "situacao": "string",
    },
}

REQUIRED_SILVER = frozenset({"partidas", "estatisticas", "gols", "cartoes"})
REQUIRED_GOLD = frozenset(GOLD_SCHEMAS)
FUTURE_STATUSES = frozenset({
    "notstarted", "not_started", "ns", "scheduled", "postponed", "canceled", "cancelled",
})


@dataclass
class ValidationIssue:
    severity: str
    code: str
    table: str
    message: str
    count: int = 1
    samples: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ValidationReport:
    started_at: str
    finished_at: str = ""
    status: str = "success"
    tables: dict[str, int] = field(default_factory=dict)
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return sum(issue.count for issue in self.issues if issue.severity == "error")

    @property
    def warnings(self) -> int:
        return sum(issue.count for issue in self.issues if issue.severity == "warning")

    def finish(self) -> None:
        self.finished_at = datetime.now(timezone.utc).isoformat()
        self.status = "failure" if self.errors else ("warning" if self.warnings else "success")

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "summary": {
                "tables": len(self.tables),
                "rows": sum(self.tables.values()),
                "errors": self.errors,
                "warnings": self.warnings,
            },
            "tables": self.tables,
            "issues": [asdict(issue) for issue in self.issues],
        }


def _json_value(value: Any) -> Any:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
    if pd.isna(value):
        return None
    return value


def _samples(frame: pd.DataFrame, columns: Iterable[str], limit: int = 5) -> list[dict[str, Any]]:
    selected = [column for column in columns if column in frame.columns]
    if not selected or frame.empty:
        return []
    return [
        {key: _json_value(value) for key, value in row.items()}
        for row in frame[selected].head(limit).to_dict(orient="records")
    ]


def _dtype_matches(dtype: Any, expected: str) -> bool:
    checks = {
        "integer": ptypes.is_integer_dtype,
        "numeric": ptypes.is_numeric_dtype,
        "date": ptypes.is_datetime64_any_dtype,
        "boolean": ptypes.is_bool_dtype,
        "string": lambda value: ptypes.is_string_dtype(value) or ptypes.is_object_dtype(value),
    }
    return bool(checks[expected](dtype))


class DataValidator:
    def __init__(
        self,
        datalake_dir: str | Path = DATALAKE_DIR,
        *,
        aliases_path: str | Path = DEFAULT_ALIASES_PATH,
        rules_path: str | Path = DEFAULT_RULES_PATH,
        today: date | None = None,
    ) -> None:
        self.datalake_dir = Path(datalake_dir)
        self.aliases_path = Path(aliases_path)
        self.rules_path = Path(rules_path)
        self.today = today or date.today()
        self.rules = json.loads(self.rules_path.read_text(encoding="utf-8"))
        self.frames: dict[str, pd.DataFrame] = {}
        self.report = ValidationReport(started_at=datetime.now(timezone.utc).isoformat())

    def issue(
        self,
        severity: str,
        code: str,
        table: str,
        message: str,
        frame: pd.DataFrame | None = None,
        sample_columns: Iterable[str] = (),
        *,
        count: int | None = None,
    ) -> None:
        actual_count = count if count is not None else (len(frame) if frame is not None else 1)
        if actual_count <= 0:
            return
        self.report.issues.append(ValidationIssue(
            severity=severity,
            code=code,
            table=table,
            message=message,
            count=int(actual_count),
            samples=_samples(frame, sample_columns) if frame is not None else [],
        ))

    def validate(self) -> ValidationReport:
        self._load_layer("silver", SILVER_SCHEMAS, REQUIRED_SILVER)
        self._load_layer("gold", GOLD_SCHEMAS, REQUIRED_GOLD)
        self._validate_partidas()
        self._validate_detail_tables()
        self._validate_club_names()
        self._validate_gold_consistency()
        self.report.finish()
        return self.report

    def _load_layer(
        self,
        layer: str,
        schemas: dict[str, dict[str, str]],
        required: frozenset[str],
    ) -> None:
        for table, schema in schemas.items():
            key = f"{layer}.{table}"
            path = self.datalake_dir / layer / f"{table}.parquet"
            if not path.exists():
                if table in required:
                    self.issue("error", "missing_table", key, f"Arquivo obrigatorio ausente: {path}")
                else:
                    self.issue("warning", "optional_table_missing", key, f"Arquivo opcional ausente: {path}")
                continue
            try:
                frame = pd.read_parquet(path)
            except Exception as exc:
                self.issue("error", "unreadable_table", key, f"Falha ao ler {path}: {exc}")
                continue

            self.report.tables[key] = len(frame)
            missing = sorted(set(schema) - set(frame.columns))
            if missing:
                self.issue(
                    "error", "missing_columns", key,
                    "Colunas obrigatorias ausentes: " + ", ".join(missing), count=len(missing),
                )
            invalid_types = [
                column for column, expected in schema.items()
                if column in frame.columns and not _dtype_matches(frame[column].dtype, expected)
            ]
            for column in invalid_types:
                self.issue(
                    "error", "invalid_column_type", key,
                    f"{column}: esperado {schema[column]}, encontrado {frame[column].dtype}",
                )
            # Semantic checks assume all required columns and types are present.
            if not missing and not invalid_types:
                self.frames[key] = frame

    def _validate_partidas(self) -> None:
        key = "silver.partidas"
        frame = self.frames.get(key)
        needed = {
            "partida_id", "temporada", "rodada", "data", "mandante", "visitante",
            "gols_mandante", "gols_visitante", "vencedor",
        }
        if frame is None or frame.empty or not needed.issubset(frame.columns):
            return

        duplicate_ids = frame[frame.duplicated(["partida_id"], keep=False)]
        self.issue(
            "error", "duplicate_match_id", key, "partida_id deve ser unico.", duplicate_ids,
            ["partida_id", "temporada", "rodada", "mandante", "visitante"],
        )

        fixture_key = ["temporada", "rodada", "mandante", "visitante"]
        duplicate_fixtures = frame[frame.duplicated(fixture_key, keep=False)]
        self.issue(
            "error", "duplicate_match_key", key,
            "A chave natural (temporada, rodada, mandante, visitante) esta duplicada.",
            duplicate_fixtures, ["partida_id", *fixture_key],
        )

        invalid_keys = frame[
            frame["partida_id"].isna() | frame["temporada"].isna() | frame["rodada"].isna()
            | frame["mandante"].isna() | frame["visitante"].isna()
            | (frame["mandante"] == frame["visitante"])
        ]
        self.issue(
            "error", "invalid_match_key", key, "Chave de partida nula ou clubes iguais.",
            invalid_keys, ["partida_id", "temporada", "rodada", "mandante", "visitante"],
        )

        dates = pd.to_datetime(frame["data"], errors="coerce")
        invalid_dates = frame[dates.isna()]
        self.issue(
            "error", "invalid_match_date", key, "Data de partida ausente ou invalida.",
            invalid_dates, ["partida_id", "temporada", "data"],
        )
        date_year = dates.dt.year
        season_mismatch = frame[
            dates.notna()
            & (date_year != frame["temporada"])
            & ~((frame["temporada"] == 2020) & (date_year == 2021) & (dates.dt.month <= 3))
        ]
        self.issue(
            "error", "date_season_mismatch", key,
            "Ano da data difere da temporada fora da excecao documentada de 2020.",
            season_mismatch, ["partida_id", "temporada", "data"],
        )

        invalid_seasons = frame[
            frame["temporada"].isna()
            | (frame["temporada"] < min(TEAMS_PER_SEASON))
            | (frame["temporada"] > CURRENT_SEASON)
        ]
        self.issue(
            "error", "invalid_season", key, "Temporada fora do intervalo configurado.",
            invalid_seasons, ["partida_id", "temporada"],
        )

        max_round = frame["temporada"].map(
            lambda season: 2 * (TEAMS_PER_SEASON.get(int(season), 20) - 1)
            if pd.notna(season) else 0
        )
        invalid_rounds = frame[
            frame["rodada"].isna() | (frame["rodada"] < 1) | (frame["rodada"] > max_round)
        ]
        self.issue(
            "error", "invalid_round", key, "Rodada fora do limite da temporada.",
            invalid_rounds, ["partida_id", "temporada", "rodada"],
        )

        home_score = pd.to_numeric(frame["gols_mandante"], errors="coerce")
        away_score = pd.to_numeric(frame["gols_visitante"], errors="coerce")
        one_score_missing = home_score.isna() ^ away_score.isna()
        self.issue(
            "error", "partial_score", key, "Apenas um dos placares esta preenchido.",
            frame[one_score_missing], ["partida_id", "gols_mandante", "gols_visitante", "status"],
        )
        negative = frame[(home_score < 0) | (away_score < 0)]
        self.issue(
            "error", "negative_score", key, "Placares nao podem ser negativos.",
            negative, ["partida_id", "gols_mandante", "gols_visitante"],
        )

        both_missing = home_score.isna() & away_score.isna()
        statuses = (
            frame["status"].fillna("").astype(str).str.lower()
            if "status" in frame.columns else pd.Series("", index=frame.index)
        )
        future_or_pending = statuses.isin(FUTURE_STATUSES) | (dates.dt.date > self.today)
        unexpected_missing = frame[both_missing & ~future_or_pending]
        self.issue(
            "error", "unexpected_missing_score", key,
            "Placar nulo sem status/data de partida futura ou pendente.",
            unexpected_missing, ["partida_id", "temporada", "data", "status"],
        )

        completed = home_score.notna() & away_score.notna()
        expected_winner = pd.Series("-", index=frame.index, dtype="object")
        expected_winner.loc[home_score > away_score] = frame.loc[home_score > away_score, "mandante"]
        expected_winner.loc[away_score > home_score] = frame.loc[away_score > home_score, "visitante"]
        winner_mismatch = frame[
            completed & frame["vencedor"].notna() & (frame["vencedor"] != expected_winner)
        ]
        self.issue(
            "error", "winner_score_mismatch", key, "Vencedor diverge do placar.",
            winner_mismatch,
            ["partida_id", "mandante", "visitante", "gols_mandante", "gols_visitante", "vencedor"],
        )

    def _expected_orphan_mask(self, table: str, frame: pd.DataFrame) -> pd.Series:
        expected = pd.Series(False, index=frame.index)
        for rule in self.rules.get("expected_orphan_details", []):
            if table not in rule.get("tables", []):
                continue
            mask = pd.Series(True, index=frame.index)
            if "source" in rule and "fonte" in frame:
                mask &= frame["fonte"] == rule["source"]
            if "season_from" in rule and "temporada" in frame:
                mask &= frame["temporada"] >= rule["season_from"]
            if "season_to" in rule and "temporada" in frame:
                mask &= frame["temporada"] <= rule["season_to"]
            expected |= mask
        return expected

    def _relative_label_mask(self, table: str, frame: pd.DataFrame) -> pd.Series:
        expected = pd.Series(False, index=frame.index)
        for rule in self.rules.get("expected_relative_club_labels", []):
            if table != rule.get("table"):
                continue
            mask = frame["clube"].isin(rule.get("values", []))
            if "source" in rule and "fonte" in frame:
                mask &= frame["fonte"] == rule["source"]
            expected |= mask
        return expected

    def _expected_negative_mask(
        self, table: str, column: str, frame: pd.DataFrame, numeric: pd.Series,
    ) -> pd.Series:
        expected = pd.Series(False, index=frame.index)
        for rule in self.rules.get("expected_negative_numeric", []):
            if table != rule.get("table") or column != rule.get("column"):
                continue
            mask = numeric.isin(rule.get("values", []))
            if "source" in rule and "fonte" in frame:
                mask &= frame["fonte"] == rule["source"]
            if "season_from" in rule and "temporada" in frame:
                mask &= frame["temporada"] >= rule["season_from"]
            if "season_to" in rule and "temporada" in frame:
                mask &= frame["temporada"] <= rule["season_to"]
            expected |= mask
        return expected

    def _validate_detail_tables(self) -> None:
        matches = self.frames.get("silver.partidas")
        if matches is None or not {"partida_id", "temporada", "rodada", "mandante", "visitante"}.issubset(matches):
            return
        match_keys = matches[["partida_id", "temporada", "rodada", "mandante", "visitante"]]

        for table in ("gols", "cartoes", "estatisticas", "escalacoes"):
            key = f"silver.{table}"
            frame = self.frames.get(key)
            if frame is None or frame.empty or "partida_id" not in frame:
                continue

            exact_duplicates = frame[frame.duplicated(keep=False)]
            self.issue(
                "error", "duplicate_detail_row", key, "Registro de detalhe exatamente duplicado.",
                exact_duplicates, ["partida_id", "temporada", "rodada", "clube", "atleta"],
            )

            joined = frame.merge(match_keys, on="partida_id", how="left", suffixes=("", "_partida"), indicator=True)
            orphan = joined[joined["_merge"] == "left_only"]
            if not orphan.empty:
                expected_mask = self._expected_orphan_mask(table, orphan)
                self.issue(
                    "warning", "expected_orphan_match_reference", key,
                    "Referencia orfa conhecida e documentada nas regras de validacao.",
                    orphan[expected_mask], ["partida_id", "temporada", "rodada", "fonte"],
                )
                self.issue(
                    "error", "orphan_match_reference", key,
                    "Detalhe referencia partida inexistente em silver.partidas.",
                    orphan[~expected_mask], ["partida_id", "temporada", "rodada", "fonte"],
                )

            linked = joined[joined["_merge"] == "both"]
            if linked.empty:
                continue
            season_mismatch = linked[
                linked["temporada"].notna()
                & linked["temporada_partida"].notna()
                & (linked["temporada"] != linked["temporada_partida"])
            ]
            round_mismatch = linked[
                linked["rodada"].notna()
                & linked["rodada_partida"].notna()
                & (linked["rodada"] != linked["rodada_partida"])
            ]
            self.issue(
                "error", "detail_season_mismatch", key, "Temporada do detalhe diverge da partida.",
                season_mismatch, ["partida_id", "temporada", "temporada_partida"],
            )
            self.issue(
                "error", "detail_round_mismatch", key, "Rodada do detalhe diverge da partida.",
                round_mismatch, ["partida_id", "rodada", "rodada_partida"],
            )

            if "clube" in linked:
                canonical_club = linked["clube"].map(
                    lambda value: canonicalize_club_name(value, aliases_path=self.aliases_path)
                    if pd.notna(value) else value
                )
                participant = (canonical_club == linked["mandante"]) | (canonical_club == linked["visitante"])
                relative = self._relative_label_mask(table, linked)
                self.issue(
                    "warning", "expected_relative_club_label", key,
                    "Rotulo relativo de clube conhecido em dado Sofascore ja publicado.",
                    linked[~participant & relative], ["partida_id", "clube", "fonte"],
                )
                self.issue(
                    "error", "club_not_in_match", key,
                    "Clube do detalhe nao corresponde ao mandante nem ao visitante.",
                    linked[~participant & ~relative],
                    ["partida_id", "clube", "mandante", "visitante", "fonte"],
                )

            numeric_columns = {
                "gols": ["minuto"],
                "cartoes": ["minuto"],
                "estatisticas": [
                    "chutes", "chutes_no_alvo", "posse_de_bola", "passes", "precisao_passes",
                    "faltas", "cartao_amarelo", "cartao_vermelho", "impedimentos", "escanteios",
                ],
                "escalacoes": ["num_camisa"],
            }[table]
            for column in numeric_columns:
                if column not in frame:
                    continue
                values = pd.to_numeric(frame[column], errors="coerce")
                invalid_mask = frame[column].notna() & (values.isna() | (values < 0))
                expected_negative = invalid_mask & self._expected_negative_mask(
                    table, column, frame, values,
                )
                self.issue(
                    "warning", "expected_negative_sentinel", key,
                    f"{column} contem sentinela negativa conhecida e documentada.",
                    frame[expected_negative], ["partida_id", "temporada", "clube", column, "fonte"],
                )
                invalid = frame[invalid_mask & ~expected_negative]
                self.issue(
                    "error", "invalid_numeric_value", key,
                    f"{column} deve ser numerico e nao negativo quando preenchido.",
                    invalid, ["partida_id", "clube", column],
                )

        goals = self.frames.get("silver.gols")
        if goals is not None and not goals.empty and "partida_id" in goals:
            # Own goals still contribute to the scoreboard, even though Gold
            # excludes them from an individual player's scoring total.
            goal_counts = goals.groupby("partida_id").size().rename("gols_registrados")
            unique_matches = matches.drop_duplicates("partida_id", keep="last")
            score_totals = unique_matches.set_index("partida_id")[["gols_mandante", "gols_visitante"]].sum(axis=1, min_count=2)
            comparison = pd.concat([score_totals.rename("gols_placar"), goal_counts], axis=1).dropna()
            mismatch_ids = comparison[comparison["gols_placar"] != comparison["gols_registrados"]].index
            mismatch = matches[matches["partida_id"].isin(mismatch_ids)]
            self.issue(
                "warning", "goal_count_score_mismatch", "silver.gols",
                "Quantidade de gols detalhados diverge do placar; pode indicar cobertura historica parcial.",
                mismatch, ["partida_id", "temporada", "mandante", "visitante", "gols_mandante", "gols_visitante"],
            )

    def _validate_club_names(self) -> None:
        columns_by_table = {
            "silver.partidas": ["mandante", "visitante", "vencedor"],
            "silver.gols": ["clube"],
            "silver.cartoes": ["clube"],
            "silver.estatisticas": ["clube"],
            "silver.escalacoes": ["clube"],
            "silver.classificacao": ["clube"],
            "gold.artilharia_historica": ["clube"],
            "gold.desempenho_clubes": ["clube"],
            "gold.fair_play": ["clube"],
            "gold.classificacao_historica": ["clube"],
            "gold.rebaixamento_acesso": ["clube"],
        }
        ignored = {"-", "mandante", "visitante"}
        for key, columns in columns_by_table.items():
            frame = self.frames.get(key)
            if frame is None or frame.empty:
                continue
            for column in columns:
                if column not in frame:
                    continue
                values = frame[column].dropna().astype(str)
                aliases: list[dict[str, Any]] = []
                unknown: list[dict[str, Any]] = []
                for name, count in values.value_counts().items():
                    if name in ignored:
                        continue
                    kind, canonical = classify_club_name(name, aliases_path=self.aliases_path)
                    if kind == "alias":
                        aliases.append({"nome": name, "canonico": canonical, "ocorrencias": int(count)})
                    elif kind == "unknown":
                        unknown.append({"nome": name, "ocorrencias": int(count)})
                if aliases:
                    alias_frame = pd.DataFrame(aliases)
                    self.issue(
                        "warning", "club_alias_found", key,
                        f"Aliases encontrados em {column}; os dados foram preservados e nao corrigidos.",
                        alias_frame, ["nome", "canonico", "ocorrencias"],
                        count=sum(item["ocorrencias"] for item in aliases),
                    )
                if unknown:
                    unknown_frame = pd.DataFrame(unknown)
                    severity = "error" if key == "silver.partidas" else "warning"
                    self.issue(
                        severity, "unknown_club_name", key,
                        f"Nomes nao cadastrados encontrados em {column}.",
                        unknown_frame, ["nome", "ocorrencias"],
                        count=sum(item["ocorrencias"] for item in unknown),
                    )

    def _validate_gold_consistency(self) -> None:
        matches = self.frames.get("silver.partidas")
        championship = self.frames.get("gold.campeonato_historico")
        if matches is not None and championship is not None and "partida_id" in matches and "partida_id" in championship:
            silver_ids = set(matches["partida_id"].dropna())
            gold_ids = set(championship["partida_id"].dropna())
            if silver_ids != gold_ids:
                missing = sorted(silver_ids - gold_ids)[:5]
                extra = sorted(gold_ids - silver_ids)[:5]
                self.issue(
                    "error", "gold_match_key_mismatch", "gold.campeonato_historico",
                    f"Chaves Gold diferem da Silver (ausentes={missing}, extras={extra}).",
                    count=len(silver_ids ^ gold_ids),
                )

        classification = self.frames.get("gold.classificacao_historica")
        if classification is not None and not classification.empty:
            if {"temporada", "clube"}.issubset(classification):
                duplicate_clubs = classification[
                    classification.duplicated(["temporada", "clube"], keep=False)
                ]
                self.issue(
                    "error", "duplicate_standing_club", "gold.classificacao_historica",
                    "Clube duplicado na classificacao da temporada.", duplicate_clubs,
                    ["temporada", "clube", "posicao"],
                )
            if {"temporada", "posicao"}.issubset(classification):
                duplicate_positions = classification[
                    classification.duplicated(["temporada", "posicao"], keep=False)
                ]
                self.issue(
                    "error", "duplicate_standing_position", "gold.classificacao_historica",
                    "Posicao duplicada na classificacao da temporada.", duplicate_positions,
                    ["temporada", "clube", "posicao"],
                )


def write_report(report: ValidationReport, path: str | Path) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def validate_or_raise() -> ValidationReport:
    """Pipeline entry point: warnings remain visible; errors stop publication."""
    report = DataValidator().validate()
    summary = report.to_dict()["summary"]
    log.info(
        "VALIDACAO status=%s tabelas=%d linhas=%d erros=%d avisos=%d",
        report.status, summary["tables"], summary["rows"], summary["errors"], summary["warnings"],
    )
    if report.errors:
        raise RuntimeError(f"Validacao falhou com {report.errors} erro(s)")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Valida as camadas Silver e Gold sem alterar dados")
    parser.add_argument("--datalake-dir", type=Path, default=DATALAKE_DIR)
    parser.add_argument("--aliases", type=Path, default=DEFAULT_ALIASES_PATH)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES_PATH)
    parser.add_argument("--report", type=Path, help="Grava o relatorio JSON neste caminho")
    parser.add_argument(
        "--strict-warnings", action="store_true",
        help="Retorna codigo 1 tambem quando houver apenas avisos",
    )
    args = parser.parse_args()

    started = perf_counter()
    report = DataValidator(
        args.datalake_dir, aliases_path=args.aliases, rules_path=args.rules,
    ).validate()
    if args.report:
        write_report(report, args.report)

    summary = report.to_dict()["summary"]
    duration = perf_counter() - started
    log.info(
        "VALIDACAO status=%s tabelas=%d linhas=%d erros=%d avisos=%d duracao_s=%.3f",
        report.status, summary["tables"], summary["rows"], summary["errors"], summary["warnings"], duration,
    )
    for issue in report.issues:
        logger = log.error if issue.severity == "error" else log.warning
        logger("[%s] %s: %s (n=%d)", issue.code, issue.table, issue.message, issue.count)

    failed = report.errors or (args.strict_warnings and report.warnings)
    status = "failure" if failed else report.status
    append_job_summary(
        f"### Validação de dados\n\n**{STATUS_LABELS[status]}** em {duration:.3f} s. "
        f"Tabelas: {summary['tables']}. Linhas: {summary['rows']}. "
        f"Erros: {summary['errors']}. Avisos: {summary['warnings']}.\n"
    )
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
