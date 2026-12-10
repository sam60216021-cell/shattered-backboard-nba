"""Midnight publication regressions: local fixtures only, no paid requests."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from generate_game_reports import preserve_ai_reports
from publish_daily_reports import POLICY, eligible_games, publish


class DailyReportTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 10, 7, tzinfo=timezone.utc)
        self.game = {"game_id": "g1", "away": "BOS", "home": "NYK",
                     "date": "2026-12-10", "tip": "2026-12-11T00:00:00Z",
                     "status": "Scheduled", "status_code": 1}

    def test_midnight_selects_arizona_tip_date_and_future_games(self):
        games = [self.game, self.game,
                 {**self.game, "game_id": "yesterday", "tip": "2026-12-10T06:59:00Z"},
                 {**self.game, "game_id": "tomorrow", "tip": "2026-12-11T07:00:00Z"},
                 {**self.game, "game_id": "canceled", "status": "Canceled"},
                 {**self.game, "game_id": "unknown", "tip": "bad"},
                 {**self.game, "game_id": "naive", "tip": "2026-12-10T18:00:00"}]
        self.assertEqual(eligible_games({"games": games}, self.now), [self.game])

    def test_success_is_saved_and_repeated_run_does_not_spend_again(self):
        with tempfile.TemporaryDirectory() as directory:
            data = self.prepare(directory)
            generate = Mock(return_value={"text": "PTS: Player 20 points. REB: Player 6 rebounds.",
                                          "stop_reason": "completed", "incomplete": False,
                                          "estimated_cost": .02, "model": "fixture"})
            publish(data, self.now, generate)
            publish(data, self.now, generate)
            self.assertEqual(generate.call_count, 1)
            report = json.loads((data / "game_reports.json").read_text())["reports"][0]
            self.assertEqual(report["policyVersion"], POLICY)
            self.assertIn("20 points", report["analysis"])
            self.assertTrue((data / "manifest.json").exists())

    def test_incomplete_generation_does_not_publish_a_report(self):
        with tempfile.TemporaryDirectory() as directory:
            data = self.prepare(directory)
            generate = Mock(return_value={"text": "partial", "stop_reason": "budget", "incomplete": True})
            with self.assertRaises(RuntimeError):
                publish(data, self.now, generate)
            self.assertFalse((data / "game_reports.json").exists())
            self.assertEqual(generate.call_count, 1)

    def test_feed_refresh_keeps_paid_reports_only_for_current_schedule(self):
        paid = {"gameID": "g1", "analysis": "paid", "policyVersion": POLICY}
        stale = {"gameID": "old", "analysis": "old", "policyVersion": POLICY}
        result = preserve_ai_reports([{"gameID": "g1", "analysis": "placeholder"}], [paid, stale])
        self.assertEqual(result, [paid])

    def test_missing_live_check_does_not_block_completed_database_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            data = self.prepare(directory)
            generate = Mock(return_value={"text": "Player 3 assists; availability unverified.",
                                          "stop_reason": "completed", "incomplete": True,
                                          "notes": ["Live lineup check unavailable."]})
            publish(data, self.now, generate)
            report = json.loads((data / "game_reports.json").read_text())["reports"][0]
            self.assertEqual(report["policyVersion"], POLICY)
            self.assertIn("Live lineup check unavailable.", report["evidence"])

    def prepare(self, directory):
        data = Path(directory)
        (data / "schedule.json").write_text(json.dumps({"games": [self.game]}))
        (data / "standings.json").write_text('{"standings": []}')
        return data
