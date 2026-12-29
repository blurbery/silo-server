// Capture the real Watch Party host in a temporary Silo library on a CI runner.
// No interceptors. The first scheduled play tells us when to press Right again.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const { BASE_URL, SIM_USER, SIM_PASS, REV, DATABASE_URL, OUT } = process.env;
const run = (bin, args, input) => execFileSync(bin, args, {
  encoding: "utf8", input, stdio: ["pipe", "pipe", "pipe"], timeout: 90000,
});
const sql = (input, ...args) => run("psql", ["-XqAt", "-v", "ON_ERROR_STOP=1", DATABASE_URL, ...args], input).trim();
const ffmpeg = (...args) => run("ffmpeg", ["-v","error","-nostdin","-y",...args]);
const round = n => Number(n.toFixed(3));

function seed() {
  const folder = sql(`SELECT p.path FROM media_folder_paths p JOIN media_folders f ON f.id = p.media_folder_id
    WHERE f.name = 'Movies' ORDER BY p.id LIMIT 1;`);
  if (!folder || !existsSync(folder)) throw Error("Missing Movies root");
  const movie = join(folder, "Two Seeks (2026).mp4");
  const font = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf";
  const clock = existsSync(font)
    ? ["-vf", `drawtext=fontfile=${font}:text='%{pts\\:hms}':x=(w-tw)/2:y=(h-th)/2:fontsize=40:fontcolor=white:box=1:boxcolor=black@0.8:boxborderw=10`]
    : [];
  const generate = filters => ffmpeg("-f","lavfi","-i","testsrc2=size=640x360:rate=24",
    "-f","lavfi","-i","anullsrc=channel_layout=stereo:sample_rate=48000", "-t","100", ...filters,
    "-c:v","libx264","-preset","veryfast","-crf","29","-g","24","-pix_fmt","yuv420p",
    "-c:a","aac","-b:a","96k","-metadata:s:a:0","language=eng","-movflags","+faststart", movie);
  try { generate(clock); } catch (err) {
    if (!clock.length || !/drawtext/.test(String(err.stderr))) throw err;
    console.log("Drawing the media clock failed. Using the player's time indicator.");
    generate([]);
  }
  const size = statSync(movie).size;
  const hash = createHash("sha256").update(readFileSync(movie)).digest("hex");
  sql(`BEGIN;
    INSERT INTO media_items (content_id,type,title,year,status,content_rating,content_rating_age)
      VALUES ('two-seeks','movie','Two Seeks',2026,'matched','G',0);
    INSERT INTO media_item_libraries (content_id,media_folder_id)
      SELECT 'two-seeks',id FROM media_folders WHERE name='Movies';
    INSERT INTO media_files (media_folder_id,file_path,canonical_root_path,content_id,container,resolution,
        duration,file_size,file_hash,codec_video,codec_audio,audio_channels,hdr,bitrate,
        subtitle_tracks,external_subtitles,video_tracks,audio_tracks,probe_source,probe_updated_at)
      SELECT id,:'movie',:'folder','two-seeks','mp4','360p',100,${size},'${hash}','h264','aac',2,false,${Math.round(size * 8 / 100)},
        '[]','[]','[{"codec":"h264","width":640,"height":360,"frame_rate":"24/1","profile":"High","level":30,"video_range":"SDR"}]',
        '[{"codec":"aac","channels":2,"layout":"stereo","language":"en","default":true,"sample_rate":48000}]','ffprobe',now()
        FROM media_folders WHERE name='Movies';
    COMMIT;`, "-v", "movie=" + movie, "-v", "folder=" + folder);
}

