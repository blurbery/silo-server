set -euo pipefail
export SECRET_KEY="$(openssl rand -base64 48)" SIM_PASS="Demo9!$(openssl rand -hex 20)"
echo "::add-mask::$SECRET_KEY"
echo "::add-mask::$SIM_PASS"
export MODE=integrated POSTGRES_TUNE=off SILO_SHUTDOWN_DELAY=0 SILO_SCANNER_REALTIME_MONITORING=false
export SILO_BACKUP_ENABLED=false SILO_FFMPEG_PATH=/usr/bin/ffmpeg
export SERIES="$RUNNER_TEMP/Series" OUT="$RUNNER_TEMP/out"
export SILO_PLUGIN_CACHE_DIR="$RUNNER_TEMP/plugins" SILO_ARTWORK_PATH="$RUNNER_TEMP/artwork"
export SILO_TRANSCODE_DIR="$RUNNER_TEMP/transcode" SILO_DOWNLOAD_ARTIFACT_DIR="$RUNNER_TEMP/downloads"
mkdir -p "$OUT" "$SERIES" "$RUNNER_TEMP"/{plugins,artwork,transcode,downloads,run}
chmod 700 "$SILO_PLUGIN_CACHE_DIR"
# A silent test card with a running time display. The two seasons' audio
# comparisons come entirely from synthetic, pre-cached fingerprints.
ffmpeg -loglevel error -nostdin -f lavfi -i color=c=0x10273b:s=960x540:r=6 -f lavfi -i anullsrc=r=48000:cl=stereo \
  -vf "drawbox=x=100:y=186:w=760:h=2:c=0x3aaea9:t=fill,drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf:text='THE BREAKWATER':fontcolor=white:fontsize=52:x=(w-tw)/2:y=215,drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf:text='%{pts\\:hms}':fontcolor=0x94dcdd:fontsize=30:x=(w-tw)/2:y=296" \
  -t 1600 -c:v libx264 -threads 2 -g 6 -preset veryfast -pix_fmt yuv420p -c:a aac -metadata:s:a:0 language=eng -movflags +faststart "$RUNNER_TEMP/card.mp4"
for side in before after; do
  export SIDE="$side" REV="$(cat "$RUNNER_TEMP/$side/version")"
  (cd "$RUNNER_TEMP/run" && exec "$RUNNER_TEMP/$side/silo") > "$RUNNER_TEMP/$side.log" 2>&1 &
  pid=$!
  trap 'kill "$pid" 2>/dev/null || true' EXIT
  for i in $(seq 1 120); do
    if curl -fs "$BASE_URL/api/v1/health" >/dev/null; then break; fi
    if ! kill -0 "$pid" 2>/dev/null; then echo "Silo startup failed"; exit 1; fi
    sleep 1
  done
  echo "Running $side at $REV"
  python3 -I detect.py
  node playback.mjs || echo "$side" >> "$RUNNER_TEMP/playback-failed"
  if [ "$side" = after ]; then CONTROL=1 python3 -I detect.py; fi
  kill -TERM "$pid"
  wait "$pid" || true
  trap - EXIT
done
test ! -f "$RUNNER_TEMP/playback-failed"
