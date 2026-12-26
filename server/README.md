# Shattered Backboard NBA server

## Prediction input repairs

Independent recommendations use an observation-only evidence boundary. Automatic
chat context, detailed player retrieval, matchup tools and report research remove
app forecasts, simulations, model confidence, inferred defender assignments and
generated prop targets. `POST /nba/chat` defaults to `include_analytics: false`;
only an explicit `include_analytics: true` request enables model comparison.
Authenticated data-only snapshot APIs retain their existing comparison behavior.
Chat returns `evidence_mode`, `/health` identifies the observation-only revision,
and generated reports save `evidencePolicy`. Recommendation evidence still
includes observed player history, season statistics, estimated possession usage,
injuries, RotoWire projected starters, and observed/derived team matchup inputs.
Missing tracking measurements stay explicitly unavailable. The report fingerprint
includes the evidence revision so an older deployment cannot satisfy readiness.

The on-device AI statistical model independently discovers candidates from the
roster and history, including bench players, without Analytics' rotation shortlist.
Its own target and matchup adjustment do not reuse Analytics projection values,
confidence, target lines or inferred defenders. Blended remains an explicitly
combined model. Neither the on-device formula nor an evidence filter establishes
that a live language-model recommendation is accurate; evaluate saved outcomes.

Routine publishing now attaches roster injury evidence to scheduled games, exports
both current and legacy standings team keys, and produces `team_advanced.json`
and `team_position_splits.json` from archived observed box scores. Team ratings
and pace are labeled estimates; position splits are complete opponent team-game
totals grouped by source-listed position, not individual defender tracking.
Pace normalizes observed overtime duration. Small position samples are shrunk
toward neutral by the app rather than treated as established matchup effects.

Player usage now adjusts recorded offensive actions for playing time and requires
a complete team box score. Missing source measurements remain null. Exact
player/date conflicts are retained in `quarantined_logs.json` and excluded from
prediction inputs, including the offline app bundle. Rebound splits recovered
from play-by-play must reconcile exactly to the recorded total and must not
contradict an existing observed split.

`report_accuracy.json`, served at `/nba/report_accuracy`, grades saved reports
only when an exact player/game result and a matching pregame audit timestamp are
available. It compares absolute error and bias with the saved recent-average
baseline on paired observations. Missing results are unresolved, never automatic
misses or zeroes. Chat can retrieve these observations through the `accuracy`
data query. These selected picks do not establish full-slate accuracy or betting
returns. Grading runs during feed refreshes and report publication, without AI.

To rebuild these adapters from an existing archive without network or paid model
calls, run `python3 server/repair_prediction_data.py`. Normal `update_server.py`
publishing keeps the same repairs current. Install the updated app build to gain
the injury/standings decoder fixes, corrected-log updates, richer shooting
history, absence-based minutes estimates and published-report accuracy display.

Potential assists, rebound chances, touches, measured defender matchups and full
validated five-player rotation stints are still unavailable. They are not inferred
or fabricated by these repairs. New source access and separate validation are
required before those can become prediction inputs.

This directory follows the same deployment model as GridPicks:

1. Double-click the `NBA Publish.command` desktop shortcut on the Mac.
2. `update_server.py` downloads the upcoming schedule, all 30 active rosters,
   current standings, and the last seven days of completed ESPN box scores.
   It merges and deduplicates player game logs, rebuilds current-season player
   averages and advanced usage, and downloads projected or confirmed starting
   lineups from RotoWire.
3. The updater validates the responses and atomically saves them in
   `server/data`. Incomplete rosters are rejected. Unmatched or unavailable lineup slates are explicitly marked unavailable without blocking fresh statistics.
4. The same run exports the complete checked-in player-log archive, roster, and
   schedule into the iOS app's `StarterLogs.json`. Every subsequent app build
   therefore contains a permanent offline baseline and only needs incremental syncs.
5. The launcher commits the server updater, generated feeds, and app archive, pushes `main`
   to GitHub, and Render deploys them automatically. Render does not scrape
   third-party sites during feed requests. AI chat separately performs bounded
   research only when requested and configured.

`build_feeds.py` remains available for importing historical game logs and
advanced feeds from an older local dataset, but routine publishing no longer
depends on the deleted `~/Documents/sports/nba-server` directory.

Use `server/render.yaml` as the Blueprint path. It explicitly sets `rootDir:
server`, declares both provider secrets and the private chat access token, and
uses the **Free** plan with temporary local budget accounting. No persistent disk
or paid service is required. No credentials belong in this repo.

For the existing service, keep `OPENAI_API_KEY` and `NBA_CHAT_TOKEN` in Render's
Environment settings. Native web research uses the same OpenAI key; no separate
search credential is required. Render does
not prompt for newly added `sync: false` secrets when updating an existing
Blueprint. Choose a long random value for `NBA_CHAT_TOKEN` and enter that same
value in the app's Chat Settings; it is separate from the OpenAI key.

If the service was created manually, updating YAML alone does not apply its
settings. Keep Root Directory `server`, instance type Free, and
`NBA_CHAT_DAILY_USD=2`. The old `NBA_CHAT_LEDGER` variable is ignored and may be
removed. Use the build and start commands in the Blueprint. Temporary accounting
and duplicate protection reset on restart/redeploy/spin-down. Request budgets
are estimates, not guaranteed billing caps; monitor OpenAI spending manually.
Deploy the commit containing `app.py`, `chat_api.py`, and the chat tests together.
The build now runs the offline regression suite, including route registration.

After deployment, run `python3 server/check_chat_deployment.py` from the repo,
then use Chat Settings → Check server and model access. See [CHAT_SETUP.md](CHAT_SETUP.md)
for secret setup and an inexpensive end-to-end check. The existing Render URL
can stay unchanged when updating the same service.

