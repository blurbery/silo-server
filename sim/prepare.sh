#!/usr/bin/env bash
# Gets a simulate runner ready: packages and media, the browser driver, and
# the server build and Jellyfin Web, all at once.
set -euo pipefail
logs=$RUNNER_TEMP/prepare
mkdir -p "$logs" "$SIM_WORK" "$SIM_OUT"
sudo mkdir -p "$SIM_MEDIA" /var/lib/silo
sudo chown "$(id -u):$(id -g)" "$SIM_MEDIA" /var/lib/silo
since=$SECONDS

packages_and_media() {
  sudo rm -f /var/lib/man-db/auto-update
  sudo apt-get update -q
  sudo apt-get install -y -q --no-install-recommends libvips42t64 ffmpeg python3-pil zstd
  echo "packages done after $((SECONDS - since))s"
  /usr/bin/python3 sim/lib/media.py "$SIM_MEDIA"
}
browser() {
  cd sim
  npm init -y > /dev/null
  PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --no-audit --no-fund playwright@1.57.0
  # Chrome is on the runner and plays H.264; only the video recorder is fetched.
  npx playwright install ffmpeg
  google-chrome --version
}
server() {
  python3 sim/harness.py fetch "silo-v1-$SIM_SHA" "$SIM_WORK/build" --wait
  tar -C "$SIM_WORK" --zstd -xf "$SIM_WORK/build/silo.tar.zst"
}
jellyfin_web() {
  if python3 sim/harness.py fetch "$SIM_JFWEB" "$SIM_WORK/jfweb-in"; then
    mkdir -p /var/lib/silo/compat/jellyfin-web
    tar -C /var/lib/silo/compat/jellyfin-web --zstd -xf "$SIM_WORK/jfweb-in/jfweb.tar.zst"
  fi
}

names=(packages_and_media browser server jellyfin_web)
pids=()
for name in "${names[@]}"; do
  ("$name"; echo "$name done after $((SECONDS - since))s") > "$logs/$name.log" 2>&1 &
  pids+=($!)
done
failed=0
for i in "${!names[@]}"; do
  wait "${pids[$i]}" || { failed=1; echo "::error::${names[$i]} failed"; }
  echo "::group::${names[$i]}"; tail -n 40 "$logs/${names[$i]}.log"; echo "::endgroup::"
done
exit $failed
