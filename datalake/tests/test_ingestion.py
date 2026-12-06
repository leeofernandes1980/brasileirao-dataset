import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from test_etl import PipelineFixture, REPO

import api_football
import api_sofascore as sofascore
import ingest_2024_2026
import ingest_sofascore
from parquet_upsert import upsert_parquet
import run_all


ROUND_PATH = "unique-tournament/325/season/87678/events/round/8"
ARGS = ["--seasons", "2026", "--round", "8"]


def response(status: int, data: dict | None = None) -> Mock:
    return Mock(status_code=status, json=Mock(return_value=data or {}))


def event(match_id=100, status="finished"):
    return {
        "id": match_id,
        "status": {"type": status},
        "startTimestamp": 1774008000,
        "homeTeam": {"id": 1, "name": "Flamengo"},
        "awayTeam": {"id": 2, "name": "Vasco da Gama"},
        "homeScore": {"current": 1} if status == "finished" else {},
        "awayScore": {"current": 0} if status == "finished" else {},
    }


class SofascoreIngestionTest(PipelineFixture):
    def setUp(self):
        super().setUp()
        self.cache = self.bronze / "api_cache"
        self.cache.mkdir()
        for override in (
            patch.multiple(sofascore, _CACHE_DIR=self.cache, _RAPIDAPI_FALLBACK_ENABLED=False),
            patch.object(ingest_sofascore, "SILVER_DIR", self.silver),
            patch.object(sofascore.time, "sleep"),
        ):
            override.start()
            self.addCleanup(override.stop)
        http = patch.object(sofascore.requests, "get", side_effect=AssertionError("HTTP precisa de fixture"))
        self.http = http.start()
        self.addCleanup(http.stop)

    def test_unrecovered_blocks_exit_with_status_and_no_silver_write(self):
        for first, second in [(403, 403), (429, 429), (403, 404)]:
            with self.subTest(first=first, second=second):
                self.http.reset_mock()
                self.http.side_effect = [response(first), response(second)]
                with self.assertLogs(level=logging.WARNING) as logs:
                    self.assertEqual(ingest_sofascore.main(ARGS + ["--fixtures-only"]), 1)
                self.assertRegex("\n".join(logs.output), rf"HTTP {first}.*HTTP {second}")
                self.assertEqual(self.http.call_count, 2)
                self.assertEqual(list(self.silver.iterdir()), [])
                self.assertEqual(list(self.cache.iterdir()), [])

    def test_retry_can_recover_a_transient_block(self):
        self.http.side_effect = [response(429), response(200, {"events": [event()]})]
        with self.assertLogs("api_sofascore", level="WARNING") as logs:
            code = ingest_sofascore.main(ARGS + ["--fixtures-only"])
        self.assertEqual(code, 0)
        self.assertIn("HTTP 429", logs.output[0])
        self.assertEqual(pd.read_parquet(self.silver / "partidas.parquet")["partida_id"].tolist(), [100])

    def test_enabled_fallback_requires_a_usable_payload_and_keeps_block_visible(self):
        with patch.multiple(sofascore, _RAPIDAPI_FALLBACK_ENABLED=True, _KEY="fixture-key"):
            self.http.side_effect = [response(403), response(403), response(200, {"events": []})]
            with self.assertLogs(level="WARNING") as logs:
                self.assertEqual(ingest_sofascore.main(ARGS + ["--fixtures-only"]), 1)
            self.assertIn("fallback sem events utilizáveis", "\n".join(logs.output))
            self.assertEqual(list(self.cache.iterdir()), [])

            self.http.side_effect = [response(403), response(403), response(200, {"events": [event()]})]
            with self.assertLogs(level="WARNING") as logs:
                self.assertEqual(ingest_sofascore.main(ARGS + ["--fixtures-only"]), 0)
            self.assertIn("recuperado via SportAPI", "\n".join(logs.output))
            self.assertNotIn("fixture-key", "\n".join(logs.output))

    def test_enabled_fallback_recovers_connection_reset_after_block(self):
        with patch.multiple(sofascore, _RAPIDAPI_FALLBACK_ENABLED=True, _KEY="fixture-key"):
            self.http.side_effect = [
                response(403),
                sofascore.requests.ConnectionError("fixture connection reset"),
                response(200, {"events": [event()]}),
            ]
            with self.assertLogs("api_sofascore", level="WARNING") as logs:
                self.assertEqual(ingest_sofascore.main(ARGS + ["--fixtures-only"]), 0)

        rendered = "\n".join(logs.output)
        self.assertIn("nova tentativa com falha de rede (ConnectionError)", rendered)
        self.assertIn("recuperado via SportAPI", rendered)
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(
            pd.read_parquet(self.silver / "partidas.parquet")["partida_id"].tolist(),
            [100],
        )

    def test_requested_round_without_matches_fails_but_optional_404_is_empty(self):
        self.http.side_effect = [response(404), response(404)]
        with self.assertLogs("ingest_sofascore", level="WARNING"):
            self.assertEqual(ingest_sofascore.main(ARGS + ["--fixtures-only"]), 1)
        self.assertEqual(sofascore.get_lineups(100), {})

    def test_pending_cache_survives_failure_and_finished_cache_is_reused(self):
        cache = sofascore._cache_path("pub", ROUND_PATH.replace("/", "_"))
        pending = {"events": [event(status="notstarted")]}
        cache.write_text(json.dumps(pending), encoding="utf-8")
        self.http.side_effect = [response(403), response(403)]
        with self.assertLogs("api_sofascore", level="WARNING"):
            with self.assertRaises(sofascore.SofascoreRequestError):
                sofascore.get_matches(2026, 8)
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), pending)

        self.http.side_effect = [response(200, {"events": [event()]})]
        self.assertEqual(sofascore.get_matches(2026, 8), [event()])
        self.http.reset_mock()
        self.assertEqual(sofascore.get_matches(2026, 8), [event()])
        self.http.assert_not_called()

    def test_failed_details_leave_fixture_pending_then_retry_and_skip_saved_details(self):
        postponed = event(match_id=99, status="postponed")
        self.http.side_effect = [response(200, {"events": [postponed]})]
        self.assertEqual(ingest_sofascore.main(ARGS + ["--fixtures-only"]), 0)
        matches = self.silver / "partidas.parquet"
        previous = matches.read_bytes()

        self.http.side_effect = [
            response(200, {"events": [event()]}),
            response(200, {"statistics": []}),
            response(429), response(429),
        ]
        with self.assertLogs(level="WARNING"):
            self.assertEqual(ingest_sofascore.main(ARGS), 1)
        self.assertEqual(matches.read_bytes(), previous)
        self.assertFalse((self.silver / "estatisticas.parquet").exists())

        self.http.side_effect = [response(200, {"incidents": []}), response(404)]
        self.assertEqual(ingest_sofascore.main(ARGS), 0)
        self.assertEqual(pd.read_parquet(matches)["partida_id"].tolist(), [100])
        stats = self.silver / "estatisticas.parquet"
        expected = pd.read_parquet(stats)
        self.assertEqual(expected["clube"].tolist(), ["Flamengo", "Vasco"])
        self.http.reset_mock()
        self.assertEqual(ingest_sofascore.main(ARGS), 0)
        self.http.assert_not_called()
        pd.testing.assert_frame_equal(pd.read_parquet(stats), expected)
        self.assertEqual(pd.read_parquet(matches)["partida_id"].tolist(), [100])

    def test_cli_rejects_invalid_round_before_network(self):
        result = subprocess.run([
            sys.executable, str(REPO / "datalake/pipelines/ingest_sofascore.py"),
            "--seasons", "2026", "--round", "39",
        ], capture_output=True, timeout=20, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode, 2)
        self.assertIn("1 e 38", result.stderr)

    def test_new_numeric_shirt_numbers_match_existing_string_schema(self):
        card_path = self.silver / "cartoes.parquet"
        lineup_path = self.silver / "escalacoes.parquet"
        report_path = self.root / "ingestion.json"
        before = pd.DataFrame({
            "partida_id": [99], "clube": ["Vasco"], "atleta": ["Atleta anterior"],
            "num_camisa": ["10"],
        })
        before.assign(minuto=pd.Series([8], dtype="Int64")).to_parquet(card_path, index=False)
        before.to_parquet(lineup_path, index=False)
        self.http.side_effect = [
            response(200, {"events": [event()]}),
            response(200, {"statistics": []}),
            response(200, {"incidents": [{
                "incidentType": "card", "incidentClass": "yellow",
                "player": {"name": "Atleta novo", "jerseyNumber": 7}, "time": -5,
            }, {
                "incidentType": "goal", "incidentClass": "regular",
                "player": {"name": "Atleta novo"}, "time": 26,
            }]}),
            response(200, {"home": {"players": [{
                "player": {"name": "Atleta novo", "jerseyNumber": 7}, "substitute": False,
            }]}}),
        ]
        self.assertEqual(ingest_sofascore.main(ARGS + ["--report", str(report_path)]), 0)
        cards = pd.read_parquet(card_path)
        self.assertEqual(cards["num_camisa"].tolist(), ["10", "7"])
        self.assertTrue(pd.isna(cards.iloc[1]["minuto"]))
        self.assertEqual(pd.read_parquet(lineup_path)["num_camisa"].tolist(), ["10", "7"])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "warning")
        self.assertEqual({table: result["inserted"] for table, result in report["tables"].items()}, {
            "partidas": 1, "gols": 1, "cartoes": 1, "estatisticas": 2, "escalacoes": 1,
        })

    def test_summary_counts_new_changed_and_repeated_matches(self):
        report = self.root / "ingestion.json"
        summary = self.root / "summary.md"
        args = ARGS + ["--fixtures-only", "--report", str(report)]
        self.http.side_effect = [
            response(200, {"events": [event(status="notstarted")]}),
            response(200, {"events": [event()]}),
        ]
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            for inserted, updated, unchanged in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
                self.assertEqual(ingest_sofascore.main(args), 0)
                data = json.loads(report.read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "success")
                self.assertGreaterEqual(data["duration_seconds"], 0)
                self.assertEqual(data["matches_processed"], 1)
                self.assertEqual(data["tables"]["partidas"], {
                    "received": 1, "inserted": inserted, "updated": updated,
                    "unchanged": unchanged, "removed": 0,
                })
        self.assertEqual(self.http.call_count, 2)
        self.assertIn("| partidas | 1 | 0 | 1 | 0 | 0 |", summary.read_text(encoding="utf-8"))

    def test_failure_summary_counts_blocks_without_showing_response_body(self):
        report = self.root / "ingestion.json"
        summary = self.root / "summary.md"
        self.http.side_effect = [response(403, {"token": "fixture-secret"}), response(429)]
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            self.assertEqual(ingest_sofascore.main(ARGS + ["--report", str(report)]), 1)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "failure")
        self.assertEqual(data["http_blocks"], {"403": 1, "429": 1})
        self.assertEqual(data["matches_processed"], 0)
        rendered = summary.read_text(encoding="utf-8")
        self.assertIn("**Falha**", rendered)
        self.assertIn("HTTP 403: 1. HTTP 429: 1.", rendered)
        self.assertNotIn("fixture-secret", rendered)


