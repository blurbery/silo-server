// Run only on a disposable, local Silo instance with its own database and synthetic library.
// Capture the real web client. The only traffic shaping is a delayed replan response in case 8.
import { chromium } from 'playwright';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, statSync, copyFileSync, writeFileSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { createHash } from 'node:crypto';
import { setTimeout as hold } from 'node:timers/promises';

const { REV, DATABASE_URL, OUT, BASE_URL, SIM_USER, SIM_PASS } = process.env;
const tmp = mkdtempSync(join(tmpdir(), 'silo-audio-'));
const out = join(OUT, 'audio');
mkdirSync(out, {recursive:true});
const layouts = {desktop:{width:1280,height:720}, mobile:{width:390,height:844}};
const scenarios = ['version', 'reselect'];
const results = [];
const files = {};
const quote = value => "'" + String(value).replaceAll("'", "''") + "'";
function sql(query) {
  return execFileSync('psql', ['-XAtq','-v','ON_ERROR_STOP=1',DATABASE_URL], {
    input:query, stdio:['pipe','pipe','pipe'], encoding:'utf8',
  }).trim();
}
function generate(height) {
  const width = height === 720 ? 1280 : 854;
  const languages = height === 720 ? ['es','en'] : ['en','es'];
  const file = join(tmp, height+'p.mp4');
  const slate = 'color=c=0x112c42:size='+width+'x'+height+':rate=24:duration=90,'
    + 'drawgrid=w=64:h=64:t=1:c=0x8dd7ef@0.15,'
    + 'drawtext=text=Audio Check:fontcolor=white:fontsize=h/14:x=(w-tw)/2:y=h*0.36,'
    + 'drawtext=text='+height+'p:fontcolor=0x8dd7ef:fontsize=h/20:x=(w-tw)/2:y=h*0.47,'
    + 'drawtext=text=•:fontcolor=0x87f3c1:fontsize=h/9:x=w*(0.5+0.22*sin(t*1.6))-tw/2:y=h*0.56';
  const args = ['-nostdin','-v','error','-f','lavfi','-i',slate];
  for(const language of languages) {
    args.push('-f','lavfi','-i','sine=frequency='+(language==='en'?440:880)+':sample_rate=48000:duration=90');
  }
  args.push('-map','0:v','-map','1:a','-map','2:a','-c:v','libx264','-profile:v','main',
    '-pix_fmt','yuv420p','-preset','veryfast','-g','48','-threads','2','-c:a','aac',
    '-b:a','96k','-ac','2','-af','volume=0.25','-movflags','+faststart');
  languages.forEach((lang,i) => args.push('-metadata:s:a:'+i,'language='+(lang==='en'?'eng':'spa'),
    '-disposition:a:'+i,lang==='en'?'default':'0'));
  try {
    execFileSync('ffmpeg',[...args,file],{stdio:'pipe'});
  } catch (error) {
    if(!/font|drawtext/i.test(String(error.stderr))) throw error;
    // Runners lacking drawtext still have a moving synthetic signal at each native resolution.
    args[args.indexOf(slate)]='testsrc2=size='+width+'x'+height+':rate=24:duration=90';
    execFileSync('ffmpeg',['-y',...args,file],{stdio:'pipe'});
  }
  const info = JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-show_format','-of','json',file]));
  const video = info.streams.find(s=>s.codec_type==='video');
  const vtracks = [{codec:video.codec_name,width:video.width,height:video.height,profile:video.profile,
    level:video.level,pixel_format:video.pix_fmt,bit_depth:8,frame_rate:'24',bitrate:+video.bit_rate}];
  const tracks = info.streams.filter(s=>s.codec_type==='audio').map(s=>({
    language:s.tags.language==='eng'?'en':'es', default:!!s.disposition.default, codec:s.codec_name,
    channels:s.channels,layout:s.channel_layout,sample_rate:+s.sample_rate,profile:s.profile,bitrate:+s.bit_rate,
  }));
  if(tracks.length!==2 || !tracks.every((t,i)=>t.language===languages[i]&&t.default===(t.language==='en'))) {
    throw Error('fixture tracks');
  }
  return {file,tracks,vtracks,bitrate:+info.format.bit_rate,hash:createHash('sha256').update(readFileSync(file)).digest('hex')};
}
function seed() {
  const folder = sql("SELECT id FROM media_folders WHERE type='movies' AND name='Movies' AND enabled LIMIT 1");
  if(!/^\d+$/.test(folder)) throw Error('movies folder');
  const root=sql("SELECT path FROM media_folder_paths WHERE media_folder_id="+folder+" ORDER BY id LIMIT 1")||process.env.MEDIA;
  if(!root || !statSync(root).isDirectory()) throw Error('movie root');
  const versions = {720:generate(720),480:generate(480)};
  for(const layout of Object.keys(layouts)) for(const scenario of scenarios) {
    const id = 'audio-'+scenario+'-'+layout;
    const title = scenario==='version'?'Audio Check · Editions':'Audio Check · Tracks';
    sql("INSERT INTO media_items (content_id,type,title,status,overview) VALUES ("+quote(id)+",'movie',"+
      quote(title)+",'matched','Two test tones. English plays at 440 Hz and Spanish at 880 Hz.');"+
      "INSERT INTO media_item_libraries (content_id,media_folder_id) VALUES ("+quote(id)+","+folder+");");
    for(const h of scenario==='version'?[720,480]:[480]) {
      const v = versions[h];
      const dest = join(root,id+'-'+h+'p.mp4');
      copyFileSync(v.file,dest);
      const meta = statSync(dest);
      const values = [quote(id),folder,quote(dest),meta.size,quote(meta.mtime.toISOString()),quote(v.hash),
        "'h264'","'aac'",quote(h+'p'),2,'false',"'mp4'",90,v.bitrate,quote(JSON.stringify(v.vtracks)),
        quote(JSON.stringify(v.tracks)),"'[]'","'[]'","'ffprobe'","now()",quote(root),quote(root)];
      const fileId = sql("INSERT INTO media_files (content_id,media_folder_id,file_path,file_size,file_modified_at,file_hash,"+
        "codec_video,codec_audio,resolution,audio_channels,hdr,container,duration,bitrate,video_tracks,audio_tracks,"+
        "subtitle_tracks,external_subtitles,probe_source,probe_updated_at,canonical_root_path,observed_root_path) VALUES ("+
        values.join(',')+") RETURNING id");
      files[fileId] = {height:h,tracks:v.tracks};
    }
  }
}

