#!/usr/bin/env bash
# Runs on the server; deploy_coordinator.ps1 sends it there. Usage: <check|deploy|rollback> <folder> <min seeders>
set -euo pipefail
action=$1 folder=${2/#\~/$HOME} min_seeders=${3:-0}
cd "$folder"
compose=(docker compose -f docker-compose.local.yml)
docker info >/dev/null 2>&1 || compose=(sudo "${compose[@]}")
state=.git/computetorrent-previous-commit

healthy() {
    local url name=$1 attempt
    for attempt in $(seq 1 45); do
        if answer=$(curl -fsS -m 5 "$2" 2>/dev/null); then echo "OK    $name"; return 0; fi
        sleep 2
    done
    echo "FAIL  $name ($2)"
    return 1
}

check() {
    local failed=0 body
    healthy 'coordinator :8001' http://127.0.0.1:8001/api/health || failed=1
    healthy 'portal :3000' http://127.0.0.1:3000/login || failed=1
    healthy 'website :3001' http://127.0.0.1:3001/login || failed=1
    healthy 'admin :3002' http://127.0.0.1:3002/api/health || failed=1
    body=$(curl -fsS -m 5 http://127.0.0.1:8001/api/health 2>/dev/null || echo '{}')
    grep -q '"database": *true' <<<"$body" && echo 'OK    database' || { echo 'FAIL  database'; failed=1; }
    # Providers need a moment to reconnect after a restart.
    local seeders=0 attempt
    for attempt in $(seq 1 30); do
        seeders=$(curl -fsS -m 5 http://127.0.0.1:8001/api/health 2>/dev/null | sed -n 's/.*"seeders_online": *\([0-9]*\).*/\1/p')
        [ "${seeders:-0}" -ge "$min_seeders" ] && break
        sleep 3
    done
    if [ "${seeders:-0}" -ge "$min_seeders" ]; then echo "OK    ${seeders:-0} provider(s) online"; else echo "FAIL  ${seeders:-0} provider(s) online, expected $min_seeders"; failed=1; fi
    # A forged Host header must not open a protected route.
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 5 -H 'Host: x/api/health?' http://127.0.0.1:8001/api/distributed/jobs)" != 200 ] \
        && echo 'OK    sign-in is enforced' || { echo 'FAIL  protected routes are open'; failed=1; }
    return $failed
}

# The services whose files differ between two commits.
changed_services() {
    local files; files=$(git diff --name-only "$1" "$2")
    if grep -q '^docker-compose.local.yml$' <<<"$files"; then
        echo orchestrator swarm petals portal website admin-dashboard; return
    fi
    grep -qE '^(orchestrator|04-task-slicer-scheduler|05-allocator-churn|06-verification-engine)/' <<<"$files" && echo orchestrator
    grep -q '^07-network-layer/' <<<"$files" && echo swarm
    grep -q '^08-provider-node/06-petals-runtime/' <<<"$files" && echo petals
    grep -q '^01-submitter-portal/' <<<"$files" && echo portal
    grep -q '^Website/' <<<"$files" && echo website
    grep -q '^admin-dashboard/' <<<"$files" && echo admin-dashboard
    true
}

move_to() {
    local from to=$1 services
    # "|| return 1" everywhere: inside an if, bash ignores set -e.
    from=$(git rev-parse HEAD)
    services=$(changed_services "$from" "$to")
    git checkout -q -B main "$to" || return 1
    echo "now at $(git log -1 --format='%h %s')"
    if [ -n "$services" ]; then
        echo "rebuilding:" $services
        # Build first: the old containers keep running until the new images exist.
        "${compose[@]}" build $services || return 1
    fi
    "${compose[@]}" up -d --remove-orphans || return 1
}

case $action in
check) check ;;
deploy)
    if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
        echo 'Files were edited on the server. Save or undo these first:'; git status --short --untracked-files=no; exit 1
    fi
    git fetch -q origin main
    old=$(git rev-parse HEAD) new=$(git rev-parse origin/main)
    if [ "$old" = "$new" ]; then echo 'Already at the newest commit.'; check; exit; fi
    git merge-base --is-ancestor "$old" "$new" || { echo 'The server has commits that origin/main lacks.'; exit 1; }
    echo "$old" > "$state"
    if move_to "$new" && check; then echo 'Deployed.'; exit 0; fi
    echo 'The new version failed. Going back.'
    move_to "$old" && check && echo 'The old version runs again.'
    exit 1 ;;
rollback)
    [ -s "$state" ] || { echo 'No earlier deployment is recorded.'; exit 1; }
    old=$(git rev-parse HEAD) target=$(cat "$state")
    [ "$old" != "$target" ] || { echo 'Already at that commit.'; check; exit; }
    move_to "$target"
    echo "$old" > "$state"  # A second rollback returns to where this one started.
    check ;;
*) echo "Unknown action $action"; exit 2 ;;
esac
