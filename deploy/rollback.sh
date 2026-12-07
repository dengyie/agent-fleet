#!/usr/bin/env bash
# AgentFleet v6 Instant Rollback Script
# Restores backed-up Nginx config (:8791 -> :8790), reloads Nginx, and verifies :8790 health.
set -euo pipefail

NGINX_CONF="${NGINX_CONF:-/etc/nginx/sites-available/agent-fleet.conf}"
NGINX_BACKUP_FILE="${NGINX_BACKUP_FILE:-/var/backups/agent-fleet/nginx.conf.pre-v6.bak}"
V5_PORT="${V5_PORT:-8790}"
V6_PORT="${V6_PORT:-8791}"
V5_HEALTH_URL="${V5_HEALTH_URL:-http://127.0.0.1:${V5_PORT}/healthz}"
V6_SERVICE_NAME="${V6_SERVICE_NAME:-fleet-hub-v6.service}"
STOP_V6="${STOP_V6:-false}"

if [[ "${1:-}" == "--stop-v6" ]]; then
    STOP_V6="true"
fi

log() {
    printf '[rollback] %s\n' "$*"
}

die() {
    printf '[rollback] ERROR: %s\n' "$*" >&2
    exit 1
}

command -v curl >/dev/null 2>&1 || die "Required command not found: curl"
command -v nginx >/dev/null 2>&1 || die "Required command not found: nginx"
command -v systemctl >/dev/null 2>&1 || die "Required command not found: systemctl"

[[ -f "${NGINX_CONF}" ]] || die "Nginx config not found at ${NGINX_CONF}"

log "Verifying v5 upstream health at ${V5_HEALTH_URL} before switching Nginx"
curl -fsS "${V5_HEALTH_URL}" >/dev/null || die "Legacy upstream ${V5_HEALTH_URL} is not healthy; aborting rollback"

tmp_nginx="$(mktemp "${NGINX_CONF}.rollback.XXXXXX")"
cleanup() {
    rm -f "${tmp_nginx}"
}
trap cleanup EXIT

if [[ -f "${NGINX_BACKUP_FILE}" ]]; then
    log "Restoring backed-up Nginx config from ${NGINX_BACKUP_FILE}"
    cp -a "${NGINX_BACKUP_FILE}" "${tmp_nginx}"
else
    log "Backup ${NGINX_BACKUP_FILE} not found; rewriting :${V6_PORT} -> :${V5_PORT} in ${NGINX_CONF}"
    sed -E "s/127\.0\.0\.1:${V6_PORT}([^0-9]|$)/127.0.0.1:${V5_PORT}\1/g" "${NGINX_CONF}" > "${tmp_nginx}"
fi

chmod 0644 "${tmp_nginx}"
mv -f "${tmp_nginx}" "${NGINX_CONF}"
trap - EXIT

log "Validating and reloading Nginx"
nginx -t
systemctl reload nginx

log "Re-verifying ${V5_HEALTH_URL} after reload"
curl -fsS "${V5_HEALTH_URL}" >/dev/null || die "Health check failed on ${V5_HEALTH_URL} after Nginx reload"

if [[ "${STOP_V6}" == "true" ]]; then
    log "Stopping ${V6_SERVICE_NAME} (--stop-v6)"
    systemctl stop "${V6_SERVICE_NAME}" || true
fi

log "Rollback complete! Traffic restored to :${V5_PORT}."
