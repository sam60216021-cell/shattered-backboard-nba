"""Observed-data adapters for prediction inputs; never manufacture tracking data."""
from collections import defaultdict
import math


def finite(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def attach_injuries(schedule, roster):
    by_team = defaultdict(list)
    for player in roster.get("players", []):
        injuries = player.get("injuries", [])
        if not injuries:
            continue
        injury = injuries[0]
        status = str(injury.get("status") or "UNKNOWN").upper()
        if status in ("DAY-TO-DAY", "DAY TO DAY"):
            status = "QUESTIONABLE"
        by_team[player.get("team")].append({
            "player_id": player["player_id"], "name": player.get("name"),
            "status": status,
            "reason": injury.get("summary") or injury.get("report") or injury.get("detail"),
            "reported_at": injury.get("reported_at"),
            "checked_at": player.get("injury_checked_at"),
            "source_url": injury.get("source_url"),
        })
    for game in schedule.get("games", []):
        game["missing_away_players"] = by_team.get(game.get("away"), [])
        game["missing_home_players"] = by_team.get(game.get("home"), [])
    return schedule


def box_metrics(box):
    stats = box.get("statistics", {})
    result = {"team": box.get("team")}
    for key, made, attempted in (
        ("fieldGoalsMade-fieldGoalsAttempted", "fgm", "fga"),
        ("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "three_p", "three_pa"),
        ("freeThrowsMade-freeThrowsAttempted", "ftm", "fta"),
    ):
        pair = str(stats.get(key, "")).split("-")
        if len(pair) != 2:
            return None
        result[made], result[attempted] = map(finite, pair)
    for source, target in (("offensiveRebounds", "oreb"), ("totalRebounds", "reb"),
                           ("totalTurnovers", "tov"), ("assists", "ast")):
        result[target] = finite(stats.get(source))
    if not result["team"] or any(v is None or v < 0 for k, v in result.items() if k != "team"):
        return None
    if any(result[a] > result[b] for a, b in (("fgm", "fga"), ("three_p", "three_pa"), ("ftm", "fta"), ("oreb", "reb"))):
        return None
    result["pts"] = 2 * result["fgm"] + result["three_p"] + result["ftm"]
    result["poss"] = result["fga"] - result["oreb"] + .44 * result["fta"] + result["tov"]
    return result if result["poss"] > 0 else None


def build_matchup_feeds(games, logs, season, updated_at):
    current = [r for rows in logs.get("logs_by_player", {}).values() for r in rows
               if r.get("season") == season]
    valid_ids = {str(r.get("game_id")) for r in current if r.get("game_id")}
    team_games = defaultdict(list)
    for gid, game in games.items():
        if str(gid) not in valid_ids:
            continue
        boxes = [box_metrics(box) for box in game.get("team_box_scores", [])]
        if len(boxes) != 2 or any(box is None for box in boxes):
            continue
        if {box["team"] for box in boxes} != {game.get("away"), game.get("home")}:
            continue
        periods = [e.get("period") for e in game.get("events", []) if isinstance(e.get("period"), int)]
        # Pace requires observed game duration; do not assume regulation for missing events.
        duration = 48 + max(0, max(periods) - 4) * 5 if periods and max(periods) >= 4 else None
        poss = sum(box["poss"] for box in boxes) / 2
        for own, opponent in (boxes, boxes[::-1]):
            team_games[own["team"]].append({**own, "opp_pts": opponent["pts"],
                                           "opp_reb": opponent["reb"], "poss": poss,
                                           "duration": duration, "date": game.get("date")})
    teams = []
    for team, rows in sorted(team_games.items()):
        total = lambda key: sum(row[key] for row in rows)
        poss, pts, fga, fta = total("poss"), total("pts"), total("fga"), total("fta")
        off, defense = 100 * pts / poss, 100 * total("opp_pts") / poss
        timed = [row for row in rows if row["duration"]]
        teams.append({"team_abbreviation": team, "team": team, "games": len(rows),
                      "pace": 48 * sum(r["poss"] for r in timed) / sum(r["duration"] for r in timed) if timed else None,
                      "off_rating": off, "def_rating": defense, "net_rating": off - defense,
                      "ts_pct": pts / (2 * (fga + .44 * fta)) if fga + .44 * fta else None,
                      "efg_pct": (total("fgm") + .5 * total("three_p")) / fga if fga else None,
                      "tov_pct": 100 * total("tov") / poss,
                      "reb_pct": 100 * total("reb") / (total("reb") + total("opp_reb")) if total("reb") + total("opp_reb") else None,
                      "ast_ratio": 100 * total("ast") / (fga + .44 * fta + total("ast") + total("tov")),
                      "start_date": min(r["date"] for r in rows), "end_date": max(r["date"] for r in rows)})

    # Sum the entire opponent position group per game, rather than treating each
    # individual player's average as a whole position's defensive allowance.
    by_game = defaultdict(list)
    for row in current:
        if row.get("game_id") and (finite(row.get("mp_seconds")) or 0) > 0:
            by_game[(str(row["game_id"]), row.get("team"), row.get("opponent"))].append(row)
    groups = defaultdict(list)
    fields = ("pts", "reb", "ast", "three_p", "stl", "blk")
    for (gid, team, opponent), rows in by_game.items():
        game = games.get(gid)
        if not game or {team, opponent} != {game.get("away"), game.get("home")}:
            continue
        # Incomplete or conflicting box scores cannot establish a position total.
        if (len({r.get("player_id") for r in rows}) != len(rows)
                or sum(r["mp_seconds"] for r in rows) < 240 * 60 - 10
                or any(not r.get("position") or any(finite(r.get(f)) is None for f in fields) for r in rows)):
            continue
        def position(raw):
            raw = raw.upper()
            return "GUARD" if "G" in raw else "WING" if "F" in raw else "BIG" if "C" in raw else None
        if any(position(r["position"]) is None for r in rows):
            continue
        for group in ("GUARD", "WING", "BIG"):
            values = {f: sum(r[f] for r in rows if position(r["position"]) == group) for f in fields}
            groups[(opponent, group)].append(values)
    splits = []
    for (team, group), rows in sorted(groups.items()):
        average = lambda field: sum(r[field] for r in rows) / len(rows)
        splits.append({"team_abbreviation": team, "team": team, "position_group": group,
                       "sample_size": len(rows), "sample_unit": "complete_opponent_team_games",
                       "pts_allowed": average("pts"), "reb_allowed": average("reb"),
                       "ast_allowed": average("ast"), "threepm_allowed": average("three_p"),
                       "stl_allowed": average("stl"), "blk_allowed": average("blk"),
                       "pra_allowed": average("pts") + average("reb") + average("ast")})
    metadata = {"season": season, "last_updated": updated_at,
                "source": "ESPN observed box scores; locally derived estimates, not official NBA tracking",
                "limitations": "Collected games only. Position groups use source-listed roles, not measured defensive assignments."}
    return ({**metadata, "teams": teams}, {**metadata, "splits": splits})


def quarantine_conflicting_dates(logs):
    """Drop ambiguous same-player/date observations; never choose a team arbitrarily."""
    conflicts = []
    for pid, rows in logs.get("logs_by_player", {}).items():
        dates = defaultdict(list)
        for row in rows:
            dates[row.get("game_date")].append(row)
        kept = []
        for day, candidates in dates.items():
            if len(candidates) == 1:
                kept.extend(candidates)
            elif all(row == candidates[0] for row in candidates):
                kept.append(candidates[0])
            else:
                conflicts.append({"player_id": pid, "game_date": day, "observations": candidates})
        logs["logs_by_player"][pid] = sorted(kept, key=lambda r: r["game_date"], reverse=True)
    return conflicts


def enrich_rebound_splits(games, logs):
    """Keep event-derived splits only when they reconcile to the observed box score."""
    rebounds = defaultdict(lambda: [0, 0])
    available = set()
    for gid, game in games.items():
        if not game.get("events"):
            continue
        available.add(str(gid))
        for event in game["events"]:
            kind = str(event.get("type", "")).lower()
            if kind not in ("offensive rebound", "defensive rebound"):
                continue
            participants = event.get("participants", [])
            if len(participants) == 1 and participants[0].get("player_id"):
                rebounds[(str(gid), str(participants[0]["player_id"]))][0 if kind == "offensive rebound" else 1] += 1
    count = 0
    for pid, rows in logs.get("logs_by_player", {}).items():
        for row in rows:
            gid = str(row.get("game_id") or "")
            if gid not in available or finite(row.get("reb")) is None:
                continue
            offensive, defensive = rebounds[(gid, str(pid))]
            if offensive + defensive != row["reb"]:
                continue
            if ((row.get("oreb") is not None and row["oreb"] != offensive)
                    or (row.get("dreb") is not None and row["dreb"] != defensive)):
                continue
            if row.get("oreb") is None or row.get("dreb") is None:
                row.update(oreb=offensive, dreb=defensive, rebound_split_source="Observed play-by-play reconciled to total rebounds")
                count += 1
    return count
