#!/usr/bin/env bash
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run this script as root (for example with sudo)" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
checkout_status="$(git -c safe.directory="${ROOT_DIR}" -C "${ROOT_DIR}" status --porcelain --untracked-files=normal)"
if [[ -n "${checkout_status}" ]]; then
  echo "Bootstrap requires a clean Git checkout of the version to deploy." >&2
  exit 1
fi

export APP_NAME="${APP_NAME:-job-bot}"
export APP_USER="${APP_USER:-jobbot}"
DEPLOY_USER="${DEPLOY_USER:-${APP_USER}}"
export APP_DIR="${APP_DIR:-/opt/job-bot/app}"
APP_PARENT="$(dirname "${APP_DIR}")"
ENV_DIR="${ENV_DIR:-/etc/job-bot}"
export ENV_FILE="${ENV_FILE:-${ENV_DIR}/job-bot.env}"
export BRANCH="${BRANCH:-main}"
export SERVICE_NAME="${APP_NAME}.service"
AUTO_UPDATE_SERVICE_NAME="${APP_NAME}-auto-update.service"
AUTO_UPDATE_TIMER_NAME="${APP_NAME}-auto-update.timer"
export LOCK_FILE="/run/${APP_NAME}-auto-update.lock"

checkout_branch="$(git -c safe.directory="${ROOT_DIR}" -C "${ROOT_DIR}" symbolic-ref --short HEAD)"
if [[ "${checkout_branch}" != "${BRANCH}" ]]; then
  echo "Checkout must be on ${BRANCH}." >&2
  exit 1
fi
if [[ "${ROOT_DIR}" != "${APP_DIR}" && -d "${APP_DIR}" && -n "$(ls -A "${APP_DIR}")" ]]; then
  echo "APP_DIR is not empty; run bootstrap from the installed checkout instead." >&2
  exit 1
fi
# Rerunning bootstrap must not replace dependencies under a running process.
if systemctl is-active --quiet "${SERVICE_NAME}"; then
  systemctl stop "${SERVICE_NAME}"
fi

apt-get update
apt-get install -y \
  ca-certificates \
  curl \
  git \
  python3 \
  python3-pip \
  python3-venv \
  rsync \
  sudo \
  ufw \
  util-linux

python3 - <<'PY'
import sys

if sys.version_info < (3, 11):
    raise SystemExit("python3.11+ is required")
PY

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi

docker compose version >/dev/null
systemctl enable --now docker

if ! getent group docker >/dev/null 2>&1; then
  groupadd docker
fi

if ! id -u "${APP_USER}" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "${APP_USER}"
fi

usermod -aG docker "${APP_USER}"

mkdir -p "${APP_PARENT}" "${APP_DIR}" "${ENV_DIR}"

if [[ "${ROOT_DIR}" != "${APP_DIR}" ]]; then
  rsync -az \
    --exclude ".env" \
    --exclude "*proxies*.txt" \
    --exclude "*.proxies" \
    --exclude ".claude" \
    --exclude ".venv" \
    --exclude ".pytest_cache" \
    --exclude "__pycache__" \
    --exclude "job_bot.db" \
    "${ROOT_DIR}/" "${APP_DIR}/"
fi

chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"

if [[ ! -f "${ENV_FILE}" ]]; then
  cp "${APP_DIR}/deploy/prod.env.example" "${ENV_FILE}"
fi

chown root:"${APP_USER}" "${ENV_FILE}"
chmod 640 "${ENV_FILE}"

ln -sfn "${ENV_FILE}" "${APP_DIR}/.env"

python3 "${APP_DIR}/deploy/render_units.py"

runuser -u "${APP_USER}" -- python3 -m venv "${APP_DIR}/.venv"
runuser -u "${APP_USER}" -- "${APP_DIR}/.venv/bin/python" -m pip install -r "${APP_DIR}/requirements.txt"
runuser -u "${APP_USER}" -- "${APP_DIR}/.venv/bin/python" -m pip install --no-deps -e "${APP_DIR}"

cat >"/etc/sudoers.d/${DEPLOY_USER}-${APP_NAME}" <<EOF
${DEPLOY_USER} ALL=(root) NOPASSWD: /usr/bin/systemctl daemon-reload, /usr/bin/systemctl enable --now ${SERVICE_NAME}, /usr/bin/systemctl enable --now ${AUTO_UPDATE_TIMER_NAME}, /usr/bin/systemctl restart ${SERVICE_NAME}, /usr/bin/systemctl start ${AUTO_UPDATE_SERVICE_NAME}, /usr/bin/systemctl restart ${AUTO_UPDATE_TIMER_NAME}, /usr/bin/systemctl start ${AUTO_UPDATE_TIMER_NAME}, /usr/bin/journalctl -u ${SERVICE_NAME}, /usr/bin/journalctl -u ${SERVICE_NAME} -n 100 --no-pager, /usr/bin/journalctl -u ${AUTO_UPDATE_SERVICE_NAME}, /usr/bin/journalctl -u ${AUTO_UPDATE_SERVICE_NAME} -n 50 --no-pager, /usr/bin/journalctl -u ${AUTO_UPDATE_TIMER_NAME}
EOF
chmod 440 "/etc/sudoers.d/${DEPLOY_USER}-${APP_NAME}"

systemctl daemon-reload
# Install only. Do not enable a production bot/timer before credentials are configured.
visudo -cf "/etc/sudoers.d/${DEPLOY_USER}-${APP_NAME}"

cat <<EOF

single-vps bootstrap complete

- app user: ${APP_USER}
- deploy user: ${DEPLOY_USER}
- app directory: ${APP_DIR}
- env file: ${ENV_FILE}
- service: ${SERVICE_NAME}
- auto-update timer: ${AUTO_UPDATE_TIMER_NAME}

next steps:
1. edit the production env file at ${ENV_FILE}
2. if the repo is private, add a read-only deploy key or clone with a credential the server can reuse for git fetch
3. start the bot and confirm it is healthy with:
   sudo systemctl enable --now ${SERVICE_NAME}
   sudo systemctl status ${SERVICE_NAME}
   sudo journalctl -u ${SERVICE_NAME} -n 100 --no-pager
4. start the auto-update timer when you are ready:
   sudo systemctl enable --now ${AUTO_UPDATE_TIMER_NAME}
5. if you want GitHub Actions deploys, add the secrets documented in deploy/single-vps.md
EOF
