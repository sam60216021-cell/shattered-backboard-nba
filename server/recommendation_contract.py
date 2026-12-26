"""One target meaning and output contract for chat-authored reports."""
REVISION = "chat-milestones-v1"


def explicit_targets(question, players):
    """Bind unambiguous single-player targets; leave ambiguous requests to the tools."""
    import re
    normalized = re.sub(r"[^a-z0-9]+", " ", question.casefold()).strip()
    by_id = {str(p.get("player_id") or p.get("id")): p for p in players}
    explicit = re.search(r"Player ID:\s*([A-Za-z0-9_-]+)", question)
    matched = []
    if explicit and explicit.group(1) in by_id:
        matched = [explicit.group(1)]
    else:
        full = []
        partial = []
        for pid, player in by_id.items():
            name = re.sub(r"[^a-z0-9]+", " ", str(player.get("name", "")).casefold()).strip()
            if name and f" {name} " in f" {normalized} ":
                full.append(pid)
            elif any(len(token) >= 4 and token not in {"will", "mark"}
                     and f" {token} " in f" {normalized} " for token in name.split()):
                partial.append(pid)
        matched = list(dict.fromkeys(full or partial))
    if len(matched) != 1:
        return []
    aliases = {"assists": "AST", "assist": "AST", "ast": "AST", "points": "PTS", "point": "PTS", "pts": "PTS",
               "rebounds": "REB", "rebound": "REB", "reb": "REB", "threes": "3PM", "three": "3PM", "3pm": "3PM",
               "steals": "STL", "steal": "STL", "stl": "STL", "blocks": "BLK", "block": "BLK", "blk": "BLK"}
    # Decimals are forecasts/lines, not silently rounded requested milestones.
    targets = [(aliases[stat.casefold()], int(value)) for value, stat in re.findall(
        r"(?<![\w.])(\d{1,3})\s*(?:\+\s*)?(?:or more\s+)?[ -]*(assists?|ast|points?|pts|rebounds?|reb|threes?|3pm|steals?|stl|blocks?|blk)\b", question, re.I)]
    category = re.search(r"Category:\s*(PTS|REB|AST|3PM|FTM|STL|BLK|PR|PA|RA|PRA)\b", question)
    target = re.search(r"Target to assess:\s*(\d{1,3}) or more", question)
    if category and target:
        targets = [(category.group(1), int(target.group(1)))]
    elif re.search(r"\b(?:over|under|below|less than)\s+\d", question, re.I):
        return []  # Strict lines have different semantics; let the explicit tool handle them.
    return [{"player_id": matched[0], "stat": stat, "target": value - .5, "direction": "OVER"}
            for stat, value in list(dict.fromkeys(targets))[:3] if 1 <= value <= 150]
REPORT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["analysis", "predictions"],
    "properties": {
        "analysis": {"type": "string"},
        "predictions": {"type": "array", "maxItems": 5, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["player_id", "stat", "value", "verdict", "rationale", "source_urls"],
            "properties": {
                "player_id": {"type": "string"},
                "stat": {"type": "string", "enum": ["PTS", "REB", "AST", "3PM", "FTM", "STL", "BLK", "PR", "PA", "RA", "PRA"]},
                "value": {"type": "integer", "minimum": 1, "maximum": 150},
                "verdict": {"type": "string", "enum": ["supported", "conditional", "avoid", "insufficient_evidence"]},
                "rationale": {"type": "string"}, "source_urls": {"type": "array", "items": {"type": "string"}},
            },
        }},
    },
}
RESEARCH_EVALUATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["stat", "projection", "target", "verdict", "analysis", "evidence", "uncertainties", "rejection_reason", "source_urls"],
    "properties": {
        "stat": REPORT_SCHEMA["properties"]["predictions"]["items"]["properties"]["stat"],
        "projection": {"type": ["number", "null"], "minimum": 0, "maximum": 150},
        "target": {"type": ["integer", "null"], "minimum": 1, "maximum": 150},
        "verdict": REPORT_SCHEMA["properties"]["predictions"]["items"]["properties"]["verdict"],
        "analysis": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "uncertainties": {"type": "array", "items": {"type": "string"}},
        "rejection_reason": {"type": ["string", "null"]},
        "source_urls": {"type": "array", "items": {"type": "string"}},
    },
}
REPORT_SCHEMA["required"].append("research")
REPORT_SCHEMA["properties"]["research"] = {
    "type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["player_id", "analysis", "evaluations"],
        "properties": {"player_id": {"type": "string"}, "analysis": {"type": "string"},
                       "evaluations": {"type": "array", "items": RESEARCH_EVALUATION_SCHEMA}},
    },
}
REPORT_TASK = """Write a game report using the same research and selection standard as a direct chat question asking whether each exact target is a good pick.
Research beyond five players across both teams. The five-player limit is ONLY for the compact overview, never the research pool or evaluated statistics.
Screen every supplied player, then investigate meaningful statistics and alternative targets using the same tools. Save every researched player and every evaluated statistic, including rejected candidates, in research; there is no five-item cap on research.
Choose up to five strongest supported targets from DISTINCT players for predictions, ordered by strength; do not force a quota.
Keep overview analysis and each overview rationale concise (one or two evidence-based sentences). Detailed analysis belongs in research.
For each research evaluation save a separately reasoned projection (null if not defensible), the exact assessed target (null if none), verdict, analytical explanation, supporting evidence, uncertainties, rejection_reason for avoid/insufficient_evidence, and source URLs.
Projections are AI assessments of expected production, not recommended at-least targets. Explain how minutes, availability, role, matchup and variability affect the number. Repeating statistical averages is not analysis; use null rather than copying an average as a projection.
Do not invent evaluations, evidence or rejection reasons. If a player or statistic cannot be assessed within available evidence/budget, explicitly record insufficient_evidence and why. Do not claim exhaustive research beyond the saved coverage.
Every number is a whole-number at-least milestone, not a mean forecast: 7 assists means 7 or more.
Before including a pick, call evaluate_player_target for that player's stat with direction OVER and target N minus 0.5.
Use the tool's observed last-10 and last-5 hits, sample sizes and misses, plus availability, minutes, role, volatility and matchup.
A high average alone does not establish a reliable milestone. Do not round a mean up into a recommendation.
Only supported or explicitly conditional selections belong in the overview; retain avoid and insufficient_evidence candidates with their specific rejection reasons in research.
Every overview selection must match a research evaluation's exact target and verdict; never recommend a target rejected in research.
Give each target the same verdict you would give if it were asked about alone in chat. Include the measured target evidence and the main risk in its rationale.
Use the supplied game ID, canonical player IDs and source timestamps. Return the required JSON without prose outside it.
"""
