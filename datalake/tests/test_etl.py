from datetime import date
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import uuid
from unittest.mock import patch

import duckdb
import pandas as pd


REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "datalake" / "pipelines"))

import build_gold
from config import SOURCE_CSVS
import transform_silver


CSV_HEADERS = {
    "partidas": (
        "ID", "Rodada", "Data", "Horário", "Mandante", "Visitante",
        "formacao_mandante", "formacao_visitante", "tecnico_mandante",
        "tecnico_visitante", "Vencedor", "Arena", "Mandante Placar",
        "Visitante Placar", "Mandante Estado", "Visitante Estado",
    ),
    "estatisticas": (
        "partida_ID", "Rodada", "Clube", "Chutes", "Chutes a gol",
        "Posse de bola", "Passes", "Precisao do passe", "Faltas",
        "Cartao amarelo", "Cartao vermelho", "Impedimentos", "Escanteios",
    ),
    "gols": ("partida_ID", "Rodada", "Clube", "Atleta", "Minuto"),
    "cartoes": ("partida_ID", "Rodada", "Clube", "Cartao", "Atleta", "num_camisa", "Posicao", "Minuto"),
}


class PipelineFixture(unittest.TestCase):
    def setUp(self) -> None:
        test_workspace = Path(__file__).resolve().parent / ".tmp"
        self.root = test_workspace / uuid.uuid4().hex
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        summary_env = patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""})
        summary_env.start()
        self.addCleanup(summary_env.stop)
        self.lake = self.root / "datalake"
        self.silver = self.lake / "silver"
        self.gold = self.lake / "gold"
        self.bronze = self.lake / "bronze"
        for folder in (self.bronze / "csv", self.silver, self.gold):
            folder.mkdir(parents=True)
        for module, paths in (
            (transform_silver, {"BRONZE_DIR": self.bronze, "SILVER_DIR": self.silver}),
            (build_gold, {"SILVER_DIR": self.silver, "GOLD_DIR": self.gold}),
        ):
            override = patch.multiple(module, **paths)
            override.start()
            self.addCleanup(override.stop)

    def write_csv(self, name, rows=(), *, header=None, encoding="utf-8"):
        path = self.bronze / "csv" / SOURCE_CSVS[name].name
        with path.open("w", newline="", encoding=encoding) as handle:
            writer = csv.writer(handle)
            writer.writerow(header or CSV_HEADERS[name])
            writer.writerows(rows)

    def write_silver_matches(self, rows):
        matches = pd.DataFrame(rows, columns=[
            "partida_id", "temporada", "rodada", "mandante", "visitante",
            "gols_mandante", "gols_visitante",
        ])
        for name in ("partida_id", "temporada", "rodada", "gols_mandante", "gols_visitante"):
            matches[name] = matches[name].astype("Int64")
        matches["data"] = pd.to_datetime(matches["temporada"].astype("string") + "-06-01")
        for name in (
            "hora", "vencedor", "arena", "formacao_mandante", "formacao_visitante",
            "tecnico_mandante", "tecnico_visitante", "estado_mandante", "estado_visitante",
        ):
            matches[name] = pd.Series(pd.NA, index=matches.index, dtype="string")
        matches["fonte"] = pd.Series("fixture", index=matches.index, dtype="string")
        matches.to_parquet(self.silver / "partidas.parquet", index=False)


