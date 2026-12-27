#!/usr/bin/env bash
# Deploy on the server checkout: update main, rebuild the image while the bot
# keeps running, wait until no translation job is running, then swap the
# container.
#   scripts/deploy.sh          manual deploy of origin/main
#   scripts/deploy.sh --auto   timer run (deploy/thesis-deploy.timer): deploy
#                              origin/main whose CI push run passed, unless that
#                              revision is recorded as deployed and its bot runs
#
# Wrapped in main() so bash parses the whole file before git rewrites it.
set -euo pipefail

# A job runs up to 4 hours (JOB_TIMEOUT_SECONDS) and more may be queued.
WAIT_SECONDS="${DEPLOY_WAIT_SECONDS:-18000}"
POLL_SECONDS=60

bot_running() {
  # These functions run in conditionals, where errexit does not apply.
  local container
  container=$(docker compose ps -q --status running thesis-bot) || exit 1
  [ -n "$container" ]
}

legacy_running_id() {
  docker ps -q --filter 'name=^/thesis-bot$' --filter status=running
}

legacy_jobs() {
  # Before /jobs, the bot ran as PID 1 and spawned Claude and the verifier
  # directly. Inspect parent IDs only, never command lines or environments.
  docker exec "$1" sh -c '
    if [ -e /jobs ]; then exec ls -A /jobs; fi
    [ -r /proc/1/status ] || exit 1
    for status in /proc/[0-9]*/status; do
      while read -r key value; do
        case "$key" in
          State:) case "$value" in Z*) continue 2 ;; esac ;;
          PPid:)
            if [ "$value" = 1 ]; then echo busy; exit 0; fi
            continue 2 ;;
        esac
      done < "$status"
      # The process may have exited since glob expansion. An existing
      # status without a readable state or parent is a failed probe.
      [ ! -e "$status" ] || exit 1
    done
  '
}

job_running() {
  # The bot gives each running job /jobs/<id> and removes it when the job ends;
  # queued jobs start right after, so an empty /jobs means an idle bot.
  # Compose cannot see the pre-Compose container we also remove below.
  local legacy jobs
  legacy=$(legacy_running_id) || exit 1
  if [ -n "$legacy" ]; then
    if jobs=$(legacy_jobs "$legacy"); then
      if [ -n "$jobs" ]; then return 0; fi
    else
      legacy=$(legacy_running_id) || exit 1
      [ -z "$legacy" ] || exit 1
    fi
  fi

  bot_running || return 1
  if ! jobs=$(docker compose exec -T thesis-bot ls -A /jobs); then
    # A crash between ps and exec leaves no job to protect.
    bot_running || return 1
    exit 1
  fi
  [ -n "$jobs" ]
}

ci_passed() {
  local conclusion
  conclusion=$(gh run list --commit "$1" --workflow ci.yml --event push \
    --json conclusion --jq '.[0].conclusion // ""')
  [ "$conclusion" = success ]
}

main() {
  cd "$(dirname "$0")/.."
  local auto=false
  [ "${1:-}" = --auto ] && auto=true

  # Serialize manual and timer runs through the revision write.
  exec 9<.
  flock -n -E 75 9 || {
    local status=$?
    if [ "$status" -eq 75 ]; then
      echo "다른 배포가 진행 중입니다." >&2
      if $auto; then exit 0; fi
    fi
    exit "$status"
  }

  # Keep the lock in this shell only. Hooks and other descendants may
  # outlive the deploy, so run the entire locked section with fd 9 closed.
  deploy "$auto" 9<&-
}

deploy() {
  local auto=$1
  # Never deploy over local changes or from another branch.
  test -f .env || { echo ".env 파일이 없습니다." >&2; exit 1; }
  test "$(git branch --show-current)" = main || { echo "main 브랜치가 아닙니다." >&2; exit 1; }
  local changes
  changes=$(git status --porcelain)
  test -z "$changes" || { echo "커밋되지 않은 변경이 있습니다." >&2; exit 1; }

  git fetch --quiet origin main
  local target deployed
  target=$(git rev-parse origin/main)
  # Written only after the new bot is up: a failed build, wait or start leaves
  # the old value, so the next timer run retries the same commit.
  deployed=$(git rev-parse --git-path thesis-deployed-revision)
  if $auto; then
    # Each case below exits 0; the next timer run tries again.
    if [ "$target" = "$(cat "$deployed" 2>/dev/null)" ] && bot_running; then
      exit 0
    fi
    if ! ci_passed "$target"; then
      echo "CI가 아직 통과하지 않아 배포를 미룹니다: ${target:0:7}"
      exit 0
    fi
  fi
  git merge --ff-only "$target"
  # A local branch ahead of the target also satisfies --ff-only.
  if [ "$(git rev-parse HEAD)" != "$target" ]; then
    echo "로컬 main이 배포 대상과 달라 배포를 중단합니다." >&2
    exit 1
  fi

  # The target may repair a broken Compose file in the previous checkout.
  if $auto && job_running; then
    echo "번역 작업이 진행 중이라 배포를 미룹니다: ${target:0:7}"
    exit 0
  fi

  # Compose bind-mounts glossary.json; a missing source would be created as a directory.
  # Jobs read it as their own UID: readable by all, writable only by its owner.
  test -f glossary.json || echo '[]' > glossary.json
  chmod 0644 glossary.json

  # The running bot keeps serving while the new image builds.
  docker compose build

  # A restart drops the running job, the in-memory queue, and outputs/.
  local waited=0 delay
  while job_running; do
    if [ "$waited" -ge "$WAIT_SECONDS" ]; then
      echo "번역 작업 대기 시간 ${WAIT_SECONDS}초가 지나 배포를 미룹니다." >&2
      exit 1
    fi
    echo "번역 작업이 진행 중이라 기다립니다 ($((waited / 60))분 경과)."
    delay=$((WAIT_SECONDS - waited))
    if [ "$delay" -gt "$POLL_SECONDS" ]; then delay=$POLL_SECONDS; fi
    sleep "$delay"
    waited=$((waited + delay))
  done

  # Only one bot may poll the token: also remove the pre-Compose `docker run` container.
  local legacy
  legacy=$(docker ps -aq --filter 'name=^/thesis-bot$')
  if [ -n "$legacy" ]; then
    docker rm -f "$legacy"
  fi
  docker compose up -d --no-build
  docker compose ps
  bot_running || { echo "봇 컨테이너가 실행되지 않았습니다." >&2; exit 1; }
  echo "$target" > "$deployed"
  echo "배포 완료: $(git rev-parse --short HEAD). 로그: docker compose logs -f thesis-bot"
}

main "$@"
