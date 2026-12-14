#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
REPO_DIR="${SCRIPT_DIR:h}"

STAGE="starting"
finish() {
    local result=$?
    if (( result != 0 )); then
        print -u2 ""
        print -u2 "NBA updater stopped while $STAGE (exit code $result)."
        print -u2 "The error above explains the failure. No automatic retry was made."
    fi
    if [[ -t 0 ]]; then
        print ""
        read -k1 "?Press any key to close." || true
    fi
    return $result
}
trap finish EXIT

cd "$REPO_DIR"
STAGE="synchronizing published reports"
print "Checking for server reports and updater changes before collecting data."
git fetch origin main
git merge --ff-only origin/main
STAGE="refreshing NBA feeds"
print "Refreshing NBA feeds. Historical game downloads can take a few minutes."
python3 -u "$SCRIPT_DIR/update_server.py"

STAGE="staging refreshed files"
git add server "Shattered Backboard NBA Stats/StarterLogs.json"

if git diff --cached --quiet -- server "Shattered Backboard NBA Stats/StarterLogs.json"; then
    echo ""
    echo "NBA feeds are already current. Nothing to publish."
else
    STAMP="$(date '+%Y-%m-%d %H:%M %Z')"
    STAGE="committing refreshed files"
    git commit --only -m "Update NBA server feeds ($STAMP)" -- server "Shattered Backboard NBA Stats/StarterLogs.json"
    STAGE="pushing to GitHub"
    git push origin main
    echo ""
    echo "Updated NBA feeds and the app's offline archive were pushed to GitHub."
    echo "Render will deploy them automatically."
    echo "NBA data-update reports will research eligible games on Render and publish the top five numerical plays."
fi

