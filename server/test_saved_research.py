"""Full research persistence, compact overviews and read-only access; no paid calls."""
import asyncio
import copy
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ai_data
import app
import chat_api
import report_generation
import trigger_reports
from recommendation_contract import REPORT_SCHEMA
from research_evidence import IndependentDataAccess
from saved_research import build_research, read_research


def get(path):
    async def run():
        events = []
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(event):
            events.append(event)
        await app.app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                       "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
                       "raw_path": path.encode(), "query_string": b"", "root_path": "", "headers": [],
                       "client": ("127.0.0.1", 1), "server": ("test", 80)}, receive, send)
        status = next(e["status"] for e in events if e["type"] == "http.response.start")
        body = b"".join(e.get("body", b"") for e in events if e["type"] == "http.response.body")
        return status, json.loads(body)
    return asyncio.run(run())


class SavedResearchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.now = datetime(2026, 12, 26, 18, tzinfo=timezone.utc)
        self.packet = {"game": {"game_id": "g1", "away": "BOS", "home": "NYK", "date": "2026-12-27",
                                "tip": "2026-12-27T22:00:00Z"}, "data_fingerprint": "snapshot",
                       "limitations": ["Tracking measurements unavailable."], "players": []}
        self.targets = []
        self.authored = {"analysis": "Minutes and role support the leading targets, with pace risks.", "predictions": [], "research": []}
        for i in range(8):
            pid = str(i)
            self.packet["players"].append({"player_id": pid, "name": f"Player {i}", "team": "BOS",
                                           "recent_minutes": [32] * 10, "injuries": [],
                                           "last_10_games": [{"pts": 20, "ast": 5} for _ in range(10)],
                                           "baseline": {"PTS": {"value": 20, "observations": 10}}})
            self.targets.append({"player_id": pid, "stat": "PTS", "target": 15.5, "direction": "OVER",
                                 "last_10": {"hits": 10, "observations": 10}, "last_5": {"hits": 5, "observations": 5}})
            self.authored["research"].append({"player_id": pid, "analysis": "Minutes stability assessed against matchup pace.",
                "evaluations": [{"stat": "PTS", "projection": 19.3, "target": 16,
                                 "verdict": "supported" if i < 6 else "avoid",
                                 "analysis": "Stable usage supports scoring, but opponent pace limits the upside.",
                                 "evidence": ["Ten observed games reached 16; recent role is stable."],
                                 "uncertainties": ["A slower matchup can reduce attempts."],
                                 "rejection_reason": None if i < 6 else "Expected minutes reduction makes this target unattractive.",
                                 "source_urls": ["https://nba.com/report", "https://unverified.invalid"]}]})
            if i < 5:
                self.authored["predictions"].append({"player_id": pid, "stat": "PTS", "value": 16,
                                                    "verdict": "supported", "rationale": "Stable usage and measured target support, tempered by pace.",
                                                    "source_urls": ["https://nba.com/report"]})

    def full(self):
        return build_research(self.authored, self.packet, self.targets, {"https://nba.com/report"}, self.now.isoformat())

    def generated(self):
        result = {"text": json.dumps(self.authored), "stop_reason": "completed", "estimated_cost": .06,
                  "sources": [{"url": "https://nba.com/report"}], "research_coverage": {"evaluated_targets": self.targets},
                  "tool_evidence": [{"tool": "evaluate_player_target", "arguments": "{}", "result": {"results": self.targets}}]}
        with patch.object(chat_api, "run_analysis", return_value=result) as run:
            report = report_generation.generate(self.packet, clock=lambda: self.now)
        self.assertEqual(run.call_args.args[0].output_mode, "game_report")
        return report

    def persist(self, report):
        with patch.object(trigger_reports, "DATA", self.data), patch.object(trigger_reports, "grade", return_value={}):
            trigger_reports.save_reports([report])

    def test_research_has_no_five_player_cap_and_retains_rejections(self):
        full = self.full()
        self.assertEqual(len(full["players"]), 8)
        self.assertEqual(full["coverage"]["statisticsAssessed"], 8)
        rejected = full["players"][7]["evaluations"][0]
        self.assertEqual(rejected["verdict"], "avoid")
        self.assertIn("minutes reduction", rejected["rejectionReason"])
        self.assertEqual(rejected["projection"], 19.3)
        self.assertEqual(rejected["target"], 16)
        self.assertEqual(rejected["sourceURLs"], ["https://nba.com/report"])
        self.assertNotIn("maxItems", REPORT_SCHEMA["properties"]["research"])
        self.assertEqual(REPORT_SCHEMA["properties"]["predictions"]["maxItems"], 5)

    def test_generate_reuses_chat_and_overview_stays_five_distinct_players(self):
        report = self.generated()
        self.assertEqual(len(report["predictions"]), 5)
        self.assertEqual(len({p["playerID"] for p in report["predictions"]}), 5)
        self.assertEqual(len(report["fullResearch"]["players"]), 8)
        self.assertEqual(report["fullResearch"]["toolEvidence"][0]["result"]["results"], self.targets)

    def test_contradictory_overview_cannot_be_published(self):
        self.authored["research"][0]["evaluations"][0]["verdict"] = "avoid"
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.generated()

    def test_empty_recommendations_do_not_discard_research_or_force_picks(self):
        self.authored["predictions"] = []
        for player in self.authored["research"]:
            player["evaluations"][0]["verdict"] = "avoid"
            player["evaluations"][0]["rejection_reason"] = "Role uncertainty outweighs historical target hits."
        report = self.generated()
        self.assertEqual(report["predictions"], [])
        self.assertEqual(report["status"], "completed")
        self.assertEqual(len(report["fullResearch"]["players"]), 8)

    def test_multiple_statistics_and_alternative_targets_retained(self):
        extra = copy.deepcopy(self.authored["research"][0]["evaluations"][0])
        extra.update(stat="AST", target=7, verdict="avoid", projection=None,
                     rejection_reason="Secondary playmaking role does not support seven assists.")
        self.authored["research"][0]["evaluations"].append(extra)
        self.targets.append({"player_id": "0", "stat": "PTS", "target": 24.5, "direction": "OVER",
                             "last_10": {"hits": 1, "observations": 10}, "last_5": {"hits": 0, "observations": 5}})
        full = self.full()
        evaluations = full["players"][0]["evaluations"]
        self.assertEqual(len(evaluations), 3)
        self.assertEqual(evaluations[1]["rejectionReason"], extra["rejection_reason"])
        self.assertEqual(evaluations[2]["target"], 25)
        self.assertEqual(evaluations[2]["verdict"], "insufficient_evidence")

    def test_unassessed_players_and_unsupported_targets_are_explicit(self):
        self.authored["research"] = self.authored["research"][:1]
        self.targets[0]["last_10"]["hits"] = 4
        full = self.full()
        self.assertFalse(full["coverage"]["complete"])
        self.assertEqual(full["coverage"]["playersAssessed"], 1)
        self.assertEqual(full["players"][0]["evaluations"][0]["verdict"], "insufficient_evidence")
        self.assertFalse(full["players"][7]["assessed"])
        self.assertIn("No analytical assessment", full["players"][7]["analysis"])

    def test_persisted_overview_compact_and_audit_complete(self):
        report = self.generated()
        self.persist(report)
        overview = json.loads((self.data / "game_reports.json").read_text())["reports"][0]
        self.assertNotIn("fullResearch", overview)
        self.assertNotIn("supportingData", overview)
        self.assertTrue(overview["fullResearchAvailable"])
        self.assertEqual(read_research("g1", self.data), report["fullResearch"])

    def test_repeated_detail_and_overview_gets_never_invoke_ai(self):
        report = self.generated()
        self.persist(report)
        with patch.object(app, "DATA", self.data), patch.object(chat_api, "post_openai", side_effect=AssertionError("Paid provider forbidden")) as paid, \
                patch.object(report_generation, "generate", side_effect=AssertionError("Generation forbidden")) as generate:
            app.load_json.cache_clear()
            try:
                for _ in range(3):
                    status, detail = get("/nba/game_reports/g1/research")
                    self.assertEqual(status, 200)
                    self.assertEqual(len(detail["players"]), 8)
                    status, overview = get("/nba/game_reports")
                    self.assertEqual(status, 200)
                    self.assertNotIn("fullResearch", overview["reports"][0])
            finally:
                app.load_json.cache_clear()
            paid.assert_not_called()
            generate.assert_not_called()

    def test_missing_corrupt_and_legacy_reads_never_backfill(self):
        with patch.object(app, "DATA", self.data), patch.object(chat_api, "post_openai", side_effect=AssertionError("Paid provider forbidden")):
            self.assertEqual(get("/nba/game_reports/absent/research")[0], 404)
            audit = self.data / "report_audit/g1.json"
            audit.parent.mkdir()
            audit.write_text("bad json")
            self.assertEqual(get("/nba/game_reports/g1/research")[0], 503)
            audit.write_text(json.dumps({"analysis": "Legacy forecast", "predictions": [], "publishedAt": self.now.isoformat()}))
            status, legacy = get("/nba/game_reports/g1/research")
            self.assertEqual(status, 200)
            self.assertEqual(legacy["version"], "legacy")
            self.assertFalse(legacy["coverage"]["complete"])
            self.assertEqual(legacy["players"], [])
        self.assertIsNone(read_research("../g1", self.data))

    def test_chat_can_read_saved_projections_without_exposing_app_models(self):
        self.persist(self.generated())
        with patch.object(ai_data, "DATA", self.data), patch.object(chat_api, "post_openai", side_effect=AssertionError("Paid provider forbidden")) as paid:
            access = IndependentDataAccess(ai_data.DataAccess())
            result = access.query({"kind": "saved_research", "game_id": "g1", "player_id": "7", "limit": 1})
            self.assertEqual(result["total"], 1)
            player = result["rows"][0]
            self.assertEqual(player["evaluations"][0]["projection"], 19.3)
            self.assertEqual(player["evaluations"][0]["verdict"], "avoid")
            self.assertEqual(player["recordType"], "saved_ai_assessment_not_observed_fact")
            self.assertIn("error", access.query({"kind": "projections"}))
            paid.assert_not_called()

    def test_legacy_notes_expose_authored_output_only(self):
        audit = self.data / "report_audit/g1.json"
        audit.parent.mkdir()
        audit.write_text(json.dumps({"analysis": "Old report", "predictions": [], "researchResponses": [
            {"output": [{"type": "reasoning", "encrypted_content": "PRIVATE_SENTINEL", "summary": ["private"]},
                        {"type": "message", "content": [{"type": "output_text", "text": "Saved lineup research."}]}]}]}))
        saved = read_research("g1", self.data)
        self.assertEqual(saved["legacyResearchNotes"], ["Saved lineup research."])
        self.assertNotIn("PRIVATE_SENTINEL", json.dumps(saved))

    def test_screened_out_players_remain_visible_with_source_reasons(self):
        self.packet["excludedCandidates"] = [{"playerID": "out", "name": "Unavailable Player", "team": "BOS",
                                               "reason": "Source reports Out.", "evidence": [{"status": "Out"}]}]
        full = self.full()
        self.assertEqual(len(full["players"]), 9)
        self.assertEqual(full["players"][-1]["analysis"], "Source reports Out.")
        self.assertTrue(full["players"][-1]["screenedOut"])

    def test_saved_query_filters_pagination_and_timestamp(self):
        self.persist(self.generated())
        with patch.object(ai_data, "DATA", self.data):
            access = ai_data.DataAccess()
            first = access.query({"kind": "saved_research", "game_id": "g1", "limit": 3})
            self.assertEqual(first["total"], 8)
            self.assertEqual(first["next_offset"], 3)
            second = access.query({"kind": "saved_research", "game_id": "g1", "limit": 3, "offset": 3})
            self.assertTrue(set(p["playerID"] for p in first["rows"]).isdisjoint(p["playerID"] for p in second["rows"]))
            self.assertEqual(access.query({"kind": "saved_research", "start_date": "2026-12-27"})["total"], 0)
            self.assertEqual(access.query({"kind": "saved_research", "search": "Player 7"})["total"], 1)


if __name__ == "__main__":
    unittest.main()