class LegacyIngestionTest(unittest.TestCase):
    def test_rebuild_stops_if_legacy_ingestion_fails(self):
        with (
            patch.object(sys, "argv", ["run_all.py", "--fixtures-only"]),
            patch.object(run_all, "API_FOOTBALL_KEY", "fixture-key"),
            patch.object(run_all.ingest_bronze, "main"),
            patch.object(run_all.transform_silver, "main"),
            patch.object(run_all.build_gold, "main") as build,
            patch.object(ingest_2024_2026, "ingest_seasons", side_effect=RuntimeError("fixture")) as ingest,
            self.assertLogs("run_all", level="ERROR"),
        ):
            with self.assertRaises(SystemExit) as error:
                run_all.main()
        self.assertEqual(error.exception.code, 1)
        ingest.assert_called_once_with([2024, 2025, 2026], fixtures_only=True)
        build.assert_not_called()

    def test_api_football_rejects_provider_error_in_http_200(self):
        with (
            patch.object(api_football, "API_FOOTBALL_KEY", "fixture-key"),
            patch.object(api_football, "_cache_path", return_value=Mock(spec=Path, exists=Mock(return_value=False))),
            patch.object(api_football.time, "sleep"),
            patch.object(api_football.requests, "get", return_value=response(200, {"errors": {"quota": "limit"}})),
        ):
            with self.assertRaisesRegex(RuntimeError, "fixtures.*HTTP 200"):
                api_football.get_fixtures(2026)


