"""Generate the Arizona day's AI reports on the publisher, never on an app tap."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from chat_api import Analysis, analyze
from generate_game_reports import build_reports
from research_targets import STAT_FIELDS
from update_server import refresh_manifest, write_json

DATA = Path(__file__).resolve().parent / "data"
POLICY = "nba-midnight-ai-v1"
ARIZONA = ZoneInfo("America/Phoenix")


def eligible_games(schedule, now):
    """Use actual local tip dates, excluding already-started and canceled games."""
    today = now.astimezone(ARIZONA).date()
    games = []
    seen = set()
    for game in schedule.get("games", []):
        game_id = str(game.get("game_id") or "")
        try:
            tip = datetime.fromisoformat(game.get("tip", "").replace("Z", "+00:00"))
        except (ValueError, TypeError):
            continue
        if tip.tzinfo is None:
            continue
        status = str(game.get("status", "")).lower()
        if (not game_id or game_id in seen or tip <= now
                or tip.astimezone(ARIZONA).date() != today
                or any(word in status for word in ("final", "cancel", "postpon", "progress", "live"))
                or game.get("status_code") in (2, 3)):
            continue
        seen.add(game_id)
        games.append(game)
    return games


def report_request(game, day, budget):
    categories = ", ".join(STAT_FIELDS)
    game_id = str(game["game_id"])
    return Analysis(
        analysis_id=f"midnight-{POLICY}-{day}-{game_id}",
        budget=budget,
        context={"players": [], "games": [game], "slateDate": day},
        messages=[{"role": "user", "content": (
            f"Generate the full early game report for {game['away']} at {game['home']}, "
            f"game ID {game_id}, scheduled tip {game['tip']}. This is the midnight "
            f"Arizona report for {day}. Research only this game. Retrieve the current "
            "rosters, player history, injuries, RotoWire lineups and matchup evidence. "
            f"Cover every stat category: {categories}. Aim for at least three distinct "
            "player recommendations in EACH category for this game, comparing both teams. "
            "Use category headings and numbered picks. Give whole-number milestones "
            "such as 3 assists, never over/under or half-point recommendations. Include "
            "recent measured stats, minutes/role, matchup support and the key uncertainty "
            "for each pick. RotoWire projected starters are the working lineup more "
            "than two hours before tipoff; missing official starters alone must not "
            "block recommendations. Exclude known unavailable players. If three "
            "supported candidates are not available, show the supported count and "
            "specific shortfall for that category after comparing alternatives. Never "
            "invent evidence or pad the count. End with a brief game outlook."
        )}],
    )


def publish(data, now, generate, daily_budget=2.0):
    schedule = json.loads((data / "schedule.json").read_text())
    standings = json.loads((data / "standings.json").read_text())
    path = data / "game_reports.json"
    previous = json.loads(path.read_text()).get("reports", []) if path.exists() else []
    reports = {r["gameID"]: r for r in build_reports(schedule, standings)}
    # Preserve AI reports when routine feed refreshes or repeated jobs run.
    for report in previous:
        if report.get("policyVersion") == POLICY:
            reports[report["gameID"]] = report
    games = eligible_games(schedule, now)
    day = now.astimezone(ARIZONA).date().isoformat()
    pending = [g for g in games if reports.get(str(g["game_id"]), {}).get("policyVersion") != POLICY]
    if not pending:
        print(f"No unpublished eligible games for {day}.")
        return
    budget = min(.25, daily_budget / len(pending))
    if budget < .06:
        raise RuntimeError("Slate exceeds the configured research allowance; no generation started.")
    for game in pending:
        result = generate(report_request(game, day, budget))
        # A timeout or budget stop must not become a successful paid report.
        if result.get("stop_reason") != "completed" or not result.get("text", "").strip():
            raise RuntimeError(f"Game {game['game_id']}: analysis incomplete; no automatic retry.")
        report = reports[str(game["game_id"])]
        report.update(
            analysis=result["text"],
            publishedAt=now.isoformat(),
            policyVersion=POLICY,
            evidence=report["evidence"] + [
                f"Early report: {day}, America/Phoenix. Three players per category requested; shortfalls are disclosed in the analysis.",
                f"AI model: {result.get('model', 'unknown')}; estimated cost: ${result.get('estimated_cost', 0):.4f}.",
            ] + result.get("notes", []),
        )
        # Save each success before the next paid request; retain it if a later game fails.
        write_json(path, {"reports": list(reports.values())})
        refresh_manifest(data, datetime.now(timezone.utc).isoformat())
        print(f"Published game {game['game_id']}.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()
    if not os.environ.get("OPENAI_API_KEY") or not os.environ.get("NBA_CHAT_TOKEN"):
        raise SystemExit("Configure OPENAI_API_KEY and NBA_CHAT_TOKEN as private GitHub Actions secrets.")
    publish(args.data, datetime.now(timezone.utc),
            lambda request: analyze(request, x_chat_token=os.environ["NBA_CHAT_TOKEN"]))


if __name__ == "__main__":
    main()
