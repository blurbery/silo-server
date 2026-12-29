"""Exercise Resume and profile transfer over HTTP on an isolated CI server."""
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

env = os.environ
out = Path(env["OUT"]) / ("compat-" + env["REV"] + ".json")
before = env["REV"] == "before"
jf = "http://127.0.0.1:" + env["JF_PORT"]
native = env["BASE_URL"] + "/api/v2"
report = {"build": (out.parent / "revision.txt").read_text().strip(), "checks": {}}


def sql(statement):
    proc = subprocess.run(
        ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "profile=" + env["SIM_PROFILE"],
         "-v", "tv=" + env["SERIES"], "-v", "movies=" + env["MEDIA"], env["DATABASE_URL"]],
        input=statement, capture_output=True, text=True, timeout=30)
    if proc.returncode:
        # Never print the connection URL, query values or raw database diagnostics.
        raise RuntimeError("Fixture SQL failed")
    return proc.stdout.strip()


def request(url, headers, body=None):
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {**headers, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.status, json.load(response)


def check(name, fn):
    row = report["checks"][name] = {}
    try:
        row["verified"] = bool(fn(row))
    except Exception as err:
        row["failure"] = type(err).__name__
        if isinstance(err, urllib.error.HTTPError):
            row["status"] = err.code
        row["verified"] = False
    print(name, json.dumps(row), flush=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    return row["verified"]


def seed(row):
    # Real catalog and progress rows. The listing endpoints read track metadata
    # from the database and do not open these synthetic paths for playback.
    result = sql("""
        BEGIN;
        INSERT INTO media_items (content_id,type,title,year,status,tvdb_id,content_rating) VALUES
            ('resume-movie','movie','Earlier Film',2020,'matched','','G'),
            ('resume-show','series','Evening',2021,'matched','777701','TV-G');
        INSERT INTO media_item_libraries (content_id,media_folder_id)
          SELECT CASE name WHEN 'Movies' THEN 'resume-movie' ELSE 'resume-show' END,id
          FROM media_folders WHERE name IN ('Movies','Series');
        -- The list loader scans overview and still_path straight into Go
        -- strings. Match the catalog writer's empty-string convention.
        INSERT INTO episodes(content_id,series_id,season_number,episode_number,title,runtime,tvdb_id,overview,still_path)
          VALUES ('resume-e1','resume-show',1,1,'First episode',45,'777711','',''),
                 ('resume-e2','resume-show',1,2,'Second episode',45,'777712','','');
        INSERT INTO episode_libraries(episode_id,media_folder_id)
          SELECT e.content_id,f.id FROM episodes e CROSS JOIN media_folders f
          WHERE e.series_id='resume-show' AND f.name='Series';
        INSERT INTO media_files(content_id,media_folder_id,file_path,container,duration,video_tracks)
          SELECT 'resume-movie',id,:'movies'||'/Earlier Film.mp4','mp4',7200,
                 '[{"codec":"h264","width":1920,"height":1080}]'
          FROM media_folders WHERE name='Movies';
        INSERT INTO media_files(content_id,episode_id,season_number,episode_number,media_folder_id,
                                file_path,container,duration,video_tracks,audio_tracks,multi_episode_start,multi_episode_end)
          SELECT 'resume-show',e.content_id,1,e.episode_number,f.id,:'tv'||'/'||e.content_id||'.mkv','mkv',2700,
                 CASE e.episode_number WHEN 1 THEN '[{"codec":"hevc","width":3840,"height":2160,"bit_depth":10}]'::jsonb
                      ELSE '[{"codec":"h264","width":1280,"height":720}]'::jsonb END,
                 '[{"codec":"aac","channels":2,"language":"en","default":true}]',
                 CASE e.episode_number WHEN 1 THEN 1 END, CASE e.episode_number WHEN 1 THEN 2 END
          FROM episodes e CROSS JOIN media_folders f WHERE e.series_id='resume-show' AND f.name='Series';
        UPDATE media_files SET
          codec_video = video_tracks->0->>'codec', codec_audio='aac', audio_channels=2,
          audio_tracks='[{"codec":"aac","channels":2,"language":"en","default":true}]',
          subtitle_tracks='[]', external_subtitles='[]', hdr=false, file_size=640000000,
          resolution=(video_tracks->0->>'height')||'p', bitrate=1800000,
          canonical_root_path=CASE WHEN content_id='resume-show' THEN :'tv' ELSE :'movies' END
          WHERE content_id IN ('resume-movie','resume-show');
        INSERT INTO user_watch_progress(user_id,profile_id,media_item_id,position_seconds,duration_seconds,
                                        completed,updated_at,resume_at)
          SELECT p.user_id,p.id,v.id,v.pos,v.duration,v.finished,now()-v.age,now()-v.age
          FROM user_profiles p CROSS JOIN (VALUES
            ('resume-movie',1800,7200,false,interval '2 minutes'),
            ('resume-e1',2700,2700,true,interval '2 minutes'),
            ('resume-e2',300,2700,false,interval '1 minute')
          ) AS v(id,pos,duration,finished,age) WHERE p.id=:'profile';
        SELECT count(*) FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id LIKE 'resume-%';
        COMMIT;
    """)
    row["progressRows"] = int(result)
    return result == "3"


def diagnostics():
    # Return only known categories. Raw server errors can carry session or path data.
    log = Path(env["RUNNER_TEMP"]) / "silo.log"
    if not log.is_file():
        return []
    with log.open("rb") as f:
        f.seek(max(0, log.stat().st_size - 131072))
        tail = f.read().decode(errors="replace").lower()
    return [tag for tag in ("resume via sections failed", "scanning compat episode target",
                            "cannot scan null", "overview", "still_path", "scan error",
                            "sqlstate", "permission denied", "context deadline exceeded", "panic")
            if tag in tail]


def resume(row):
    client = {"X-Emby-Authorization": 'MediaBrowser Client="Catalog fixture", Device="Browser", DeviceId="resume-fixture", Version="1.0"'}
    status, login = request(jf + "/Users/AuthenticateByName", client,
                            {"Username": env["SIM_USER"], "Pw": env["SIM_PASS"]})
    row["signInStatus"] = status
    client["X-Emby-Token"] = login["AccessToken"]
    for kind in ("Movie", "Episode"):
        path = "/UserItems/Resume?Limit=1&IncludeItemTypes=" + kind
        if kind == "Episode":
            path += "&Fields=MediaSourceCount,Width,Height"
        try:
            status, doc = request(jf + path, client)
        except Exception as err:
            entry = row[kind] = {"request": path, "failure": type(err).__name__}
            if isinstance(err, urllib.error.HTTPError):
                entry["status"] = err.code
                if b"Unexpected compat error" in err.read(2048):
                    entry["error"] = "Unexpected compat error"
            entry["serverSignals"] = diagnostics()
            continue
        items = doc.get("Items") or []
        row[kind] = {"request": path, "status": status, "count": len(items),
                     "items": [{k: item[k] for k in ("Type", "Name", "IndexNumber", "MediaSourceCount", "Width", "Height")
                                if k in item} for item in items]}
    movies = row["Movie"].get("items", [])
    episodes = row["Episode"].get("items", [])
    movie_ok = row["Movie"].get("status") == 200 and (
        not movies if before else len(movies) == 1 and movies[0].get("Name") == "Earlier Film")
    expected = (1,1280,720) if before else (2,3840,2160)
    ep_ok = (row["Episode"].get("status") == 200 and len(episodes) == 1 and episodes[0].get("Type") == "Episode" and
             episodes[0].get("IndexNumber") == 2 and
             tuple(episodes[0].get(k, 0) for k in ("MediaSourceCount","Width","Height")) == expected)
    row["movieVerified"] = movie_ok
    row["episodeVerified"] = ep_ok
    return movie_ok and ep_ok


def transfer(row):
    # Export E02. Give that provider identity to E01 in the second catalog.
    # Remove only this test profile's synthetic episode rows to observe a fresh import.
    auth = {"Authorization": "Bearer " + env["SIM_TOKEN"], "X-Profile-Id": env["SIM_PROFILE"]}
    sql("DELETE FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id='resume-e1';")
    row["exportStatus"], doc = request(native + "/profile/export", auth)
    source = next(item for item in doc["items"] if item["content_id"] == "resume-e2")
    row["sourceEpisode"] = source["episode"]
    row["hasProviderIdentity"] = source.get("tvdb_id") == "777712"
    if not row["hasProviderIdentity"]:
        return False
    sql("""
        BEGIN;
        DELETE FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id='resume-e2';
        UPDATE episodes SET tvdb_id='777713' WHERE content_id='resume-e2';
        UPDATE episodes SET tvdb_id='777712' WHERE content_id='resume-e1';
        COMMIT;
    """)
    row["providerNowIdentifiesEpisode"] = 1
    row["importStatus"], imported = request(native + "/profile/import", auth, doc)
    row["unmatchedCount"] = len(imported.get("unmatched") or [])
    result = sql("""
        SELECT e.episode_number, p.position_seconds::int FROM user_watch_progress p
        JOIN episodes e ON p.media_item_id=e.content_id
        WHERE p.profile_id=:'profile' AND e.series_id='resume-show' ORDER BY e.episode_number;
    """)
    row["restored"] = [{"episode": int(n), "seconds": int(t)}
                       for n,t in (line.split("|") for line in result.splitlines())]
    return result == ("2|300" if before else "1|300")


if not check("seed", seed):
    sys.exit(1)
a = check("resume", resume)
b = check("profileTransfer", transfer)
sys.exit(0 if a and b else 1)
