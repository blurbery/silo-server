#!/usr/bin/env bash
# A backup of an install that began on the image from before the single
# container, restored into a new install with a new key.
set -euo pipefail
IMAGE="ghcr.io/silo-server/silo-server:238544dc3d6e323eab3000fdd59b5ed3f178f845"
OLD_COMMIT=7ee9615f2269c7b73abde5e7c48a6982d676b29a   # the last one before the images were merged
OLD_IMAGE="ghcr.io/silo-server/silo-server:$OLD_COMMIT"
REPO="$PWD"; ROOT="$RUNNER_TEMP/proof"; BASE=http://localhost:8090
PW="Aa1!$(openssl rand -hex 16)"; echo "::add-mask::$PW"
OLD_KEY="$(openssl rand -base64 48)"; NEW_KEY="$(openssl rand -base64 48)"
echo "::add-mask::$OLD_KEY"; echo "::add-mask::$NEW_KEY"
say()  { printf '\n=== %s\n' "$*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }

server() { # name key
  mkdir -p "$ROOT/$1" && cp "$REPO/docker-compose.yml" "$ROOT/$1/"
  cat > "$ROOT/$1/.env" <<ENV
COMPOSE_PROJECT_NAME=proof-$1
SILO_IMAGE=$OLD_IMAGE
SILO_OMNIBUS_IMAGE=$IMAGE
MEDIA_ROOT=$ROOT/media
SILO_DATA_ROOT=$ROOT/$1/data
SECRET_KEY=$2
ENV
}
ready() { for _ in $(seq 1 180); do curl -fs "$BASE/api/v1/health" >/dev/null && return 0; sleep 2; done; fail "Silo did not start"; }
sql()   { docker compose exec -T -u silo silo psql -h /run/postgresql -d silo -AtX -v ON_ERROR_STOP=1 -c "$1"; }
api()   { local m=$1 p=$2; shift 2; curl -fsS -X "$m" "$BASE/api/v2$p" -H "Authorization: Bearer $T" -H "X-Profile-Id: $P" "$@"; }
login() { curl -fsS "$BASE/api/v2/auth/login" -H 'Content-Type: application/json' --data "$(jq -n --arg p "$PW" '{username:"owner",password:$p}')" | jq -er .access_token; }
signin() { T="$(login)"; P="$(curl -fsS "$BASE/api/v2/profiles" -H "Authorization: Bearer $T" | jq -er '.items[0].id')"; }
identity() { sql "SELECT coalesce((SELECT value FROM server_settings WHERE key='artwork.storage_identity'),'(none recorded)')"; }
get() { # url: status, type and hash of what the server answers
  local u; u="$(sed -E 's#^https?://[^/]+##' <<<"$1")"
  curl -sS -o /tmp/body -w '%{http_code} %{content_type}' "$BASE$u" -H "Authorization: Bearer $T" -H "X-Profile-Id: $P"
  printf ' sha256:%.16s\n' "$(sha256sum < /tmp/body)"
}
served() { # what people see: poster, avatar, both subtitles
  echo "poster: $(get "$(api GET "/catalog/items/$ITEM" | jq -er .poster_url)")"
  echo "avatar: $(get "$(curl -fsS "$BASE/api/v2/profiles" -H "Authorization: Bearer $T" | jq -er '.items[0].avatar_url')")"
  local id provider
  while IFS='|' read -r id provider; do echo "subtitle from $provider: $(get "/api/v2/admin/subtitles/$id/download")"; done < <(sql "SELECT id,provider FROM downloaded_subtitles ORDER BY provider")
}

say "Media, a poster, an avatar and a subtitle"
film="$ROOT/media/Big Buck Bunny (2008)"; mkdir -p "$film" "$ROOT/up"; chmod -R a+rwX "$ROOT"
ff() { docker run --rm --entrypoint /opt/silo-ffmpeg/bin/ffmpeg -v "$ROOT:/w" "$IMAGE" -loglevel error "$@"; }
ff -f lavfi -i testsrc=size=640x360:rate=24:duration=60 -pix_fmt yuv420p -c:v libx264 "/w/media/Big Buck Bunny (2008)/Big Buck Bunny (2008).mkv"
ff -f lavfi -i testsrc2=size=600x900 -frames:v 1 /w/up/poster.png
ff -f lavfi -i testsrc2=size=512x512 -frames:v 1 /w/up/avatar.png
sudo chmod -R a+rX "$ROOT/media" "$ROOT/up"
printf '1\n00:00:01,000 --> 00:00:03,000\nThis line was uploaded.\n' > "$ROOT/up/uploaded.srt"
printf '1\n00:00:01,000 --> 00:00:03,000\nThis line came from a provider.\n' > "$ROOT/up/provider.srt"

say "Old install: the image and Compose file from before the single container"
server old "$OLD_KEY"; cd "$ROOT/old"
curl -fsSL -o docker-compose.split.yml "https://raw.githubusercontent.com/Silo-Server/silo-server/$OLD_COMMIT/docker-compose.split.yml"
docker compose -f docker-compose.split.yml up -d; ready
oldsql() { docker compose -f docker-compose.split.yml exec -T postgres psql -U silo -d silo -AtX -c "$1"; }
curl -fsS "$BASE/api/v2/auth/setup" -H 'Content-Type: application/json' --data \
  "$(jq -n --arg p "$PW" '{username:"owner",email:"owner@example.test",password:$p,create_default_profile:true,default_profile_name:"Owner"}')" >/dev/null
signin
api POST /libraries -H 'Content-Type: application/json' --data '{"name":"Films","type":"movies","paths":["/mnt/media"]}' >/dev/null
ITEM=""
for _ in $(seq 1 90); do
  ITEM="$(oldsql "SELECT content_id FROM media_items LIMIT 1")"
  [ -n "$ITEM" ] && [ "$(oldsql 'SELECT count(*) FROM movie_match_queue')" = 0 ] && break; sleep 2
done
[ -n "$ITEM" ] || fail "the scan made no title"
FILE="$(oldsql "SELECT id FROM media_files LIMIT 1")"
api POST "/admin/items/$ITEM/images/upload" -F type=poster -F "image=@$ROOT/up/poster.png;type=image/png" >/dev/null
api PUT "/profiles/$P/avatar" -F "avatar=@$ROOT/up/avatar.png;type=image/png" >/dev/null
api POST /subtitles/upload -F "media_file_id=$FILE" -F language=en -F "file=@$ROOT/up/uploaded.srt" >/dev/null
echo "recorded location: $(oldsql "SELECT value FROM server_settings WHERE key='artwork.storage_identity'")"

say "The same install, moved into the single container as documented"
docker compose -f docker-compose.split.yml down
docker compose run --rm -T -v "$ROOT/old/data:/silo-data" --entrypoint /etc/silo-omnibus/migrate-compose-stack silo
docker compose up -d; ready; signin
echo "recorded location after the move: $(identity)"
# A subtitle downloaded from a provider: the row and the file such a download leaves.
key="subtitles/$FILE/en_opensubtitles_proof.srt"
sudo install -D -o 1000 -g 1000 -m 0644 "$ROOT/up/provider.srt" "$ROOT/old/data/config/silo/artwork/$key"
sql "INSERT INTO downloaded_subtitles (media_file_id,provider,language,format,release_name,s3_key,score,hearing_impaired,content_sha256)
  VALUES ($FILE,'opensubtitles','en','srt','proof','$key',1,false,'$(sha256sum < "$ROOT/up/provider.srt" | cut -d' ' -f1)')" >/dev/null
served | tee "$ROOT/served-before.txt"
[ "$(grep -c ': 200 ' "$ROOT/served-before.txt")" = 4 ] || fail "the old server does not serve all four files"

say "Back up"
id="$(api POST /admin/backups | jq -er .id)"
for _ in $(seq 1 90); do
  b="$(api GET /admin/backups | jq -c --arg id "$id" '.items[]|select(.id==$id)')"
  [ -n "$b" ] && [ "$(jq -r .status <<<"$b")" != in_progress ] && break; sleep 2
done
jq -c '{id,status,encrypted,blob_count,location}' <<<"$b"
[[ "$(jq -r .status <<<"$b")" == complete* ]] || fail "the backup did not complete"
dir="$(sudo find "$ROOT/old/data/config/silo/artwork/backups" -maxdepth 2 -type d -name "$id")"
sudo cp -a "$dir" "$ROOT/kept"
sudo tar -tf "$ROOT/kept/blobs.tar" | sed -E 's/[0-9a-f]{12,}/<hash>/g' | sort | uniq -c

say "RIGHT KEY: a full restore on that same server"
docker compose exec -T silo /command/s6-svc -d /run/service/svc-silo
docker compose exec -T silo /command/s6-svwait -D /run/service/svc-silo
if docker compose exec -T -w /config/silo silo /command/s6-envdir /run/s6/container_environment \
  /command/s6-setuidgid silo silo backup restore --from "$(jq -r .location <<<"$b")" 2>&1 | tee "$ROOT/right-key.log"; then
  echo "RESULT: with the right key, the full restore WORKS"
else
  echo "RESULT: with the right key, the full restore is REFUSED"
fi
docker compose down

say "New install with a new key: the page's commands"
server new "$NEW_KEY"; cd "$ROOT/new"
docker compose up -d; ready
sudo cp -a "$ROOT/kept" "$ROOT/new/data/config/silo/$id"
docker compose exec -T silo /command/s6-svc -d /run/service/svc-silo
docker compose exec -T silo /command/s6-svwait -D /run/service/svc-silo
say "Restore without --database-only"
if docker compose exec -T -w /config/silo silo /command/s6-envdir /run/s6/container_environment \
  /command/s6-setuidgid silo silo backup restore --from "/config/silo/$id" \
  --accept-lost-credentials --accept-superuser 2>&1 | tee "$ROOT/n1.log"; then fail "it was not refused"; fi
grep -q 'another storage location' "$ROOT/n1.log" || fail "refused for another reason"
[ "$(sql 'SELECT count(*) FROM users')" = 0 ] || fail "the refused restore changed the database"
say "Again with --database-only"
docker compose exec -T -w /config/silo silo /command/s6-envdir /run/s6/container_environment \
  /command/s6-setuidgid silo silo backup restore --from "/config/silo/$id" \
  --accept-lost-credentials --accept-superuser --database-only 2>&1 | tee "$ROOT/n2.log"
echo "recorded location now: $(identity)"
say "Unpack the files"
docker compose exec -T silo /command/s6-setuidgid silo tar -xf "/config/silo/$id/blobs.tar" \
  --strip-components=1 -C /config/silo/artwork
sudo tar -tf "$ROOT/kept/blobs.tar" | cut -d/ -f2- | while IFS= read -r f; do
  sudo stat -c '%u:%g %a' "$ROOT/new/data/config/silo/artwork/$f"; done | sort | uniq -c
echo "not owned by the PUID account: $(sudo find "$ROOT/new/data/config/silo/artwork" ! -user 1000 | wc -l)"
docker compose restart silo; ready
signin; echo "the admin signed in with the old password"
served | tee "$ROOT/served-after.txt"
diff "$ROOT/served-before.txt" "$ROOT/served-after.txt" || fail "the new server serves something else"
echo "recorded location after the start: $(identity)"
say "A new upload works too"
api PUT "/profiles/$P/avatar" -F "avatar=@$ROOT/up/poster.png;type=image/png" >/dev/null
echo "recorded location after an upload: $(identity)"
docker compose restart silo; ready; signin
say "ALL PASSED"