async function moving(page) {
  await page.waitForFunction(() => [...document.querySelectorAll('video')].some(v =>
    v.readyState>=2 && !v.paused && v.currentTime>0.2 && v.videoWidth>0),null,{timeout:18000});
  const at = () => page.evaluate(() => {
    const v = [...document.querySelectorAll('video')].find(el=>!el.paused && el.videoWidth>0);
    return v ? {height:v.videoHeight, time:+v.currentTime.toFixed(2)} : null;
  });
  const a = await at();
  await hold(550);
  const b = await at();
  return {height:b?.height, advancing:!!a && !!b && b.time>a.time};
}
// Sample a clone of the media element's audio. The original stream and audio routing stay untouched.
async function frequency(page) {
  return page.evaluate(async()=>{
    const v = [...document.querySelectorAll('video')].find(el=>!el.paused && el.videoWidth>0);
    if(!v?.captureStream) return null;
    let stream, ctx;
    try {
      stream=v.captureStream();
      if(!stream.getAudioTracks().length) return null;
      ctx=new AudioContext();
      const input=ctx.createMediaStreamSource(stream);
      const meter=ctx.createAnalyser();
      meter.fftSize=8192;
      input.connect(meter);
      await Promise.race([ctx.resume(),new Promise(r=>setTimeout(r,400))]);
      await new Promise(r=>setTimeout(r,380));
      const bins=new Float32Array(meter.frequencyBinCount);
      meter.getFloatFrequencyData(bins);
      const max=Math.max(...bins);
      return max > -85 ? Math.round(bins.indexOf(max)*ctx.sampleRate/meter.fftSize) : null;
    } catch { return null; }
    finally {
      stream?.getTracks().forEach(t=>t.stop());
      if(ctx) await ctx.close();
    }
  }).catch(()=>null);
}

