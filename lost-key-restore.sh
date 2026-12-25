#!/usr/bin/env bash
set -euo pipefail
IMAGE="${IMAGE:-ghcr.io/silo-server/silo-server:238544dc3d6e323eab3000fdd59b5ed3f178f845}"
REPO="$PWD"; ROOT="$RUNNER_TEMP/proof"; BASE=http://localhost:8090
PW="Aa1!$(openssl rand -hex 16)"; echo "::add-mask::$PW"
say()  { printf '\n=== %s\n' "$*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }

# A server folder: the shipped Compose file and an .env, as in the quick start.
server() { # name key
  mkdir -p "$ROOT/$1" && cp "$REPO/docker-compose.yml" "$ROOT/$1/"
  cat > "$ROOT/$1/.env" <<ENV
COMPOSE_PROJECT_NAME=proof-$1
SILO_OMNIBUS_IMAGE=$IMAGE
MEDIA_ROOT=$ROOT/media
SILO_DATA_ROOT=$ROOT/$1/data
SECRET_KEY=$2
ENV
}
ready() { for _ in $(seq 1 120); do curl -fs "$BASE/api/v1/ready" >/dev/null && return 0; sleep 2; done; fail "Silo did not become ready"; }
sql()   { docker compose exec -T -u silo silo psql -h /run/postgresql -d silo -AtX -v ON_ERROR_STOP=1 -c "$1"; }
stop_silo() { # Silo only; PostgreSQL keeps running
  docker compose exec -T silo /command/s6-svc -d /run/service/svc-silo
  docker compose exec -T silo /command/s6-svwait -D /run/service/svc-silo
}
restore() { # the manual's command
  docker compose exec -T -w /config/silo silo /command/s6-envdir /run/s6/container_environment \
    /command/s6-setuidgid silo silo backup restore "$@"
}
api() { # method path token profile [json]
  local a=(-fsS -X "$1" "$BASE/api/v2$2" -H "Authorization: Bearer $3" -H "X-Profile-Id: $4")
  [ $# -lt 5 ] || a+=(-H 'Content-Type: application/json' --data "$5")
  curl "${a[@]}"
}
login() { curl -fsS "$BASE/api/v2/auth/login" -H 'Content-Type: application/json' --data "$(jq -n --arg u "$1" --arg p "$PW" '{username:$u,password:$p}')" | jq -er .access_token; }
data() { # the rows that must survive, one line each
  sql "SELECT 'account',id,username,email,role,enabled,md5(password_hash) FROM users ORDER BY id"
  sql "SELECT 'profile',user_id,id,name,is_primary FROM user_profiles ORDER BY user_id,id"
  sql "SELECT 'history',user_id,profile_id,media_item_id,watched_at,completed FROM user_watch_history ORDER BY id"
  sql "SELECT 'progress',user_id,profile_id,media_item_id,position_seconds,completed FROM user_watch_progress ORDER BY 2,3,4"
  sql "SELECT 'library',f.id,f.type,f.name,f.enabled,p.path FROM media_folders f JOIN media_folder_paths p ON p.media_folder_id=f.id ORDER BY f.id,p.path"
}
shown() { sed -E 's/\|[0-9a-f]{32}$/|(password hash)/'; }
others() { # what the old key protects, or lets someone in: counted
  for t in api_keys invitations invite_codes stream_nodes notification_webhooks auth_sessions; do
    sql "SELECT '$t: '||count(*) FROM $t"
  done
  sql "SELECT 'request server '||name||': on='||enabled||', credential='||(api_key_ref<>'') FROM request_integrations"
  sql "SELECT 'autoscan connection '||name||': credential='||(coalesce(api_key_ref,'')<>'') FROM autoscan_connections"
  sql "SELECT 'import source '||name||': on='||enabled||', credential='||(coalesce(admin_token,'')<>'') FROM history_import_sources"
  sql "SELECT 'subtitle provider '||provider_name||': on='||enabled||', credential='||(coalesce(api_key,'')<>'' OR coalesce(password,'')<>'') FROM subtitle_provider_config ORDER BY 1"
  sql "SELECT 'plugin '||plugin_id||': on='||enabled FROM plugin_installations ORDER BY 1"
  sql "SELECT 'setting '||key||'='||value FROM server_settings WHERE key IN ('email.enabled','email.smtp_host','server.public_url') ORDER BY 1"
  sql "SELECT 'email.smtp_password set: '||count(*) FROM server_settings WHERE key='email.smtp_password' AND value<>''"
  sql "SELECT 'mdblist.api_key set: '||count(*) FROM server_settings WHERE key='mdblist.api_key' AND value<>''"
}
check_value() { printf %s "$1" | docker run --rm -i --entrypoint silo "$IMAGE" secret check; }

OLD_KEY="$(openssl rand -base64 48)"; NEW_KEY="$(openssl rand -base64 48)"
echo "::add-mask::$OLD_KEY"; echo "::add-mask::$NEW_KEY"
OLD_CHECK="$(check_value "$OLD_KEY")"; NEW_CHECK="$(check_value "$NEW_KEY")"
echo "check values: old $OLD_CHECK, new $NEW_CHECK"

say "Media: one short clip"
film="$ROOT/media/Big Buck Bunny (2008)"; mkdir -p "$film"; chmod -R a+rwX "$ROOT/media"
docker run --rm --entrypoint /opt/silo-ffmpeg/bin/ffmpeg -v "$film:/out" "$IMAGE" -loglevel error \
  -f lavfi -i testsrc=size=640x360:rate=24:duration=60 -pix_fmt yuv420p -c:v libx264 "/out/Big Buck Bunny (2008).mkv"
sudo chmod -R a+rX "$ROOT/media"

say "Old server: two accounts, an extra profile, a library and a play"
server old "$OLD_KEY"; cd "$ROOT/old"
cat >> .env <<'ENV'   # more settings whose fate the restore decides
SILO_MDBLIST_API_KEY=placeholder-credential
SILO_PUBLIC_URL=https://old.example.test
SILO_SMTP_ENABLED=true
SILO_SMTP_HOST=smtp.example.test
SILO_SMTP_PASSWORD=placeholder-credential
SILO_SMTP_FROM_ADDRESS=silo@example.test
ENV
docker compose up -d; ready
T="$(curl -fsS "$BASE/api/v2/auth/setup" -H 'Content-Type: application/json' --data \
  "$(jq -n --arg p "$PW" '{username:"owner",email:"owner@example.test",password:$p,create_default_profile:true,default_profile_name:"Owner"}')" | jq -er .access_token)"
P="$(curl -fsS "$BASE/api/v2/profiles" -H "Authorization: Bearer $T" | jq -er '.items[0].id')"
api POST /profiles "$T" "$P" '{"name":"Second profile"}' >/dev/null
api POST /admin/users "$T" "$P" "$(jq -n --arg p "$PW" '{username:"viewer",email:"viewer@example.test",password:$p,role:"user",create_default_profile:true,default_profile_name:"Viewer"}')" >/dev/null
api POST /libraries "$T" "$P" '{"name":"Films","type":"movies","paths":["/mnt/media"]}' >/dev/null
item=""
for _ in $(seq 1 90); do
  item="$(sql "SELECT content_id FROM media_items LIMIT 1")"
  [ -n "$item" ] && [ "$(sql 'SELECT count(*) FROM movie_match_queue')" = 0 ] && break
  sleep 2
done
[ -n "$item" ] || fail "the scan made no title"
api POST /admin/api-keys "$T" "$P" '{"label":"proof key"}' >/dev/null || echo "note: no API key made"
api POST /admin/invite-codes "$T" "$P" '{"code":"PROOFCODE1","max_uses":1}' >/dev/null || echo "note: no invite code made"
api POST /admin/nodes "$T" "$P" '{"name":"gpu-1","type":"transcode","url":"http://192.0.2.10:8082"}' >/dev/null || echo "note: no node made"
seed() { sql "$2" >/dev/null 2>/dev/null || fail "no $1 row made"; }
seed "request server" "INSERT INTO request_integrations (id,name,enabled,base_url,api_key_ref,capability_id,supported_media_types) VALUES (gen_random_uuid()::text,'Radarr',true,'http://192.0.2.11:7878','placeholder','arr','{movie}')"
seed "autoscan connection" "INSERT INTO autoscan_connections (name,kind,base_url,api_key_ref) VALUES ('Radarr','radarr','http://192.0.2.11:7878','placeholder')"
seed "import source" "INSERT INTO history_import_sources (name,source_type,base_url,enabled,admin_token) VALUES ('Old server','emby','http://192.0.2.12:8096',true,'placeholder')"
seed "subtitle provider" "INSERT INTO subtitle_provider_config (provider_name,enabled,api_key,username,password) VALUES ('opensubtitles',true,'placeholder','proof','placeholder') ON CONFLICT (provider_name) DO UPDATE SET enabled=true,api_key='placeholder',username='proof',password='placeholder'"
api POST "/watched/$item" "$T" "$P" >/dev/null

say "Old server: back up now, on this server's disk"
id="$(api POST /admin/backups "$T" "$P" | jq -er .id)"
for _ in $(seq 1 90); do
  b="$(api GET /admin/backups "$T" "$P" | jq -c --arg id "$id" '.items[]|select(.id==$id)')"
  [ "$(jq -r .status <<<"$b")" = in_progress ] || [ -z "$b" ] || break; sleep 2
done
jq '{id,status,encrypted,key_check,location}' <<<"$b"
[[ "$(jq -r .status <<<"$b")" == complete* ]] || fail "the backup did not complete"
[ "$(jq -r .encrypted <<<"$b")" = false ] || fail "a local backup is encrypted"
[ "$(jq -r .key_check <<<"$b")" = "$OLD_CHECK" ] || fail "key_check is not the old key's"
data > "$ROOT/before.txt"; shown < "$ROOT/before.txt"; others | tee "$ROOT/others-before.txt"
[ "$(grep -c ^account "$ROOT/before.txt")" = 2 ] && [ "$(grep -c ^profile "$ROOT/before.txt")" = 3 ] &&
  grep -q ^history "$ROOT/before.txt" && grep -q ^library "$ROOT/before.txt" || fail "the seed data is incomplete"

say "(a) The same database with another key"
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$NEW_KEY|" .env
docker compose up -d
for _ in $(seq 1 60); do docker compose logs --no-log-prefix silo 2>&1 | grep -q 'restarting in 5s' && break; sleep 2; done
docker compose logs --no-log-prefix silo > "$ROOT/wrong-key.log" 2>&1
grep -m1 -A1 'loading settings:' "$ROOT/wrong-key.log" || fail "no key error in the log"
grep -q 'SECRET_KEY does not match the key these settings were encrypted with' "$ROOT/wrong-key.log" || fail "another message"
grep -q "has check value $NEW_CHECK" "$ROOT/wrong-key.log" || fail "the message lacks this key's check value"
for _ in $(seq 1 10); do ! curl -fs "$BASE/api/v1/health" >/dev/null || fail "Silo answered with the wrong key"; sleep 2; done
echo "(a) Silo refused to start for 20 more seconds."
stop_silo
say "(a) The restore command on that database, with the new key"
if restore --from "$(jq -r .location <<<"$b")" --accept-lost-credentials --accept-superuser 2>&1 | tee "$ROOT/old-db.log"; then fail "it restored in place"; fi
diff "$ROOT/before.txt" <(data) >/dev/null && echo "The old data is unchanged."
sudo cp -a "$ROOT/old/data/config/silo/artwork/backups" "$ROOT/kept-backups"
docker compose down

say "(b) New install, new key, no account"
server new "$NEW_KEY"; cd "$ROOT/new"
docker compose up -d; ready
curl -fsS "$BASE/api/v2/system/setup"; echo
sudo install -d -o 1000 -g 1000 "$ROOT/new/data/config/silo/old-backup"
sudo cp -a "$(sudo find "$ROOT/kept-backups" -maxdepth 2 -type d -name "$id")" "$ROOT/new/data/config/silo/old-backup/"
FROM="/config/silo/old-backup/$id"
stop_silo
say "(b) no flags"
if restore --from "$FROM" 2>&1 | tee "$ROOT/r1.log"; then fail "it restored without flags"; fi
grep -q 'this backup cannot be verified' "$ROOT/r1.log"
say "(b) --accept-lost-credentials only"
if restore --from "$FROM" --accept-lost-credentials 2>&1 | tee "$ROOT/r2.log"; then echo "RESULT: --accept-superuser is NOT needed"; else
  grep -q 'refusing to load a backup that cannot be verified as a PostgreSQL superuser' "$ROOT/r2.log" || fail "refused for another reason"
  [ "$(sql 'SELECT count(*) FROM users')" = 0 ] || fail "a refused restore changed the database"
  echo "RESULT: --accept-superuser IS needed"
  say "(b) both flags"
  restore --from "$FROM" --accept-lost-credentials --accept-superuser 2>&1 | tee "$ROOT/r3.log"
fi
data > "$ROOT/after.txt"
diff "$ROOT/before.txt" "$ROOT/after.txt" >/dev/null || { diff "$ROOT/before.txt" "$ROOT/after.txt" | shown; false; } || fail "the restored data differs"
echo "Accounts (password hashes included), profiles, history, progress and libraries are identical."
echo "Before:"; cat "$ROOT/others-before.txt"; echo "After:"; others
sql "SELECT 'encrypted settings now: '||string_agg(key, ', ' ORDER BY key) FROM server_settings WHERE value LIKE 'enc:v1:%'"
[ -z "$(sql "SELECT 1 FROM server_settings WHERE key='mdblist.api_key' AND value<>''")" ] || fail "the old credential is still there"

say "(b) Silo starts on it"
docker compose restart silo; ready
T="$(login owner)"; login viewer >/dev/null; echo "owner and viewer signed in with their old passwords"
P="$(curl -fsS "$BASE/api/v2/profiles" -H "Authorization: Bearer $T" | jq -er '.items[]|select(.is_primary).id')"
api GET /admin/users "$T" "$P" | jq -c "[.items[]|{username,role}]"
api GET /libraries "$T" "$P" | jq -e '[.items[].name]==["Films"]'
api GET /history "$T" "$P" | jq -e '.items|length>=1'
curl -fsS "$BASE/api/v2/system/setup"; echo
docker compose logs --no-log-prefix silo 2>&1 | grep -iE 'does not match|authenticate ciphertext' && fail "a decryption error after the restore" || true
say "ALL PASSED"
