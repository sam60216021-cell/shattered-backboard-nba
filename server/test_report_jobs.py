"""Cost-safety, identity and persistence tests without paid generation."""
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from fastapi import HTTPException

import report_jobs as jobs
import report_identity as identity
import trigger_reports


class ReportJobTests(unittest.TestCase):
    def test_paid_attempt_recovery_requires_reason_and_exact_policy(self):
        claim = {"gameID": "g1", "status": "unresolved"}
        self.assertEqual(trigger_reports.attempted_game_ids([claim]), {"g1"})
        for review in ({"approvedPolicy": "old", "reason": "Fixed"}, {"approvedPolicy": jobs.POLICY}):
            self.assertEqual(trigger_reports.attempted_game_ids([{**claim, "manualRecovery": review}]), {"g1"})
        reviewed = {**claim, "manualRecovery": {"approvedPolicy": jobs.POLICY, "reason": "Reviewed provider parameter failure"}}
        self.assertEqual(trigger_reports.attempted_game_ids([reviewed]), set())
        # A new unresolved attempt still blocks this game, even with an older review.
        self.assertEqual(trigger_reports.attempted_game_ids([reviewed, claim]), {"g1"})

    def setUp(self):
        jobs.JOBS.clear()
        self.addCleanup(jobs.JOBS.clear)
        self.body = jobs.StartBatch(batch_id="a"*32, fingerprint="f"*64)

    def test_unsigned_trigger_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            jobs.start(self.body)
        self.assertEqual(error.exception.status_code, 401)

    def test_provider_readiness_failure_never_creates_a_reservation(self):
        with patch.object(trigger_reports, "fingerprint", return_value="f"*64), patch.object(trigger_reports, "wait_snapshot"), patch.object(trigger_reports, "api", return_value={"ready": False, "providerStatus": 401}), patch.object(trigger_reports, "write_json") as write:
            with self.assertRaises(RuntimeError):
                trigger_reports.main()
            write.assert_not_called()

    def test_readiness_uses_token_count_only_and_exposes_no_secret(self):
        from chat_api import ProviderFailure
        with patch.object(jobs, "authenticate"), patch.object(jobs, "post", side_effect=ProviderFailure("OpenAI", "/v1/responses/input_tokens", 401, "invalid_api_key")) as provider:
            result = jobs.readiness()
            self.assertEqual(provider.call_args.args[0], "responses/input_tokens")
            self.assertEqual(result["paidCallsStarted"], 0)
            self.assertEqual(result["providerStatus"], 401)

    def test_no_reservation_or_wrong_snapshot_never_starts_worker(self):
        with patch.object(jobs, "authenticate"), patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(jobs, "fingerprint", return_value="f"*64), patch.object(jobs, "read", return_value={}), patch.object(jobs.threading, "Thread") as thread:
            with self.assertRaises(HTTPException) as error:
                jobs.start(self.body)
            self.assertEqual(error.exception.status_code, 409)
            thread.assert_not_called()
            with patch.object(jobs, "fingerprint", return_value="different"):
                with self.assertRaises(HTTPException):
                    jobs.start(self.body)
            thread.assert_not_called()

    def test_repeated_request_starts_only_one_worker(self):
        claims = {"claims": [{"gameID": "g1", "batchID": "a"*32, "fingerprint": "f"*64, "status": "reserved"}]}
        def read(data, name, default):
            return claims if name == "report_claims" else {"reports": []}
        with patch.object(jobs, "authenticate"), patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(jobs, "fingerprint", return_value="f"*64), patch.object(jobs, "read", side_effect=read), patch.object(jobs.threading, "Thread") as thread:
            jobs.start(self.body)
            jobs.start(self.body)
            self.assertEqual(thread.call_count, 1)

    def test_completed_game_is_not_regenerated(self):
        def read(data, name, default):
            return {"claims": [{"gameID": "g1", "batchID": "a"*32, "fingerprint": "f"*64, "status": "reserved"}]} if name == "report_claims" else {"reports": [{"gameID": "g1", "predictions": [{"id": "old"}]}]}
        with patch.object(jobs, "authenticate"), patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(jobs, "fingerprint", return_value="f"*64), patch.object(jobs, "read", side_effect=read), patch.object(jobs.threading, "Thread") as thread:
            with self.assertRaises(HTTPException):
                jobs.start(self.body)
            thread.assert_not_called()

    def test_oidc_identity_pins_repository_owner_workflow_and_main(self):
        claims = {"repository": identity.REPOSITORY, "repository_id": identity.REPOSITORY_ID,
                  "repository_owner_id": identity.OWNER_ID, "ref": "refs/heads/main", "workflow_ref": identity.WORKFLOW,
                  "event_name": "push", "sub": "repo:"+identity.REPOSITORY+":ref:refs/heads/main"}
        with patch.object(identity._KEYS, "get_signing_key_from_jwt", return_value=Mock(key="fixture")), patch.object(identity.jwt, "decode", return_value=claims):
            self.assertEqual(identity.verify_scheduler("Bearer fixture"), claims)
            for field in ("repository_id", "repository_owner_id", "workflow_ref", "ref", "sub"):
                with patch.object(identity.jwt, "decode", return_value={**claims, field: "wrong"}):
                    with self.assertRaises(ValueError):
                        identity.verify_scheduler("Bearer fixture")

    def test_saved_reports_and_original_history_are_durable_and_app_compatible(self):
        import json
        with tempfile.TemporaryDirectory() as directory, patch.object(trigger_reports, "DATA", Path(directory)):
            old = {"gameID": "g1", "publishedAt": "old", "predictions": [{"id": "old"}]}
            (Path(directory)/"game_reports.json").write_text(json.dumps({"reports": [old]}))
            new = {"gameID": "g1", "publishedAt": "new", "predictions": [{"id": "new"}], "supportingData": {"minutes": 30}, "researchResponses": ["actual"]}
            trigger_reports.save_reports([new])
            current = json.loads((Path(directory)/"game_reports.json").read_text())["reports"][0]
            self.assertNotIn("researchResponses", current)
            self.assertEqual(json.loads((Path(directory)/"report_history.json").read_text())["reports"], [old])
            self.assertEqual(json.loads((Path(directory)/"report_audit/g1.json").read_text()), new)


if __name__ == "__main__":
    unittest.main()