// Capture only the player's visible lifetime. Preserve frame times, including
// a frozen clock, without recording sign-in, room credentials or setup.
async function record(page, viewport, output) {
  const dir = mkdtempSync(join(tmpdir(),"player-"));
  const client = await page.context().newCDPSession(page);
  const frames = [];
  client.on("Page.screencastFrame", ({data,metadata,sessionId}) => {
    void client.send("Page.screencastFrameAck",{sessionId}).catch(()=>{});
    const time = metadata.timestamp ?? Date.now()/1000;
    if (frames.length && time - frames.at(-1).time < 1/25) return;
    const file = frames.length+".jpg";
    writeFileSync(join(dir,file),Buffer.from(data,"base64"));
    frames.push({time,file});
  });
  await client.send("Page.startScreencast",{
    format:"jpeg",quality:88,maxWidth:viewport.width,maxHeight:viewport.height,
  });
  return async () => {
    await client.send("Page.stopScreencast");
    await client.detach();
    if (frames.length < 2) throw Error("Too few video frames");
    const list = frames.map(({time,file},i) =>
      "file "+file+"\nduration "+Math.max(0.04,(frames[i+1]?.time ?? Date.now()/1000)-time)
    ).join("\n")+"\nfile "+frames.at(-1).file+"\n";
    writeFileSync(join(dir,"frames.txt"),list);
    ffmpeg("-f","concat","-safe","1","-i",join(dir,"frames.txt"),
      "-vf","fps=25,pad=ceil(iw/2)*2:ceil(ih/2)*2","-c:v","libx264","-crf","20",
      "-preset","veryfast","-pix_fmt","yuv420p","-movflags","+faststart",output);
  };
}

