"""Prediction data regressions; no provider calls or credentials."""
import json
from pathlib import Path
import tempfile
import unittest

from prediction_data import attach_injuries, build_matchup_feeds, quarantine_conflicting_dates, enrich_rebound_splits
from grade_reports import grade
from update_server import rebuild_player_advanced, rebuild_stats, made_attempted


class PredictionDataTests(unittest.TestCase):
    def test_injuries_attach_to_correct_team_and_keep_unknown_health(self):
        schedule = {"games": [{"away": "BOS", "home": "NYK"}]}
        roster = {"players": [{"player_id": "p", "name": "Player", "team": "BOS",
                              "injuries": [{"status": "Day-To-Day", "summary": "20-minute limit"}]}]}
        game = attach_injuries(schedule, roster)["games"][0]
        self.assertEqual(game["missing_away_players"][0]["status"], "QUESTIONABLE")
        self.assertEqual(game["missing_home_players"], [])
        self.assertIn("20-minute", game["missing_away_players"][0]["reason"])

    def test_conflicting_player_date_is_quarantined_without_selecting_team(self):
        rows = [{"player_id": "p", "game_date": "2026-11-01", "team": "BOS", "game_id": "g1"},
                {"player_id": "p", "game_date": "2026-11-01", "team": "NYK", "game_id": "g2"}]
        data = {"logs_by_player": {"p": rows}}
        self.assertEqual(len(quarantine_conflicting_dates(data)), 1)
        self.assertEqual(data["logs_by_player"]["p"], [])

    def fixture(self):
        stats = {"fieldGoalsMade-fieldGoalsAttempted": "40-80", "threePointFieldGoalsMade-threePointFieldGoalsAttempted": "10-30",
                 "freeThrowsMade-freeThrowsAttempted": "10-20", "offensiveRebounds": "10", "totalRebounds": "40",
                 "totalTurnovers": "10", "assists": "20"}
        games = {"g": {"game_id": "g", "date": "2026-11-01", "away": "BOS", "home": "NYK",
                       "events": [{"period": 4}], "team_box_scores": [{"team": "BOS", "statistics": stats}, {"team": "NYK", "statistics": stats}]}}
        logs = {"logs_by_player": {str(i): [{"player_id": str(i), "game_id": "g", "game_date": "2026-11-01",
                          "season": 2027, "team": "BOS", "opponent": "NYK", "position": "G" if i < 2 else "F",
                          "mp_seconds": 48 * 60, "pts": 10, "reb": 2, "ast": 3, "three_p": 1, "stl": 0, "blk": 0}]
                          for i in range(5)}}
        return games, logs

    def test_box_scores_produce_ratings_and_position_totals_per_game(self):
        games, logs = self.fixture()
        advanced, positions = build_matchup_feeds(games, logs, 2027, "now")
        self.assertEqual(len(advanced["teams"]), 2)
        self.assertAlmostEqual(advanced["teams"][0]["pace"], 88.8)
        self.assertAlmostEqual(advanced["teams"][0]["def_rating"], 10000 / 88.8)
        guard = next(r for r in positions["splits"] if r["position_group"] == "GUARD")
        self.assertEqual(guard["pts_allowed"], 20)
        self.assertEqual(guard["sample_size"], 1)
        logs["logs_by_player"]["0"][0]["position"] = None
        self.assertEqual(build_matchup_feeds(games, logs, 2027, "now")[1]["splits"], [])

    def test_overtime_pace_uses_actual_duration(self):
        games, logs = self.fixture()
        games["g"]["events"] = [{"period": 5}]
        advanced, _ = build_matchup_feeds(games, logs, 2027, "now")
        self.assertAlmostEqual(advanced["teams"][0]["pace"], 88.8 * 48 / 53)

    def test_usage_is_minutes_adjusted_and_excludes_incomplete_team_games(self):
        logs = {"logs_by_player": {str(i): [{"season": 2027, "team": "BOS", "game_date": "2026-11-01",
                              "mp_seconds": 48 * 60, "fga": 10, "fta": 0, "tov": 0}] for i in range(5)}}
        rows = rebuild_player_advanced(logs, {"players": []}, "now", 2027)["players"]
        self.assertEqual(rows[0]["estimated_usage_pct"], 20)
        logs["logs_by_player"].pop("4")
        rows = rebuild_player_advanced(logs, {"players": []}, "now", 2027)["players"]
        self.assertIsNone(rows[0]["estimated_usage_pct"])

    def test_event_rebounds_require_exact_reconciliation_and_preserve_existing_values(self):
        games = {"g": {"events": [{"type": "Offensive Rebound", "participants": [{"player_id": "p"}]}]}}
        row = {"game_id": "g", "reb": 2}
        logs = {"logs_by_player": {"p": [row]}}
        self.assertEqual(enrich_rebound_splits(games, logs), 0)
        row["reb"] = 1
        self.assertEqual(enrich_rebound_splits(games, logs), 1)
        self.assertEqual((row["oreb"], row["dreb"]), (1, 0))
        row["oreb"], row["dreb"] = 0, None
        self.assertEqual(enrich_rebound_splits(games, logs), 0)

    def test_missing_shooting_and_statistics_stay_unknown(self):
        self.assertEqual(made_attempted(None), (None, None))
        logs = {"logs_by_player": {"p": [{"season": 2027, "mp_seconds": 1800, "pts": 10},
                                          {"season": 2027, "mp_seconds": 1800, "pts": None}]}}
        row = rebuild_stats(logs, {"players": []}, "now", 2027)["players"][0]
        self.assertEqual(row["pts"], 10)
        self.assertIsNone(row["ast"])
        self.assertIsNone(row["fg_pct"])
        self.assertEqual(row["observations"]["pts"], 1)

    def test_grading_requires_exact_game_and_verified_pregame_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            (data / "report_audit").mkdir()
            pick = {"playerID": "p", "market": "PTS", "projectedValue": 20, "baseline": {"value": 18}}
            report = {"gameID": "g", "publishedAt": "2026-11-01T10:00:00Z", "predictions": [pick]}
            (data / "report_history.json").write_text(json.dumps({"reports": [report]}))
            (data / "report_audit/g.json").write_text(json.dumps({**report, "supportingData": {"game": {"tip": "2026-11-01T20:00:00Z"}}}))
            (data / "player_logs.json").write_text(json.dumps({"logs_by_player": {"p": [{"game_id": "g", "pts": 22}]}}))
            result = grade(data)
            self.assertEqual(result["graded"], 1)
            self.assertEqual(result["summaries"][0]["meanAbsoluteError"], 2)
            self.assertEqual(result["summaries"][0]["baselineMeanAbsoluteError"], 4)
            (data / "player_logs.json").write_text(json.dumps({"logs_by_player": {"p": [{"game_id": "other", "pts": 22}]}}))
            self.assertEqual(grade(data)["graded"], 0)
            report["publishedAt"] = "2026-11-02T10:00:00Z"
            (data / "report_history.json").write_text(json.dumps({"reports": [report]}))
            self.assertEqual(grade(data)["graded"], 0)
