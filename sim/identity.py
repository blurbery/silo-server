"""Check provider disagreement and repeated restore preview over HTTP on an isolated CI server."""
import json
import os
from pathlib import Path
import subprocess
import sys, time, traceback
import urllib.error
import urllib.request

env = os.environ
out = Path(env["OUT"]) / ("identity-" + env["REV"] + ".json")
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
        row["line"] = traceback.extract_tb(err.__traceback__)[-1].lineno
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


auth = {"Authorization": "Bearer " + env["SIM_TOKEN"], "X-Profile-Id": env["SIM_PROFILE"]}
backups = native + "/admin/backups"


def preview(row):
    sql("DELETE FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id != 'resume-e2';")
    row["export"], doc = request(native + "/profile/export", auth)
    row["backup"], started = request(backups, auth, {})
    target = started["id"]
    for attempt in range(120):
        _, data = request(backups, auth)
        status = next((item["status"] for item in data["items"] if item["id"] == target), "")
        if status.startswith("complete"):
            break
        time.sleep(1)
    else:
        raise RuntimeError("Backup did not complete")

    def read_preview():
        code, result = request(backups + "/" + target + "/restore-set", auth)
        profile = next(p for s in result["sections"] for item in s.get("items") or []
                       for p in (item.get("account") or {}).get("profiles") or []
                       if p.get("local_id") == env["SIM_PROFILE"])
        history = next(t for t in profile["data_types"] if t["id"] == "watch_history")
        return {"http": code, "pending": history.get("pending"), "selectable": profile["selectable"]}

    sql("""
        BEGIN;
        UPDATE episodes SET tvdb_id='777713' WHERE content_id='resume-e2';
        UPDATE episodes SET tvdb_id='777712' WHERE content_id='resume-e1';
        UPDATE user_watch_progress SET position_seconds=600, updated_at=now()+interval '1 hour'
          WHERE profile_id=:'profile' AND media_item_id='resume-e2';
        COMMIT;
    """)
    row["first"] = read_preview()
    row["import"], _ = request(native + "/profile/import", auth, doc)
    row["matchedSeconds"] = int(sql("SELECT position_seconds::int FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id='resume-e1';"))
    row["second"] = read_preview()
    result = subprocess.run(["node", "restore-admin.mjs"], env=dict(env, SIM_BACKUP=target),
                            timeout=135)
    row["captures"] = result.returncode == 0
    return (row["captures"] and row["matchedSeconds"] == 300 and row["first"]["selectable"] and
            row["second"]["selectable"] == before and row["second"]["pending"] == 0 and
            row["first"]["pending"] == (0 if before else 1))


def conflict(row):
    sql("""
        BEGIN;
        DELETE FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id != 'resume-e2';
        UPDATE episodes SET tmdb_id='775554' WHERE content_id='resume-e2';
        COMMIT;
    """)
    row["export"], doc = request(native + "/profile/export", auth)
    source = next(item for item in doc["items"] if item["content_id"] == "resume-e2")
    assert source.get("tvdb_id") and source.get("tmdb_id") == "775554"
    sql("""
        BEGIN;
        DELETE FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id='resume-e2';
        UPDATE episodes SET tmdb_id='777775' WHERE content_id='resume-e2';
        INSERT INTO media_items(content_id,type,title) VALUES ('past-show','series','Former show');
        INSERT INTO episodes(content_id,series_id,season_number,episode_number,tmdb_id)
          VALUES ('past-episode','past-show',1,1,'775554');
        COMMIT;
    """)
    row["import"], imported = request(native + "/profile/import", auth, doc)
    row["unmatched"] = len(imported.get("unmatched") or [])
    row["positionsWritten"] = int(sql("SELECT count(*) FROM user_watch_progress WHERE profile_id=:'profile' AND media_item_id IN ('resume-e2','past-episode');"))
    return row["positionsWritten"] == int(before) and row["unmatched"] == int(not before)


if not check("seed", seed):
    sys.exit(1)
a = check("preview", preview)
b = check("conflict", conflict)
sys.exit(0 if a and b else 1)
