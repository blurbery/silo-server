"""Exercise real profile transfer and restore into a separate empty store."""
import os,json,urllib.request,urllib.error,subprocess,time,pathlib,uuid,hashlib,sys
env=os.environ
headers={'Authorization':'Bearer '+env['SIM_TOKEN'],'X-Profile-Id':env['SIM_PROFILE']}
db=env['DATABASE_URL']
temp=pathlib.Path(env['RUNNER_TEMP'])
def req(path,method='GET',body=None):
    data=json.dumps(body).encode() if body is not None else None
    h=headers.copy()
    if data: h['Content-Type']='application/json'
    r=urllib.request.Request(env['BASE_URL']+'/api/v2/'+path,data=data,headers=h,method=method)
    try:
        with urllib.request.urlopen(r,timeout=90) as response:
            return response.status,json.load(response)
    except urllib.error.HTTPError as e:
        return e.code,json.loads(e.read() or '{}')
def sql(statement,database=db):
    p=subprocess.run(['psql','-XAtq','-v','ON_ERROR_STOP=1',database],capture_output=True,input=statement,text=True)
    if p.returncode:
        print('SQL:',p.stderr.splitlines()[0][:140])
        raise ValueError('failed to seed fixture')
    return p.stdout.strip()
def profiles():
    pid=env['SIM_PROFILE']
    assert pid.replace('-','').replace('_','').isalnum()
    sql(f"""INSERT INTO user_personal_collections (id,user_id,profile_id,creator_profile_id,name,description,native)
    SELECT 'long-text',user_id,id,id,repeat('影',350),repeat('画',2800),true FROM user_profiles WHERE id='{pid}';""")
    code,exported=req('profile/export')
    results={'export':code}
    if code==200:
        sql("UPDATE user_personal_collections SET name='Short', description='' WHERE id='long-text';")
        code,imported=req('profile/import','POST',exported)
        results['import']=code
        results['original_text_count']=int(sql("SELECT count(*) FROM user_personal_collections WHERE name=repeat('影',350) AND description=repeat('画',2800);"))
    sql("""UPDATE user_personal_collections SET name='Short', description='',sort_config='{"field":"title","order":"asc","unknown":true}' WHERE id='long-text';""")
    code,conflict=req('profile/export')
    results['unsupported_sort']=code
    results['names_collections']='collections' in conflict.get('detail','')
    return results
def backup():
    # A synthetic subtitle fixture with one track of each origin.
    sql("""INSERT INTO media_items(content_id,type,title) VALUES ('test-film','movie','Subtitle Workshop');
    INSERT INTO media_item_libraries(content_id,media_folder_id) SELECT 'test-film',id FROM media_folders WHERE name='Movies';""")
    film=pathlib.Path(env['MEDIA'])/'Subtitle Workshop (2026).mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=c=navy:size=320x180:rate=24:duration=10','-c:v','libx264','-pix_fmt','yuv420p',str(film)],check=True)
    fileid=int(sql(f"INSERT INTO media_files(media_folder_id,file_path,content_id) SELECT id,'{film}','test-film' FROM media_folders WHERE name='Movies' RETURNING id;"))
    payload={}
    for provider,language in [('upload','en'),('opensubtitles','es'),('transcribed','en'),('translated','fr')]:
        key=f'subtitles/{fileid}/{provider}.srt'
        path=pathlib.Path(env['SILO_ARTWORK_PATH'])/key
        path.parent.mkdir(parents=True,exist_ok=True)
        payload[key]=f'1\n00:00:01,000 --> 00:00:03,000\n{provider}\n'.encode()
        path.write_bytes(payload[key])
        digest=hashlib.sha256(payload[key]).hexdigest()
        sql(f"""INSERT INTO downloaded_subtitles(media_file_id,provider,language,format,release_name,s3_key,score,hearing_impaired,content_sha256)
        VALUES ({fileid},'{provider}','{language}','srt','Sample','{key}',1,false,'{digest}');""")
    print('Include downloaded subtitles:',sql("SELECT value FROM server_settings WHERE key='backup.include_subtitles';"))
    code,started=req('admin/backups','POST')
    print('Start backup HTTP',code,flush=True)
    if code!=202: raise ValueError('manual backup unavailable')
    target=started['id']
    for attempt in range(100):
        code,r=req('admin/backups')
        row=next((item for item in r.get('items',[]) if item['id']==target),{})
        if row.get('status','in_progress')!='in_progress': break
        time.sleep(1)
    print('Backup state:',row.get('status'))
    if not row.get('status','').startswith('complete'): raise ValueError('no usable backup')
    src=next((d for d in temp.rglob(target) if d.is_dir() and (d/'manifest.json').is_file()),None)
    if src is None: src=pathlib.Path(row['location'])
    sql('CREATE DATABASE restored;')
    restored=db.replace('/silo?', '/restored?')
    assert db!=restored
    dest=temp/'restored-files'
    dest.mkdir()
    r=subprocess.run([str(temp/'silo'),'backup','restore','--from',str(src),'--into',restored,'--blobs-into',str(dest),'--accept-superuser'],cwd=temp/'run',capture_output=True,text=True,timeout=220)
    if r.returncode:
        print('Restore error:',r.stderr.strip()[-260:].replace(db,'[db]').replace(restored,'[empty db]'))
        raise ValueError('separate restore failed')
    rows=sql('SELECT provider,s3_key FROM downloaded_subtitles ORDER BY provider;',restored)
    files={}
    for row in rows.splitlines():
        origin,key=row.split('|')
        f=dest/key
        files[origin]=f.is_file() and f.read_bytes()==payload[key]
    return {'start':202,'restore_exit':r.returncode,'restored_rows_and_matching_bytes':files}
failed=False
summary={}
for probe in [backup,profiles]:
    try:
        summary[probe.__name__]=probe()
        print(probe.__name__,json.dumps(summary[probe.__name__]),flush=True)
    except Exception as e:
        print(probe.__name__,'failed at line',__import__('traceback').extract_tb(e.__traceback__)[-1].lineno,type(e).__name__)
        failed=True
(pathlib.Path(env['OUT'])/'results.json').write_text(json.dumps(summary,indent=2))
sys.exit(int(failed))
