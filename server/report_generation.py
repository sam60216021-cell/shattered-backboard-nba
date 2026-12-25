"""Bounded server-only local research -> public research -> numerical selection."""
import json
import os
from datetime import datetime, timezone
from urllib.request import Request

from basketball_reports import INSTRUCTIONS, STATS, tipoff, validate
from chat_api import provider_json, PRICES, ProviderFailure
from research_evidence import observations, REVISION as EVIDENCE_REVISION

MODEL = "gpt-6-luna"
BUDGET = .20


class ResearchFailure(RuntimeError):
    def __init__(self, stage, paid_calls, error):
        self.details = {"stage": stage, "paidCallsStarted": paid_calls, "errorType": type(error).__name__}
        if isinstance(error, ProviderFailure):
            self.details.update(providerStatus=error.status, providerCode=error.code, endpoint=error.path)
        super().__init__("Research failed; inspect controlled diagnostics")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["analysis", "predictions"],
          "properties": {"analysis": {"type": "string"}, "predictions": {"type": "array", "maxItems": 5,
          "items": {"type": "object", "additionalProperties": False,
                    "required": ["player_id", "stat", "value", "rationale", "source_urls"],
                    "properties": {"player_id": {"type": "string"}, "stat": {"type": "string", "enum": list(STATS)},
                                   "value": {"type": "number"}, "rationale": {"type": "string"},
                                   "source_urls": {"type": "array", "items": {"type": "string"}}}}}}}


def text(response):
    if response.get("status") != "completed":
        raise ValueError("Provider did not complete; no automatic paid retry")
    result = "\n".join(c.get("text", "") for o in response.get("output", []) if o.get("type") == "message"
                       for c in o.get("content", []) if c.get("type") == "output_text")
    if not result.strip():
        raise ValueError("Provider returned no analysis")
    return result


def source_urls(response):
    urls = set()
    for item in response.get("output", []):
        if item.get("type") == "web_search_call" and item.get("status") == "completed":
            urls.update(s["url"] for s in item.get("action", {}).get("sources", []) if str(s.get("url", "")).startswith("https://"))
        for part in item.get("content", []):
            urls.update(s["url"] for s in part.get("annotations", []) if s.get("type") == "url_citation" and str(s.get("url", "")).startswith("https://"))
    return urls


def post(path, body):
    request = Request("https://api.openai.com/v1/" + path, data=json.dumps(body).encode(),
                      headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
    return provider_json(request, "OpenAI", "/v1/" + path, timeout=600)


def generate(packet, progress=lambda value: None, request=post, clock=lambda: datetime.now(timezone.utc)):
    packet = observations(packet)
    used = 0.
    responses = []
    paid_calls = 0

    def call(inputs, **options):
        nonlocal used, paid_calls
        if tipoff(packet["game"]) <= clock():
            raise ValueError("Game started; pregame generation stopped")
        payload = {"model": MODEL, "store": False, "service_tier": "default", "instructions": INSTRUCTIONS,
                   "input": inputs, "max_output_tokens": 12000, **options}
        # Match the existing Chat engine: counting accepts input fields, not
        # generation options such as tool_choice, max_tool_calls or include.
        count_payload = {k: payload[k] for k in ("model", "instructions", "input", "tools") if k in payload}
        try:
            count = request("responses/input_tokens", count_payload).get("input_tokens")
        except Exception as error:
            raise ResearchFailure("input_preflight", paid_calls, error) from None
        if not isinstance(count, int) or not 0 <= count <= 180000:
            raise ValueError("Input token preflight unavailable or too large; no generation started")
        web = bool(options.get("tools"))
        # Reserve native-search fees and added search text before each paid request.
        reserve = ((count + (40000 if web else 0))*PRICES[MODEL][0] + 12000*PRICES[MODEL][1])/1e6 + (.04 if web else 0)
        if used + reserve > BUDGET:
            raise ValueError("Report research allowance reached; no paid retry")
        used += reserve
        paid_calls += 1
        try:
            result = request("responses", payload)
        except Exception as error:
            raise ResearchFailure("generation", paid_calls, error) from None
        text(result)
        usage = result.get("usage", {})
        if not all(isinstance(usage.get(k), int) for k in ("input_tokens", "output_tokens")):
            raise ValueError("Usage unavailable; reserved cost retained, no paid retry")
        actual = (usage["input_tokens"]*PRICES[MODEL][0] + usage["output_tokens"]*PRICES[MODEL][1])/1e6
        actual += .01*sum(o.get("type") == "web_search_call" for o in result.get("output", []))
        used += actual-reserve
        responses.append(result)
        return result

    local = json.dumps(packet, separators=(",", ":"), allow_nan=False)
    if len(local.encode()) > 350000:
        raise ValueError("Game evidence exceeds research context limit")
    progress("Analyzing recent games, minutes, roles and defensive matchups")
    first = call([{"role": "user", "content": local + "\nAnalyze local evidence first, compare both teams, shortlist candidates and identify facts to independently verify. Do not select the final five yet."}])
    inputs = [{"role": "user", "content": local}, {"role": "assistant", "content": text(first)},
              {"role": "user", "content": "Research the shortlist independently now. Use separate targeted public searches (up to four) for both teams' current NBA official/team injury reports, player availability, minutes/rotation changes and matchup evidence. Challenge the local averages. Cite actual retrieved URLs and dates. Disclose missing checks. No RotoWire numerical projections."}]
    progress("Researching current injuries, rotations and player matchups")
    public = call(inputs, tools=[{"type": "web_search"}], tool_choice="required", max_tool_calls=4,
                  include=["web_search_call.action.sources"])
    sources = source_urls(public)
    inputs += [{"role": "assistant", "content": text(public)}, {"role": "user", "content":
              "Choose the strongest five plays total (fewer only if unsupported), descending research support. Give independent realistic numerical values, explain each adjustment from recent actual performance, minutes and matchup, include conditional availability and verified source URLs. No OVER/UNDER or bookmaker lines. Return the required JSON."}]
    progress("Selecting and validating the five strongest numerical plays")
    final = call(inputs, text={"format": {"type": "json_schema", "name": "nba_five_plays", "strict": True, "schema": SCHEMA}})
    if tipoff(packet["game"]) <= clock():
        raise ValueError("Game started before generation finished; pregame report not published")
    report = validate(json.loads(text(final)), packet, sources, clock().isoformat())
    report.update(model=MODEL, estimatedCost=round(used, 6), evidencePolicy=EVIDENCE_REVISION,
                  completedWebSearches=sum(o.get("type") == "web_search_call" and o.get("status") == "completed"
                                           for o in public.get("output", [])),
                  researchResponses=responses)
    return report