class SilverTransformTest(PipelineFixture):
    def test_csv_dates_rollover_and_details_use_match_season(self):
        self.write_csv("partidas", [
            (1, 38, "25/02/2021", "21:00", " São Paulo ", "Vasco", "", "", "", "", " São Paulo ", "Estádio", 1, 0, "SP", "RJ"),
            (2, 1, "29/05/2021", "19:00", "Vasco", "São Paulo", "", "", "", "", "-", "", 0, 0, "RJ", "SP"),
        ], encoding="latin-1")
        self.write_csv("estatisticas", [
            (1, 38, "Vasco ", 11, 3, " 52% ", 401, "82.5%", 9, 2, 0, 1, 6),
        ])
        self.write_csv("gols", [(1, 38, "São Paulo", " João ", "45+2")])
        self.write_csv("cartoes", [(1, 38, " Vasco ", "Amarelo", " Atleta ", 8, "M", "90+1")])

        transform_silver.main()

        matches = pd.read_parquet(self.silver / "partidas.parquet")
        self.assertEqual(matches["temporada"].tolist(), [2020, 2021])
        self.assertEqual(matches["data"].dt.date.tolist(), [date(2021, 2, 25), date(2021, 5, 29)])
        self.assertEqual(matches["rodada"].tolist(), [38, 1])
        self.assertEqual(matches["gols_mandante"].tolist(), [1, 0])
        self.assertEqual(matches["mandante"].tolist(), ["São Paulo", "Vasco"])
        self.assertEqual(matches.iloc[0]["arena"], "Estádio")

        stats = pd.read_parquet(self.silver / "estatisticas.parquet").iloc[0]
        self.assertEqual((stats["temporada"], stats["clube"], stats["posse_de_bola"]), (2020, "Vasco", 52.0))
        self.assertEqual(stats["precisao_passes"], 82.5)

        goal = pd.read_parquet(self.silver / "gols.parquet").iloc[0]
        self.assertEqual((goal["temporada"], goal["atleta"], goal["minuto"]), (2020, "João", 45))
        self.assertTrue(pd.isna(goal["tipo_de_gol"]))
        card = pd.read_parquet(self.silver / "cartoes.parquet").iloc[0]
        self.assertEqual((card["temporada"], card["clube"], card["minuto"]), (2020, "Vasco", 90))

    def test_six_column_goal_csv_preserves_type(self):
        self.write_silver_matches([(1, 2019, 2, "Clube A", "Clube B", 0, 1)])
        self.write_csv("gols", [(1, 2, "Clube B", "Atleta", "12'", "Penalty")],
                       header=(*CSV_HEADERS["gols"], "Tipo de Gol"))
        transform_silver.transform_gols()
        goal = pd.read_parquet(self.silver / "gols.parquet").iloc[0]
        self.assertEqual((goal["minuto"], goal["tipo_de_gol"]), (12, "Penalty"))


