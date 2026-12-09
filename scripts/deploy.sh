#!/usr/bin/env bash
# Deploy on the server checkout: update main, rebuild the image while the bot
# keeps running, wait until no translation job is running, then swap the
# container. Manual: scripts/deploy.sh   CI: scripts/deploy.sh <commit-sha>
#
# Wrapped in main() so bash parses the whole file before git rewrites it.
set -euo pipefail

# A job runs up to 4 hours (JOB_TIMEOUT_SECONDS) and more may be queued.
WAIT_SECONDS="${DEPLOY_WAIT_SECONDS:-18000}"
POLL_SECONDS=60

job_running() {
  # The bot gives each running job /jobs/<id> and removes it when the job ends;
  # queued jobs start right after, so an empty /jobs means an idle bot.
  [ -n "$(docker compose ps -q --status running thesis-bot)" ] || return 1
  [ -n "$(docker compose exec -T thesis-bot ls -A /jobs)" ]
}

main() {
  cd "$(dirname "$0")/.."
  local sha="${1:-}"

  # Never deploy over local changes or from another branch.
  test -f .env || { echo ".env 파일이 없습니다." >&2; exit 1; }
  test "$(git branch --show-current)" = main || { echo "main 브랜치가 아닙니다." >&2; exit 1; }
  test -z "$(git status --porcelain)" || { echo "커밋되지 않은 변경이 있습니다." >&2; exit 1; }

  git fetch origin main
  if [ -n "$sha" ]; then
    # An older CI run must not roll back a newer deployment.
    if [ "$(git rev-parse origin/main)" != "$sha" ]; then
      echo "더 새로운 커밋이 있어 이 배포를 건너뜁니다: $sha"
      exit 0
    fi
    git merge --ff-only "$sha"
  else
    git merge --ff-only origin/main
  fi

  # Compose bind-mounts glossary.json; a missing source would be created as a directory.
  # Jobs read it as their own UID: readable by all, writable only by its owner.
  test -f glossary.json || echo '[]' > glossary.json
  chmod 0644 glossary.json

  # The running bot keeps serving while the new image builds.
  docker compose build

  # A restart drops the running job, the in-memory queue, and outputs/.
  local waited=0
  while job_running; do
    if [ "$waited" -ge "$WAIT_SECONDS" ]; then
      echo "번역 작업이 $((WAIT_SECONDS / 60))분 넘게 이어져 배포를 미룹니다." >&2
      exit 1
    fi
    echo "번역 작업이 진행 중이라 기다립니다 ($((waited / 60))분 경과)."
    sleep "$POLL_SECONDS"
    waited=$((waited + POLL_SECONDS))
  done

  # Only one bot may poll the token: also remove the pre-Compose `docker run` container.
  docker rm -f thesis-bot 2>/dev/null || true
  docker compose up -d --no-build --force-recreate
  docker compose ps
  echo "배포 완료: $(git rev-parse --short HEAD). 로그: docker compose logs -f thesis-bot"
}

main "$@"
