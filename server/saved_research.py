"""Durable, read-only research records shared by reports and AI Research Chat.

Only authored results and observed tool data are saved, never private model reasoning.
Reading these files cannot invoke a provider or start report generation.
"""
import json
import math
import re
from pathlib import Path

from research_targets import STAT_FIELDS, strong_target_support
from research_evidence import observations

DATA = Path(__file__).resolve().parent / "data"
VERSION = "full-research-v1"
MISSING = "No analytical assessment was saved for this player within this research run."


def build_research(result, packet, evaluated_targets, sources, generated_at, tool_evidence=()):
    """Keep the complete research pool separate from the five-player overview."""
    players = {str(p["player_id"]): p for p in packet["players"]}
    authored = {}
    for item in result.get("research", []):
        pid = str(item.get("player_id"))
        if pid in players:
            authored.setdefault(pid, []).append(item)
    rows = []
    assessments = 0
    for pid, player in players.items():
        evaluations = []
        seen = set()
        analysis = "\n\n".join(str(p.get("analysis", "")).strip() for p in authored.get(pid, [])).strip()
        for item in authored.get(pid, []):
            for evaluation in item.get("evaluations", []):
                stat, target = evaluation.get("stat"), evaluation.get("target")
                if stat not in STAT_FIELDS:
                    continue
                if type(target) is not int or not 1 <= target <= 150:
                    target = None
                key = (stat, target)
                if key in seen:
                    continue
                seen.add(key)
                projection = evaluation.get("projection")
                if type(projection) not in (int, float) or not 0 <= projection <= 150:
                    projection = None
                verdict = evaluation.get("verdict")
                if verdict not in ("supported", "conditional", "avoid", "insufficient_evidence"):
                    verdict = "insufficient_evidence"
                explanation = str(evaluation.get("analysis", "")).strip()
                evidence = [str(v).strip() for v in evaluation.get("evidence", []) if str(v).strip()]
                uncertainties = [str(v).strip() for v in evaluation.get("uncertainties", []) if str(v).strip()]
                reason = evaluation.get("rejection_reason")
                measured = next((v for v in evaluated_targets if str(v.get("player_id")) == pid
                                 and v.get("stat") == stat and target is not None
                                 and v.get("target") == target - .5 and v.get("direction") == "OVER"), None)
                snapshot_windows = {}
                for size in (10, 5):
                    values = [sum(row[field] for field in STAT_FIELDS[stat])
                              for row in player["last_10_games"][:size]
                              if all(type(row.get(field)) in (int, float) and math.isfinite(row[field])
                                     for field in STAT_FIELDS[stat])]
                    snapshot_windows[f"last_{size}"] = {"observations": len(values),
                                                         "hits": sum(v >= target for v in values) if target else 0}
                if verdict in ("supported", "conditional") and (
                        not measured or not strong_target_support(measured) or not strong_target_support(snapshot_windows)
                        or not explanation or not evidence):
                    verdict = "insufficient_evidence"
                    reason = "The saved assessment lacks verified support for this exact target."
                if verdict in ("avoid", "insufficient_evidence") and not str(reason or "").strip():
                    reason = "No specific rejection reason was saved; this candidate is not approved."
                if not explanation:
                    projection = None
                evaluations.append({"stat": stat, "projection": projection, "target": target,
                                    "verdict": verdict, "analysis": explanation,
                                    "evidence": evidence, "uncertainties": uncertainties,
                                    "rejectionReason": reason, "targetEvidence": measured,
                                    "sourceURLs": list(dict.fromkeys(u for u in evaluation.get("source_urls", []) if u in sources))})
                assessments += 1
        # Target tools may have evaluated alternatives that the final answer omitted.
        # Preserve their measured results without inventing an AI verdict/projection.
        for measured in evaluated_targets:
            if str(measured.get("player_id")) != pid:
                continue
            target = measured.get("target", 0) + .5
            if measured.get("direction") != "OVER" or target != int(target):
                continue
            key = (measured.get("stat"), int(target))
            if key in seen:
                continue
            seen.add(key)
            evaluations.append({"stat": key[0], "projection": None, "target": key[1],
                                "verdict": "insufficient_evidence", "analysis": "Measured target only; no analytical verdict was saved.",
                                "evidence": [], "uncertainties": ["Minutes, role and matchup assessment not saved for this target."],
                                "rejectionReason": "Not approved: a tool evaluation alone is not a recommendation.",
                                "targetEvidence": measured, "sourceURLs": []})
        rows.append({"playerID": pid, "name": player["name"], "team": player.get("team", ""),
                     "analysis": analysis or MISSING, "assessed": bool(authored.get(pid) and evaluations),
                     "evaluations": evaluations})
    researched = sum(row["assessed"] for row in rows)
    # Screening exclusions are source-based eligibility decisions, not invented
    # model assessments. They remain visible alongside the investigated pool.
    for excluded in packet.get("excludedCandidates", []):
        if excluded["playerID"] not in players:
            rows.append({"playerID": excluded["playerID"], "name": excluded["name"], "team": excluded["team"],
                         "analysis": excluded["reason"], "assessed": False, "screenedOut": True, "evaluations": []})
    snapshot = observations({key: value for key, value in packet.items() if key != "players"})
    snapshot["players"] = [{key: value for key, value in player.items() if key not in ("baseline", "baseline_source")}
                           for player in packet["players"]]
    return {"version": VERSION, "gameID": str(packet["game"]["game_id"]), "generatedAt": generated_at,
            "dataFingerprint": packet["data_fingerprint"], "summary": result.get("analysis", ""),
            "players": rows, "evaluatedTargets": evaluated_targets, "sources": sorted(sources),
            "limitations": packet.get("limitations", []), "toolEvidence": list(tool_evidence), "observedData": snapshot,
            "coverage": {"playersSupplied": len(players), "playersAssessed": researched,
                         "statisticsAssessed": assessments, "targetsMeasured": len(evaluated_targets),
                         "complete": researched == len(players), "playersScreenedOut": len(packet.get("excludedCandidates", [])),
                         "note": "All saved assessments and target evaluations are retained. Unassessed players/statistics are not recommendations; projections may be unavailable."}}