class GoldRulesTest(PipelineFixture):
    def test_standings_points_and_tiebreakers(self):
        self.write_silver_matches([
            (1, 2025, 1, "Clube A", "Clube X", 1, 0),
            (2, 2025, 1, "Clube B", "Clube W", 3, 3),
            (3, 2025, 2, "Clube X", "Clube B", 0, 0),
            (4, 2025, 3, "Clube B", "Clube Y", 0, 0),
            (5, 2025, 1, "Clube C", "Clube Z", 3, 1),
            (6, 2025, 1, "Clube V", "Clube D", 2, 4),
        ])
        with duckdb.connect() as con:
            build_gold.build_classificacao_historica(con)
        standings = pd.read_parquet(self.gold / "classificacao_historica.parquet")
        leaders = standings.sort_values("posicao").iloc[:4]
        self.assertEqual(leaders["clube"].tolist(), ["Clube D", "Clube C", "Clube A", "Clube B"])
        self.assertEqual(leaders["pontos"].tolist(), [3, 3, 3, 3])
        by_club = standings.set_index("clube")
        self.assertEqual(by_club.loc["Clube B", "empates"], 3)
        self.assertEqual(by_club.loc["Clube V", "derrotas"], 1)
        self.assertEqual(by_club.loc["Clube V", "pontos"], 0)

    def test_historical_adjustments_apply_only_to_their_club_and_year(self):
        penalties = [
            (2003, "Paysandu", -8), (2004, "Sao Caetano", -24),
            (2010, "Gremio Prudente", -3), (2013, "Flamengo", -4),
            (2013, "Portuguesa", -4), (2018, "Sport", -3),
        ]
        self.write_silver_matches([
            (i, season, i, club, "Clube Controle", 1, 0)
            for i, (season, club, _) in enumerate(penalties, start=1)
        ] + [(7, 2014, 1, "Flamengo", "Clube Controle", 1, 0)])
        with duckdb.connect() as con:
            build_gold.build_classificacao_historica(con)
        standings = pd.read_parquet(self.gold / "classificacao_historica.parquet").set_index(["temporada", "clube"])
        for season, club, penalty in penalties:
            with self.subTest(season=season, club=club):
                self.assertEqual(standings.loc[(season, club), "ajuste_pontos"], penalty)
                self.assertEqual(standings.loc[(season, club), "pontos"], 3 + penalty)
                self.assertEqual(standings.loc[(season, "Clube Controle"), "ajuste_pontos"], 0)
        self.assertEqual(standings.loc[(2014, "Flamengo"), "pontos"], 3)

    def test_relegation_and_cup_zones_vary_by_season(self):
        seasons = {2003: 24, 2004: 24, 2025: 20, 2026: 20}
        self.write_silver_matches([
            (i, season, 1, "Clube 01", "Clube 02", 1, 0)
            for i, season in enumerate(seasons, start=1)
        ])
        pd.DataFrame([
            (season, f"Clube {position:02d}", position, 100 - position)
            for season, count in seasons.items()
            for position in range(1, count + 1)
        ], columns=["temporada", "clube", "posicao", "pontos"]).to_parquet(
            self.gold / "classificacao_historica.parquet", index=False,
        )
        with duckdb.connect() as con:
            build_gold.build_rebaixamento_acesso(con)
        zones = pd.read_parquet(self.gold / "rebaixamento_acesso.parquet")
        for season, relegated, last_lib, sula in [
            (2003, [23, 24], 4, []), (2004, [21, 22, 23, 24], 4, []),
            (2025, [17, 18, 19, 20], 6, list(range(7, 13))),
            (2026, [17, 18, 19, 20], 5, list(range(6, 12))),
        ]:
            with self.subTest(season=season):
                positions = zones[zones["temporada"] == season].groupby("situacao")["posicao"].agg(list)
                self.assertEqual(positions["Campeão"], [1])
                self.assertEqual(positions["Libertadores"], list(range(2, last_lib + 1)))
                self.assertEqual(positions.get("Sul-Americana", []), sula)
                self.assertEqual(positions["Rebaixado"], relegated)


