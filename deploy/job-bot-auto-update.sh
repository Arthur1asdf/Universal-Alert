#!/usr/bin/env bash
set -euo pipefail

# Parse the whole operation before Git can replace this script on disk.
main() {

  export APP_NAME="${APP_NAME:-job-bot}"
  export APP_DIR="${APP_DIR:-/opt/job-bot/app}"
  export APP_USER="${APP_USER:-jobbot}"
  export ENV_FILE="${ENV_FILE:-/etc/job-bot/job-bot.env}"
  export BRANCH="${BRANCH:-main}"
  export SERVICE_NAME="${SERVICE_NAME:-${APP_NAME}.service}"
  export LOCK_FILE="${LOCK_FILE:-/run/${APP_NAME}-auto-update.lock}"
  READY_TIMEOUT_SECONDS="${READY_TIMEOUT_SECONDS:-120}"

  if [[ "$(id -u)" -ne 0 ]]; then
    echo "Run the updater as root through its systemd unit." >&2
    exit 1
  fi
  exec 9>"${LOCK_FILE}"
  flock -n 9 || { echo "A deployment is already in progress." >&2; exit 1; }

  run_as_app_user() {
    sudo -H -u "${APP_USER}" -- "$@"
  }
  app_git() {
    run_as_app_user git -C "${APP_DIR}" "$@"
  }
  wait_for_runtime() {
    local deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
    local invocation
    while (( SECONDS < deadline )); do
      invocation="$(systemctl show "${SERVICE_NAME}" --property=InvocationID --value)"
      if [[ -n "${invocation}" ]] && systemctl is-active --quiet "${SERVICE_NAME}" &&
         journalctl -u "${SERVICE_NAME}" "_SYSTEMD_INVOCATION_ID=${invocation}" --no-pager -o cat |
           grep 'feed_run_started' >/dev/null; then
        return 0
      fi
      sleep 2
    done
    echo "Bot did not start polling within ${READY_TIMEOUT_SECONDS}s; inspect journalctl -u ${SERVICE_NAME}." >&2
    return 1
  }

  app_git rev-parse --is-inside-work-tree >/dev/null
  checkout_status="$(app_git status --porcelain --untracked-files=normal)"
  if [[ -n "${checkout_status}" ]]; then
    echo "Working tree is dirty (including untracked files); refusing to deploy." >&2
    exit 1
  fi
  checkout_branch="$(app_git symbolic-ref --short HEAD)"
  if [[ "${checkout_branch}" != "${BRANCH}" ]]; then
    echo "Checkout must be on ${BRANCH}; refusing to deploy another branch." >&2
    exit 1
  fi
  app_git fetch origin "refs/heads/${BRANCH}"
  current_commit="$(app_git rev-parse HEAD)"
  remote_commit="$(app_git rev-parse FETCH_HEAD)"
  app_git merge-base --is-ancestor "${current_commit}" "${remote_commit}"
  if [[ "${current_commit}" == "${remote_commit}" ]] && systemctl is-active --quiet "${SERVICE_NAME}"; then
    wait_for_runtime
    echo "Already running ${current_commit}."
    exit 0
  fi

  # Stop before changing imports or dependencies. Installation failures stay stopped;
  # never roll code back automatically after a schema migration.
  systemctl stop "${SERVICE_NAME}"
  trap 'echo "Deployment failed; inspect the update and bot journals before retrying." >&2' ERR
  app_git -c core.hooksPath=/dev/null merge --ff-only "${remote_commit}"
  run_as_app_user python3 -m venv "${APP_DIR}/.venv"
  run_as_app_user "${APP_DIR}/.venv/bin/python" -m pip install -r "${APP_DIR}/requirements.txt"
  run_as_app_user "${APP_DIR}/.venv/bin/python" -m pip install --no-deps -e "${APP_DIR}"
  python3 "${APP_DIR}/deploy/render_units.py"
  systemctl daemon-reload
  # A newly installed inactive unit may not be loaded yet. reset-failed rejects
  # that state; only clear an actual failure before starting the service.
  if systemctl is-failed --quiet "${SERVICE_NAME}"; then
    systemctl reset-failed "${SERVICE_NAME}"
  fi
  systemctl start "${SERVICE_NAME}"
  wait_for_runtime
  trap - ERR
  echo "Deployed ${remote_commit}; Discord connected and core polling started."
  exit 0
}
main "$@"
