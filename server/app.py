"""Static NBA feed service for Render.

The maintainer's Mac builds JSON files in ``data``. Render deploys those files
with this API, so the service never needs to scrape NBA sources at request time.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
app = FastAPI(title="Shattered Backboard NBA Data", version="2.0")
app.add_middleware(GZipMiddleware, minimum_size=1_024, compresslevel=5)

from chat_api import router as chat_router
app.include_router(chat_router)
from ai_data import router as ai_data_router
app.include_router(ai_data_router)
from report_jobs import router as reports_router
app.include_router(reports_router)


class ChatBodyLimit:
    """Bound chat uploads before JSON parsing, including chunked requests."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or (scope.get("path") != "/nba/chat" and not scope.get("path", "").startswith("/nba/ai/")):
            return await self.app(scope, receive, send)
        chunks = []
        size = 0
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            size += len(event.get("body", b""))
            if size > 700_000:
                await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"detail":"Chat upload exceeds limit"}'})
                return
            chunks.append(event.get("body", b""))
            if not event.get("more_body", False):
                break
        delivered = False
        async def bounded_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()
        await self.app(scope, bounded_receive, send)


app.add_middleware(ChatBodyLimit)


@lru_cache(maxsize=16)
def load_json(name: str, default_json: Optional[str] = None):
    default = json.loads(default_json) if default_json is not None else None
    path = DATA / name
    if not path.exists():
        if default is not None:
            return default
        raise HTTPException(status_code=404, detail=f"Feed {name} is not available")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=503, detail=f"Feed {name} could not be loaded") from error


@app.get("/")
def index():
    manifest = load_json("manifest.json", "{}")
    return {
        "status": "ok",
        "service": "Shattered Backboard NBA Data",
        "season": manifest.get("season"),
        "generated_at": manifest.get("generated_at"),
    }


@app.head("/", status_code=200)
def index_head():
    """Cheap readiness response for Render and external uptime monitors."""
    return None


@app.get("/health")
def health():
    from recommendation_contract import REVISION as RECOMMENDATION_REVISION
    return {"status": "ok", "manifest": (DATA / "manifest.json").exists(),
            "chat_revision": "independent-observations-v1", "recommendation_policy": RECOMMENDATION_REVISION,
            "report_engine": "ai_chat", "chat_storage": "ephemeral"}


@app.head("/health", status_code=200)
def health_head():
    return None


@app.get("/nba/manifest")
def manifest():
    return load_json("manifest.json", "{}")


@app.get("/nba/schedule")
def schedule(date: Optional[str] = Query(default=None)):
    payload = load_json("schedule.json", '{"games": []}')
    games = payload.get("games") or []
    if date:
        games = [game for game in games if str(game.get("date") or payload.get("date") or "") == date]
    return {**payload, "date": date or payload.get("date"), "games": games}


@app.get("/nba/game_reports")
def game_reports(game_ids: Optional[str] = Query(default=None)):
    """Return already-published, durable reports only; this endpoint never runs AI."""
    payload = load_json("game_reports.json", '{"reports": []}')
    # Empty deterministic placeholders are pending work, never completed reports.
    from basketball_reports import completed_report
    from recommendation_contract import REVISION as RECOMMENDATION_REVISION
    reports = [{k: v for k, v in r.items() if k not in ("fullResearch", "supportingData", "researchResponses")}
               for r in payload.get("reports", []) if completed_report(r)]
    for report in reports:
        if report.get("recommendationPolicy") != RECOMMENDATION_REVISION:
            report["reviewRequired"] = True
            report["analysis"] = ("Earlier forecast report: these numbers were not validated as at-least picks by the current AI Chat policy. Review the exact target in AI Chat before using it.\n\n"
                                  + report.get("analysis", ""))
    wanted = {value.strip() for value in (game_ids or "").split(",") if value.strip()}
    if wanted:
        reports = [report for report in reports if str(report.get("game_id") or report.get("gameID") or "") in wanted]
    claims = load_json("report_claims.json", '{"claims": []}').get("claims", [])
    completed = {r["gameID"] for r in reports}
    statuses = {str(g["game_id"]): "pending" for g in load_json("schedule.json", '{"games": []}').get("games", [])}
    for claim in claims:
        statuses[claim["gameID"]] = "generating" if claim.get("status") == "reserved" else "failed"
    statuses.update({gid: "completed" for gid in completed})
    if wanted:
        statuses = {gid: state for gid, state in statuses.items() if gid in wanted}
    return {"reports": reports, "statuses": statuses, "storage": "published_bundle", "generation": "data_update_triggered"}


