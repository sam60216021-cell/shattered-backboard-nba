"""Same target semantics and support rules in reports and chat; no paid requests."""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import chat_api
from basketball_reports import validate, completed_report
from recommendation_contract import REVISION, explicit_targets
from research_targets import evaluate_target, strong_target_support


class RecommendationConsistencyTests(unittest.TestCase):
    def packet(self, values):
        return {"game": {"game_id": "g"}, "data_fingerprint": "snapshot", "limitations": [],
                "players": [{"player_id": "p", "name": "Example", "recent_minutes": [35] * len(values),
                             "last_10_games": [{"ast": value} for value in values],
                             "baseline": {"AST": {"value": sum(values) / len(values), "observations": len(values)}}}]}

    def pick(self, value=7, verdict="supported"):
        return {"analysis": "Target-specific research", "predictions": [
            {"player_id": "p", "stat": "AST", "value": value, "verdict": verdict,
             "rationale": "Role and measured target support reviewed.", "source_urls": []}]}

    def evaluation(self, values, target=7):
        access = SimpleNamespace(query=lambda _: {"rows": [{"ast": v} for v in values]})
        return evaluate_target(access, "p", "AST", target - .5, "OVER")

    def test_high_mean_does_not_imply_a_supported_seven_assist_target(self):
        values = [16, 0, 15, 1, 14, 0, 13, 1, 12, 2]
        packet = self.packet(values)
        self.assertGreater(packet["players"][0]["baseline"]["AST"]["value"], 7)
        assessment = self.evaluation(values)
        self.assertEqual(assessment["last_10"]["hits"], 5)
        self.assertFalse(strong_target_support(assessment))
        with self.assertRaises(ValueError):
            validate(self.pick(), packet, set(), "2026-12-26T10:00:00Z", evaluated_targets=[assessment])
        self.assertIn("mean near the target is not", chat_api.INSTRUCTIONS)

    def test_same_supported_target_keeps_measured_basis_and_milestone_meaning(self):
        values = [7, 8, 9, 7, 6, 8, 9, 7, 6, 8]
        evaluation = self.evaluation(values)
        report = validate(self.pick(), self.packet(values), set(), "2026-12-26T10:00:00Z", evaluated_targets=[evaluation])
        selected = report["predictions"][0]
        self.assertEqual(selected["target"], 7)
        self.assertEqual(selected["recommendationType"], "at_least")
        self.assertEqual(selected["targetEvidence"]["last_10"]["hits"], 8)
        self.assertEqual(selected["evidenceFingerprint"], "snapshot")

    def test_no_evaluation_wrong_threshold_fractional_and_avoid_are_not_picks(self):
        values = [8] * 10
        cases = [(self.pick(), []), (self.pick(), [self.evaluation(values, target=8)]),
                 (self.pick(7.2), [self.evaluation(values)]),
                 (self.pick(verdict="avoid"), [self.evaluation(values)])]
        for selection, evidence in cases:
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                validate(selection, self.packet(values), set(), "now", evaluated_targets=evidence)

    def test_report_cannot_publish_if_supplied_snapshot_disagrees_with_tool(self):
        with self.assertRaises(ValueError):
            validate(self.pick(), self.packet([2] * 10), set(), "now", evaluated_targets=[self.evaluation([8] * 10)])

    def test_no_picks_is_a_completed_result_not_a_reason_to_spend_again(self):
        report = {"status": "completed", "predictions": [], "recommendationPolicy": REVISION}
        self.assertTrue(completed_report(report))
        self.assertFalse(completed_report({"status": "pending", "predictions": []}))

    def test_api_labels_old_forecasts_and_keeps_completed_no_pick_reports(self):
        import app
        legacy = {"gameID": "old", "analysis": "Earlier average forecast", "predictions": [{"id": "old-pick"}]}
        current = {"gameID": "new", "analysis": "No supported targets", "status": "completed",
                   "recommendationPolicy": REVISION, "predictions": []}
        def load(name, fallback):
            if name == "game_reports.json":
                return {"reports": [legacy, current]}
            return {"games": [], "claims": []}
        with patch.object(app, "load_json", side_effect=load):
            response = app.game_reports(game_ids=None)
        self.assertEqual(len(response["reports"]), 2)
        self.assertTrue(response["reports"][0]["reviewRequired"])
        self.assertIn("Earlier forecast report", response["reports"][0]["analysis"])
        self.assertEqual(legacy["analysis"], "Earlier average forecast")
        self.assertEqual(response["statuses"]["new"], "completed")

    def test_plain_deni_question_binds_exact_milestone_without_rounding_a_forecast(self):
        players = [{"player_id": "p", "name": "Deni Avdija"}]
        self.assertEqual(explicit_targets("Is Deni a good pick for 7 assists?", players),
                         [{"player_id": "p", "stat": "AST", "target": 6.5, "direction": "OVER"}])
        self.assertEqual(explicit_targets("Deni 7.2 assists", players), [])
        self.assertEqual(explicit_targets("Deni over 7 assists", players), [])
        self.assertEqual(explicit_targets("Deni 7 assists", players + [{"player_id": "other", "name": "Deni Example"}]), [])

    def test_named_target_counts_are_supplied_even_if_model_skips_the_tool(self):
        from test_chat_api import request, response
        rows = [{"ast": value} for value in [16, 0, 15, 1, 14, 0, 13, 1, 12, 2]]
        access = SimpleNamespace(records={}, missing=[], players=lambda: [{"player_id": "p", "name": "Deni Avdija"}],
                                 query=lambda _: {"rows": rows})
        with patch.object(chat_api, "DataAccess", return_value=access), patch.object(chat_api, "post_openai", side_effect=[
                {"input_tokens": 1000}, response()]) as provider:
            chat_api.run_analysis(request(messages=[{"role": "user", "content": "Is Deni a good pick for 7 assists?"}]))
        evidence = json.loads(provider.call_args.args[1]["input"][0]["content"].removeprefix("APP EVIDENCE: "))
        assessment = evidence["requestedTargetAssessments"][0]
        self.assertEqual(assessment["target"], 6.5)
        self.assertEqual(assessment["last_10"]["hits"], 5)
        self.assertEqual(assessment["historical_support"], "mixed_or_insufficient")
