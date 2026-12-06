from __future__ import annotations

import sys
from pathlib import Path
import unittest


PIPELINES = Path(__file__).resolve().parents[1] / "pipelines"
sys.path.insert(0, str(PIPELINES))

from club_names import alias_usage, canonicalize_club_name, classify_club_name  # noqa: E402
import api_sofascore as sofascore  # noqa: E402


class ClubNamesTest(unittest.TestCase):
    def setUp(self) -> None:
        alias_usage(reset=True)

    def test_exact_alias_is_canonicalized_and_audited(self) -> None:
        self.assertEqual(canonicalize_club_name("São Paulo", track=True), "Sao Paulo")
        self.assertEqual(alias_usage(), {("São Paulo", "Sao Paulo"): 1})

    def test_unknown_name_is_not_guessed(self) -> None:
        self.assertEqual(canonicalize_club_name("Sao Pauloo"), "Sao Pauloo")
        self.assertEqual(classify_club_name("Sao Pauloo"), ("unknown", None))

    def test_statistics_use_real_club_names(self) -> None:
        stats = [{
            "period": "ALL",
            "groups": [{
                "statisticsItems": [{
                    "key": "shotsOnTarget", "name": "Chutes no alvo",
                    "homeValue": 4, "awayValue": 2,
                }],
            }],
        }]
        rows = sofascore.parse_statistics(10, stats, "Flamengo", "Vasco")
        self.assertEqual([row["clube"] for row in rows], ["Flamengo", "Vasco"])

    def test_negative_incident_minute_becomes_missing(self) -> None:
        incidents = [{
            "incidentType": "card",
            "incidentClass": "yellow",
            "isHome": True,
            "time": -5,
            "player": {"name": "Atleta"},
        }]
        _, cards = sofascore.parse_incidents(10, incidents, "Flamengo", "Vasco")
        self.assertIsNone(cards[0]["minuto"])


if __name__ == "__main__":
    unittest.main()