def read_research(game_id, data=None):
    """Load one saved audit. Never regenerate or backfill missing research."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(game_id)):
        return None
    root = Path(data) if data is not None else DATA
    path = root / "report_audit" / (str(game_id) + ".json")
    try:
        audit = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    full = audit.get("fullResearch")
    if isinstance(full, dict) and full.get("version") == VERSION:
        return full
    # Legacy audits contain original forecasts and observations, but never had
    # a structured candidate/rejection ledger. Do not manufacture one now.
    notes = [part["text"] for response in audit.get("researchResponses", []) if isinstance(response, dict)
             for item in response.get("output", []) if item.get("type") == "message"
             for part in item.get("content", []) if part.get("type") == "output_text" and isinstance(part.get("text"), str)]
    return {"version": "legacy", "gameID": str(game_id), "generatedAt": audit.get("publishedAt"),
            "summary": audit.get("analysis", ""), "players": [], "evaluatedTargets": [],
            "sources": sorted({u for p in audit.get("predictions", []) for u in p.get("sourceURLs", [])}),
            "limitations": ["This earlier report did not save complete candidate research or rejection reasons. No new research was generated when opening it."],
            "coverage": {"playersSupplied": 0, "playersAssessed": 0, "statisticsAssessed": 0,
                         "targetsMeasured": 0, "complete": False, "note": "Legacy report: complete research unavailable."},
            "legacyPredictions": audit.get("predictions", []), "legacyEvidence": audit.get("evidence", []),
            "legacyResearchNotes": notes}


def query_saved_research(query, data=None):
    """Paginated saved player assessments for chat. AI opinions stay labeled."""
    root = Path(data) if data is not None else DATA
    if query.game_id:
        ids = [query.game_id]
    else:
        ids = [p.stem for p in (root / "report_audit").glob("*.json")]
    rows = []
    unavailable = []
    for gid in ids:
        try:
            saved = read_research(gid, root)
        except (OSError, ValueError):
            unavailable.append(gid)
            continue
        if not saved:
            continue
        date = (saved.get("generatedAt") or "")[:10]
        if query.start_date and date < query.start_date or query.end_date and date > query.end_date:
            continue
        candidates = saved.get("players", [])
        if saved.get("version") == "legacy":
            candidates = [{"playerID": str(p.get("playerID", "")), "name": p.get("label", "").split(" — ")[0],
                           "team": "", "analysis": p.get("rationale", ""), "assessed": False,
                           "evaluations": [], "legacyForecast": p, "legacySummary": saved.get("summary"),
                           "limitations": saved["limitations"]} for p in saved.get("legacyPredictions", [])]
        for player in candidates:
            if query.player_id and player["playerID"] != query.player_id:
                continue
            if query.team and player.get("team", "").upper() != query.team.upper():
                continue
            if query.search and query.search.casefold() not in player.get("name", "").casefold():
                continue
            rows.append({**player, "gameID": gid, "generatedAt": saved.get("generatedAt"),
                         "dataFingerprint": saved.get("dataFingerprint"), "coverage": saved.get("coverage"),
                         "recordType": "saved_ai_assessment_not_observed_fact"})
    rows.sort(key=lambda row: (row.get("generatedAt") or "", row["gameID"], row["playerID"]), reverse=True)
    total = len(rows)
    end = query.offset + query.limit
    return {"rows": rows[query.offset:end], "total": total, "next_offset": end if end < total else None,
            "unavailable_game_ids": unavailable,
            "note": "Previously paid, saved AI research; not fresh verification or analytical-model predictions. Check timestamp and current observations before changing or endorsing a target. Reading incurred no AI request."}
