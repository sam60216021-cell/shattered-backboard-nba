# Shattered Backboard NBA server

This directory follows the same deployment model as GridPicks:

1. Double-click the `NBA Publish.command` desktop shortcut on the Mac.
2. `update_server.py` downloads the upcoming schedule, all 30 active rosters,
   current standings, and the last seven days of completed ESPN box scores.
   It merges and deduplicates player game logs, rebuilds current-season player
   averages and advanced usage, and downloads projected or confirmed starting
   lineups from RotoWire.
3. The updater validates the responses and atomically saves them in
   `server/data`. Incomplete rosters and mismatched lineup slates are rejected.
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

## Midnight Arizona AI reports

`.github/workflows/midnight-reports.yml` requests a daily run at **00:00
America/Phoenix (07:00 UTC)**. GitHub may delay scheduled runs; reports become
available after research, the publishing commit, and the Render deployment finish.
The app does not need to be open, and the Mac does not need to be awake.

Before the first run, add these **repository Actions secrets** in GitHub → Settings
→ Secrets and variables → Actions:

| Secret | Value |
| --- | --- |
| `OPENAI_API_KEY` | The existing private OpenAI project API key used on Render |
| `NBA_CHAT_TOKEN` | The existing private chat token used on Render and in the app |
| `RENDER_DEPLOY_HOOK` | The existing service's private deploy-hook URL from Render Settings |

Render environment variables are not automatically shared with GitHub Actions.
Never put these values in a commit or chat. This job generates reports on the
GitHub runner using the refreshed archive and the same bounded chat engine. Its
local $2 estimated daily allowance is separate from the Render chat allowance;
it is not a shared or guaranteed billing cap. The slate splits that allowance
across games, up to $0.25 per game. No provider retry is automatic.

Enable repository Actions with read/write workflow permissions and allow the bot
to push publishing commits to `main` (branch protections may require a different
publication arrangement). Then select **Actions → Midnight Arizona reports → Run
workflow** on `main` for a first check. A successful deployment serves the reports
at `/nba/game_reports`; paid reports have `policyVersion: nba-midnight-ai-v1`.

Only upcoming games tipping on the current Arizona date are generated. Each report
requests three distinct players per stat category (PTS, REB, AST, 3PM, PRA, PR, PA,
RA, FTM, STL, BLK), whole-number milestones and supporting evidence. Insufficient
evidence must be disclosed instead of inventing picks. The full report is stored
in `analysis`; individual review buttons are not generated by this publisher.
RotoWire projected starters are used as the working lineup until the two-hour
window. There is **no automatic second run** before tipoff; ask chat for a fresh
review if desired. Manual workflow runs skip games already published under this
policy, preserving paid results. Routine desktop publishing also preserves them.

Each completed game is saved immediately. If a later game fails, the workflow
still commits and deploys successful reports, while the run remains failed for
inspection. Do not blindly rerun a failed paid job: an interrupted request may
have incurred cost without returning a saved report. Review the failed step first.
The run also saves a 14-day report artifact before committing; if a concurrent
desktop push prevents publication, recover those reports from the artifact rather
than paying to regenerate them.

`update_server.py` now creates `data/game_reports.json` only after schedule,
roster, logs, standings, and data-quality validation have succeeded. Reports are
keyed by canonical NBA game ID and served read-only at `/nba/game_reports`.
They are durable deployment artifacts, so Render sleep or ephemeral disk cannot
erase a published report. The iOS app caches the last successful copy locally.

The basic report builder remains deterministic preparation; the midnight CI
publisher enriches eligible games with AI analysis after validation. It writes
the same schema atomically and deploys the resulting `game_reports.json`. Reports
are never generated by expanding the Schedule UI, and provider credentials remain
outside the app.

