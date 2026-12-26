"""Offline NBA report lifecycle regressions. No provider calls or real claims."""
import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from basketball_reports import build_packet, eligible, fingerprint, validate, POLICY
from report_generation import generate
from generate_game_reports import preserve_ai_reports


class BasketballReportTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        self.game = {"game_id": "g1", "away": "PHX", "home": "DEN", "date": "2026-12-14",
                     "tip": "2026-12-15T02:00:00Z", "status": "Scheduled", "status_code": 1}
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.data = Path(self.directory.name)
        self.write("schedule", {"games": [self.game]})
        self.write("roster", {"players": [{"player_id": "1", "name": "Role Player", "team": "PHX", "pos": "G", "injuries": []}]})
        self.write("player_logs", {"season": 2027, "logs_by_player": {"1": [
            {"player_id": "1", "season": 2027, "game_date": "2026-12-12", "game_id": "old1", "pts": 18, "reb": None, "mp_seconds": 1800},
            {"player_id": "1", "season": 2027, "game_date": "2026-12-11", "game_id": "old2", "pts": 12, "mp_seconds": 1500},
            {"player_id": "1", "season": 2026, "game_date": "2026-04-12", "game_id": "previous", "pts": 80}]}})

    def write(self, name, obj):
        (self.data / (name + ".json")).write_text(json.dumps(obj))

    def packet(self):
        return build_packet("g1", self.data, self.now)

    def test_no_two_hour_or_midnight_restriction(self):
        self.assertTrue(eligible(self.game, self.now))
        self.assertTrue(eligible(self.game, self.now+timedelta(hours=34)))

    def test_started_finished_naive_and_postponed_excluded(self):
        for changes in ({"tip": self.now.isoformat()}, {"status_code": 2}, {"status_code": 3},
                        {"status": "Postponed"}, {"tip": "2026-12-14T01:00:00"}):
            self.assertFalse(eligible({**self.game, **changes}, self.now))

    def test_current_nba_season_and_missing_not_zero(self):
        player = self.packet()["players"][0]
        self.assertEqual(len(player["last_10_games"]), 2)
        self.assertNotIn("REB", player["baseline"])
        self.assertAlmostEqual(player["baseline"]["PTS"]["value"], 15.16, places=2)
        self.assertEqual(player["recent_minutes"], [30, 25])

    def test_roto_lineup_out_excluded(self):
        self.write("lineups", {"rows": [{"game_id": "g1", "away_lineup": [
            {"name": "Role Player", "team": "PHX", "status": "OUT", "source": "rotowire"}]}]})
        with self.assertRaises(ValueError):
            self.packet()

    def test_roster_injury_out_excluded(self):
        self.write("roster", {"players": [{"player_id": "1", "name": "Role Player", "team": "PHX", "injuries": [{"status": "Out"}]}]})
        with self.assertRaises(ValueError):
            self.packet()

    def test_duplicate_game_logs_not_double_counted(self):
        payload = json.loads((self.data / "player_logs.json").read_text())
        payload["logs_by_player"]["1"].append(payload["logs_by_player"]["1"][0])
        self.write("player_logs", payload)
        self.assertEqual(len(self.packet()["players"][0]["last_10_games"]), 2)

    def test_fingerprint_ignores_outputs_but_detects_new_statistics(self):
        old = fingerprint(self.data)
        self.write("report_claims", {"claims": [{"gameID": "g1"}]})
        self.write("game_reports", {"reports": []})
        self.assertEqual(old, fingerprint(self.data))
        self.write("roster", {"players": []})
        self.assertNotEqual(old, fingerprint(self.data))

    def test_numerical_validation_sources_order_and_cap(self):
        packet = self.packet()
        packet["players"][0]["baseline"].update({k: {"value": 5, "observations": 2} for k in ("REB", "AST", "PRA", "3PM", "STL")})
        picks = [{"player_id": "1", "stat": s, "value": 16.25, "rationale": "Minutes and matchup support this adjustment.",
                  "source_urls": ["https://nba.com/real", "https://invented.invalid"]} for s in ("PTS", "REB", "AST", "PRA", "3PM", "STL")]
        report = validate({"analysis": "Game outlook", "predictions": picks}, packet, {"https://nba.com/real"}, self.now.isoformat())
        self.assertEqual(len(report["predictions"]), 5)
        self.assertEqual([p["recommendationRank"] for p in report["predictions"]], [1,2,3,4,5])
        self.assertEqual(report["predictions"][0]["projectedValue"], 16.25)
        self.assertEqual(report["predictions"][0]["sourceURLs"], ["https://nba.com/real"])
        self.assertEqual(report["publishedAt"], self.now.isoformat())

    def test_invalid_players_missing_stats_and_over_under_rejected(self):
        for pick in ({"player_id": "999", "stat": "PTS", "value": 12, "rationale": "Valid"},
                     {"player_id": "1", "stat": "REB", "value": 12, "rationale": "Valid"},
                     {"player_id": "1", "stat": "PTS", "value": float("nan"), "rationale": "Valid"},
                     {"player_id": "1", "stat": "PTS", "value": 12, "rationale": "Take OVER 12"}):
            with self.assertRaises(ValueError):
                validate({"analysis": "Report", "predictions": [pick]}, self.packet(), set(), self.now.isoformat())

    def test_feed_refresh_preserves_new_paid_reports(self):
        saved = {"gameID": "g1", "predictions": [{"id": "p"}], "policyVersion": POLICY}
        self.assertEqual(preserve_ai_reports([{"gameID": "g1"}], [saved]), [saved])

    def test_report_uses_chat_research_and_exact_target_evaluation(self):
        import chat_api
        from recommendation_contract import REPORT_TASK
        calls = []
        final = {"analysis": "Chat researched outlook", "predictions": [
            {"player_id": "1", "stat": "PTS", "value": 16, "verdict": "supported",
             "rationale": "Ten of ten and five of five observed games reached 16 points; minutes support the target.",
             "source_urls": ["https://nba.com/report"]}]}
        final["research"] = [{"player_id": "1", "analysis": "Stable role and available recent observations.",
                              "evaluations": [{"stat": "PTS", "projection": 19, "target": 16,
                                               "verdict": "supported", "analysis": "Stable minutes support the measured target, with scoring variability remaining.",
                                               "evidence": ["Ten observed games reached 16 points."],
                                               "uncertainties": ["Game script can shorten minutes."],
                                               "rejection_reason": None, "source_urls": ["https://nba.com/report"]}]}]
        target = {"type": "function_call", "name": "evaluate_player_target", "call_id": "target",
                  "arguments": json.dumps({"targets": [{"player_id": "1", "stat": "PTS", "target": 15.5, "direction": "OVER"}]})}
        def request(path, body):
            if path.endswith("input_tokens"):
                return {"input_tokens": 1000}
            calls.append(copy.deepcopy(body))
            if len(calls) == 1:
                output = [{"type": "web_search_call", "status": "completed", "action": {"type": "search", "sources": [{"url": "https://nba.com/report"}]}}, target]
            else:
                output = [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(final)}]}]
            return {"model": "gpt-6-luna", "status": "completed", "output": output,
                    "usage": {"input_tokens": 1000, "output_tokens": 100}}
        packet = self.packet()
        packet["players"][0]["last_10_games"] = [
            {"game_date": f"2026-12-{day:02}", "pts": 20, "mp_seconds": 1800} for day in range(12, 2, -1)]
        packet["players"][0]["baseline"]["PTS"] = {"value": 20, "observations": 10}
        packet["game"]["simulation"] = {"score": "MODEL_OUTPUT_SENTINEL"}
        packet["players"][0]["analyticsProjection"] = "MODEL_OUTPUT_SENTINEL"
        evaluated = {"player_id": "1", "stat": "PTS", "target": 15.5, "direction": "OVER",
                     "last_10": {"games_available": 10, "observations": 10, "hits": 10},
                     "last_5": {"games_available": 5, "observations": 5, "hits": 5}}
        with patch.object(chat_api, "evaluate_target", return_value=evaluated):
            report = generate(packet, request=request, clock=lambda: self.now+timedelta(seconds=35))
        self.assertNotIn("MODEL_OUTPUT_SENTINEL", json.dumps(calls))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["instructions"], chat_api.INSTRUCTIONS + "\n" + REPORT_TASK)
        self.assertTrue(any(tool.get("name") == "evaluate_player_target" for tool in calls[0]["tools"]))
        self.assertEqual(calls[1]["text"]["format"]["type"], "json_schema")
        self.assertEqual(report["researchEngine"], "ai_chat")
        self.assertEqual(report["predictions"][0]["recommendationType"], "at_least")
        self.assertEqual(report["predictions"][0]["target"], 16)
        self.assertEqual(report["completedWebSearches"], 1)
        self.assertEqual(report["generatedAt"], (self.now+timedelta(seconds=35)).isoformat())

    def test_no_new_paid_call_after_tipoff(self):
        with self.assertRaises(ValueError):
            generate(self.packet(), request=lambda *a: self.fail("Must not contact provider"),
                     clock=lambda: datetime(2026, 12, 15, 2, tzinfo=timezone.utc))

    def test_input_preflight_failure_stops_paid_generation(self):
        paths = []
        def request(path, body):
            paths.append(path)
            return {}
        from report_generation import ResearchFailure
        with self.assertRaises(ResearchFailure) as error:
            generate(self.packet(), request=request, clock=lambda: self.now)
        self.assertEqual(error.exception.details["paidCallsStarted"], 0)
        self.assertEqual(paths, ["responses/input_tokens"])


if __name__ == "__main__":
    unittest.main()
