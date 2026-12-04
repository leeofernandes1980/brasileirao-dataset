import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipelines"))
import api_sofascore as sofascore


class SofascoreConnectionFallbackTest(unittest.TestCase):
    def setUp(self):
        cache = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.multiple(
            sofascore,
            _CACHE_DIR=Path(cache),
            _RAPIDAPI_FALLBACK_ENABLED=True,
            _KEY="fixture-key",
            _HDR={},
            _consecutive_blocks=0,
        ))
        self.enterContext(patch.object(sofascore.time, "sleep"))
        self.http = self.enterContext(patch.object(sofascore.requests, "get"))

    def test_recovers_when_public_connection_is_reset(self):
        events = [{"id": 100, "status": {"type": "finished"}}]
        self.http.side_effect = [
            sofascore.requests.ConnectionError("connection reset"),
            Mock(status_code=200, json=Mock(return_value={"events": events})),
        ]
        with self.assertLogs("api_sofascore", level="WARNING"):
            self.assertEqual(sofascore.get_matches(2026, 37), events)
        path = "unique-tournament/325/season/87678/events/round/37"
        self.assertEqual([call.args[0] for call in self.http.call_args_list], [
            f"{sofascore._BASE_PUBLIC}/{path}", f"{sofascore._BASE}/{path}",
        ])

    def test_recovers_when_retry_after_403_loses_connection(self):
        events = [{"id": 100}]
        self.http.side_effect = [
            Mock(status_code=403),
            sofascore.requests.Timeout("read timeout"),
            Mock(status_code=200, json=Mock(return_value={"events": events})),
        ]
        with self.assertLogs("api_sofascore", level="WARNING"):
            self.assertEqual(sofascore.get_matches(2026, 37), events)
        self.assertEqual(self.http.call_count, 3)

    def test_connection_failure_on_details_does_not_use_fallback(self):
        self.http.side_effect = sofascore.requests.ConnectionError("connection reset")
        with self.assertLogs("api_sofascore", level="WARNING"):
            with self.assertRaises(sofascore.requests.ConnectionError):
                sofascore.get_statistics(100)
        self.http.assert_called_once()

    def test_connection_failure_without_opt_in_does_not_use_fallback(self):
        self.http.side_effect = sofascore.requests.ConnectionError("connection reset")
        with patch.object(sofascore, "_RAPIDAPI_FALLBACK_ENABLED", False):
            with self.assertLogs("api_sofascore", level="WARNING"):
                with self.assertRaises(sofascore.requests.ConnectionError):
                    sofascore.get_matches(2026, 37)
        self.http.assert_called_once()
