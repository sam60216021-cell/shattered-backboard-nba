"""Publish data-triggered Render research without copying provider keys to GitHub.

Only orchestration and persistence run here. Every AI call runs on Render.
An unresolved durable reservation is intentionally never automatically retried.
"""
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from basketball_reports import DATA, POLICY, eligible, fingerprint, read, completed_report
from report_generation import BUDGET
from report_identity import AUDIENCE
from update_server import refresh_manifest, write_json
from grade_reports import grade

BASE = "https://shattered-backboard-nba.onrender.com"


def api(path, method="GET", body=None, authenticated=False):
    headers = {"Content-Type": "application/json"}
    if authenticated:
        request = Request(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&" + urlencode({"audience": AUDIENCE}),
                          headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
        with urlopen(request, timeout=30) as response:
            headers["Authorization"] = "Bearer " + json.load(response)["value"]
    request = Request(BASE + path, method=method, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
    with urlopen(request, timeout=60) as response:
        return json.load(response)


def commit(message):
    subprocess.run(["git", "add", "server/data"], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    subprocess.run(["git", "commit", "-m", message], check=True)
    # Never rebase away results on a conflicting feed publication. Artifacts retain them.
    subprocess.run(["git", "push", "origin", "HEAD:main"], check=True)


def wait_snapshot(expected):
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        try:
            result = api("/nba/reports/status")
            if result.get("policy") == POLICY and result.get("fingerprint") == expected and result.get("ready"):
                return result
        except (HTTPError, URLError, TimeoutError, ValueError):
            pass
        time.sleep(15)
    raise RuntimeError("Matching Render code/data/key did not become ready; no AI request sent")


def save_reports(reports):
    path = DATA / "game_reports.json"
    previous = read(DATA, "game_reports", {}).get("reports", [])
    current = {r["gameID"]: r for r in previous}
    history = read(DATA, "report_history", {}).get("reports", [])
    archived = {(r.get("gameID"), r.get("publishedAt")) for r in history}
    for report in reports:
        old = current.get(report["gameID"])
        if old and completed_report(old) and old != report and (old.get("gameID"), old.get("publishedAt")) not in archived:
            history.append(old)
        # Store the full research audit separately; app endpoint stays compact.
        audit = DATA / "report_audit" / (report["gameID"] + ".json")
        audit.parent.mkdir(parents=True, exist_ok=True)
        write_json(audit, report)
        current[report["gameID"]] = {k: v for k, v in report.items() if k not in ("researchResponses", "supportingData", "fullResearch")}
    write_json(path, {"reports": list(current.values())})
    if history:
        write_json(DATA / "report_history.json", {"reports": history})
    write_json(DATA / "report_accuracy.json", grade(DATA))


def attempted_game_ids(claims):
    """Paid/unresolved attempts require a recorded review for this exact policy."""
    return {c["gameID"] for c in claims if c.get("status") not in ("authentication_blocked", "preflight_failed", "not_started")
            and not (c.get("manualRecovery", {}).get("approvedPolicy") == POLICY
                     and c.get("manualRecovery", {}).get("reason"))}


def main():
    now = datetime.now(timezone.utc)
    expected = fingerprint()
    wait_snapshot(expected)
    readiness = api("/nba/reports/readiness", authenticated=True)
    print(json.dumps({"providerReadiness": readiness}), flush=True)
    if not readiness.get("ready"):
        raise RuntimeError("Render provider readiness failed before any new report reservation")
    reports = read(DATA, "game_reports", {}).get("reports", [])
    completed = {r["gameID"] for r in reports if completed_report(r)}
    claims = read(DATA, "report_claims", {}).get("claims", [])
    attempted = attempted_game_ids(claims)
    # Durable rolling-day reservations, independent of Render's temporary disk.
    recent = [c for c in claims if c.get("reservedAt", "") > (now-timedelta(days=1)).isoformat()]
    allowance = float(os.environ.get("NBA_REPORT_DAILY_USD", "2"))
    if not 0 < allowance <= 20:
        raise ValueError("Invalid NBA_REPORT_DAILY_USD")
    remaining = max(0, int((allowance-sum(c.get("reservedUSD", BUDGET) for c in recent)+1e-8)/BUDGET))
    games = sorted([g for g in read(DATA, "schedule", {}).get("games", []) if eligible(g, now)
                    and str(g["game_id"]) not in completed | attempted], key=lambda g: g["tip"])
    unique = {}
    for game in games:
        unique.setdefault(str(game["game_id"]), game)
    games = list(unique.values())[:min(15, remaining)]
    if not games:
        print("No unattempted eligible games within the saved research allowance. Existing reports retained.")
        return
    batch_id = uuid.uuid4().hex
    additions = [{"gameID": str(g["game_id"]), "batchID": batch_id, "fingerprint": expected,
                  "reservedAt": now.isoformat(), "reservedUSD": BUDGET, "status": "reserved"} for g in games]
    claims.extend(additions)
    write_json(DATA / "report_claims.json", {"claims": claims})
    refresh_manifest(DATA, now.isoformat())
    commit("Reserve NBA research attempts before Render execution")
    wait_snapshot(expected)
    # Fingerprint deliberately excludes reservations, so verify their actual deployment too.
    # The POST returns 409 without spending until the committed claims deploy.
    deadline = time.monotonic() + 900
    started = None
    while time.monotonic() < deadline:
        try:
            started = api("/nba/reports/jobs", "POST", {"batch_id": batch_id, "fingerprint": expected}, True)
            break
        except HTTPError as error:
            if error.code != 409:
                raise
            time.sleep(15)
        # Ambiguous network errors are NOT retried: the server may already be spending.
    if not started:
        raise RuntimeError("Claims did not deploy; reservation retained, no paid retry")
    print(f"Render researching {len(games)} games; batch {batch_id}", flush=True)
    deadline = time.monotonic() + 5400
    result = None
    try:
        while time.monotonic() < deadline:
            time.sleep(15)  # GET polls keep the free instance awake, without AI requests.
            try:
                result = api("/nba/reports/jobs/" + batch_id, authenticated=True)
            except HTTPError as error:
                if error.code == 404:
                    raise RuntimeError("Render restarted; no automatic paid retry") from None
                if error.code >= 500:
                    continue
                raise
            except (URLError, TimeoutError):
                continue
            if result.get("instance") != started["instance"]:
                raise RuntimeError("Render instance changed; no automatic paid retry")
            save_reports(result.get("reports", []))
            print(result.get("progress"), flush=True)
            if result["status"] != "running":
                break
        else:
            raise RuntimeError("Report batch timed out; reservations retained")
    finally:
        saved = {r["gameID"]: r for r in read(DATA, "game_reports", {}).get("reports", []) if completed_report(r)}
        failures = {e["gameID"]: e for e in (result or {}).get("errors", [])}
        skipped = set((result or {}).get("skippedGameIDs", []))
        for c in additions:
            c["status"] = "completed" if c["gameID"] in saved else "unresolved"
            error = failures.get(c["gameID"], {})
            if error:
                c["diagnostics"] = error
            if error.get("stage") == "input_preflight" and error.get("paidCallsStarted") == 0:
                c.update(status="preflight_failed", reservedUSD=0)
            elif c["gameID"] in skipped:
                c.update(status="not_started", reservedUSD=0)
            if c["gameID"] in saved:
                c["reservedUSD"] = saved[c["gameID"]].get("estimatedCost", BUDGET)
        write_json(DATA / "report_claims.json", {"claims": claims})
        refresh_manifest(DATA, datetime.now(timezone.utc).isoformat())
        commit("Publish Render-researched NBA five-play reports and audit records")
    if result and result.get("errors"):
        print(json.dumps({"errors": result["errors"]}), flush=True)
        raise RuntimeError("Some games failed; completed reports saved and unresolved attempts retained")
    # Reconcile actual cost before admitting the rest of a large slate. This
    # keeps the saved daily allowance without stopping after ten cheap reports.
    main()


if __name__ == "__main__":
    main()
