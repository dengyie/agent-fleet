#!/usr/bin/env bash
# AgentFleet v6 Shadow Instance Cutover SOP
# Repeatable, side-by-side migration & atomic Nginx cutover from v5 (:8790) to v6 (:8791).
set -euo pipefail

V6_STAGE_DIR="${V6_STAGE_DIR:-/opt/agent-fleet-v6}"
V6_BIN="${V6_BIN:-${V6_STAGE_DIR}/bin/fleet-hub}"
V6_CONFIG="${V6_CONFIG:-${V6_STAGE_DIR}/config.yaml}"
V6_WEB_DIR="${V6_WEB_DIR:-${V6_STAGE_DIR}/web/dist}"
V6_DATA_DIR="${V6_DATA_DIR:-${V6_STAGE_DIR}/data}"
V6_SERVICE_NAME="${V6_SERVICE_NAME:-fleet-hub-v6.service}"
V6_SERVICE_PATH="${V6_SERVICE_PATH:-/etc/systemd/system/${V6_SERVICE_NAME}}"
V6_LISTEN_ADDR="${V6_LISTEN_ADDR:-127.0.0.1:8791}"
V6_BASE_URL="http://${V6_LISTEN_ADDR}"

V5_DB_PATH="${V5_DB_PATH:-/opt/agent-fleet/data/fleet.db}"
V5_DIR="${V5_DIR:-$(dirname "${V5_DB_PATH}")}"
V5_PORT="${V5_PORT:-8790}"
V6_PORT="${V6_PORT:-8791}"

NGINX_CONF="${NGINX_CONF:-/etc/nginx/sites-available/agent-fleet.conf}"
NGINX_BACKUP_DIR="${NGINX_BACKUP_DIR:-/var/backups/agent-fleet}"
NGINX_BACKUP_FILE="${NGINX_BACKUP_FILE:-${NGINX_BACKUP_DIR}/nginx.conf.pre-v6.bak}"

SRC_BIN="${SRC_BIN:-}"
SRC_WEB_DIR="${SRC_WEB_DIR:-}"
SRC_SERVICE_TEMPLATE="${SRC_SERVICE_TEMPLATE:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fleet-hub.service}"
MAX_RSS_KB="${MAX_RSS_KB:-524288}" # 512 MiB budget

log() {
    printf '[shadow-cutover] %s\n' "$*"
}

die() {
    printf '[shadow-cutover] ERROR: %s\n' "$*" >&2
    exit 1
}

require_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

require_cmd curl
require_cmd nginx
require_cmd systemctl
require_cmd install

log "Step 1/6: Staging ${V6_STAGE_DIR}"
install -d -m 0755 "${V6_STAGE_DIR}" "${V6_STAGE_DIR}/bin" "${V6_DATA_DIR}" "${V6_DATA_DIR}/releases" "${V6_DATA_DIR}/artifacts" "${V6_STAGE_DIR}/web"

if [[ -n "${SRC_BIN}" ]]; then
    install -m 0755 "${SRC_BIN}" "${V6_BIN}"
fi
[[ -x "${V6_BIN}" ]] || die "v6 binary not found or not executable at ${V6_BIN} (set SRC_BIN=/path/to/fleet-hub or pre-stage it)"

if [[ -n "${SRC_WEB_DIR}" ]]; then
    rm -rf "${V6_WEB_DIR}"
    mkdir -p "${V6_WEB_DIR}"
    cp -a "${SRC_WEB_DIR}/." "${V6_WEB_DIR}/"
fi
[[ -f "${V6_WEB_DIR}/index.html" ]] || die "Frontend bundle missing at ${V6_WEB_DIR}/index.html (set SRC_WEB_DIR=/path/to/web/dist or pre-stage it)"
[[ -f "${V6_CONFIG}" ]] || die "Hub config missing at ${V6_CONFIG}"

log "Step 2/6: Running v5 -> v6 migration dry-run then live import (v5_dir=${V5_DIR})"
[[ -d "${V5_DIR}" ]] || die "v5 directory not found at ${V5_DIR}"
"${V6_BIN}" --config "${V6_CONFIG}" migrate-v5 --v5-dir "${V5_DIR}" --dry-run
"${V6_BIN}" --config "${V6_CONFIG}" migrate-v5 --v5-dir "${V5_DIR}"