class DashboardExportTest(PipelineFixture):
    def run_exporter(self):
        # Preserve the script's expected layout while running its normal CLI.
        script = self.root / "dashboard" / "scripts" / "export_data.py"
        script.parent.mkdir(parents=True)
        shutil.copyfile(REPO / "dashboard" / "scripts" / script.name, script)
        return subprocess.run([sys.executable, str(script)], capture_output=True, timeout=30)

    def export_dashboard(self):
        result = self.run_exporter()
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertRegex(result.stdout.decode("utf-8"), r"EXPORTACAO_RESUMO status=success duracao_s=\d+\.\d+")
        return self.root / "dashboard" / "public" / "data"

    def test_export_preserves_consumer_contract_and_pending_fixture(self):
        self.write_silver_matches([
            (1, 2025, 1, "Clube A", "Clube B", 2, 0),
            (2, 2026, 1, "Clube B", "Clube A", 1, 0),
            (3, 2026, 2, "Clube A", "Clube B", None, None),
        ])
        self.write_csv("estatisticas")
        self.write_csv("gols", [
            (1, 1, "Clube A", "João", "5", ""),
            (1, 1, "Clube B", "Outro", "20", "Gol Contra"),
        ], header=(*CSV_HEADERS["gols"], "Tipo de Gol"))
        self.write_csv("cartoes", [
            (1, 1, "Clube B", "Amarelo", "Outro", 4, "D", "15"),
            (1, 1, "Clube B", "Vermelho", "Outro", 4, "D", "80"),
        ])
        transform_silver.transform_estatisticas()
        transform_silver.transform_gols()
        transform_silver.transform_cartoes()
        build_gold.main()
        public = self.export_dashboard()
        json_paths = {path.stem: path for path in (public / "json").glob("*.json")}
        self.assertEqual(set(json_paths), {
            "artilharia", "campeoes", "cartoes", "classificacao", "clubes",
            "desempenho_clubes", "estatisticas", "fair_play", "gols",
            "partidas_resumo", "rebaixamento_acesso", "temporadas_meta",
        })
        data = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in json_paths.items()}
        self.assertTrue(all(isinstance(rows, list) for rows in data.values()))
        self.assertEqual(data["campeoes"], [{"temporada": 2025, "clube": "Clube A", "pontos": 3}])
        self.assertEqual(data["artilharia"], [
            {"temporada": 2025, "atleta": "João", "clube": "Clube A", "gols": 1, "penaltis": 0, "gols_contra": 0},
        ])
        self.assertEqual(data["fair_play"][0]["pontos_fair_play"], 4)
        self.assertEqual(data["fair_play"][0]["partidas_com_cartao"], 1)
        self.assertEqual(data["estatisticas"], [])
        self.assertEqual([row["partida_id"] for row in data["partidas_resumo"]], [2, 3, 1])
        pending = data["partidas_resumo"][1]
        self.assertIsNone(pending["gols_mandante"])
        self.assertIsNone(pending["gols_visitante"])
        self.assertTrue(pending["data"].startswith("2026-06-01"))
        current_meta = data["temporadas_meta"][0]
        self.assertEqual(
            tuple(current_meta[key] for key in ("temporada", "total_partidas", "partidas_disputadas", "total_gols")),
            (2026, 2, 1, 1),
        )
        current = [row for row in data["classificacao"] if row["temporada"] == 2026]
        self.assertEqual([(row["clube"], row["jogos"], row["pontos"]) for row in current], [
            ("Clube B", 1, 3), ("Clube A", 1, 0),
        ])
        self.assertEqual(
            {row["situacao"] for row in data["rebaixamento_acesso"] if row["temporada"] == 2026},
            {"Em andamento"},
        )
        expected_parquets = {
            "campeonato_historico", "classificacao_historica", "artilharia_historica",
            "fair_play", "rebaixamento_acesso", "gols", "cartoes", "estatisticas",
        }
        self.assertEqual({path.stem for path in (public / "parquet").glob("*.parquet")}, expected_parquets)
        for name in expected_parquets:
            layer = self.silver if name in {"gols", "cartoes", "estatisticas"} else self.gold
            self.assertEqual((public / "parquet" / f"{name}.parquet").read_bytes(),
                             (layer / f"{name}.parquet").read_bytes())

    def test_export_of_empty_pipeline_writes_empty_arrays(self):
        for name in CSV_HEADERS:
            self.write_csv(name)
        transform_silver.main()
        summary = self.root / "summary.md"
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            build_gold.main()
            public = self.export_dashboard()
        rendered = summary.read_text(encoding="utf-8")
        self.assertIn("### Geração Gold", rendered)
        self.assertIn("### Exportação do dashboard", rendered)
        self.assertEqual(rendered.count("**Sucesso**"), 2)
        json_paths = list((public / "json").glob("*.json"))
        self.assertEqual(len(json_paths), 12)
        for path in json_paths:
            with self.subTest(export=path.name):
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), [])

    def test_failed_build_and_export_still_report_their_result(self):
        summary = self.root / "summary.md"
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            with self.assertRaises(SystemExit):
                build_gold.main()
            result = self.run_exporter()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EXPORTACAO_RESUMO status=failure", result.stdout.decode("utf-8"))
        self.assertEqual(summary.read_text(encoding="utf-8").count("**Falha**"), 2)
