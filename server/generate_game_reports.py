"""Build durable, deterministic NBA game reports from the published feed snapshot.

This runs after a successful feed update on the publisher, not on an app tap. It
does not require an API key and never fabricates current injuries or sportsbook
lines. A separate authenticated worker may enrich the same schema with AI text.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


def load(name, fallback):
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def build_reports(schedule, standings):
    by_team = {str(row.get("team") or row.get("abbrev") or "").upper(): row for row in standings.get("standings", [])}
    reports = []
    seen = set()
    for game in schedule.get("games", []):
        game_id = str(game.get("game_id") or game.get("id") or "").strip()
        away, home = str(game.get("away") or "").upper(), str(game.get("home") or "").upper()
        if not game_id or game_id in seen or not away or not home or away == home:
            continue
        seen.add(game_id)
        away_row, home_row = by_team.get(away, {}), by_team.get(home, {})
        evidence = [f"Scheduled NBA game: {away} at {home} on {game.get('date', 'unknown date')}"]
        for team, row in ((away, away_row), (home, home_row)):
            if row:
                evidence.append(f"{team}: {row.get('wins', '?')}-{row.get('losses', '?')} record; feed timestamp is separate from report time.")
        reports.append({
            "gameID": game_id,
            "analysis": f"Pre-game NBA report for {away} at {home}. Review current availability, expected minutes, rest, pace and opponent tendencies before acting.",
            "publishedAt": datetime.now(timezone.utc).isoformat(),
            "evidence": evidence,
            "predictions": [],
            "policyVersion": "nba-report-v1-local-evidence",
            "status": "pending",
        })
    return reports


def preserve_ai_reports(reports, previous):
    """Routine feed updates must not replace a paid report with placeholder text."""
    saved = {r.get("gameID"): r for r in previous
             if (str(r.get("policyVersion", "")).startswith("nba-midnight-ai-")
                 or r.get("predictions") or (r.get("status") == "completed" and r.get("recommendationPolicy")))}
    return [saved.get(report["gameID"], report) for report in reports]


def main():
    reports = build_reports(load("schedule.json", {"games": []}), load("standings.json", {"standings": []}))
    reports = preserve_ai_reports(reports, load("game_reports.json", {}).get("reports", []))
    temporary = DATA / "game_reports.json.tmp"
    temporary.write_text(json.dumps({"reports": reports}, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(DATA / "game_reports.json")


if __name__ == "__main__":
    main()
