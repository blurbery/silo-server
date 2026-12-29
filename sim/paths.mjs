// Capture real scanner behavior on disposable, generated media only.
import { chromium, request } from "playwright";
import { execFileSync } from "node:child_process";
import { join, dirname } from "node:path";
import { mkdirSync, writeFileSync, mkdtempSync, renameSync, symlinkSync, statSync } from "node:fs";
import { setTimeout as pause } from "node:timers/promises";

const {BASE_URL, DATABASE_URL, SIM_TOKEN, SIM_PROFILE, SIM_USER, SIM_PASS, OUT, REV, MEDIA} = process.env;
const report = { revision: REV, scans: [], captures: [], issues: [] };
const output = name => join(OUT, REV + "-" + name);
mkdirSync(OUT, { recursive: true });
function save() {
  writeFileSync(output("paths.json"), JSON.stringify(report, null, 2) + "\n");
}
class Note extends Error {}
function check(ok, note) { if (!ok) throw new Note(note); }
async function run(step, action) {
  try {
    const result = await action();
    console.log("paths", step, "complete");
    return result;
  } catch (e) {
    // Never print HTTP headers, full API replies, login UI or connection strings.
    const why = e instanceof Note ? e.message : [e.name, e.code ?? "", e.message?.split(":")[0]?.match(/^[A-Za-z.]{1,38}$/)?.[0]].filter(Boolean).join(" ");
    report.issues.push({step, why});
    console.warn("paths", step, why);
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

const now = () => db("SELECT clock_timestamp();");
async function completed(lib, from, mode, label) {
  const row = {label, mode};
  report.scans.push(row);
  await until(()=>{
    row.status = db("SELECT status FROM scan_runs WHERE media_folder_id="+lib+
      " AND requested_at >= "+quote(from)+" AND mode="+quote(mode)+" ORDER BY requested_at LIMIT 1;");
    check(!["cancelled","failed"].includes(row.status),"Scan "+row.status);
    return row.status==="completed";
  }, 70000, "No completed scan in the queue");
}
async function scan(library_id,path,label) {
  const from = now();
  const response = await call("scan",{library_id,path});
  await completed(library_id,from,response.mode,label);
}
function makeMovie(root, title, seconds) {
  const dir=join(root,title);
  mkdirSync(dir,{recursive:true});
  const file=join(dir,title+".mp4");
  execFileSync("ffmpeg",["-v","error","-nostdin","-n","-f","lavfi","-i","testsrc2=size=640x360:rate=24",
    "-f","lavfi","-i","anullsrc=r=48000:cl=stereo","-t",String(seconds),"-c:v","libx264",
    "-threads","2","-crf","26","-preset","veryfast","-pix_fmt","yuv420p","-g","24","-c:a","aac",
    "-metadata:s:a:0","language=eng","-movflags","+faststart",file],{stdio:"pipe",timeout:50000});
  check(statSync(file).size>=131072,"File too small for scanner identity checks");
  return file;
}
function seedMovie(lib, file, id, title, year) {
  check(db("SELECT count(*) FROM media_files WHERE file_path="+quote(file)+" AND media_folder_id="+lib+";")==="1","No scanned file for "+title);
  // Assign synthetic metadata instead of calling an external match provider.
  db("BEGIN; INSERT INTO media_items(content_id,type,title,sort_title,year,genres,status) VALUES ("+
    quote(id)+",'movie',"+quote(title)+","+quote(title)+","+year+",'{Drama}','matched');"+
    " INSERT INTO media_item_libraries(content_id,media_folder_id,first_seen_at) VALUES ("+quote(id)+","+lib+",now()-interval '1 day');"+
    " UPDATE media_files SET content_id="+quote(id)+", match_attempted_at=now() WHERE file_path="+quote(file)+"; COMMIT;");
}
async function linkedCopy() {
  const lib=library("Movies");
  const title="Harbour Lights (2020)";
  const original=makeMovie(MEDIA,title,36);
  makeMovie(MEDIA,"Western Wind (2021)",28);
  await scan(lib,undefined,"original and control");
  seedMovie(lib,original,"path-harbour-lights","Harbour Lights",2020);
  db("UPDATE media_files SET intro_start=3, intro_end=12, intro_markers_source='manual', markers_source='manual' WHERE file_path="+quote(original)+";");
  const fileId=db("SELECT id FROM media_files WHERE file_path="+quote(original)+" AND file_size>=131072 AND coalesce(file_hash,'')<>'' AND file_modified_at IS NOT NULL;");
  check(/^\d+$/.test(fileId),"Source file has no hash or modification time");
  const backupRoot=join(MEDIA,"Backup");
  const backup=join(backupRoot,title,title+".mp4");
  mkdirSync(dirname(backup),{recursive:true});
  execFileSync("cp",["--preserve=timestamps",original,backup],{stdio:"pipe"});
  const sourceStat=statSync(original,{bigint:true});
  const copyStat=statSync(backup,{bigint:true});
  check(sourceStat.size===copyStat.size && sourceStat.mtimeNs===copyStat.mtimeNs,"Backup did not preserve source metadata");
  renameSync(original,original+".offline");
  symlinkSync(original+".unavailable",original);
  await scan(lib,backupRoot,"backup subtree only");
  const observation = file => JSON.parse(db("SELECT coalesce((SELECT json_build_object('sameFileRow',id="+fileId+
      ",'sameTitle',coalesce(content_id='path-harbour-lights',false),'manualIntro',coalesce(intro_markers_source='manual' AND intro_start=3 AND intro_end=12,false)) FROM media_files WHERE file_path="+quote(file)+"),'null'::json);"));
  report.symlink={sameBytesAndTimestamp:true, original:observation(original), backup:observation(backup)};
  check(report.symlink.backup,"The copy was not indexed");
}

async function screen(browser,lib,stage,layout,viewport) {
  const mobile=layout==="mobile";
  const ctx=await browser.newContext({viewport,isMobile:mobile,hasTouch:mobile,ignoreHTTPSErrors:true,colorScheme:"dark",locale:"en-US"});
  try {
    const page=await ctx.newPage();
    page.setDefaultTimeout(15000);
    await page.goto(BASE_URL+"/login");
    await page.locator("#username").fill(SIM_USER);
    await page.locator("#password").fill(SIM_PASS);
    await page.locator('form button[type="submit"]').click();
    await page.waitForURL(url=>!["/login","/profiles"].includes(url.pathname));
    await page.goto(BASE_URL+"/library/"+lib+"?tab=library");
    const card=page.locator('a[href*="path-open-water"]:visible').or(page.getByText("Open Water", {exact:true})).first();
    await card.waitFor();
    await page.evaluate(()=>document.fonts.ready);
    await pause(700);
    const image="library-"+stage+"-"+layout+".png";
    await page.screenshot({path:output(image)});
    report.captures.push(image);
  } finally { await ctx.close(); }
}
async function observe(lib,browser,stage) {
  const counts=JSON.parse(db("SELECT json_build_object("+
    "'removedTitleListed',(SELECT count(*) FROM media_item_libraries WHERE content_id='path-north-shore' AND media_folder_id="+lib+"),"+
    "'removedFileHeld',(SELECT count(*) FROM media_files WHERE content_id='path-north-shore' AND missing_since IS NOT NULL),"+
    "'collectionMembership',(SELECT count(*) FROM library_collection_items WHERE media_item_id='path-north-shore'),"+
    "'expiredHiddenItem',(SELECT count(*) FROM media_items WHERE content_id='path-retired'),"+
    "'keptTitleListed',(SELECT count(*) FROM media_item_libraries WHERE content_id='path-open-water' AND media_folder_id="+lib+"));"));
  report[stage]={counts};
  await run(stage+" catalog API",async()=>{
    const listed=await call("catalog?library_id="+lib);
    report[stage].titles=listed.items.map(item=>item.title).sort();
  });
  if (stage==="repeat" || !browser) return;
  for (const [layout,viewport] of Object.entries({desktop:{width:1366,height:768},mobile:{width:390,height:844}})) {
    await run(stage+" "+layout,()=>screen(browser,lib,stage,layout,viewport));
  }
}

async function removeRoot() {
  const temp = mkdtempSync(join(dirname(MEDIA),"coast-"));
  const keep=join(temp,"Retained"), old=join(temp,"Original");
  const kept=makeMovie(keep,"Open Water (2022)",35);
  const removed=makeMovie(old,"North Shore (2021)",31);
  const start=now();
  await call("libraries",{name:"Coastline",type:"movies",paths:[keep,old],
    realtime_monitoring:false,chapter_thumbnails_enabled:false,intro_detection_enabled:false});
  const lib=library("Coastline");
  await completed(lib,start,"library","initial two roots");
  seedMovie(lib,kept,"path-open-water","Open Water",2022);
  seedMovie(lib,removed,"path-north-shore","North Shore",2021);
  // A manual collection tests retention during the grace period. The third
  // title is already hidden and its missing file is past the 24-hour grace.
  db("BEGIN; INSERT INTO library_collections(id,library_id,slug,title,collection_type) VALUES ('coast-picks',"+lib+",'coast-picks','Coast Picks','manual');"+
    " INSERT INTO library_collection_items(collection_id,media_item_id,position) VALUES ('coast-picks','path-north-shore',0);"+
    " INSERT INTO media_items(content_id,type,title,genres,status) VALUES ('path-retired','movie','Fading Wake','{}','matched');"+
    " INSERT INTO media_files(media_folder_id,file_path,content_id,missing_since) VALUES ("+lib+","+quote(join(old,"Fading Wake.mp4"))+",'path-retired',now()-interval '2 days'); COMMIT;");
  const browser=await run("open browser",()=>chromium.launch({channel:"chrome"}));
  try {
    await observe(lib,browser,"initial");
    const patchStart=now();
    const response=await api.patch("/api/v2/libraries/"+lib,{data:{paths:[keep]}});
    check(response.ok(),"Path change HTTP "+response.status());
    // The path update queues precisely the scan whose outcome matters.
    // An extra manual scan here would mask the stale membership.
    await completed(lib,patchStart,"library","automatic scan after path removal");
    await observe(lib,browser,"removed");
    await scan(lib,undefined,"second scan during grace");
    await observe(lib,browser,"repeat");
  } finally { await browser?.close(); }
}

try {
  await run("dangling link",linkedCopy);
  await run("removed path",removeRoot);
} finally {
  save();
  await api.dispose();
}
if (report.issues.length) process.exitCode=1;
