"""Rebuild prediction adapters from saved observations; no network or AI calls."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from audit_data import audit
from export_app_bundle import export_bundle
from grade_reports import grade
from prediction_data import attach_injuries, build_matchup_feeds, enrich_rebound_splits, quarantine_conflicting_dates
from update_server import rebuild_player_advanced, rebuild_stats, refresh_manifest, write_json


def repair(data, bundle):
    def read(name, fallback=None):
        path = data / (name + ".json")
        return json.loads(path.read_text()) if path.exists() else (fallback or {})
    logs, roster = read("player_logs"), read("roster")
    games = read("game_details").get("games_by_id", {})
    season = logs["season"]
    updated = logs["last_updated"]  # Preserve actual source freshness.
    conflicts = quarantine_conflicting_dates(logs)
    if conflicts:
        previous = read("quarantined_logs").get("conflicts", [])
        write_json(data / "quarantined_logs.json", {"conflicts": previous + conflicts})
    splits_filled = enrich_rebound_splits(games, logs)
    advanced, positions = build_matchup_feeds(games, logs, season, updated)
    standings = read("standings")
    for row in standings.get("standings", []):
        row["team_abbreviation"] = row.get("abbr") or row.get("team_abbreviation")
    write_json(data / "standings.json", standings)
    write_json(data / "schedule.json", attach_injuries(read("schedule"), roster))
    write_json(data / "player_logs.json", logs)
    write_json(data / "stats.json", rebuild_stats(logs, roster, updated, season))
    write_json(data / "player_advanced.json", rebuild_player_advanced(logs, roster, updated, season))
    write_json(data / "team_advanced.json", advanced)
    write_json(data / "team_position_splits.json", positions)
    accuracy = grade(data)
    write_json(data / "report_accuracy.json", accuracy)
    quality = audit(data)
    write_json(data / "data_quality.json", quality)
    refresh_manifest(data, datetime.now(timezone.utc).isoformat())
    export_bundle(data, bundle)
    return {"teamAdvanced": len(advanced["teams"]), "positionSplits": len(positions["splits"]),
            "reboundSplitsRecovered": splits_filled, "quarantinedConflicts": len(conflicts),
            "gradedReportsPicks": accuracy["graded"], "totalReportPicks": accuracy["total"],
            "integrityIssues": quality["issues"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path(__file__).parent / "data")
    parser.add_argument("--bundle", type=Path, default=Path(__file__).parent.parent / "Shattered Backboard NBA Stats" / "StarterLogs.json")
    args = parser.parse_args()
    print(json.dumps(repair(args.data, args.bundle), indent=2))
