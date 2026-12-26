"""Keep app model outputs out of independent recommendation evidence."""
import re

REVISION = "independent-observations-v1"
CONTEXT_FIELDS = {"games", "lineups", "coverage", "now", "timezone", "slateDate", "report_packet"}
PLAYER_FIELDS = {"id", "name", "team", "game", "samples", "latestLog", "availability",
                 "minutes", "stats", "matchup", "logs", "injuries", "position"}
MODEL_FIELDS = {"props", "player_props", "playerprops", "stored_props", "over_pct", "under_pct",
                "overpct", "underpct", "confidence", "confidences", "floors", "ceilings",
                "decline", "uncertainty", "volatility", "streakfactor", "streak_factor",
                "model_health", "model_outputs", "tracked", "line", "lines", "targets",
                "ai", "numbermodels", "defender_estimate", "projected_minutes", "predictions"}


def model_field(key):
    normalized = re.sub(r"[^a-z0-9_]", "", str(key).lower())
    return normalized in MODEL_FIELDS or any(part in normalized for part in (
        "projection", "simulation", "analytics", "blended", "forecast", "moneyline",
        "winprobability", "win_probability", "defendermatchup", "defender_matchup",
        "pipeline_output", "predicted", "projectedvalue", "projected_value"))


def observations(value):
    if isinstance(value, dict):
        return {key: observations(item) for key, item in value.items() if not model_field(key)}
    if isinstance(value, list):
        return [observations(item) for item in value]
    return value


def player_evidence(player):
    return observations({key: value for key, value in player.items() if key in PLAYER_FIELDS})


def context_evidence(context):
    return observations({key: value for key, value in context.items() if key in CONTEXT_FIELDS})


class IndependentDataAccess:
    """Restrict the chat tool path; authenticated data-only comparison APIs stay intact."""
    def __init__(self, underlying):
        self.underlying = underlying
        self.records = underlying.records
        self.missing = underlying.missing

    def query(self, query):
        args = query if isinstance(query, dict) else query.model_dump()
        if args.get("kind") == "projections":
            return {"error": "App model outputs are excluded from independent research. Use observations, history and team/matchup evidence instead."}
        result = self.underlying.query(query)
        if args.get("kind") == "saved_research":
            # Trusted server-authored assessments, explicitly labeled as opinions.
            # Keep their projections intact for review; app model outputs remain blocked.
            return result
        result = observations(result)
        if args.get("kind") == "matchup":
            for row in result.get("rows", []):
                app = row.get("app", {})
                row["app"] = {key: app[key] for key in (
                    "schedule", "details", "game_details", "stored_injuries", "stored_lineups"
                ) if key in app}
        result["evidence_policy"] = REVISION
        return result