async function listen(browser, layout, scenario) {
  const viewport = layouts[layout];
  const name = REV+'-'+scenario+'-'+layout;
  const record = {rev:REV,layout,scenario,requests:[],plans:[],stage:'sign in',status:'incomplete'};
  results.push(record);
  const context = await browser.newContext({baseURL:BASE_URL,viewport,locale:'en-US',colorScheme:'dark',
    isMobile:layout==='mobile',hasTouch:layout==='mobile',deviceScaleFactor:1,
    recordVideo:{dir:tmp,size:viewport}});
  context.setDefaultTimeout(9000);
  let page, clip;
  const release = Promise.withResolvers();
  const pending = Promise.withResolvers();
  const tasks = [];
  try {
    // Never export the sign-in recording. The second tab belongs to the same disposable browser context.
    const login = await context.newPage();
    await login.goto('/login');
    await login.locator('#username').fill(SIM_USER);
    await login.locator('#password').fill(SIM_PASS);
    await login.locator('form button[type="submit"]').click();
    await login.waitForURL(at=>at.pathname!=='/login' && at.pathname!=='/profiles',{timeout:20000});
    await login.waitForLoadState('networkidle',{timeout:3500}).catch(()=>{});
    page = await context.newPage();
    await login.close();
    const starts = /\/api\/v2\/playback\/start(?:\?|$)/;
    const replans = /\/api\/v2\/playback\/[^/]+\/replan(?:\?|$)/;
    const shot = suffix => page.screenshot({path:join(out,name+'-'+suffix+'.png'),timeout:5000});
    const body = req => {try{return req.postDataJSON()||{}}catch{return {}}};
    const decisions = res => starts.test(res.url()) || replans.test(res.url());
    const specific = (re,op) => res => re.test(res.url()) && res.request().method()==='POST' &&
      (!op || body(res.request()).operation===op);
    page.on('request',req=>{
      if(!decisions(req) || req.method()!=='POST') return;
      const b=body(req);
      record.requests.push(starts.test(req.url()) ? {action:'start',height:files[b.file_id]?.height,
        audio_track_index:b.audio_track_index??'omitted'} : {action:b.operation,audio:b.selected_tracks?.audio?.index});
    });
    page.on('response',res=>{
      if(!decisions(res) || res.request().method()!=='POST') return;
      const item={status:res.status()};
      record.plans.push(item);
      tasks.push(res.json().then(json=>{
        const plan=json.playback_plan;
        const file=files[plan?.effective_media_file_id];
        item.height=file?.height;
        item.audio=plan?.selected_tracks?.audio?.index;
        item.language=file?.tracks[item.audio]?.language;
      }).catch(()=>{}));
    });
    if(scenario==='reselect') {
      let held=false;
      await page.route(replans,async route=>{
        if(held || body(route.request()).operation!=='track_change') return route.continue();
        held=true;
        try {
          const response=await route.fetch();
          pending.resolve(true);
          const ok = await Promise.race([release.promise,hold(12000,false)]);
          record.returnedBeforeRelease=!!ok;
          await route.fulfill({response});
        } catch { pending.resolve(false); await route.abort().catch(()=>{}); }
      });
    }
    record.stage='open title';
    await page.goto('/item/audio-'+scenario+'-'+layout, {waitUntil:'domcontentloaded'});
    const actions=page.locator('.detail-action-bar:visible').first();
    await actions.waitFor({timeout:20000});
    const trigger=actions.locator('.detail-stream-actions button').filter({hasText:/^Audio/i}).first();
    await trigger.waitFor();
    if(scenario==='version') {
      record.stage='select source';
      const versions=actions.locator('.detail-stream-actions button').filter({hasText:/^Version/i}).first();
      await versions.click();
      await page.getByRole('dialog').getByRole('button',{name:/^720p/i}).first().click();
      record.stage='select English';
      await trigger.click();
      const english=page.getByRole('dialog').getByRole('button',{name:/^English/i}).first();
      await english.waitFor();
      await hold(550);
      await english.click();
      if(await trigger.getAttribute('aria-expanded')==='true') await trigger.click();
      await hold(450);
    }
    await shot('detail');
    record.stage='start playback';
    const start=page.waitForResponse(specific(starts),{timeout:22000}).catch(()=>null);
    await actions.locator('.detail-primary-actions button').first().click();
    if(!(await start)?.ok()) throw Error('start');
    record.stage='first frame';
    record.initialVideo=await moving(page);
    record.initialHz=await frequency(page);
    const show=async()=>{
      await page.mouse.move(38,112);
      await page.mouse.move(viewport.width*0.52,viewport.height*0.44,{steps:4});
    };
    const tracks=page.locator('button.hud-item[role="menuitemradio"]');
    const openAudio=async()=>{
      await show();
      const direct=page.locator('button[aria-label^="Audio tracks"]');
      if(await direct.count()) await direct.first().click();
      else {
        await page.locator('button[aria-label="More player options"]').first().click();
        await page.getByText('Audio tracks',{exact:true}).first().click();
      }
      await tracks.nth(1).waitFor();
    };
    const checked=()=>tracks.evaluateAll(rows=>rows.findIndex(x=>x.getAttribute('aria-checked')==='true'));
    if(scenario==='version') {
      record.stage='switch versions';
      await show();
      await page.locator('button.hud-icon-btn--labeled[aria-haspopup="menu"]').first().click();
      const alternative=page.locator('button[role="menuitem"].hud-item:not([aria-current])').filter({
        has:page.locator('span[title]'),
      }).first();
      await alternative.waitFor();
      await alternative.scrollIntoViewIfNeeded();
      await hold(500);
      await shot('source');
      const swapped=page.waitForResponse(specific(starts),{timeout:22000}).catch(()=>null);
      await alternative.click();
      if(!(await swapped)?.ok()) throw Error('replacement');
    } else {
      record.stage='open audio';
      await openAudio();
      record.initialCheck=await checked();
      await hold(550);
      await shot('initial');
      record.stage='choose Spanish';
      await tracks.nth(1).click();
      if(!await Promise.race([pending.promise,hold(12000,false)])) throw Error('first request');
      record.stage='choose English while Spanish is pending';
      await openAudio();
      await hold(300);
      const first=page.waitForResponse(specific(replans,'track_change'),{timeout:18000}).catch(()=>null);
      await tracks.nth(0).click();
      release.resolve(true);
      if(!(await first)?.ok()) throw Error('first decision');
      if(REV==='after' && record.requests.filter(r=>r.action==='track_change').length<2) {
        await page.waitForResponse(specific(replans,'track_change'),{timeout:5500}).catch(()=>{});
      }
    }
    // Give the new transport time to attach, then check that video time advances.
    record.stage='confirm playback';
    await hold(1600);
    record.finalVideo=await moving(page);
    record.finalHz=await frequency(page);
    record.stage='confirm active audio';
    await openAudio();
    record.finalCheck=await checked();
    await hold(700);
    await shot('result');
    await hold(950);
    await Promise.all(tasks);
    const requested=record.requests.filter(r=>r.action==='start');
    const changes=record.requests.filter(r=>r.action==='track_change');
    const target=REV==='before'?1:0;
    const finalPlan=record.plans.at(-1);
    const matched=scenario==='version'
      ? requested.length===2 && requested[0].height===720 && requested[0].audio_track_index===1 &&
        requested[1].height===480 && requested[1].audio_track_index===(REV==='before'?1:'omitted')
      : record.initialCheck===0 && record.returnedBeforeRelease &&
        changes.map(c=>c.audio).join(',')===(REV==='before'?'1':'1,0');
    record.status=matched && record.finalCheck===target && finalPlan?.audio===target &&
      record.initialVideo.advancing && record.finalVideo.advancing &&
      (!record.finalHz || Math.abs(record.finalHz-(target===0?440:880))<15)
      ? 'confirmed':'inspect';
    record.stage='finished';
    clip=page.video();
  } catch(error) {
    record.error=error.name;
    if(page && !page.isClosed() && /^\/(?:watch|item)\//.test(new URL(page.url()).pathname)) {
      await page.screenshot({path:join(out,name+'-diagnostic.png'),timeout:4500}).catch(()=>{});
      record.elements=await page.evaluate(()=>({
        detail:document.querySelectorAll('.detail-action-bar').length,
        menuButtons:document.querySelectorAll('button.hud-item').length,
        videos:[...document.querySelectorAll('video')].map(v=>({
          width:v.videoWidth,ready:v.readyState,paused:v.paused,error:v.error?.code,
        })),
      })).catch(()=>null);
    }
  } finally {
    release.resolve(false);
    await context.close().catch(()=>{});
    if(clip) {
      try {
        const saved=await clip.path();
        execFileSync('ffmpeg',['-nostdin','-v','error','-i',saved,'-an','-c:v','libx264','-preset','veryfast',
          '-crf','19','-threads','2','-pix_fmt','yuv420p','-movflags','+faststart',join(out,name+'.mp4')],{stdio:'pipe'});
        record.clip='mp4';
      } catch {
        await clip.saveAs(join(out,name+'.webm'));
        record.clip='webm';
      }
    }
    console.log(JSON.stringify(record));
    writeFileSync(join(out,REV+'-audio.json'),JSON.stringify(results,null,2));
  }
}

