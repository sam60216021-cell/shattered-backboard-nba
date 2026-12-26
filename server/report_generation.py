"""Game reports are authored by the same research engine used by AI Chat."""
import json
from datetime import datetime, timezone

import chat_api as chat
from basketball_reports import STATS, tipoff, validate, number
from recommendation_contract import REPORT_SCHEMA, REPORT_TASK, REVISION as RECOMMENDATION_REVISION
from research_evidence import observations, REVISION as EVIDENCE_REVISION
from saved_research import build_research

MODEL = "gpt-6-luna"
BUDGET = .20
SCHEMA = REPORT_SCHEMA


class ResearchFailure(RuntimeError):
    def __init__(self, stage, paid_calls, error):
        self.details = {"stage": stage, "paidCallsStarted": paid_calls, "errorType": type(error).__name__}
        if isinstance(error, chat.ProviderFailure):
            self.details.update(providerStatus=error.status, providerCode=error.code, endpoint=error.path)
        super().__init__("Research failed; inspect controlled diagnostics")


def post(path, body):
    return chat.post_openai(path, body)


def report_context(packet):
    players = []
    for player in packet["players"]:
        rows = player["last_10_games"]
        stats = {}
        for stat, fields in STATS.items():
            values = [sum(row[field] for field in fields) for row in rows
                      if all(number(row.get(field)) for field in fields)]
            recent = [sum(row[field] for field in fields) for row in rows[:5]
                      if all(number(row.get(field)) for field in fields)]
            mean = sum(values) / len(values) if values else None
            stats[stat] = {
                "n": len(values), "mean10": mean,
                "mean5": sum(recent) / len(recent) if recent else None,
                "sd": (sum((value - mean) ** 2 for value in values) / len(values)) ** .5 if values else None,
            }
        injuries = player.get("injuries", [])
        players.append({
            "id": player["player_id"], "name": player["name"], "team": player["team"],
            "game": str(packet["game"]["game_id"]), "stats": stats, "logs": rows,
            "samples": len(rows), "latestLog": rows[0].get("game_date") if rows else None,
            "availability": injuries[0].get("status", "unknown") if injuries else "unknown",
            "injuries": injuries, "position": player.get("position"),
            "minutes": sum(player["recent_minutes"]) / len(player["recent_minutes"]) if player["recent_minutes"] else None,
        })
    # Player observations are already available through get_players; do not send
    # a duplicate archive in the initial context or anchor on a weighted mean.
    return {"players": players, "games": [packet["game"]],
            "report_packet": {key: value for key, value in packet.items() if key != "players"},
            "lineups": [packet["lineups"]] if packet.get("lineups") else [],
            "slateDate": packet["game"]["date"], "timezone": "America/Phoenix"}


def generate(packet, progress=lambda value: None, request=post, clock=lambda: datetime.now(timezone.utc)):
    packet = observations(packet)
    paid_calls = 0
    last_error = None

    def invoke(path, body):
        nonlocal paid_calls, last_error
        if tipoff(packet["game"]) <= clock():
            raise ValueError("Game started; pregame generation stopped")
        if path == "responses":
            paid_calls += 1
        try:
            return request(path, body)
        except Exception as error:
            last_error = error
            raise

    if tipoff(packet["game"]) <= clock():
        raise ValueError("Game started; pregame generation stopped")
    progress("AI Chat is researching the game and evaluating exact player targets")
    analysis = chat.Analysis(
        analysis_id="report-" + str(packet["game"]["game_id"]) + "-" + packet["data_fingerprint"][:32],
        model=MODEL, budget=BUDGET, output_mode="game_report",
        context=report_context(packet), web=True, max_searches=2,
        messages=[{"role": "user", "content":
            f"Research {packet['game']['away']} at {packet['game']['home']}, game ID {packet['game']['game_id']}, "
            f"tipoff {packet['game']['tip']}. " + REPORT_TASK}],
    )
    result = chat.run_analysis(analysis, provider=invoke)
    if result.get("stop_reason") != "completed":
        stage = "input_preflight" if str(result.get("stop_reason", "")).startswith("preflight") else "generation"
        raise ResearchFailure(stage, paid_calls, last_error or ValueError(result.get("stop_reason"))) from None
    if tipoff(packet["game"]) <= clock():
        raise ValueError("Game started before generation finished; report not published")
    sources = {source["url"] for source in result.get("sources", [])}
    authored = json.loads(result["text"])
    targets = result.get("research_coverage", {}).get("evaluated_targets", [])
    full = build_research(authored, packet, targets, sources, clock().isoformat(), result.get("tool_evidence", []))
    # The overview may only promote an exact assessment present in full research.
    # This prevents a compact recommendation from contradicting its own detail.
    for pick in authored.get("predictions", []):
        matches = [e for p in full["players"] if p["playerID"] == str(pick.get("player_id"))
                   for e in p["evaluations"] if e["stat"] == pick.get("stat")
                   and e["target"] == pick.get("value") and e["verdict"] == pick.get("verdict")
                   and e["verdict"] in ("supported", "conditional")]
        if not matches:
            raise ValueError("Overview target does not match the saved research assessment")
    progress("Validating chat-supported milestones and their measured target evidence")
    report = validate(
        authored, packet, sources, full["generatedAt"], evaluated_targets=targets,
    )
    report.update(
        model=MODEL, estimatedCost=result["estimated_cost"], evidencePolicy=EVIDENCE_REVISION,
        recommendationPolicy=RECOMMENDATION_REVISION, researchEngine="ai_chat",
        completedWebSearches=result.get("successful_searches", 0),
        researchDiagnostics=result.get("diagnostics", []), researchResponses=[],
        researchNotes=result.get("notes", []),
        fullResearch=full, fullResearchAvailable=True, researchVersion=full["version"],
    )
    return report
