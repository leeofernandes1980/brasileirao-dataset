from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
import uuid
from unittest.mock import patch

import pandas as pd


PIPELINES = Path(__file__).resolve().parents[1] / "pipelines"
sys.path.insert(0, str(PIPELINES))

from validate_data import (  # noqa: E402
    DataValidator,
    GOLD_SCHEMAS,
    SILVER_SCHEMAS,
    main,
    write_report,
)


def _empty_frame(schema: dict[str, str]) -> pd.DataFrame:
    dtypes = {
        "integer": "Int64",
        "numeric": "Float64",
        "string": "string",
        "date": "datetime64[ns]",
        "boolean": "boolean",
    }
    return pd.DataFrame({column: pd.Series(dtype=dtypes[kind]) for column, kind in schema.items()})


def _frame(schema: dict[str, str], rows: list[dict], **extra_types: str) -> pd.DataFrame:
    result = pd.DataFrame(rows)
    kinds = {**schema, **extra_types}
    for column, kind in kinds.items():
        if column not in result:
            result[column] = pd.NA
        if kind == "integer":
            result[column] = pd.to_numeric(result[column], errors="coerce").astype("Int64")
        elif kind == "numeric":
            result[column] = pd.to_numeric(result[column], errors="coerce").astype("Float64")
        elif kind == "date":
            result[column] = pd.to_datetime(result[column], format="%Y-%m-%d", errors="coerce")
        elif kind == "boolean":
            result[column] = result[column].astype("boolean")
        else:
            result[column] = result[column].astype("string")
    return result[list(kinds)]


class ValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        # Keep fixtures inside a tracked workspace directory. Some restricted
        # Windows environments make tempfile's mode-700 directories unreadable.
        self.root = Path(__file__).parent / ".tmp" / uuid.uuid4().hex
        self.root.mkdir()
        (self.root / "silver").mkdir()
        (self.root / "gold").mkdir()
        for table, schema in SILVER_SCHEMAS.items():
            _empty_frame(schema).to_parquet(self.root / "silver" / f"{table}.parquet", index=False)
        for table, schema in GOLD_SCHEMAS.items():
            _empty_frame(schema).to_parquet(self.root / "gold" / f"{table}.parquet", index=False)

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def validator(self) -> DataValidator:
        return DataValidator(self.root, today=date(2026, 6, 1))

    def write(self, layer: str, table: str, frame: pd.DataFrame) -> None:
        frame.to_parquet(self.root / layer / f"{table}.parquet", index=False)

    def test_empty_complete_layers_are_valid(self) -> None:
        report = self.validator().validate()
        self.assertEqual(report.status, "success")
        self.assertEqual(report.errors, 0)
        self.assertEqual(report.warnings, 0)

    def test_incomplete_current_season_fixture_is_not_false_error(self) -> None:
        match = {
            "partida_id": 1, "temporada": 2026, "rodada": 10,
            "data": "2026-06-10", "hora": "20:00", "mandante": "Flamengo",
            "visitante": "Vasco", "vencedor": None, "arena": None,
            "gols_mandante": None, "gols_visitante": None,
            "fonte": "sofascore", "status": "notstarted",
        }
        self.write(
            "silver", "partidas",
            _frame(SILVER_SCHEMAS["partidas"], [match], status="string"),
        )
        gold_match = {
            **match,
            "resultado": "empate", "total_gols": None,
        }
        self.write(
            "gold", "campeonato_historico",
            _frame(GOLD_SCHEMAS["campeonato_historico"], [gold_match]),
        )

        report = self.validator().validate()
        self.assertEqual(report.errors, 0, report.to_dict())

    def test_invalid_scores_duplicates_names_and_orphans_fail(self) -> None:
        rows = [
            {
                "partida_id": 1, "temporada": 2026, "rodada": 1,
                "data": "2026-01-10", "hora": "20:00", "mandante": "Clube Inventado",
                "visitante": "Vasco", "vencedor": "Vasco", "arena": None,
                "gols_mandante": -1, "gols_visitante": 2, "fonte": "teste",
            },
            {
                "partida_id": 1, "temporada": 2026, "rodada": 1,
                "data": "2026-01-10", "hora": "20:00", "mandante": "Clube Inventado",
                "visitante": "Vasco", "vencedor": "Vasco", "arena": None,
                "gols_mandante": -1, "gols_visitante": 2, "fonte": "teste",
            },
        ]
        self.write("silver", "partidas", _frame(SILVER_SCHEMAS["partidas"], rows))
        goal = {
            "partida_id": 999, "temporada": 2026, "rodada": 1, "clube": "Vasco",
            "atleta": "Atleta", "minuto": 10, "tipo_de_gol": "Normal", "fonte": "teste",
        }
        self.write("silver", "gols", _frame(SILVER_SCHEMAS["gols"], [goal]))

        report = self.validator().validate()
        codes = {issue.code for issue in report.issues if issue.severity == "error"}
        self.assertIn("duplicate_match_id", codes)
        self.assertIn("duplicate_match_key", codes)
        self.assertIn("negative_score", codes)
        self.assertIn("orphan_match_reference", codes)
        self.assertIn("unknown_club_name", codes)
        self.assertEqual(report.status, "failure")

    def test_documented_legacy_orphan_is_warning(self) -> None:
        goal = {
            "partida_id": 999, "temporada": 2003, "rodada": 1, "clube": "Flamengo",
            "atleta": "Atleta", "minuto": 10, "tipo_de_gol": "Normal", "fonte": "sofascore",
        }
        self.write("silver", "gols", _frame(SILVER_SCHEMAS["gols"], [goal]))

        report = self.validator().validate()
        codes = {issue.code for issue in report.issues}
        self.assertIn("expected_orphan_match_reference", codes)
        self.assertNotIn("orphan_match_reference", codes)
        self.assertEqual(report.errors, 0)

    def test_invalid_dates_seasons_rounds_and_partial_scores(self) -> None:
        match = {
            "temporada": 2025, "rodada": 1, "data": "2025-08-01",
            "mandante": "Flamengo", "visitante": "Vasco", "vencedor": "Flamengo",
            "gols_mandante": 2, "gols_visitante": 0, "fonte": "teste",
        }
        self.write("silver", "partidas", _frame(SILVER_SCHEMAS["partidas"], [
            {**match, "partida_id": 1, "data": "2025-02-31"},
            {**match, "partida_id": 2, "temporada": 2024},
            {**match, "partida_id": 3, "temporada": 2002, "data": "2002-08-01"},
            {**match, "partida_id": 4, "rodada": 39, "gols_visitante": None},
            {**match, "partida_id": 5, "temporada": 2003, "data": "2003-11-30", "rodada": 46},
        ]))
        report = self.validator().validate()
        affected_matches = {
            issue.code: {row["partida_id"] for row in issue.samples}
            for issue in report.issues if issue.table == "silver.partidas"
        }
        self.assertEqual(affected_matches, {
            "invalid_match_date": {1},
            "date_season_mismatch": {2},
            "invalid_season": {3},
            "invalid_round": {4},
            "partial_score": {4},
        })

    def test_required_files_and_invalid_schemas_are_reported(self) -> None:
        match = _frame(SILVER_SCHEMAS["partidas"], [{
            "partida_id": 1, "temporada": 2025, "rodada": 1, "data": "2025-08-01",
            "mandante": "Flamengo", "visitante": "Vasco", "vencedor": "-",
            "gols_mandante": 0, "gols_visitante": 0, "fonte": "teste",
        }])
        self.write("silver", "partidas", match.assign(temporada="temporada inválida"))
        self.write("silver", "gols", _empty_frame(SILVER_SCHEMAS["gols"]).drop(columns="clube"))
        (self.root / "gold" / "fair_play.parquet").unlink()
        report = self.validator().validate()
        self.assertEqual(report.status, "failure")
        self.assertEqual({(issue.code, issue.table) for issue in report.issues}, {
            ("invalid_column_type", "silver.partidas"),
            ("missing_columns", "silver.gols"),
            ("missing_table", "gold.fair_play"),
        })

    def test_report_is_json_serializable(self) -> None:
        report = self.validator().validate()
        output = self.root / "report.json"
        write_report(report, output)
        payload = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["summary"]["errors"], 0)

    def test_cli_reports_warning_and_blocking_error_in_job_summary(self) -> None:
        summary = self.root / "summary.md"
        args = ["validate_data.py", "--datalake-dir", str(self.root)]
        (self.root / "silver" / "classificacao.parquet").unlink()
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), patch.object(sys, "argv", args):
            main()
            (self.root / "gold" / "fair_play.parquet").unlink()
            with self.assertRaises(SystemExit) as failed:
                main()
        self.assertEqual(failed.exception.code, 1)
        rendered = summary.read_text(encoding="utf-8")
        self.assertIn("**Aviso**", rendered)
        self.assertIn("Erros: 0. Avisos: 1.", rendered)
        self.assertIn("**Falha**", rendered)
        self.assertIn("Erros: 1. Avisos: 1.", rendered)


if __name__ == "__main__":
    unittest.main()
