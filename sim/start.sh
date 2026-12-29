set -euo pipefail
export SECRET_KEY="$(openssl rand -base64 48)"
export SIM_PASS="Test9!$(openssl rand -hex 20)"
echo "::add-mask::$SECRET_KEY"
echo "::add-mask::$SIM_PASS"
export REDIS_URL=redis://127.0.0.1:6379 MODE=integrated PORT=8080 JF_PORT=8096 ABS_PORT=13378
export POSTGRES_TUNE=off SILO_SHUTDOWN_DELAY=0 SILO_SCANNER_REALTIME_MONITORING=false
export SILO_BACKUP_ENABLED=false SILO_BACKUP_INCLUDE_SUBTITLES=false SILO_FFMPEG_PATH=/usr/bin/ffmpeg
export MEDIA="$RUNNER_TEMP/Movies" SERIES="$RUNNER_TEMP/Series" OUT="$RUNNER_TEMP/out"
export SILO_PLUGIN_CACHE_DIR="$RUNNER_TEMP/plugins" SILO_ARTWORK_PATH="$RUNNER_TEMP/artwork"
export SILO_TRANSCODE_DIR="$RUNNER_TEMP/transcode" SILO_DOWNLOAD_ARTIFACT_DIR="$RUNNER_TEMP/downloads"
mkdir -p "$MEDIA" "$SERIES" "$OUT" "$RUNNER_TEMP"/{plugins,artwork,transcode,downloads,run}
chmod 700 "$SILO_PLUGIN_CACHE_DIR"
cp "$RUNNER_TEMP/version" "$OUT/revision.txt"
(cd "$RUNNER_TEMP/run" && exec "$RUNNER_TEMP/silo") > "$RUNNER_TEMP/silo.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
for i in $(seq 1 180); do
  if curl -fs "$BASE_URL/api/v1/health" >/dev/null; then break; fi
  if ! kill -0 "$pid" 2>/dev/null; then
    grep -Ei 'error|fatal|panic' "$RUNNER_TEMP/silo.log" | tail -6 | cut -c1-145
    exit 1
  fi
  sleep 1
done
python3 -I setup.py
export SIM_TOKEN="$(cat "$RUNNER_TEMP/test-token")" SIM_PROFILE="$(cat "$RUNNER_TEMP/test-profile")"
echo "::add-mask::$SIM_TOKEN"
if [ -f "$CASE.py" ]; then python3 -I "$CASE.py"; else node "$CASE.mjs"; fi
