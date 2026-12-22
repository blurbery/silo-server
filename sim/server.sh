#!/usr/bin/env bash
# server.sh start|stop|kill <a|b|c>: runs one Silo API server. All share
# PostgreSQL, Redis and the master key, as a multi-server deployment does.
set -euo pipefail
action=$1 name=$2
case "$name" in
  a) port=8080 jf=8096 abs=13378 ;;
  b) port=8081 jf=8097 abs=13379 ;;
  c) port=8082 jf=8098 abs=13380 ;;
  *) echo "unknown server $name"; exit 2 ;;
esac
run="$RUNNER_TEMP/server-$name"
pidfile="$run/silo.pid"
case "$action" in
  start)
    mkdir -p "$run"/{plugins,transcode,downloads,net} "$RUNNER_TEMP/artwork"
    chmod 700 "$run/plugins"
    export SECRET_KEY; SECRET_KEY=$(cat "$RUNNER_TEMP/secret-key")
    export REDIS_URL='redis://127.0.0.1:6379' MODE=integrated PORT=$port JF_PORT=$jf ABS_PORT=$abs
    export POSTGRES_TUNE=off SILO_SHUTDOWN_DELAY=0 SILO_BACKUP_ENABLED=false SILO_SCANNER_REALTIME_MONITORING=false
    export SILO_PLUGIN_CACHE_DIR="$run/plugins" SILO_ARTWORK_PATH="$RUNNER_TEMP/artwork" SILO_TRANSCODE_DIR="$run/transcode"
    export SILO_DOWNLOAD_ARTIFACT_DIR="$run/downloads" SILO_NET_DIR="$run/net" HOSTNAME="sim-$name"
    cd "$run"
    echo "=== start $(date -u +%FT%TZ)" >> "$RUNNER_TEMP/silo-$name.log"
    nohup "$RUNNER_TEMP/silo" >> "$RUNNER_TEMP/silo-$name.log" 2>&1 &
    echo $! > "$pidfile"
    ;;
  stop|kill)
    pid=$(cat "$pidfile")
    if [ "$action" = kill ]; then kill -9 "$pid"; else kill -TERM "$pid"; fi
    for _ in $(seq 1 60); do kill -0 "$pid" 2>/dev/null || exit 0; sleep 1; done
    echo "server $name did not exit"; kill -9 "$pid"
    ;;
esac
