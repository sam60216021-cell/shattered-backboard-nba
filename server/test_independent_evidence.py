"""Independence regressions use synthetic model markers and mocked providers."""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import chat_api as chat
from research_evidence import IndependentDataAccess, observations
from test_chat_api import request, response


class IndependentEvidenceTests(unittest.TestCase):
    def capture(self, model_value):
        calls = []
        player = {"id": "p", "name": "Player", "team": "BOS", "game": "g",
                  "stats": {"PTS": {"mean10": 20, "mean5": 21, "n": 10, "projection": model_value}},
                  "props": [{"line": model_value}], "confidence": model_value,
                  "logs": [{"date": "2026-12-20", "PTS": 20, "projection": model_value}]}
        context = {"players": [player], "games": [{"id": "g", "injuries": [{"status": "Questionable"}],
                   "simulation": {"home_mean": model_value}}], "analytics": model_value}
        tool = {"type": "function_call", "name": "get_players", "call_id": "read", "arguments": '{"ids":["p"]}'}
        round_number = 0
        def provider(path, body):
            nonlocal round_number
            calls.append(copy.deepcopy(body))
            if path.endswith("input_tokens"):
                return {"input_tokens": 1000}
            round_number += 1
            return response([tool]) if round_number == 1 else response()
        with patch.object(chat, "post_openai", side_effect=provider):
            result = chat.run_analysis(request(context=context))
        return calls, result

    def test_changing_analytics_cannot_change_automatic_model_evidence(self):
        low, result = self.capture("ANALYTICS_LOW_SENTINEL")
        high, _ = self.capture("ANALYTICS_HIGH_SENTINEL")
        self.assertEqual(low, high)
        encoded = json.dumps(high)
        self.assertNotIn("SENTINEL", encoded)
        self.assertIn("Questionable", encoded)
        self.assertIn('mean10', encoded)
        self.assertEqual(result["evidence_mode"], "independent-observations-v1")

    def test_tools_remove_simulations_props_and_estimated_defenders(self):
        payload = {"rows": [{"schedule": {"game_id": "g", "player_props": [{"projection": 999}]},
                             "lineups": [{"name": "Actual Starter", "status": "PROJECTED"}],
                             "app": {"simulation": {"score": 999}, "stored_props": [{"line": 999}],
                                     "stored_injuries": [{"name": "Actual Player", "status": "Out"}],
                                     "defender_estimate": {"confidence": 1}}}]}
        underlying = SimpleNamespace(records={}, missing=[], query=lambda _: payload)
        result = IndependentDataAccess(underlying).query({"kind": "matchup"})
        self.assertNotIn("999", json.dumps(result))
        self.assertIn("Actual Starter", json.dumps(result))
        self.assertEqual(result["rows"][0]["app"]["stored_injuries"][0]["status"], "Out")

    def test_model_projection_tool_is_blocked_before_data_access(self):
        def forbidden(_):
            self.fail("Independent research must not read model projections")
        result = IndependentDataAccess(SimpleNamespace(records={}, missing=[], query=forbidden)).query({"kind": "projections"})
        self.assertIn("error", result)

    def test_report_filter_preserves_measured_baselines_and_new_defensive_inputs(self):
        packet = {"players": [{"baseline": {"PTS": {"value": 20, "observations": 10}},
                               "last_10_games": [{"pts": 20, "fga": 15, "three_pa": 6}],
                               "analyticsProjection": {"PTS": 999}}],
                  "matchup_evidence": {"team_advanced": {"teams": [{"pace": 99, "def_rating": 110}]}},
                  "simulation": {"score": 999}}
        cleaned = observations(packet)
        self.assertNotIn("999", json.dumps(cleaned))
        self.assertEqual(cleaned["players"][0]["baseline"]["PTS"]["value"], 20)
        self.assertIn("def_rating", json.dumps(cleaned))
