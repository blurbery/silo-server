import os, pathlib, subprocess
os.environ.update(SILO_TEST_DATABASE_URL=os.environ['DATABASE_URL'],CGO_ENABLED="0")
passed=True
for package,name in [('markers','TestContributionStoreLeavesOutPartsOfASplitEpisode'),('downloads','TestMergeDuplicateDeviceDownloadsDB')]:
    result=subprocess.run(['go','test','-trimpath','-tags','silo_node','-count=1','-v','-run','^'+name+'$','./internal/'+package],cwd='../source',stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    text=result.stdout
    expected='--- FAIL: ' if os.environ["REV"]=='before' else '--- PASS: '
    for line in text.splitlines():
        if any(word in line for word in ('retained=', 'submission status=', 'file: ', '--- FAIL:', '--- SKIP:', '--- PASS:', 'duplicate key', 'violates unique', 'ERROR:', '[build failed]', '.go:')): print(line[:210])
    if expected+name+' (' not in text or ('--- SKIP: '+name) in text or (result.returncode and os.environ['REV']=='after'):
        print('Unexpected result in',package)
        passed=False
    (pathlib.Path(os.environ['OUT'])/(package+'.txt')).write_text(text[-5000:])
raise SystemExit(0 if passed else 1)
