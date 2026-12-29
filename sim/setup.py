import json, os, uuid, urllib.request, urllib.error, time, pathlib
env=os.environ
headers={'X-Silo-Device-Id':str(uuid.uuid4()),'X-Silo-Device-Name':'Test server','Content-Type':'application/json'}
def api(p,body=None):
    url=env['BASE_URL']+'/api/v2/'+p
    req=urllib.request.Request(url,json.dumps(body).encode() if body else None,headers)
    try:
        with urllib.request.urlopen(req,timeout=45) as r: return json.load(r)
    except urllib.error.HTTPError as err:
        data=json.loads(err.read())
        print(p,err.code,str(data.get('detail',''))[:160],[(v.get('location'),v.get('message','')[:95]) for v in data.get('errors',[])])
        raise SystemExit(1)
admin=api('auth/setup',dict(username=env['SIM_USER'],email='editor@example.test',password=env['SIM_PASS'],create_default_profile=True,default_profile_name=env['SIM_USER']))
token=admin['access_token']
headers['Authorization']='Bearer '+token
profile=str(api('profiles')['items'][0]['id'])
headers['X-Profile-Id']=profile
temp=pathlib.Path(env['RUNNER_TEMP'])
(temp/'test-token').write_text(token)
(temp/'test-profile').write_text(profile)
for name,path in [('Movies','MEDIA'),('Series','SERIES')]:
    response=api('libraries',dict(name=name,type=name.lower(),paths=[env[path]],realtime_monitoring=False,chapter_thumbnails_enabled=False,intro_detection_enabled=False))
    print('Created',name)
time.sleep(3)
