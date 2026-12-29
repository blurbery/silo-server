// Ephemeral fixtures for a fresh Silo instance in a GitHub Actions job.
// Only Silo's scanner populates the sidecars. All selections and inbox
// deliveries come from the live v2 API and unmodified web app.
import { chromium, request } from "playwright";
import { execFileSync } from "node:child_process";
import { join, basename } from "node:path";
import { mkdirSync, writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { setTimeout as pause } from "node:timers/promises";

const {BASE_URL, DATABASE_URL, SIM_TOKEN, SIM_PROFILE, SIM_USER, SIM_PASS, OUT, REV, MEDIA, SERIES} = process.env;
const movieId = "catalog-sea-glass";
const show = "catalog-morning-tide", e1 = show + "-e1", e2 = show + "-e2";
const report = { revision: REV, scans: [], captures: [], issues: [] };
const output = name => join(OUT, REV + "-" + name);
mkdirSync(OUT, { recursive: true });
function save() {
  writeFileSync(output("catalog.json"), JSON.stringify(report, null, 2) + "\n");
}
class Note extends Error {}
function check(ok, note) { if (!ok) throw new Note(note); }
async function run(step, action) {
  try {
    const result = await action();
    console.log("catalog", step, "complete");
    return result;
  } catch (e) {
    // Never print HTTP headers, full API replies, login UI or connection strings.
    const why = e instanceof Note ? e.message : [e.name, e.code ?? "", e.message?.split(":")[0]?.match(/^[A-Za-z.]{1,38}$/)?.[0]].filter(Boolean).join(" ");
    report.issues.push({step, why});
    console.warn("catalog", step, why);
  } finally { save(); }
}
function db(statement) {
  try {
    return execFileSync("psql", [DATABASE_URL, "-XqAt", "-v", "ON_ERROR_STOP=1", "-f", "-"],
      {input: statement + "\n", encoding:"utf8", stdio:"pipe", timeout:15000}).trim();
  } catch (e) {
    const detail = String(e.stderr ?? "").match(/ERROR:\s*([^\n]+)/)?.[1] ?? "";
    throw new Note("Fixture query failed " + detail.replace(/".*?"|'.*?'|\/\S+/g, "…").slice(0,90));
  }
}
const quote = x => "'" + String(x).replaceAll("'", "''") + "'";
function library(name) {
  const id = db("SELECT id FROM media_folders WHERE enabled AND name = " + quote(name) + " LIMIT 1;");
  check(/^\d+$/.test(id), "Missing " + name + " library");
  return id;
}
const api = await request.newContext({
  baseURL: BASE_URL, ignoreHTTPSErrors: true, timeout: 20000,
  extraHTTPHeaders: {Authorization: "Bearer " + SIM_TOKEN, "X-Profile-Id": SIM_PROFILE, Accept:"application/json"}
});
async function call(path, data) {
  const res = data === undefined ? await api.get("/api/v2/" + path) : await api.post("/api/v2/" + path, {data});
  check(res.ok(), path.split("/")[0] + " HTTP " + res.status());
  return res.json();
}
async function until(fn, ms, reason) {
  const end = Date.now() + ms;
  do {
    const result = await fn();
    if (result) return result;
    await pause(450);
  } while (Date.now() < end);
  throw new Note(reason);
}
async function scan(library_id, path, label) {
  const start = db("SELECT clock_timestamp();");
  const response = await call("scan", {library_id, path});
  const record = {label, mode: response.mode, status:response.status};
  report.scans.push(record);
  await until(() => {
    const status = db("SELECT status FROM scan_runs WHERE media_folder_id = " + library_id +
      " AND requested_at >= " + quote(start) + " AND mode = " + quote(response.mode) +
      " ORDER BY requested_at DESC LIMIT 1;");
    record.status = status || response.status;
    check(!["failed","cancelled"].includes(status), "Scan " + status);
    return status === "completed";
  }, 65000, "No completed scan in the queue");
}
function video(file, duration, width, height) {
  // Entirely synthetic colour bars and a silent audio track.
  execFileSync("ffmpeg", ["-v","error","-nostdin","-n","-f","lavfi","-i",
    "smptebars=size=" + width + "x" + height + ":rate=24",
    "-f","lavfi","-i","anullsrc=r=48000:cl=stereo","-t",String(duration),
    "-c:v","libx264","-preset","ultrafast","-threads","2","-pix_fmt","yuv420p","-g","24",
    "-c:a","aac","-metadata:s:a:0","language=eng","-movflags","+faststart",file], {stdio:"pipe", timeout:50000});
}

async function subtitles() {
  const lib = library("Movies");
  const dir = join(MEDIA, "Sea Glass (2010)");
  mkdirSync(dir, {recursive:true});
  const base = "Sea.Glass.2010";
  const all = ["", ".CD1", ".CD2"].map(part => join(dir, base + part + ".mp4"));
  const text = base + ".CD2.en.srt";
  writeFileSync(join(dir, text), "1\n00:00:00,100 --> 00:00:05,000\nSecond disc only.\n");
  all.forEach((file, i) => video(file, 36-i, i ? 640 : 1280, i ? 360 : 720));
  await scan(lib, dir, "movie directory");
  const files = JSON.parse(db("SELECT coalesce(json_agg(json_build_object('file',file_path,'tracks',external_subtitles) ORDER BY file_path),'[]') FROM media_files WHERE file_path IN (" + all.map(quote).join(",") + ");"));
  report.scanner = files.map(row => ({file:basename(row.file), sidecarCount:row.tracks?.length ?? 0}));
  check(files.length === 3 && files.some(row=>row.file === all[2] && row.tracks?.length === 1), "Scanner did not discover three files and the second disc sidecar");
  // Give only the standalone cut a local metadata match. This keeps the
  // default file identical for both viewports and revisions without a provider.
  db("BEGIN; INSERT INTO media_items(content_id,type,title,year,genres,status,overview,original_language) VALUES (" +
    quote(movieId) + ",'movie','Sea Glass',2010,'{Drama}','matched','A walk along the shore at low tide.','en');" +
    " INSERT INTO media_item_libraries(content_id,media_folder_id,first_seen_at) VALUES ("+quote(movieId)+","+lib+",now());"+
    " UPDATE media_files SET content_id="+quote(movieId)+" WHERE file_path="+quote(all[0])+"; COMMIT;");
  const detail = await call("catalog/items/" + movieId);
  check(detail.versions?.length === 1, "Expected one standalone cut in the detail response");
  const version = detail.versions[0];
  report.subtitleDetail = {movie:detail.title, file:basename(all[0]), external:(version.subtitle_tracks ?? [])
    .filter(s => s.external).map(s=>({language:s.language, codec:s.codec, file:s.file_name ? basename(s.file_name) : undefined}))};
}

const directName = "Morning.Tide.S01E01.mp4", sharedName = "Morning.Tide.S01E01-E02.mp4";
async function prepareSeries() {
  const lib = library("Series");
  const direct = join(SERIES,directName), shared = join(SERIES,sharedName);
  mkdirSync(SERIES,{recursive:true});
  video(direct, 42, 1280, 720);
  video(shared, 84, 640, 360);
  // Probe media once before assigning the synthetic episode metadata.
  await scan(lib, undefined, "probe series files");
  check(db("SELECT count(*) FROM media_files WHERE file_path IN ("+quote(direct)+","+quote(shared)+");") === "2", "Missing probed episode files");
  // A full scan dispatches its availability detector asynchronously. Wait
  // for it to seed before attaching this fixture to the scanned file rows.
  await until(()=>db("SELECT count(*) FROM notification_library_seed_state WHERE library_id="+lib+";")==="1", 7000, "No initial series seed").catch(()=>{});
  await pause(800);
  db([
    "BEGIN;",
    "INSERT INTO media_items(content_id,type,title,year,genres,status,overview,original_language,season_count) VALUES ("+quote(show)+",'series','Morning Tide',2020,'{Documentary}','matched','Life by the water.','en',1);",
    "INSERT INTO media_item_libraries(content_id,media_folder_id,first_seen_at) VALUES ("+quote(show)+","+lib+",now());",
    "INSERT INTO episodes(content_id,series_id,season_number,episode_number,title,overview,runtime) VALUES ("+quote(e1)+","+quote(show)+",1,1,'Low Water','The tide goes out.',1),("+quote(e2)+","+quote(show)+",1,2,'High Water','The tide returns.',1);",
    "INSERT INTO episode_libraries(episode_id,media_folder_id) VALUES ("+quote(e1)+","+lib+"),("+quote(e2)+","+lib+");",
    "UPDATE media_files SET content_id="+quote(show)+", episode_id="+quote(e1)+", season_number=1, episode_number=1 WHERE file_path IN ("+quote(direct)+","+quote(shared)+");",
    "UPDATE media_files SET multi_episode_start=1, multi_episode_end=2, presentation_kind='multi_episode' WHERE file_path="+quote(shared)+";",
    "COMMIT;"
  ].join("\n"));
  return {lib,shared};
}

function ffmpeg(...args){ execFileSync('ffmpeg',['-nostdin','-v','error',...args],{stdio:'pipe',timeout:30000}); }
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

async function release({lib,shared}) {
  // This is the database state when a viewer has finished E01 and Silo
  // knows E02's metadata but has yet to record an available file for it.
  db([
    "BEGIN;",
    "INSERT INTO notification_library_seed_state(library_id) VALUES ("+lib+") ON CONFLICT DO NOTHING;",
    "INSERT INTO episode_availability(library_id,episode_id,series_id,season_number,episode_number,episode_key) VALUES ("+lib+","+quote(e1)+","+quote(show)+",1,1,1000001) ON CONFLICT DO NOTHING;",
    "INSERT INTO profile_series_interest(user_id,profile_id,library_id,series_id,next_up_candidate,last_completed_episode_key,next_expected_episode_key) SELECT user_id,id,"+lib+","+quote(show)+",true,1000001,1000002 FROM user_profiles WHERE id="+quote(SIM_PROFILE)+" ON CONFLICT (user_id,profile_id,library_id,series_id) DO UPDATE SET next_up_candidate=true,last_completed_episode_key=1000001,next_expected_episode_key=1000002;",
    "COMMIT;"
  ].join("\n"));
  const state = () => JSON.parse(db("SELECT json_build_object('episodes', (SELECT count(*) FROM episode_availability WHERE series_id="+quote(show)+"),'events',(SELECT count(*) FROM release_events WHERE episode_id="+quote(e2)+"),'deliveries',(SELECT count(*) FROM notification_deliveries WHERE episode_id="+quote(e2)+"),'waiting',(SELECT count(*) FROM profile_series_interest WHERE profile_id="+quote(SIM_PROFILE)+" AND series_id="+quote(show)+" AND next_up_candidate));"));
  report.release = {initial:state()};
  check(report.release.initial.episodes === 1 && report.release.initial.waiting === 1,"Unexpected initial viewer or episode state");
  for (const name of ["first","repeat"]) {
    await scan(lib, shared, name + " shared file scan");
    // Availability detection and fanout are asynchronous. An empty result
    // is the expected outcome on the original revision.
    if (name === "first") await until(()=>state().events > 0, 5000, "No event yet").catch(()=>{});
    await pause(900);
    report.release[name] = state();
    const link = db("SELECT count(*) FROM media_files WHERE file_path="+quote(shared)+" AND episode_id="+quote(e1)+" AND multi_episode_start=1 AND multi_episode_end=2 AND missing_since IS NULL;");
    check(link==="1","Shared version changed during file scan");
  }
  if (report.release.repeat.events > 0) {
    await until(()=>db("SELECT count(*) FROM release_events WHERE episode_id="+quote(e2)+" AND processed_at IS NOT NULL;")==="1",105000,"Fanout did not finish");
  }
  report.release.final = state();
  const {items} = await call("notifications");
  report.inbox = items.filter(item=>item.series_id === show).map(item=>({
    type:item.type, episode: item.episode_id===e2 ? "E02" : "other", next_up:item.reason_flags?.next_up
  }));
}

async function createPicks() {
  let picks = await call("shuffles", {scope:{kind:"season",id:show+"-S1"}});
  // A shuffle can start with E02. Advance once to compare the same
  // finishing episode on both revisions.
  if (picks.current.content_id === e2) {
    picks = await call("shuffles/"+picks.id+"/advance", {from_content_id:e2});
  }
  check(picks.current.content_id === e1,"Could not begin with the first episode");
  report.shuffle = [picks.current,picks.next].map(pick=>({title:pick.title,episode:pick.episode_number}));
  return picks;
}

async function take(page, name) {
  await page.evaluate(()=>document.fonts.ready);
  await pause(480);
  check(!/\/(login|profiles)/.test(new URL(page.url()).pathname),"Web login incomplete");
  await page.screenshot({path:output(name+".png")});
  report.captures.push(name+".png");
}

async function capture(browser, name, viewport, ready) {
  const mobile = name === "mobile";
  const context = await browser.newContext({viewport, locale:"en-US",colorScheme:"dark",ignoreHTTPSErrors:true, isMobile:mobile,hasTouch:mobile});
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(16000);
    await page.goto(BASE_URL+"/login");
    await page.locator("#username").fill(SIM_USER);
    await page.locator("#password").fill(SIM_PASS);
    await page.locator('form button[type="submit"]').click();
    await page.waitForURL(url=>!["/login","/profiles"].includes(url.pathname));
    await page.waitForLoadState("networkidle").catch(()=>{});
    if (report.subtitleDetail) await run("subtitle menu "+name, async()=>{
      await page.goto(BASE_URL+"/item/"+movieId);
      const subs = page.locator(".detail-stream-actions button").filter({hasText:/^Subs/i}).first();
      await subs.waitFor();
      await subs.evaluate(el=>el.scrollIntoView({block:"center"}));
      await subs.click();
      const expected = report.subtitleDetail.external.length ? "External" : "No subtitles available.";
      await page.getByText(expected,{exact:true}).first().waitFor();
      await page.getByText("Loading downloaded...",{exact:true}).waitFor({state:"hidden"});
      await take(page,"subtitles-"+name);
    });
    if (report.inbox) await run("notification inbox "+name, async()=>{
      await page.goto(BASE_URL+"/notifications");
      const marker = report.inbox.length ? /Morning Tide|High Water/ : /No notifications yet/;
      await page.getByText(marker).first().waitFor();
      await take(page,"notifications-"+name);
    });
    if (ready) await run("shuffle post-roll "+name, async()=>{
      const picks = await createPicks();
      await page.goto(BASE_URL+"/watch/"+e1+"?shuffle="+encodeURIComponent(picks.id)+"&restart=1");
      const video = page.locator("video").first();
      await video.waitFor({state:"attached"});
      await page.waitForFunction(()=>Array.from(document.querySelectorAll("video")).some(v=>v.readyState>=2 && Number.isFinite(v.duration) && v.duration>4),null,{timeout:25000});
      // Use the media element's seek, never force a player state or UI.
      const end = await record(page,viewport,output("shuffle-"+name+".mp4"));
      await page.evaluate(async()=>{
        const v = Array.from(document.querySelectorAll("video")).find(v=>v.readyState>=2 && Number.isFinite(v.duration) && v.duration>4);
        v.currentTime = v.duration-3;
        if (v.paused) await v.play();
      });
      const expected = picks.next.content_id === e2 ? /Pick Another|Stop shuffling|High Water/ : /There are no more episodes|finished Morning Tide/;
      await page.getByText(expected).first().waitFor({timeout:11000});
      await take(page,"shuffle-"+name);
      await pause(1400);
      await end();
      report.captures.push("shuffle-"+name+".mp4");
    });
  } finally { await context.close(); }
}

try {
  await run("disc sidecar", subtitles);
  const series = await run("series metadata", prepareSeries);
  if (series) {
    await run("release and repeat",()=>release(series));
    await run("compare season picks",createPicks);
  }
  const browser = await chromium.launch({channel:"chrome",args:["--autoplay-policy=no-user-gesture-required"]});
  try {
    for (const [name,viewport] of Object.entries({desktop:{width:1366,height:768},mobile:{width:390,height:844}})) {
      await run("web "+name,()=>capture(browser,name,viewport,series));
    }
  } finally { await browser.close(); }
} finally {
  save();
  await api.dispose();
}
if (report.issues.length) process.exitCode = 1;