log "Step 3/6: Deploying ${V6_SERVICE_NAME} on ${V6_LISTEN_ADDR}"
if [[ -f "${SRC_SERVICE_TEMPLATE}" ]]; then
    tmp_unit="$(mktemp)"
    sed \
        -e "s|WorkingDirectory=.*|WorkingDirectory=${V6_STAGE_DIR}|" \
        -e "s|ExecStart=.*|ExecStart=${V6_BIN} serve --config ${V6_CONFIG} --listen ${V6_LISTEN_ADDR}|" \
        -e "s|ReadWritePaths=.*|ReadWritePaths=${V6_DATA_DIR}|" \
        "${SRC_SERVICE_TEMPLATE}" > "${tmp_unit}"
    install -m 0644 "${tmp_unit}" "${V6_SERVICE_PATH}"
    rm -f "${tmp_unit}"
else
    die "Service template not found at ${SRC_SERVICE_TEMPLATE}"
fi

systemctl daemon-reload
systemctl enable "${V6_SERVICE_NAME}" >/dev/null
systemctl restart "${V6_SERVICE_NAME}"

log "Step 4/6: Verifying /healthz, SPA /, and RSS memory footprint on ${V6_BASE_URL}"
healthy=0
for _ in $(seq 1 30); do
    if curl -fsS "${V6_BASE_URL}/healthz" >/dev/null 2>&1; then
        healthy=1
        break
    fi
    sleep 1
done
[[ "${healthy}" -eq 1 ]] || die "${V6_SERVICE_NAME} failed /healthz check on ${V6_BASE_URL}/healthz"

health_json="$(curl -fsS "${V6_BASE_URL}/healthz")"
log "Healthz response: ${health_json}"

spa_html="$(curl -fsS "${V6_BASE_URL}/")"
if ! grep -qiE '<!doctype html|<html' <<< "${spa_html}"; then
    die "SPA check failed: ${V6_BASE_URL}/ did not return HTML"
fi
log "SPA / check passed"

main_pid="$(systemctl show -p MainPID --value "${V6_SERVICE_NAME}")"
[[ -n "${main_pid}" && "${main_pid}" != "0" ]] || die "Could not determine MainPID for ${V6_SERVICE_NAME}"
rss_kb="$(ps -o rss= -p "${main_pid}" | tr -d '[:space:]')"
[[ -n "${rss_kb}" ]] || die "Could not read RSS for PID ${main_pid}"
log "Process RSS: ${rss_kb} KiB (limit ${MAX_RSS_KB} KiB)"
if (( rss_kb > MAX_RSS_KB )); then
    die "Process RSS ${rss_kb} KiB exceeds ${MAX_RSS_KB} KiB budget"
fi

log "Step 5/6: Backing up Nginx config ${NGINX_CONF} -> ${NGINX_BACKUP_FILE}"
[[ -f "${NGINX_CONF}" ]] || die "Nginx config not found at ${NGINX_CONF}"
install -d -m 0755 "${NGINX_BACKUP_DIR}"
cp -a "${NGINX_CONF}" "${NGINX_BACKUP_FILE}"

log "Step 6/6: Atomically switching Nginx upstream :${V5_PORT} -> :${V6_PORT}"
tmp_nginx="$(mktemp "${NGINX_CONF}.tmp.XXXXXX")"
restore_on_err() {
    rm -f "${tmp_nginx}"
    cp -a "${NGINX_BACKUP_FILE}" "${NGINX_CONF}"
    nginx -t >/dev/null 2>&1 && systemctl reload nginx >/dev/null 2>&1 || true
}
trap restore_on_err ERR

sed -E "s/127\.0\.0\.1:${V5_PORT}([^0-9]|$)/127.0.0.1:${V6_PORT}\1/g" "${NGINX_CONF}" > "${tmp_nginx}"
chmod 0644 "${tmp_nginx}"
mv -f "${tmp_nginx}" "${NGINX_CONF}"

nginx -t
systemctl reload nginx
trap - ERR

log "Cutover complete! Nginx is now routing traffic to ${V6_LISTEN_ADDR}."
log "To rollback immediately if needed, run: $(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/rollback.sh"
