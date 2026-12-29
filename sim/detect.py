"""Seed only the catalog and cache, then let the running server place markers."""
import json, os, pathlib, random, struct, subprocess, time, urllib.request, urllib.error, uuid
env = os.environ
before = env["SIDE"] == "before"
out = pathlib.Path(env["OUT"])
report = {"revision": env["REV"]}
headers = {"X-Silo-Device-Id":str(uuid.uuid4()), "X-Silo-Device-Name":"Simulation", "Content-Type":"application/json"}

def sql(statement):
    r = subprocess.run(["psql",env["DATABASE_URL"],"-XqAt","-v","ON_ERROR_STOP=1","-f","-"],input=statement,text=True,capture_output=True,timeout=40)
    if r.returncode:
        for line in r.stderr.splitlines():
            if "ERROR:" in line:
                print("Fixture SQL:", line.split("ERROR:")[-1][:105])
        raise SystemExit("Fixture query failed")
    return r.stdout.strip()

def api(method, path, body=None, extra=None):
    req = urllib.request.Request(env["BASE_URL"]+"/api/v2/"+path,json.dumps(body).encode() if body is not None else None,
                                 headers | (extra or {}),method=method)
    try:
        with urllib.request.urlopen(req,timeout=45) as r:
            return json.loads(r.read() or b"{}"), r.headers
    except urllib.error.HTTPError as e:
        print(method, path, "HTTP", e.code)
        raise SystemExit(1)

def wait_for(fn, message):
    end=time.monotonic()+80
    while time.monotonic()<end:
        value=fn()
        if value:
            return value
        time.sleep(0.4)
    raise SystemExit(message)

def seed():
    _, current=api("GET","admin/settings")
    api("PUT","admin/settings",{"values":{"markers.mode":"local","markers.detect_intros":"true",
        "markers.detect_credits":"false","markers.lazy_playback":"false"}},{"If-Match":current["ETag"]})
    levels=api("GET","libraries/provider-defaults?library_type=series")[0]["levels"]
    local=[{"content_level":level["content_level"],"entries":[{k:v for k,v in e.items() if k in
        ("plugin_installation_id","capability_id","priority","enabled")} for e in level["entries"] if e.get("local")]} for level in levels]
    library=int(api("POST","libraries",{"name":"Shows","type":"series","paths":[env["SERIES"]],"realtime_monitoring":False,
        "trailer_kinds":[],"providers":{"levels":local},"chapter_thumbnails_enabled":False,"intro_detection_enabled":True})[0]["id"])
    wait_for(lambda:sql(f"SELECT count(*) FROM scan_runs WHERE media_folder_id={library} AND status='completed'")!="0","Empty library scan did not finish")
    source=pathlib.Path(env["RUNNER_TEMP"])/"card.mp4"
    size=source.stat().st_size
    statements=["BEGIN;", "INSERT INTO media_items(content_id,type,title,year,genres,status,original_language,season_count) VALUES ('coast','series','The Breakwater',2026,'{Drama}','matched','en',2);",
        f"INSERT INTO media_item_libraries(content_id,media_folder_id,first_seen_at) VALUES ('coast',{library},now());"]
    rand=random.Random(7441)
    for season,total,target in [(1,22,12),(2,43,15)]:
        points={i:[rand.getrandbits(32) for _ in range(3200)] for i in range(1,total+1)}
        ref=points[target]
        partners=sorted((i for i in points if i!=target), key=lambda i:(abs(i-target),i))
        if season==1:
            # Eleven noisy fragments in the middle of the theme, nine full
            # versions, and a second 29 s recording in the other twelve files.
            alternate=[rand.getrandbits(32) for _ in range(243)]
            for i in partners[:12]:
                points[i][512:755]=alternate
            for i in partners[:11]:
                points[i][2790:2870]=[v ^ (31 if j in (0,79) else 63) for j,v in enumerate(ref[2790:2870])]
            for i in partners[12:]:
                points[i][2672:2915]=[v ^ 0x7000 for v in ref[2672:2915]]
        else:
            # The extension is present in four neighbors and seven distant
            # episodes. Fourteen partners repeat the tail at another offset.
            for i in partners:
                end=943 if i in partners[:4]+partners[-7:] else 863
                points[i][152:end]=ref[152:end]
            for i in partners[4:18]:
                points[i][1304:1376]=ref[872:944]
        statements.append(f"INSERT INTO seasons(content_id,series_id,season_number) VALUES ('coast-s{season}','coast',{season});")
        for ep,p in points.items():
            code=f"coast-s{season}e{ep}"
            path=pathlib.Path(env["SERIES"])/(code+".mp4")
            os.link(source,path)
            payload=struct.pack("<3200I",*p).hex()
            statements.append(f"""
            INSERT INTO episodes(content_id,series_id,season_id,season_number,episode_number,title,runtime)
              VALUES ('{code}','coast','coast-s{season}',{season},{ep},'Episode {ep}',27);
            INSERT INTO episode_libraries(episode_id,media_folder_id) VALUES ('{code}',{library});
            INSERT INTO media_files(media_folder_id,file_path,content_id,episode_id,season_number,episode_number,
              file_hash,file_size,duration,codec_video,codec_audio,container,resolution,audio_channels,bitrate,video_tracks,audio_tracks,
              subtitle_tracks,external_subtitles,chapters,probe_updated_at)
            VALUES ({library},'{path}','coast','{code}',{season},{ep},'{code}',{size},1600,'h264','aac','mp4','540p',2,100000,
              '[{{"codec":"h264","width":960,"height":540,"frame_rate":"6/1","profile":"High"}}]',
              '[{{"language":"en","codec":"aac","channels":2,"layout":"stereo","default":true,"sample_rate":48000}}]',
              '[]','[]','[]',now());
            INSERT INTO media_intro_fingerprints(media_file_id,algorithm_version,config_hash,kind,file_hash,file_size,duration_seconds,
              window_start_seconds,window_end_seconds,sample_duration_seconds,point_count,fingerprint_format,points,status)
            SELECT id,1,'475b8bded0ab1398','intro_fingerprint',file_hash,file_size,duration,0,400,396.19,3200,
              'chromaprint:raw:uint32le',decode('{payload}','hex'),'complete' FROM media_files WHERE episode_id='{code}';
            """)
    sql("\n".join(statements+["COMMIT;"]))