@app.get("/nba/game_reports/{game_id}/research")
def full_game_research(game_id: str):
    """Read the saved full report. Deliberately no generation fallback or AI calls."""
    from saved_research import read_research
    try:
        result = read_research(game_id, DATA)
    except (OSError, ValueError):
        raise HTTPException(503, "Saved research could not be read; no new research was started") from None
    if result is None:
        raise HTTPException(404, "No saved full research is available for this game")
    return result


@app.get("/nba/standings")
def standings():
    return load_json("standings.json", '{"standings": []}')


@app.get("/nba/report_accuracy")
def report_accuracy():
    return load_json("report_accuracy.json", '{"predictions": [], "summaries": [], "graded": 0, "total": 0}')


@app.get("/nba/stats")
def stats():
    return load_json("stats.json", '{"players": []}')


@app.get("/nba/roster")
def roster():
    return load_json("roster.json", '{"players": []}')


@app.get("/nba/lineups")
def lineups():
    return load_json("lineups.json", '{"rows": []}')


@app.get("/nba/team_advanced")
def team_advanced():
    return load_json("team_advanced.json", '{"teams": []}')


@app.get("/nba/team_position_splits")
def team_position_splits():
    return load_json("team_position_splits.json", '{"splits": []}')


@app.get("/nba/player_advanced")
def player_advanced():
    return load_json("player_advanced.json", '{"players": []}')


@app.get("/nba/player_logs")
def player_logs(
    player_id: str = Query(min_length=1, max_length=80),
    season: Optional[int] = Query(default=None, ge=1947, le=2200),
    days: int = Query(default=90, ge=1, le=730),
    start_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    payload = load_json("player_logs.json", '{"logs_by_player": {}}')
    logs = list((payload.get("logs_by_player") or {}).get(str(player_id), []))
    if season is not None:
        logs = [row for row in logs if int(row.get("season") or season) == season]
    if start_date:
        logs = [row for row in logs if str(row.get("game_date") or "") >= start_date]
    logs.sort(key=lambda row: str(row.get("game_date") or ""), reverse=True)
    return {"player_id": player_id, "season": season or payload.get("season"), "logs": logs[:days]}


@app.get("/nba/player_logs_bulk")
def player_logs_bulk(
    player_ids: str = Query(min_length=1, max_length=4_000),
    season: Optional[int] = Query(default=None, ge=1947, le=2200),
    days: int = Query(default=90, ge=1, le=730),
    start_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    payload = load_json("player_logs.json", '{"logs_by_player": {}}')
    source = payload.get("logs_by_player") or {}
    requested = [value.strip() for value in player_ids.split(",") if value.strip()]
    result = {}
    for player_id in requested:
        rows = list(source.get(player_id, []))
        if season is not None:
            rows = [row for row in rows if int(row.get("season") or season) == season]
        if start_date:
            rows = [row for row in rows if str(row.get("game_date") or "") >= start_date]
        rows.sort(key=lambda row: str(row.get("game_date") or ""), reverse=True)
        result[player_id] = rows[:days]
    return {"season": season or payload.get("season"), "logs_by_player": result}


@app.get("/nba/box_score")
def box_score(game_id: str = Query(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")):
    """Return ESPN's live summary shape used by the in-app pick tracker."""
    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={game_id}"
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 ShatteredBackboard/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        raise HTTPException(status_code=error.code, detail="Box score is not available") from error
    except (URLError, TimeoutError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=502, detail="Box score provider is unavailable") from error
