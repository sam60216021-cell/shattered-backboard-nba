"""NBA evidence adapter and five-play validation; no app prediction models used."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from research_evidence import REVISION as EVIDENCE_REVISION
from recommendation_contract import REVISION as RECOMMENDATION_REVISION
from research_targets import strong_target_support

POLICY = "nba-chat-full-research-v6"
DATA = Path(__file__).resolve().parent / "data"
FEEDS = ("schedule", "roster", "player_logs", "lineups", "player_advanced",
         "team_advanced", "team_position_splits", "research_defense", "standings")
STATS = {"PTS": ("pts",), "REB": ("reb",), "AST": ("ast",), "3PM": ("three_p",),
         "PRA": ("pts", "reb", "ast"), "PR": ("pts", "reb"),
         "PA": ("pts", "ast"), "RA": ("reb", "ast"), "FTM": ("ftm",), "STL": ("stl",), "BLK": ("blk",)}


def read(data, name, fallback=None):
    path = Path(data) / (name + ".json")
    return json.loads(path.read_text()) if path.exists() else (fallback if fallback is not None else {})


def fingerprint(data=DATA):
    digest = hashlib.sha256((POLICY + EVIDENCE_REVISION + RECOMMENDATION_REVISION).encode())
    for name in FEEDS:
        digest.update(name.encode())
        path = Path(data) / (name + ".json")
        digest.update(path.read_bytes() if path.exists() else b"missing")
    return digest.hexdigest()


def tipoff(game):
    try:
        value = datetime.fromisoformat(game["tip"].replace("Z", "+00:00"))
        return value if value.tzinfo else None
    except (KeyError, ValueError, TypeError):
        return None


def eligible(game, now):
    tip = tipoff(game)
    status = str(game.get("status", "")).lower()
    return bool(game.get("game_id") and game.get("home") and game.get("away")
                and game["home"] != game["away"] and tip and now < tip <= now + timedelta(days=2)
                and game.get("status_code") not in (2, 3)
                and not any(x in status for x in ("final", "cancel", "postpon", "progress", "live")))


def number(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


def completed_report(report):
    return bool(report.get("predictions")) or (report.get("status") == "completed"
           and report.get("recommendationPolicy") == RECOMMENDATION_REVISION)


def unavailable(player):
    statuses = [str(player.get("status", ""))]
    for injury in player.get("injuries", []):
        statuses.append(str(injury.get("status", "")) if isinstance(injury, dict) else str(injury))
    return any(s.strip().lower() in ("out", "inactive", "suspended", "out for season") for s in statuses)


def build_packet(game_id, data=DATA, now=None):
    now = now or datetime.now(timezone.utc)
    feeds = {name: read(data, name) for name in FEEDS}
    games = [g for g in feeds["schedule"].get("games", []) if str(g.get("game_id")) == game_id]
    if len(games) != 1 or not eligible(games[0], now):
        raise ValueError("Game unavailable, started, or outside the next two days")
    game = games[0]
    teams = {game["away"], game["home"]}
    logs = feeds["player_logs"].get("logs_by_player", {})
    lineup = next((r for r in feeds["lineups"].get("rows", []) if str(r.get("game_id")) == game_id), {})
    # Name alone never establishes identity. An exact unique team/name match is required.
    roster = feeds["roster"].get("players", [])
    counts = {}
    id_counts = {}
    for r in roster:
        key = (r.get("team"), str(r.get("name", "")).casefold())
        counts[key] = counts.get(key, 0) + 1
        pid = str(r.get("player_id") or "")
        id_counts[pid] = id_counts.get(pid, 0) + 1
    candidates = []
    excluded = []
    seen = set()
    for player in roster:
        pid = str(player.get("player_id") or "")
        if player.get("team") not in teams or not pid or id_counts[pid] != 1 or pid in seen or unavailable(player):
            if player.get("team") in teams and pid and id_counts[pid] == 1 and unavailable(player):
                excluded.append({"playerID": pid, "name": player.get("name", pid), "team": player["team"],
                                 "reason": "Excluded from pregame recommendations: source-reported unavailability.",
                                 "evidence": player.get("injuries", [])})
            continue
        seen.add(pid)
        key = (player.get("team"), str(player.get("name", "")).casefold())
        starters = [r for side in ("away_lineup", "home_lineup") for r in lineup.get(side, [])
                    if (r.get("team"), str(r.get("name", "")).casefold()) == key]
        role = starters[0] if len(starters) == 1 and counts[key] == 1 else None
        if role and unavailable(role):
            excluded.append({"playerID": pid, "name": player.get("name", pid), "team": player["team"],
                             "reason": "Excluded from pregame recommendations: lineup source reports this player unavailable.",
                             "evidence": role})
            continue
        # Season-ending year, not calendar year; latest actual games before tipoff.
        season = feeds["player_logs"].get("season")
        rows = sorted([r for r in logs.get(pid, []) if str(r.get("player_id", pid)) == pid
                       and (season is None or str(r.get("season")) == str(season))
                       and str(r.get("game_date", "")) < str(game.get("date", ""))],
                      key=lambda r: str(r.get("game_date", "")), reverse=True)
        unique = {}
        date_games = {}
        for row in rows:
            gid = str(row.get("game_id") or row.get("game_date"))
            date_games.setdefault(row.get("game_date"), set()).add(gid)
            if gid in unique and row != unique[gid]:
                # Conflicting observations are unknown rather than arbitrarily selected.
                for field in {f for fields in STATS.values() for f in fields} | {"mp_seconds"}:
                    if unique[gid].get(field) != row.get(field):
                        unique[gid][field] = None
            else:
                unique[gid] = dict(row)
        recent = [r for r in unique.values() if len(date_games.get(r.get("game_date"), set())) == 1][:10]
        baselines = {}
        for stat, fields in STATS.items():
            observations = [(10-i, sum(r[f] for f in fields)) for i, r in enumerate(recent)
                            if all(number(r.get(f)) for f in fields)]
            if observations:
                baselines[stat] = {"value": round(sum(w*v for w, v in observations)/sum(w for w, v in observations), 2),
                                   "observations": len(observations)}
        if not baselines:
            excluded.append({"playerID": pid, "name": player.get("name", pid), "team": player["team"],
                             "reason": "Insufficient evidence: no usable current-season recent statistical observations.", "evidence": []})
            continue
        minutes = [r["mp_seconds"]/60 for r in recent if number(r.get("mp_seconds"))]
        candidates.append({"player_id": pid, "name": player.get("name"), "team": player["team"],
                           "position": player.get("pos"), "injuries": player.get("injuries", []),
                           "injury_checked_at": player.get("injury_checked_at"), "lineup_reference": role,
                           "last_10_games": recent, "recent_minutes": minutes,
                           "baseline": baselines, "baseline_source": "independent_recent_actual_games"})
    if not candidates:
        raise ValueError("No identity-verified players with actual current-season observations")
    evidence = {}
    for name in ("player_advanced", "team_advanced", "team_position_splits", "research_defense", "standings"):
        feed = feeds[name]
        evidence[name] = {k: [r for r in v if isinstance(r, dict) and (r.get("team") or r.get("team_abbreviation") or r.get("abbr")) in teams]
                          if isinstance(v, list) else v for k, v in feed.items()}
    return {"league": "NBA", "game": game, "as_of": now.isoformat(), "season": feeds["player_logs"].get("season"),
            "players": candidates, "excludedCandidates": excluded, "matchup_evidence": evidence, "lineups": lineup,
            "data_fingerprint": fingerprint(data),
            "coverage": {name: {"updated_at": feeds[name].get("last_updated", feeds[name].get("as_of")),
                                 "source": feeds[name].get("source", feeds[name].get("method"))} for name in FEEDS},
            "limitations": ["Derived position splits use complete opponent team-game totals; research_defense position observations use per-player game samples. Neither measures individual defensive assignments.",
                            "Potential assists, rebound chances, touches and measured tracking matchups are not in the stored feeds; disclose any gaps rather than infer measurements.",
                            "Missing measurements are unknown, never zero. RotoWire is lineup/role evidence only."]}




def validate(result, packet, sources, generated_at, evaluated_targets=None):
    players = {p["player_id"]: p for p in packet["players"]}
    predictions = []
    seen = set()
    overview_players = set()
    for pick in result.get("predictions", []):
        player = players.get(str(pick.get("player_id")))
        stat, value = pick.get("stat"), pick.get("value")
        key = (str(pick.get("player_id")), stat)
        if not player or stat not in player["baseline"] or key in seen or not number(value) or not 0 <= value <= 150:
            continue
        if "research" in result and player["player_id"] in overview_players:
            continue
        target_evidence = None
        if evaluated_targets is not None:
            if value < 1 or value != int(value) or pick.get("verdict") not in ("supported", "conditional"):
                continue
            target_evidence = next((item for item in evaluated_targets
                                    if str(item.get("player_id")) == player["player_id"] and item.get("stat") == stat
                                    and item.get("direction") == "OVER" and item.get("target") == value - .5), None)
            if not target_evidence or not strong_target_support(target_evidence):
                continue
            windows = {}
            for size in (10, 5):
                values = [sum(row[field] for field in STATS[stat]) for row in player["last_10_games"][:size]
                          if all(number(row.get(field)) for field in STATS[stat])]
                windows[f"last_{size}"] = {"observations": len(values), "hits": sum(actual >= value for actual in values)}
            if not strong_target_support(windows):
                continue
        rationale = str(pick.get("rationale", "")).strip()
        if not rationale or re.search(r"\b(?:take|bet|play|recommend)\s+(?:the\s+)?(?:over|under)\b", rationale, re.I):
            continue
        cited = [u for u in pick.get("source_urls", []) if u in sources]
        rank = len(predictions) + 1
        predictions.append({"id": f"{packet['game']['game_id']}-{player['player_id']}-{stat}",
                            "label": f"{player['name']} — {round(value, 2):g} {stat}", "market": stat,
                            "comparisonLine": None, "rationale": rationale,
                            "playerID": player["player_id"], "projectedValue": round(value, 2),
                            "baseline": player["baseline"][stat], "recommendationRank": rank,
                            "sourceURLs": cited, "researchStatus": "public_sources_cited" if cited else "preliminary",
                            "generatedAt": generated_at})
        if target_evidence is not None:
            predictions[-1].update(target=int(value), recommendationType="at_least", verdict=pick["verdict"],
                                   targetEvidence=target_evidence, evidenceFingerprint=packet["data_fingerprint"],
                                   assessedAt=generated_at)
        seen.add(key)
        overview_players.add(player["player_id"])
        if len(predictions) == 5:
            break
    if (not predictions and result.get("predictions")) or not str(result.get("analysis", "")).strip():
        raise ValueError("No valid numerical plays returned; no completed report published")
    # The current app forwards the first eight evidence strings into Chat. Keep
    # each selected play's own reasoning and measured basis within that window.
    review_evidence = []
    for prediction in predictions:
        player = players[prediction["playerID"]]
        review_evidence.append(f"{prediction['label']}. Original reasoning: {prediction['rationale']} "
                               f"Recent-game reference: {prediction['baseline']['value']} from {prediction['baseline']['observations']} observed games. "
                               f"Recent minutes: {player['recent_minutes']}. Sources: {', '.join(prediction['sourceURLs']) or 'not independently verified'}.")
    return {"gameID": str(packet["game"]["game_id"]), "analysis": result["analysis"],
            "predictions": predictions, "publishedAt": generated_at, "generatedAt": generated_at,
            "lastUpdatedAt": generated_at, "policyVersion": POLICY, "status": "completed",
            "dataFingerprint": packet["data_fingerprint"], "evidence": review_evidence + sorted(sources),
            "supportingData": packet, "recommendationFormat": "chat_supported_milestones" if evaluated_targets is not None else "legacy_numerical_forecasts",
            "researchLimitations": packet["limitations"]}
