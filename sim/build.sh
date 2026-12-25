#!/usr/bin/env bash
# Builds the web app and the server in src/ side by side. The web app and the
# Go build cache come from earlier runs when their inputs match.
set -euo pipefail
here=$PWD
out=${RUNNER_TEMP:?}
export CGO_ENABLED=1 GOPRIVATE='github.com/Silo-Server/*' GONOSUMDB='github.com/Silo-Server/*'
export GOFLAGS=-trimpath
gocache=$(go env GOCACHE)
gomod=$(go env GOMODCACHE)
webdist="webdist-v1-$(git -C src rev-parse HEAD:web | cut -c1-16)"
gokey="gocache-v1-$(go env GOVERSION)-$(sha256sum src/go.sum | cut -c1-16)"
since=$SECONDS
say() { echo "[$((SECONDS - since))s] $*"; }

packages() {
  sudo rm -f /var/lib/man-db/auto-update
  for _ in 1 2 3; do
    if sudo timeout -k 5 200 sh -c 'apt-get -q -o Acquire::http::Timeout=15 update && apt-get -q -y -o Acquire::http::Timeout=15 install --no-install-recommends libvips-dev'; then return; fi
  done
  return 1
}
web() {
  if python3 "$here/sim/harness.py" fetch "$webdist" "$out/webdist-in"; then
    mkdir -p src/web/dist
    tar -C src/web/dist --zstd -xf "$out/webdist-in/webdist.tar.zst"
    return
  fi
  cd src/web
  pnpm install --frozen-lockfile
  pnpm exec vite build
  tar -C dist --zstd -cf "$out/webdist.tar.zst" .
  echo "webdist=$webdist" >> "$GITHUB_OUTPUT"
}
modules() {
  if python3 "$here/sim/harness.py" fetch "$gokey" "$out/gocache-in"; then
    mkdir -p "$gocache" "$gomod"
    tar --zstd -xPf "$out/gocache-in/gocache.tar.zst"
    rm -r "$out/gocache-in"
    return
  fi
  touch "$out/gocache-miss"
  (cd src && go mod download)
}

packages > "$out/packages.log" 2>&1 & p=$!
modules > "$out/modules.log" 2>&1 & m=$!
web > "$out/web.log" 2>&1 & w=$!
wait $p || { cat "$out/packages.log"; exit 1; }; say "packages installed"
wait $m || { cat "$out/modules.log"; exit 1; }; say "Go modules ready"
# Everything but the binary itself, which embeds the finished web app.
(cd src && go build ./internal/... ./migrations/... ./contracts/...); say "Go packages built"
wait $w || { cat "$out/web.log"; exit 1; }; say "web app ready"
(cd src && go build -o "$out/silo" ./cmd/silo/); say "server linked"
tar -C "$out" --zstd -cf "$out/silo.tar.zst" silo
if [ -f "$out/gocache-miss" ]; then
  tar -I 'zstd -T0 -3' -cPf "$out/gocache.tar.zst" --exclude='*/cache/download/*.zip' --exclude='*/cache/vcs' "$gocache" "$gomod"
  echo "gocache=$gokey" >> "$GITHUB_OUTPUT"
fi
say "packed"; ls -lh "$out"/*.zst
