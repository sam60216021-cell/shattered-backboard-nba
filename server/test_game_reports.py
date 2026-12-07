import unittest

from generate_game_reports import build_reports


class GameReportTests(unittest.TestCase):
    def test_reports_require_a_canonical_nba_game_and_distinct_teams(self):
        reports = build_reports({"games": [
            {"game_id": "nba-1", "date": "2026-12-05", "away": "PHX", "home": "DEN"},
            {"game_id": "nba-1", "date": "2026-12-05", "away": "PHX", "home": "DEN"},
            {"game_id": "bad", "away": "BOS", "home": "BOS"},
        ]}, {"standings": [{"team": "PHX", "wins": 10, "losses": 5}]})
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["gameID"], "nba-1")
        self.assertIn("PHX", reports[0]["evidence"][0])
        self.assertEqual(reports[0]["predictions"], [])