For manual Web Service setup, use this start command:

```text
uvicorn app:app --host 0.0.0.0 --port $PORT --workers 1 --no-access-log
```

See [AI_DATA_ACCESS.md](AI_DATA_ACCESS.md) for the complete source inventory, targeted AI queries, incremental app snapshot synchronization, measured validation, and unavailable data.
# Published game reports

## Data-update NBA reports

`.github/workflows/automatic-reports.yml` starts after validated source feeds are
pushed to `main`. There is no midnight timer and no two-hour requirement. The
worker processes unstarted games within the next two days, in tipoff order.
All OpenAI analysis runs on the existing Render service, using its existing
`OPENAI_API_KEY`. GitHub uses signed, short-lived OIDC identity; no new Actions
API key, chat token or deploy-hook secret is required. Automatic Render deployment
from `main` must remain enabled, with one Uvicorn worker as configured.

Reports use **the same research engine, instructions, target-evaluation tools and
selection standard as AI Chat**, rather than a separate forecast generator.
They contain up to **five ranked whole-number targets per game**, comparing both
teams. A number means at least that many: 7 assists is evaluated as reaching 7,
not as a rounded 7.2-assist mean forecast. Every published target requires an
exact target-tool evaluation and independently matching observations in the saved
game snapshot. The shared conservative screen requires at least five measured
last-10 observations with 70% clearing the target and at least three measured
last-5 observations with 60% clearing it. These are screening rules, not calibrated
probabilities; minutes, role and matchup can still justify rejecting a target.
Weak or unevaluated targets are omitted, and a completed no-pick report is valid.
Research uses the chat engine's existing tool and spending limits, including up
to two native search actions by default. No paid retry is automatic.
Inputs include last ten games, minutes, usage, roles, projected RotoWire starters,
injuries, opponent positional observations, pace/efficiency, rest and game script.
Missing data is disclosed. RotoWire numerical projections and NFL data are never
used. No OVER/UNDER recommendations or sportsbook lines are produced. Detailed
reasoning, target counts, assessment timestamp and evidence fingerprint are saved
on each selection. Chat review passes that exact player/game/target and its
original assessment time. A changed verdict must identify the correction or
dated new evidence; chat must never agree solely for consistency. Older forecast
reports are explicitly marked as requiring review, not silently reclassified as
chat-approved targets. Existing paid reports and their audits are preserved.

Completed reports are stored in `data/game_reports.json`. Exact supporting data
and chat research diagnostics are archived in `data/report_audit/`; original projections
are retained in `data/report_history.json` before routine schedule turnover.
Actual generation and last-update timestamps are recorded at completion, not at
batch launch. `/nba/game_reports` returns completed target reports (including
explicit no-pick results) and labeled earlier forecast reports, plus
per-game status; opening a report never starts AI. `/nba/reports/status` exposes
safe deployment/progress information and never exposes credentials.

The five-player cap applies only to the compact overview. The same Chat engine
screens the supplied pool and saves all authored player/stat assessments,
separately reasoned projections (or null when unsupported), exact targets,
supporting evidence, uncertainty and rejected candidates with reasons in the
audit's `fullResearch` record. It also retains all target-tool results and the
generation-time source observations. Unassessed coverage and source-screened
exclusions are explicit; no quota or statistical-average substitution is allowed.
Overview selections must agree with the exact target/verdict in full research.
Existing per-game research budgets and tool limits still apply; removing the
five-player cap does not promise exhaustive assessment of every possible statistic.

`GET /nba/game_reports/{game_id}/research` reads this saved audit only. Missing
records return 404 and corrupt records return 503; neither path generates or
retries AI. Schedule keeps at most five overview rows and opens **View Full
Research** in a separate sheet, caching successful reads locally. Older audits
expose their original forecasts, evidence and authored research notes with an
explicit incomplete-coverage label, without manufacturing rejection histories.
Provider reasoning/encrypted response fields are never returned by this route.

Chat's established `query_nba_data` tool accepts `kind: saved_research`, with
player/game filters and pagination. Saved AI assessments are explicitly labeled
as earlier opinions, not observed facts or app analytical predictions. Named
target reviews also receive relevant saved assessments before generation.
Chat still verifies current evidence independently and explains changed advice.
Reading saved reports invokes no AI/search endpoint; a requested new Chat
analysis continues to use the normal Chat allowance. New generation runs may
spend more of their existing allowance on the broader record, without changing
the configured budget or starting another research engine.

Before starting work, the workflow commits `data/report_claims.json` reservations.
This prevents repeated spending across free-tier restarts. It waits for matching
server code, source-data fingerprint and deployed reservations before one POST.
Read-only polls keep Render awake while it works. A timeout/restart leaves an
unresolved reservation; never automatically reset it. Inspect Actions artifacts
and server logs before an intentional recovery. Completed games are skipped.
Do not rerun an old batch POST: the saved reservation is its cost safety boundary.

The estimated report allowance is $2 per rolling day (separate from Chat), with
$0.20 reserved per game. Completed usage releases unused reservation for other
eligible games. This is conservative admission/accounting, not a guaranteed
provider billing cap. A larger slate may wait until allowance is available.
Existing models, paid historical reports, Chat and unrelated app features are
preserved. The old midnight publisher remains only for historical compatibility;
the active workflow never calls it and never executes AI on the GitHub runner.

To check or rerun orchestration: GitHub → Actions → **NBA data-update reports** →
Run workflow on `main`. Already completed or unresolved games are not regenerated.
The usual desktop **NBA Publish.command** refreshes data and starts this workflow
after its push. Report-only bot commits do not recursively start paid jobs.
