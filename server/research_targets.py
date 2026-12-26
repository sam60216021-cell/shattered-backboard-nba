"""Read-only target hit rates. Does not alter or estimate model projections."""
import math

STAT_FIELDS = {"PTS": ("pts",), "REB": ("reb",), "AST": ("ast",),
               "3PM": ("three_p",), "PRA": ("pts", "reb", "ast"),
               "PR": ("pts", "reb"), "PA": ("pts", "ast"), "RA": ("reb", "ast"),
               "FTM": ("ftm",), "STL": ("stl",), "BLK": ("blk",)}

TARGET_POLICY = """Use one conservative target-support standard in chat and reports:
strong historical support requires at least 5 measured last-10 observations with
at least 70% clearing the exact target, and at least 3 measured last-5 observations
with at least 60% clearing it. These are historical screening rules, not calibrated
win probabilities or guarantees. Role, availability or matchup concerns can still
make a historically supported target a poor pick. A mean near the target is not
enough. Mixed historical support must not be described as a solid recommendation;
offer a better-supported lower target or candidate instead. Missing official
starters alone is not a reason to reject an otherwise supported conditional pick.
"""


def strong_target_support(result):
    for key, minimum, rate in (("last_10", 5, .70), ("last_5", 3, .60)):
        window = result.get(key, {})
        count, hits = window.get("observations", 0), window.get("hits", 0)
        if count < minimum or hits < count * rate:
            return False
    return True


def evaluate_target(data_access, player_id, stat, target, direction):
    if (stat not in STAT_FIELDS or direction not in ("OVER", "UNDER")
            or isinstance(target, bool) or not isinstance(target, (int, float))
            or not math.isfinite(target) or target < 0):
        return {"error": "Provide a supported statistic, finite nonnegative target and OVER/UNDER."}
    from ai_data import feed
    query = {"kind": "history", "player_id": player_id, "limit": 10}
    season = feed("player_logs").get("season")
    if isinstance(season, int):
        query["season"] = season
    history = data_access.query(query)
    if "error" in history:
        return history
    rows = history.get("rows", [])
    windows = {}
    for size in (10, 5):
        observations = []
        for row in rows[:size]:
            fields = STAT_FIELDS[stat]
            values = [row.get(field) for field in fields]
            # Conflicting source values are unknown, never silently selected.
            if (any(field in row.get("app_differences", {}) for field in fields)
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                               and math.isfinite(v) for v in values)):
                continue
            observations.append(sum(values))
        hits = sum(v > target if direction == "OVER" else v < target for v in observations)
        windows[f"last_{size}"] = {
            "hits": hits, "observations": len(observations),
            "games_available": len(rows[:size]), "missing_observations": len(rows[:size]) - len(observations),
            "pushes": sum(v == target for v in observations),
            "hit_rate": hits / len(observations) if observations else None,
            "complete_window": len(observations) == size,
        }
    support = strong_target_support(windows)
    return {"player_id": player_id, "stat": stat, "target": target, "direction": direction,
            "historical_support": "strong" if support else "mixed_or_insufficient",
            **windows, "source": "Existing history query; latest games, no opponent filter",
            "note": "Strict OVER/UNDER; equality is a push included in the denominator. Missing/conflicting values stay unknown. Retrieve the app projection separately. Target is an analysis threshold, not a sportsbook line."}