async function capture(browser, name, viewport) {
  const base = join(OUT,"group-"+REV+"-"+name);
  const context = await browser.newContext({viewport, colorScheme:"dark", ignoreHTTPSErrors:true,
    isMobile:name==="mobile", hasTouch:name==="mobile", locale:"en-US"});
  const page = await context.newPage();
  page.setDefaultTimeout(16000);
  const report = { revision:REV, viewport, participants:1, steps:[], transport:[], errors:[] };
  const step = label => { report.steps.push(label); console.log(name,label); };
  page.on("response", r => {
    const {pathname} = new URL(r.url());
    if (r.status() >= 400 && pathname.startsWith("/api/v2/"))
      report.errors.push([r.request().method(),pathname.split("/")[3],r.status()]);
  });
  let recording, started, firstPlay, final;
  const requests = [];
  const commands = [];
  page.on("websocket", ws => {
    if (!ws.url().includes("/watch-together/")) return;
    for (const dir of ["framesent","framereceived"]) {
      ws.on(dir, ({payload}) => {
        let msg;
        try { msg=JSON.parse(String(payload)); } catch { return; }
        if (!started) return;
        const at = Date.now();
        if (dir==="framesent" && msg.type==="transport_request" && msg.action==="seek") {
          const event = {ms:at-started, from:"host", action:"seek", paused:msg.is_paused, position:round(msg.position_seconds)};
          if (firstPlay) event.msBeforeFirstPlay = firstPlay - at;
          requests.push(event);
          report.transport.push(event);
        }
        if (dir!=="framereceived" || msg.type!=="transport_command") return;
        const cmd = msg.command;
        const event = {ms:at-started, from:"server", action:cmd.action, state:cmd.playback_state,
          position:round(cmd.position_seconds), leadMs:Date.parse(cmd.execute_at)-at};
        commands.push(event);
        report.transport.push(event);
        const seeks = commands.filter(e=>e.action==="seek").length;
        if (seeks===1 && cmd.action==="play" && !firstPlay) {
          firstPlay = Date.parse(cmd.execute_at);
          void page.keyboard.press("ArrowRight").catch(()=>{ report.secondPressFailed=true; });
        }
        if (seeks>=2 && !final && ["play","pause"].includes(cmd.action)) final=event;
      });
    }
  });

  const clock = async () => page.evaluate(() => {
    const v = [...document.querySelectorAll("video")].find(x => x.duration > 50);
    return v ? {paused:v.paused,time:Number(v.currentTime.toFixed(3)),ready:v.readyState} : null;
  });
  let room;
  try {
    step("Sign in");
    await page.goto(BASE_URL+"/login");
    await page.locator("#username").fill(SIM_USER);
    await page.locator("#password").fill(SIM_PASS);
    await page.locator('form button[type="submit"]').click();
    await page.waitForURL(u=>u.pathname!=="/login" && u.pathname!=="/profiles");
    step("Open two-seek fixture");
    await page.goto(BASE_URL+"/item/two-seeks");
    await page.getByRole("button",{name:"More actions", exact:true}).first().click();
    step("Open Watch Party sheet");
    await page.getByRole("menuitem",{name:"Start a Watch Party"}).click();
    step("Stage the film");
    await page.getByRole("button",{name:"Create party & copy invite"}).click();
    await page.waitForURL(u=>u.pathname.startsWith("/rooms/"));
    room = new URL(page.url()).pathname.split("/")[2];
    step("Start a host-only party");
    await page.getByRole("button",{name:/^(Start alone anyway|Start from beginning)$/}).first().click();
    step("Wait for playback");
    await page.waitForFunction(()=>[...document.querySelectorAll("video")]
      .some(v=>v.duration>50 && v.readyState>=2),null,{timeout:40000});
    const moving = ()=>page.waitForFunction(()=>[...document.querySelectorAll("video")]
      .some(v=>v.duration>50 && v.readyState>=3 && !v.paused && !v.seeking && v.currentTime>2),
      null,{timeout:12000});
    try { await moving(); } catch {
      if ((await clock())?.paused) await page.keyboard.press("k");
      await moving();
    }
    // The lobby's short-lived invite toast can contain the room code.
    await page.locator("[data-sonner-toast]").first().waitFor({state:"hidden",timeout:12000});
    await page.mouse.move(viewport.width*0.65,viewport.height*0.79);
    await page.evaluate(()=>document.fonts.ready);
    recording = await record(page,viewport,base+".mp4");
    report.initial = await clock();
    await page.screenshot({path:base+"-playing.png"});
    await delay(1200);
    step("Skip forward twice across the scheduled restart");
    started = Date.now();
    await page.keyboard.press("ArrowRight");
    for (let i=0;i<300 && !final;i++) await delay(50);
    if (!final) throw Error("Missing commands");
    // Observe the media clock after dispatch, leaving time for playback to advance.
    await delay(Math.max(0,started+final.ms+final.leadMs-Date.now())+500);
    await page.mouse.move(viewport.width*0.68,viewport.height*0.68);
    report.sample = await clock();
    await delay(1500);
    report.outcome = await clock();
    await page.screenshot({path:base+"-result.png"});
    await delay(700);
    step("Encode playback capture");
    await recording();
    recording = null;
    report.verified = requests.length===2 && requests[0].paused===false &&
      requests[1].paused===true && requests[1].msBeforeFirstPlay>0 &&
      Math.abs(requests[1].position-final.position)<1 &&
      (REV==="before"
        ? final.action==="pause" && report.outcome?.paused===true && Math.abs(report.outcome.time-report.sample.time)<0.1
        : final.action==="play" && report.outcome?.paused===false && report.outcome.time-report.sample.time>0.75);
    if (!report.verified) process.exitCode=1;
  } catch (err) {
    report.failedStep = report.steps.at(-1);
    report.failure = err.name;
    report.verified = false;
    process.exitCode=1;
    if (recording) await recording().catch(()=>{});
    if (started) await page.screenshot({path:base+"-incomplete.png"}).catch(()=>{});
    // Restrict diagnostics to non-sensitive state, never error text, URLs or cookies.
    report.video = await clock().catch(()=>null);
    report.buttonCount = await page.getByRole("button").count().catch(()=>null);
    report.playbackControls = await page.getByRole("button",{name:/^play|^pause|^start|^resume/i}).count().catch(()=>null);
  } finally {
    writeFileSync(base+".json",JSON.stringify(report,null,2));
    console.log(JSON.stringify(report));
    await context.close();
    if (room && /^[a-f0-9-]+$/i.test(room) && process.env.SIM_TOKEN && process.env.SIM_PROFILE) {
      await browser.newContext({ignoreHTTPSErrors:true}).then(async ctx=>{
        await ctx.request.delete(BASE_URL+"/api/v2/watch-together/rooms/"+room, {
          headers:{"Authorization":"Bearer "+process.env.SIM_TOKEN,"X-Profile-Id":process.env.SIM_PROFILE},
        }).catch(()=>{});
        await ctx.close();
      });
    }
  }
}

let browser;
try {
  seed();
  browser = await chromium.launch({channel:"chrome",args:["--autoplay-policy=no-user-gesture-required"]});
  await capture(browser,"desktop",{width:1280,height:720});
  await capture(browser,"mobile",{width:390,height:844});
} catch(err) {
  // A failed SQL invocation can contain the connection string in its command line.
  const stage = ["ffmpeg","psql"].find(bin=>err.cmd?.startsWith(bin)) ?? "browser or library setup";
  const sqlError = String(err.stderr).match(/ERROR: {1,2}([^\n]+)/)?.[1]?.split(/["']/)[0]?.slice(0,55);
  console.log("Watch Party fixture failed",stage,err.name,err.status??"",sqlError??"");
  process.exitCode=1;
} finally {
  if (browser) await browser.close();
}
