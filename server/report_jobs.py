"""Render-side background research. Git-backed claims survive free-tier restarts."""
import copy
import logging
import os
import threading
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from basketball_reports import DATA, POLICY, build_packet, fingerprint, read, completed_report
from report_generation import generate, post, MODEL
from chat_api import ProviderFailure
from report_identity import verify_scheduler
from research_evidence import REVISION as EVIDENCE_REVISION
from recommendation_contract import REVISION as RECOMMENDATION_REVISION

router = APIRouter()
INSTANCE = uuid.uuid4().hex
LOCK = threading.Lock()
JOBS = {}


def authenticate(authorization):
    try:
        verify_scheduler(authorization)
    except Exception:
        raise HTTPException(401, "Signed main-branch report workflow required") from None


class StartBatch(BaseModel):
    batch_id: str = Field(min_length=16, max_length=100)
    fingerprint: str = Field(min_length=64, max_length=64)


@router.get("/nba/reports/status")
def status():
    return {"policy": POLICY, "recommendationPolicy": RECOMMENDATION_REVISION, "researchEngine": "ai_chat",
            "evidencePolicy": EVIDENCE_REVISION, "fingerprint": fingerprint(), "instance": INSTANCE,
            "ready": bool(os.environ.get("OPENAI_API_KEY")), "storage": "git_published_bundle",
            "jobs": [{"batchID": key, "status": job["status"], "progress": job["progress"], "errors": job["errors"]} for key, job in JOBS.items()]}


@router.get("/nba/reports/jobs/{batch_id}")
def get_job(batch_id: str, authorization: str = Header(default="")):
    authenticate(authorization)
    with LOCK:
        job = copy.deepcopy(JOBS.get(batch_id))
    if not job:
        raise HTTPException(404, "Job not present on this instance; never automatically repeat paid analysis")
    return {**job, "instance": INSTANCE}


@router.get("/nba/reports/readiness")
def readiness(authorization: str = Header(default="")):
    """Validate provider access without generating tokens or spending a reservation."""
    authenticate(authorization)
    try:
        result = post("responses/input_tokens", {"model": MODEL, "input": "NBA report readiness check"})
        return {"ready": isinstance(result.get("input_tokens"), int), "model": MODEL, "paidCallsStarted": 0}
    except ProviderFailure as error:
        return {"ready": False, "model": MODEL, "paidCallsStarted": 0, "providerStatus": error.status,
                "providerCode": error.code, "endpoint": error.path}


def work(batch_id, claims):
    def update(**values):
        with LOCK:
            JOBS[batch_id].update(values)
    errors = []
    for index, claim in enumerate(claims):
        gid = claim["gameID"]
        try:
            # The immutable server snapshot and fresh tipoff check are used for every game.
            packet = build_packet(gid)
            report = generate(packet, lambda value: update(progress=f"{gid}: {value}"))
            with LOCK:
                JOBS[batch_id]["reports"].append(report)
            update(progress=f"Completed {gid}; {len(JOBS[batch_id]['reports'])}/{len(claims)} games")
        except Exception as error:
            logging.getLogger("nba.reports").warning("game=%s stage=research error_type=%s", gid, type(error).__name__)
            # Provider errors may contain prompt fragments or secrets; expose controlled text only.
            details = getattr(error, "details", {"errorType": type(error).__name__})
            errors.append({"gameID": gid, "message": "Research interrupted or validation failed. Reserved attempt retained; no automatic paid retry.", **details})
            update(errors=list(errors))
            # A provider/configuration failure affects the batch, not just one
            # player. Stop here instead of submitting the same failure repeatedly.
            if details.get("stage") in ("input_preflight", "generation"):
                update(skippedGameIDs=[c["gameID"] for c in claims[index+1:]])
                break
    update(status="completed" if not errors else "completed_with_errors", progress="Research finished; publishing completed reports")


@router.post("/nba/reports/jobs", status_code=202)
def start(body: StartBatch, authorization: str = Header(default="")):
    authenticate(authorization)
    if not os.environ.get("OPENAI_API_KEY"):
        raise HTTPException(503, "Configure the existing Render OPENAI_API_KEY")
    if body.fingerprint != fingerprint():
        raise HTTPException(409, "Data snapshot or report policy has not deployed yet")
    claims = [c for c in read(DATA, "report_claims", {}).get("claims", [])
              if c.get("batchID") == body.batch_id and c.get("fingerprint") == body.fingerprint
              and c.get("status") == "reserved"]
    # A committed reservation is required before any paid request. It survives restarts.
    if not claims or len(claims) > 15:
        raise HTTPException(409, "No valid durable reservation for this batch")
    completed = {r.get("gameID") for r in read(DATA, "game_reports", {}).get("reports", []) if completed_report(r)}
    if any(c["gameID"] in completed for c in claims):
        raise HTTPException(409, "Completed reports already exist; no duplicate analysis")
    with LOCK:
        if body.batch_id in JOBS:
            return {"batchID": body.batch_id, "instance": INSTANCE, "status": JOBS[body.batch_id]["status"]}
        if any(j["status"] == "running" for j in JOBS.values()):
            raise HTTPException(409, "Another report batch is running")
        JOBS[body.batch_id] = {"status": "running", "progress": "Preparing game evidence", "reports": [], "errors": [], "skippedGameIDs": []}
        threading.Thread(target=work, args=(body.batch_id, claims), daemon=True).start()
    return {"batchID": body.batch_id, "instance": INSTANCE, "status": "running"}
