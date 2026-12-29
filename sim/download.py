"""Exercise the live v2 download registry on a disposable Silo instance in fork CI."""
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

env = os.environ
revision = env["REV"]
if revision not in ("before", "after") or any(
    urllib.parse.urlsplit(env[key]).hostname not in ("127.0.0.1", "localhost")
    for key in ("BASE_URL", "DATABASE_URL")
):
    sys.exit("Requires the disposable loopback simulation.")
after = revision == "after"
out = pathlib.Path(env["OUT"]) / (revision + "-downloads.json")
results = {}
device = str(uuid.uuid4())
roots = {"series": pathlib.Path(env["SERIES"]), "movie": pathlib.Path(env["MEDIA"])}
sample = pathlib.Path(env["RUNNER_TEMP"]) / "fixture-download.mp4"
libraries = {}


class Failure(Exception):
    pass


def check(condition, label):
    if not condition:
        raise Failure(label)


def sql(statement):
    result = subprocess.run(["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", env["DATABASE_URL"]],
                            input=statement, capture_output=True, text=True, timeout=20)
    if result.returncode:
        # Only expose the field or relation, never the SQL or connection information.
        match = re.search(r'ERROR:\s+(column|relation|table)\s+"([a-z_]+)"', result.stderr)
        raise Failure("SQL " + (" ".join(match.groups()) if match else "error"))
    return result.stdout.strip()


def call(path, body=None, managed=True):
    headers = {"Authorization": "Bearer " + env["SIM_TOKEN"], "X-Profile-Id": env["SIM_PROFILE"],
               "Content-Type": "application/json"}
    if managed:
        headers.update({"X-Silo-Device-Id": device, "X-Silo-Device-Name": "Test tablet"})
    req = urllib.request.Request(env["BASE_URL"] + "/api/v2/" + path,
                                 json.dumps(body).encode() if body is not None else None, headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, {}


def setup(row):
    # The fresh server starts with downloads disabled and caches configuration for 30 seconds.
    sql("""INSERT INTO server_settings (key,value)
        VALUES ('download.enabled','true'),('download.max_concurrent_per_user','20')
        ON CONFLICT(key) DO UPDATE SET value=excluded.value;""")
    for kind, name in [("movie", "Movies"), ("series", "Series")]:
        folder = sql(f"SELECT id FROM media_folders WHERE name='{name}' AND enabled LIMIT 1")
        check(folder.isdigit(), "library missing")
        libraries[kind] = int(folder)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=navy:size=640x360:rate=24:duration=4", "-f", "lavfi", "-i",
                    "anullsrc=r=48000:cl=stereo", "-t", "4", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-threads", "2", "-c:a", "aac",
                    "-movflags", "+faststart", str(sample)], check=True, capture_output=True, timeout=45)
    deadline = time.monotonic() + 55
    while True:
        code, cap = call("capabilities/downloads")
        row.update(http=code, enabled=cap.get("enabled"), allowed=cap.get("allowed"))
        if code == 200 and cap.get("allowed"):
            return
        check(time.monotonic() < deadline, "download capability unavailable")
        time.sleep(2)


def title(key, kind="series"):
    sql(f"""INSERT INTO media_items(content_id,type,title,status,content_rating,content_rating_age)
            VALUES ('{key}','{kind}','{key}','matched','G',0);
            INSERT INTO media_item_libraries(content_id,media_folder_id) VALUES ('{key}',{libraries[kind]});""")


def episode(key, season, number):
    ep = f"{key}-s{season}e{number}"
    sql(f"""INSERT INTO episodes(content_id,series_id,season_number,episode_number,title)
             VALUES ('{ep}','{key}',{season},{number},'Episode {number}');
             INSERT INTO episode_libraries(episode_id,media_folder_id) VALUES ('{ep}',{libraries['series']});""")
    return ep


def media(key, ep=None, span=False):
    kind = "series" if ep else "movie"
    path = roots[kind] / ((ep or key) + ".mp4")
    shutil.copyfile(sample, path)
    quoted = str(path).replace("'", "''")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    episode_id = f"'{ep}'" if ep else "NULL"
    bounds = "1,2" if span else "NULL,NULL"
    return sql(f"""INSERT INTO media_files
           (media_folder_id,file_path,content_id,episode_id,file_size,file_hash,container,
            codec_video,codec_audio,resolution,audio_channels,hdr,duration,video_tracks,audio_tracks,
            multi_episode_start,multi_episode_end,probe_updated_at,probe_source)
           VALUES ({libraries[kind]},'{quoted}','{key}',{episode_id},{path.stat().st_size},'{digest}',
            'mp4','h264','aac','360p',2,false,4,
            '[{{"codec":"h264","width":640,"height":360}}]',
            '[{{"codec":"aac","language":"en","channels":2,"default":true}}]',
            {bounds},now(),'ffprobe') RETURNING id""")