let browser;
let stage='environment';
try {
  if(!['before','after'].includes(REV)||!['localhost','127.0.0.1'].includes(new URL(BASE_URL).hostname)||
     !['localhost','127.0.0.1'].includes(new URL(DATABASE_URL).hostname)) throw Error('local simulation required');
  stage='generate fixtures';
  seed();
  stage='launch chrome';
  browser=await chromium.launch({channel:'chrome',args:['--autoplay-policy=no-user-gesture-required']});
  for(const layout of Object.keys(layouts)) for(const scenario of scenarios) {
    stage=scenario+' '+layout;
    try { await listen(browser,layout,scenario); }
    catch(error) { console.log(stage,error.name); process.exitCode=1; }
  }
  if(results.some(r=>r.status!=='confirmed')) process.exitCode=1;
} catch(error) {
  // Avoid dumping command arguments, session values or paths into public workflow logs.
  const detail=error.stderr?.toString()||'';
  const diagnostic=detail.match(/(?:ERROR:\s+|Error (?:applying|initializing) )([^\n]{1,120})/)?.[1];
  const safe=diagnostic?.match(/^(?:column|relation|table|filter|option) ["']?[a-zA-Z0-9_]+["']?/i);
  console.log('Audio simulation stopped during '+stage+' ('+error.name+').',safe?.[0]||'');
  process.exitCode=1;
} finally {
  await browser?.close();
}
