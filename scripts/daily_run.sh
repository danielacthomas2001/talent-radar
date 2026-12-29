#!/bin/bash
# What launchd runs every morning: get Docker, the database and the network ready, then run the
# pipeline. Without a database there is no digest, so this logs the reason and exits with 1.
set -u
cd "$(dirname "$0")/.." || exit 1

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') daily_run: $*"; }

# wait_for <tries> <command...>: try every 5 seconds.
wait_for() {
	local tries=$1
	shift
	for ((i = 1; i <= tries; i++)); do
		"$@" >/dev/null 2>&1 && return 0
		((i < tries)) && sleep 5
	done
	return 1
}

log "starting"

if ! docker info >/dev/null 2>&1; then
	log "starting Docker Desktop"
	open -g -a Docker
	if ! wait_for 36 docker info; then
		log "FAILED: Docker didn't start, so there is no digest today"
		exit 1
	fi
fi

if ! docker compose up -d --wait; then
	log "FAILED: the database didn't start, so there is no digest today"
	exit 1
fi

# Wi-Fi can take a moment after waking. If it never comes back, the run reports it.
wait_for 12 curl --silent --max-time 5 https://boards-api.greenhouse.io ||
	log "no network yet, running anyway"

uv run --frozen talent-radar run "$@"
status=$?
log "finished with exit code $status"
exit "$status"