def monitor(row):
    key = "new-seasons"
    endpoint = "downloads/subscriptions"
    title(key)
    code, sub = call(endpoint, dict(series_id=key, mode="latest_season", delete_watched=False,
                                    max_storage_bytes=0))
    row["create_http"] = code
    check(code in (200, 201) and sub.get("target_season") is None, "empty monitor setup")
    original = {"subscription_id": sub["id"], "etag": sub["etag"]}

    def sync(name):
        code, data = call(endpoint + "/sync", original)
        row[name] = {"http": code, "examined": data.get("examined"), "registered": data.get("registered")}
        check(code == 200, name)
        return data["registered"]

    check(sync("empty") == 0, "empty sync")
    for season in (0, 1, 8):
        media(key, episode(key, season, 1))
    registered = sync("first_available")
    code, updated = call(endpoint + "/" + sub["id"])
    row["target_season"] = updated.get("target_season")
    check(code == 200, "read monitor")
    code, listing = call("downloads")
    check(code == 200, "read device registry")
    row["seasons"] = sorted(int(item["episode_id"].split("-s")[-1].split("e")[0])
                            for item in listing["items"] if item["content_id"] == key)
    retry = sync("original_validator_retry")
    media(key, episode(key, 9, 1))
    next_count = sync("newer_season")
    check(row["first_available"]["examined"] == 3 and row["newer_season"]["examined"] == 4 and
          registered == (1 if after else 0) and row["seasons"] == ([8] if after else [])
          and row["target_season"] == (8 if after else None) and retry == 0 and next_count == (1 if after else 0),
          "season selection differs")


def combined(row):
    key = "two-episodes"
    title(key)
    first, second, third = [episode(key, 1, n) for n in (1, 2, 3)]
    fid = media(key, first, span=True)
    media(key, third)
    for name, ep, explicit in [("requested_E02", second, True), ("outside_E03", third, True),
                               ("automatic_E02", second, False)]:
        payload = {"content_id": key, "episode_id": ep}
        if explicit:
            payload.update(media_file_id=fid, expected_revision=0)
        code, data = call("downloads", payload, managed=explicit)
        items = data.get("items", [])
        matched = len(items) == 1 and items[0].get("episode_id") == ep and items[0].get("media_file_id") == fid
        saved = items[0].get("episode_id") if items else None
        row[name] = {"http": code, "stored_requested_episode_with_shared_file": matched,
                     "saved_episode": {first: 1, second: 2, third: 3}.get(saved)}
    check(row["outside_E03"]["http"] == 404, "range guard")
    check(row["requested_E02"]["stored_requested_episode_with_shared_file"] == after and
          row["requested_E02"]["http"] == (202 if after else 404), "explicit E02")
    check(row["automatic_E02"]["http"] == 202 and
          row["automatic_E02"]["saved_episode"] == (2 if after else 1) and
          row["automatic_E02"]["stored_requested_episode_with_shared_file"] == after, "automatic E02")


def merge(row):
    for label, failed in [("both_ready", False), ("failed_destination", True)]:
        source, dest = label + "-copy", label + "-main"
        case = row[label] = {"create_http": []}
        for key in (source, dest):
            title(key, "movie")
            fid = media(key)
            status, data = call("downloads", dict(content_id=key, media_file_id=fid, expected_revision=0))
            case["create_http"].append(status)
            check(status == 202 and len(data.get("items", [])) == 1, "register movie")
        if failed:
            sql(f"UPDATE downloads SET status='failed' WHERE content_id='{dest}'")
        status, merged = call("admin/items/" + source + "/merge", {"into": dest})
        case["merge_http"] = status
        case["merged_into_destination"] = merged.get("merged_into") == dest
        code, data = call("downloads")
        check(code == 200, "movie registry")
        items = [item for item in data["items"] if item["content_id"] in (source, dest)]
        case["copies"] = len(items)
        case["under_destination"] = sum(item["content_id"] == dest for item in items)
        case["statuses"] = sorted(item["status"] for item in items)
        case["retained"] = ("destination" if items[0]["media_file_id"] == fid else "source") if len(items) == 1 else "both"
    for label, case in row.items():
        if after:
            check(case["merge_http"] == 200 and case["merged_into_destination"]
                  and case["copies"] == case["under_destination"] == 1
                  and case["statuses"] == ["ready"] and case["retained"] ==
                  ("destination" if label == "both_ready" else "source"), label)
        else:
            check(case["merge_http"] == 422 and case["copies"] == 2 and case["under_destination"] == 1, label)


for name, run in [("setup", setup), ("monitor", monitor), ("shared_episode", combined), ("duplicate_movies", merge)]:
    row = results[name] = {}
    try:
        run(row)
        row["confirmed"] = True
    except Exception as err:
        row.update(confirmed=False, issue=str(err) if isinstance(err, Failure) else type(err).__name__)
    print(revision, name, json.dumps(row), flush=True)
    out.write_text(json.dumps(results, indent=2) + "\n")
    if name == "setup" and not row["confirmed"]:
        break
if not all(row["confirmed"] for row in results.values()):
    sys.exit(1)
