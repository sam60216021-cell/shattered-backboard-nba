"""Grade immutable pregame reports by exact player/game ID, without AI calls."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path

from prediction_data import finite

FIELDS = {"PTS": ("pts",), "REB": ("reb",), "AST": ("ast",), "3PM": ("three_p",),
          "FTM": ("ftm",), "STL": ("stl",), "BLK": ("blk",), "PR": ("pts", "reb"),
          "PA": ("pts", "ast"), "RA": ("reb", "ast"), "PRA": ("pts", "reb", "ast")}


def grade(data):
    data = Path(data)
    def read(name, fallback):
        path = data / (name + ".json")
        return json.loads(path.read_text()) if path.exists() else fallback
    logs = read("player_logs", {}).get("logs_by_player", {})
    reports = read("report_history", {}).get("reports", []) + read("game_reports", {}).get("reports", [])
    seen, results = set(), []
    for report in reports:
        gid = str(report.get("gameID", ""))
        audit_path = data / "report_audit" / (gid + ".json")
        audit = json.loads(audit_path.read_text()) if audit_path.exists() else {}
        # An audit for a newer report cannot verify the timing of an older revision.
        same = audit.get("publishedAt") == report.get("publishedAt")
        tip = audit.get("supportingData", {}).get("game", {}).get("tip") if same else None
        try:
            timestamp = datetime.fromisoformat(report.get("generatedAt", report.get("publishedAt", "")).replace("Z", "+00:00"))
            before_tip = timestamp < datetime.fromisoformat(tip.replace("Z", "+00:00")) if tip else False
        except (ValueError, TypeError):
            before_tip = False
        for pick in report.get("predictions", []):
            pid, stat = str(pick.get("playerID", "")), pick.get("market")
            identity = (gid, pid, stat, report.get("publishedAt"))
            if identity in seen:
                continue
            seen.add(identity)
            row = {"gameID": gid, "playerID": pid, "stat": stat, "publishedAt": report.get("publishedAt"),
                   "model": report.get("model"), "policyVersion": report.get("policyVersion"),
                   "projectedValue": pick.get("projectedValue"), "status": "unresolved",
                   "measurementType": "milestone" if pick.get("recommendationType") == "at_least" else "forecast"}
            observations = [r for r in logs.get(pid, []) if str(r.get("game_id")) == gid]
            fields = FIELDS.get(stat, ())
            prediction = finite(pick.get("projectedValue"))
            if not before_tip:
                row["reason"] = "Pregame timing not verified against the matching saved audit"
            elif len(observations) != 1:
                row["reason"] = "No unique exact player/game result; do not infer a DNP or a zero"
            elif not fields or prediction is None or any(finite(observations[0].get(f)) is None for f in fields):
                row["reason"] = "Missing measured statistic or projection"
            else:
                actual = sum(observations[0][f] for f in fields)
                row.update(status="graded", actualValue=actual, absoluteError=abs(prediction - actual), signedError=prediction - actual)
                if row["measurementType"] == "milestone":
                    row.update(target=pick.get("target", prediction), reachedTarget=actual >= pick.get("target", prediction))
                baseline = finite(pick.get("baseline", {}).get("value"))
                if baseline is not None and row["measurementType"] == "forecast":
                    row.update(baselineValue=baseline, baselineAbsoluteError=abs(baseline - actual))
            results.append(row)
    grouped = defaultdict(list)
    for row in results:
        if row["status"] == "graded":
            grouped[(row["stat"], row["measurementType"])].append(row)
    summaries = []
    for (stat, measurement_type), rows in sorted(grouped.items()):
        paired = [r for r in rows if "baselineAbsoluteError" in r]
        summaries.append({"stat": stat, "measurementType": measurement_type, "graded": len(rows),
                          "targetsReached": sum(r.get("reachedTarget", False) for r in rows) if measurement_type == "milestone" else None,
                          "meanAbsoluteError": sum(r["absoluteError"] for r in rows) / len(rows),
                          "bias": sum(r["signedError"] for r in rows) / len(rows),
                          "baselineComparisons": len(paired),
                          "baselineMeanAbsoluteError": sum(r["baselineAbsoluteError"] for r in paired) / len(paired) if paired else None,
                          "pairedModelMeanAbsoluteError": sum(r["absoluteError"] for r in paired) / len(paired) if paired else None})
    return {"last_updated": datetime.now(timezone.utc).isoformat(), "predictions": results, "summaries": summaries,
            "graded": sum(r["status"] == "graded" for r in results), "total": len(results),
            "limitations": "Selected published picks only, not the entire slate. Unmatched results are unknown. Errors measure forecasts, not betting returns or calibrated success probabilities."}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path(__file__).parent / "data")
    args = parser.parse_args()
    from update_server import write_json
    write_json(args.data / "report_accuracy.json", grade(args.data))