def detect():
    key="detect_intro_markers"
    last=int(sql(f"SELECT coalesce(max(id),0) FROM task_executions WHERE task_key='{key}'"))
    api("POST","admin/tasks/"+key+"/run")
    row=wait_for(lambda:sql(f"SELECT json_build_object('status',status,'summary',result_data) FROM task_executions WHERE task_key='{key}' AND id>{last} AND completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"), "Marker task timed out")
    run=json.loads(row)
    summary=run["summary"] or {}
    result={k:summary.get(k) for k in ["chromaprint_supported","fingerprint_cache_hits","fingerprints_computed","groups_skipped",
         "chromaprint_markers_written","chromaprint_markers_withdrawn","fingerprint_extraction_errors"]}
    print("Marker task",run["status"],result)
    assert run["status"]=="completed" and not summary.get("errors")
    return result

user=dict(username="Editor",password=env["SIM_PASS"])
if before:
    user.update(email="editor@example.test",create_default_profile=True,default_profile_name="Editor")
auth=api("POST","auth/setup" if before else "auth/login",user)[0]
headers["Authorization"]="Bearer "+auth["access_token"]
headers["X-Profile-Id"]=str(api("GET","profiles")[0]["items"][0]["id"])
if env.get("CONTROL"):
    # After the comparison and playback checks, give the same file a
    # simulated provider's result and correct it through the native API.
    fid=int(sql("SELECT id FROM media_files WHERE episode_id='coast-s1e12'"))
    path="markers/files/"+str(fid)
    sql(f"""UPDATE media_files SET intro_start=330, intro_end=358, markers_source='online',
        intro_markers_source='online', intro_markers_algorithm='online:v1', intro_markers_provider='fixture',
        intro_markers_confidence=0.94, intro_markers_detected_at=now(), marker_segments='[]' WHERE id={fid}""")
    def selection():
        intro=api("GET",path)[0]["intro"]
        return [intro.get(k) for k in ("source","start_seconds","end_seconds")]
    report["suggestion"]=selection()
    api("PUT",path,{"intro":{"start_seconds":332,"end_seconds":361}})
    report["correction"]=selection()
    report["refresh"]=detect()
    report["afterRefresh"]=selection()
    report["stored"]=json.loads(sql(f"SELECT json_build_array(intro_markers_source,intro_start,intro_end) FROM media_files WHERE id={fid}"))
    (out/"manual.json").write_text(json.dumps(report,indent=2)+"\n")
    assert report["suggestion"]==["online",330,358]
    assert report["correction"]==report["afterRefresh"]==report["stored"]==["manual",332,361]
    print("Manual correction preserved")
    raise SystemExit(0)
if before:
    seed()
report["detection"]=detect()
report["repeat"]=detect()
report["states"]=sql("SELECT season_id,config_hash,status FROM intro_season_analysis_state WHERE config_hash IN ('13a6f9f116188aff','bfde9106efe77e9e') ORDER BY 1,2").splitlines()
report["counts"]=sql("SELECT season_number,count(intro_start),count(*) FROM media_files GROUP BY 1 ORDER BY 1").splitlines()
report["targets"]={}
for code in ("coast-s1e12","coast-s2e15"):
    marker=json.loads(sql(f"SELECT json_build_object('id',id,'start',intro_start,'end',intro_end,'algorithm',intro_markers_algorithm) FROM media_files WHERE episode_id='{code}'"))
    intro=api("GET","markers/files/"+str(marker["id"]))[0]["intro"]
    report["targets"][code]={"stored":marker,"effective":{k:intro.get(k) for k in ("start_seconds","end_seconds","algorithm","confidence")}}
print("Season counts and targets",report["counts"],report["targets"])
(out/(env["SIDE"]+".json")).write_text(json.dumps(report,indent=2)+"\n")
assert report["detection"]["fingerprint_cache_hits"]==65 and report["detection"]["fingerprints_computed"]==0
assert report["repeat"]["groups_skipped"]==2
for code,start,end in [("coast-s1e12",331.6,360.6),("coast-s2e15",19.7,106.6)]:
    for source in ("stored","effective"):
        record=report["targets"][code][source]
        suffix="_seconds" if source=="effective" else ""
        a,b=record["start"+suffix],record["end"+suffix]
        if before:
            assert a is None and b is None, (code,source)
        else:
            assert a is not None and abs(a-start)<0.5 and abs(b-end)<0.5, (code,source)