class ParquetUpsertTest(PipelineFixture):
    def test_duplicate_in_other_match_is_preserved_and_null_key_is_unchanged(self):
        path = self.silver / "cartoes.parquet"
        keys = ["partida_id", "atleta", "minuto"]
        existing = pd.DataFrame({
            "partida_id": [1, 2, 2],
            "atleta": ["A", "B", "B"],
            "minuto": pd.Series([None, 10, 10], dtype="Int64"),
            "cartao": ["Amarelo", "Amarelo", "Vermelho"],
        })
        existing.to_parquet(path, index=False)
        same = upsert_parquet(path, existing.iloc[:1], keys)
        self.assertEqual((same.unchanged, same.updated, same.removed), (1, 0, 0))
        updated = upsert_parquet(path, existing.iloc[:1].assign(cartao="Vermelho"), keys)
        self.assertEqual((updated.updated, updated.removed, updated.total), (1, 0, 3))
        self.assertEqual(
            pd.read_parquet(path).query("partida_id == 2")["cartao"].tolist(),
            ["Amarelo", "Vermelho"],
        )

    def test_same_content_skips_parquet_write_even_if_order_differs(self):
        path = self.silver / "partidas.parquet"
        frame = pd.DataFrame({"partida_id": [1, 2], "gols": pd.Series([None, 2], dtype="Int64")})
        frame.to_parquet(path, index=False)
        with patch.object(pd.DataFrame, "to_parquet", side_effect=AssertionError("reescrita desnecessária")):
            result = upsert_parquet(path, frame.iloc[::-1], ["partida_id"])
        self.assertEqual((result.unchanged, result.updated, result.inserted), (2, 0, 0))

    def test_write_failure_keeps_previous_file_and_cleans_temporary_file(self):
        path = self.silver / "gols.parquet"
        upsert_parquet(path, pd.DataFrame({"partida_id": [1]}), ["partida_id"])
        previous = path.read_bytes()

        def fail_write(temporary, **kwargs):
            temporary.write_bytes(b"partial fixture")
            raise OSError("fixture write failure")

        with patch.object(pd.DataFrame, "to_parquet", side_effect=fail_write):
            with self.assertRaisesRegex(OSError, "fixture write failure"):
                upsert_parquet(path, pd.DataFrame({"partida_id": [2]}), ["partida_id"])
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(list(self.silver.iterdir()), [path])
