#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SERVICE_NAME="${SERVICE_NAME:-web}"
DB_PATH="${DB_PATH:-/data/db.sqlite3}"
BACKUP_DB="${BACKUP_DB:-1}"
BACKUP_DIR="${BACKUP_DIR:-$REPO_ROOT/backups}"
LOG_TAIL_LINES="${LOG_TAIL_LINES:-50}"
CONTAINER_NAME="${CONTAINER_NAME:-}"

require_command() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "Missing required command: $1" >&2
        exit 1
    fi
}

resolve_container_name() {
    if [[ -n "$CONTAINER_NAME" ]]; then
        echo "$CONTAINER_NAME"
        return
    fi

    docker compose config 2>/dev/null | awk -v service="$SERVICE_NAME" '
        /^services:/ {
            in_services = 1
            next
        }
        in_services && match($0, /^[[:space:]]{2}[^[:space:]].*:$/) {
            current = $1
            sub(":", "", current)
            in_target = (current == service)
        }
        in_target && $1 == "container_name:" {
            print $2
            exit
        }
    '
}

remove_conflicting_container() {
    local container_name=$1
    local existing_id

    if [[ -z "$container_name" ]]; then
        return
    fi

    existing_id="$(docker ps -aq --filter "name=^/${container_name}$")"
    if [[ -z "$existing_id" ]]; then
        return
    fi

    echo "Removing leftover container '$container_name' to avoid name conflicts..."
    docker rm -f "$existing_id"
}

on_error() {
    local exit_code=$?

    echo "Redeploy failed. Recent logs for '$SERVICE_NAME':" >&2
    (
        cd "$REPO_ROOT"
        docker compose logs --tail "$LOG_TAIL_LINES" "$SERVICE_NAME"
    ) >&2 || true

    exit "$exit_code"
}

trap on_error ERR

require_command docker

if ! docker compose version >/dev/null 2>&1; then
    echo "Docker Compose plugin is required but not available." >&2
    exit 1
fi

cd "$REPO_ROOT"

if [[ "$BACKUP_DB" == "1" && -f "$DB_PATH" ]]; then
    mkdir -p "$BACKUP_DIR"
    backup_file="$BACKUP_DIR/db-$(date +%Y%m%d-%H%M%S).sqlite3"
    cp "$DB_PATH" "$backup_file"
    echo "Backed up SQLite database to $backup_file"
elif [[ "$BACKUP_DB" == "1" ]]; then
    echo "No SQLite database found at $DB_PATH; skipping backup."
fi

resolved_container_name="$(resolve_container_name)"

echo "Stopping current Docker Compose services..."
docker compose down --remove-orphans

remove_conflicting_container "$resolved_container_name"

echo "Rebuilding and restarting Docker Compose services..."
docker compose up --build -d --force-recreate

echo "Current Docker Compose status:"
docker compose ps

container_id="$(docker compose ps -q "$SERVICE_NAME")"
if [[ -z "$container_id" ]]; then
    echo "Service '$SERVICE_NAME' is not running after redeploy." >&2
    exit 1
fi

container_status="$(docker inspect -f '{{.State.Status}}' "$container_id")"
if [[ "$container_status" != "running" ]]; then
    echo "Service '$SERVICE_NAME' is in status '$container_status'." >&2
    exit 1
fi

echo "Redeploy finished successfully."