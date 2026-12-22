// Runs the offline-drive scenario against one build and records what it saw.
// Every Play is a click in the web app; API reads and database rows are taken
// alongside. The same steps run on the build without the fix and with it.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { randomUUID, randomBytes } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const { API: api, DSN: dsn, OUT: out, WORK: work, SILO_LOG: siloLog, SILO_PID: pidFile, REV: rev, SHA: sha } = process.env;
fs.mkdirSync(out, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const steps = [];
const errors = [];
const log = (m) => console.log(new Date().toISOString().slice(11, 19), m);
const sql = (q) => execFileSync("psql", [dsn, "-tAF", "|", "-c", q], { encoding: "utf8" }).trim();
const sh = (...a) => execFileSync(a[0], a.slice(1), { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
const save = () => fs.writeFileSync(path.join(out, "steps.json"), JSON.stringify({ rev, sha, steps, errors }, null, 2));
const record = (name, data) => { steps.push({ name, ...data }); log(`${name}: ${JSON.stringify(data)}`); save(); };

const admin = { username: "admin", password: `Sim-${randomBytes(10).toString("hex")}-Aa9!` };
let token, profileId;
async function call(method, p, body, ok = true) {
  const res = await fetch(api + p, {
    method,
    headers: {
      Accept: "application/json", "Content-Type": "application/json", "X-Silo-Device-Id": "sim-driver",
      ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(profileId ? { "X-Profile-Id": profileId } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let json; try { json = JSON.parse(text); } catch { json = text; }
  if (res.status === 401 && p !== "/api/v2/auth/login") {
    token = undefined;
    token = (await call("POST", "/api/v2/auth/login", admin)).access_token;
    return call(method, p, body, ok);
  }
  if (ok && !res.ok) throw new Error(`${method} ${p}: ${res.status} ${text.slice(0, 500)}`);
  return ok ? json : { status: res.status, body: json };
}

const LIBS = {
  Movies: ["/mnt/drive-a/Movies", "/mnt/drive-b/Movies"],
  "Linked Films": ["/srv/linked"],
  Archive: ["/mnt/drive-c"],
};
const libId = {};
const scanCount = () => Number(sql("SELECT count(*) FROM scan_runs"));

async function scanAll() {
  const since = sql("SELECT now()");
  for (const id of Object.values(libId)) await call("POST", "/api/v2/scan", { library_id: String(id) });
  for (let i = 0; i < 300; i++) {
    const [active, done] = sql(`SELECT count(*) FILTER (WHERE status IN ('accepted','running')), count(DISTINCT media_folder_id) FILTER (WHERE status IN ('completed','failed','cancelled') AND completed_at >= '${since}') FROM scan_runs`).split("|").map(Number);
    if (active === 0 && done === Object.keys(LIBS).length) return sql(`SELECT media_folder_id, status FROM scan_runs WHERE completed_at >= '${since}' ORDER BY 1`).split("\n");
    await sleep(1000);
  }
  throw new Error("scans did not finish");
}
async function titles() {
  const res = {};
  for (const [name, id] of Object.entries(libId)) {
    const page = await call("GET", `/api/v2/catalog?library_id=${id}&limit=100`);
    res[name] = page.items.map((i) => i.title).sort();
  }
  return res;
}
const files = () => sql("SELECT regexp_replace(file_path, '^.*/', '') || ' @ ' || split_part(file_path, '/', 3) || CASE WHEN missing_since IS NULL THEN '' ELSE ' MISSING' END FROM media_files ORDER BY 1").split("\n");
const missing = () => files().filter((f) => f.endsWith(" MISSING")).map((f) => f.slice(0, -8));
const contentId = (title) => sql(`SELECT content_id FROM media_items WHERE title = '${title}'`);
const fileName = (id) => sql(`SELECT regexp_replace(file_path, '^.*/', '') || ' @ ' || split_part(file_path, '/', 3) FROM media_files WHERE id = ${Number(id)}`);
const state = async () => ({ listed: await titles(), missing_files: missing() });

function mounted(d) { try { sh("mountpoint", "-q", `/mnt/drive-${d}`); return true; } catch { return false; } }
async function unmount(...ds) {
  for (const d of ds) {
    for (let i = 0; i < 20 && mounted(d); i++) { try { sh("sudo", "umount", `/mnt/drive-${d}`); } catch { await sleep(1000); } }
    if (mounted(d)) { log(`drive ${d} stayed busy: ${sh("sh", "-c", `sudo fuser -vm /mnt/drive-${d} 2>&1 || true`)}`); sh("sudo", "umount", "-l", `/mnt/drive-${d}`); }
  }
}
const mount = (...ds) => ds.forEach((d) => sh("sudo", "mount", "-o", "loop", `${work}/drive-${d}.img`, `/mnt/drive-${d}`));

let browser;
const ctx = {};
async function openContext(name) {
  const opts = name === "desktop"
    ? { viewport: { width: 1440, height: 900 } }
    : { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true };
  const context = await browser.newContext({ ...opts, colorScheme: "dark", serviceWorkers: "block" });
  const page = await context.newPage();
  await page.goto(api + "/login", { waitUntil: "networkidle" });
  await page.fill("#username", admin.username);
  await page.fill("#password", admin.password);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
  await page.waitForLoadState("networkidle");
  await page.goto(api + "/", { waitUntil: "networkidle" });
  if (new URL(page.url()).pathname.startsWith("/profiles")) {
    await page.getByText(admin.username, { exact: true }).first().click();
    await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
    await page.waitForLoadState("networkidle");
  }
  await page.waitForTimeout(1500);
  const skip = page.getByRole("button", { name: "Skip tour" });
  if (await skip.isVisible().catch(() => false)) { await skip.click(); await page.waitForTimeout(500); }
  await page.close();
  ctx[name] = context;
}
async function shot(page, view, name) { await page.screenshot({ path: path.join(out, `${rev}-${name}-${view}.png`) }); }
async function libraryShot(name, lib = "Movies") {
  for (const [view, context] of Object.entries(ctx)) {
    const page = await context.newPage();
    try {
      await page.goto(`${api}/library/${libId[lib]}?tab=library`, { waitUntil: "networkidle" });
      await page.waitForTimeout(1500);
      await shot(page, view, name);
    } catch (e) { errors.push(`${name} ${view}: ${e.message.split("\n")[0]}`); await shot(page, view, `${name}-failure`).catch(() => {}); }
    await page.close();
  }
}
async function openItem(view, title) {
  const page = await ctx[view].newPage();
  page.starts = [];
  page.on("response", async (res) => {
    if (res.request().method() !== "POST" || !res.url().endsWith("/api/v2/playback/start")) return;
    const sent = res.request().postDataJSON() ?? {};
    const body = await res.json().catch(() => ({}));
    const plan = body.playback_plan;
    page.starts.push({
      requested: fileName(sent.file_id), allow_alternate_versions: sent.allow_alternate_versions ?? "not sent (true)",
      status: res.status(), ...(body.detail ? { detail: body.detail } : {}), ...(body.terminal ? { terminal: body.terminal } : {}),
      ...(plan ? { plays: fileName(plan.effective_media_file_id), warnings: (plan.degradation_warnings ?? []).map((w) => w.code ?? w) } : {}),
    });
  });
  await page.goto(`${api}/item/${contentId(title)}`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1000);
  return page;
}
const playButton = (page) => page.getByRole("button", { name: /^(Play|Resume)\b/ }).first();
async function pressPlay(page, view, name) {
  if (!(await playButton(page).isEnabled({ timeout: 5000 }).catch(() => false))) {
    if (name) await shot(page, view, name);
    return { play_button_enabled: false };
  }
  await playButton(page).click({ timeout: 15000 });
  for (let i = 0; i < 40 && page.starts.length === 0; i++) await sleep(500);
  await page.waitForTimeout(6000);
  if (page.starts.length === 0) throw new Error("Play was pressed but no start was sent");
  const video = await page.evaluate(() => { const v = document.querySelector("video"); return v ? { seconds: Math.round(v.currentTime), height: v.videoHeight } : null; }).catch(() => null);
  if (name) await shot(page, view, name);
  const text = (await page.locator("body").innerText().catch(() => "")).split("\n").map((s) => s.trim()).filter(Boolean).slice(0, 12);
  return { starts: page.starts, video, screen_text: text };
}
async function play(view, title, name) {
  const page = await openItem(view, title);
  try { return await pressPlay(page, view, name); }
  catch (e) {
    if (name) await shot(page, view, name);
    errors.push(`${title} ${view}: ${e.message.split("\n")[0]}`);
    return { starts: page.starts, no_play: e.message.split("\n")[0], button_disabled: await playButton(page).isDisabled().catch(() => null) };
  } finally { await page.close(); }
}
const logSize = () => fs.statSync(siloLog).size;
const logLines = (from) => fs.readFileSync(siloLog, "utf8").slice(0).split("\n").filter((l) => /leaving it listed|playback file missing|left files untouched/.test(l)).slice(from);

try {
  for (let i = 0; ; i++) {
    const ok = await fetch(api + "/api/v1/health").then((r) => r.ok).catch(() => false);
    if (ok) break;
    process.kill(Number(fs.readFileSync(pidFile, "utf8")), 0);
    if (i > 300) throw new Error("server never became healthy");
    await sleep(1000);
  }
  token = (await call("POST", "/api/v2/auth/setup", { ...admin, email: "admin@example.test", create_default_profile: true, default_profile_name: admin.username })).access_token;
  profileId = String((await call("GET", "/api/v2/profiles")).items[0].id);
  // Local .nfo files only: the made-up ids must not be looked up at TMDB.
  const defaults = await call("GET", "/api/v2/libraries/provider-defaults?library_type=movies");
  const levels = defaults.levels.map((l) => ({
    content_level: l.content_level,
    entries: l.entries.map((e) => ({ plugin_installation_id: e.plugin_installation_id, capability_id: e.capability_id, priority: e.priority, enabled: e.local })),
  }));
  for (const [name, paths] of Object.entries(LIBS)) {
    const lib = await call("POST", "/api/v2/libraries", { name, type: "movies", paths, realtime_monitoring: false, trailer_kinds: [], trickplay_enabled: false, trickplay_generate: false, chapter_thumbnails_enabled: false, intro_detection_enabled: false, providers: { levels } });
    libId[name] = Number(lib.id);
  }
  await sleep(3000);
  await scanAll();
  for (let i = 0; i < 120 && Number(sql("SELECT count(DISTINCT content_id) FROM media_files WHERE content_id LIKE 'movie-tmdb-99000%'")) < 10; i++) await sleep(1000);
  await sleep(5000);
  record("setup", { ...(await state()), files: files(), items: sql("SELECT content_id, title, status FROM media_items ORDER BY 2,1").split("\n") });
  if (files().length !== 13 || contentId("Paper Mountain") === "" || sql(`SELECT count(*) FROM media_files WHERE content_id = '${contentId("Paper Mountain")}'`) !== "2") throw new Error("setup did not catalog the films as expected");

  browser = await chromium.launch({ channel: "chrome" });
  for (const v of ["desktop", "phone"]) await openContext(v);
  await libraryShot("1-library-drives-online");

  // Round 1: drives A and C drop out, nobody scans, the drives come back.
  const scansBefore = scanCount();
  // A title of its own on each surface, opened before the drive goes, so both
  // presses meet a file nobody has tried yet.
  const only = { desktop: "Harbor Lights", phone: "Cedar Lane" };
  const open = { desktop: await openItem("desktop", only.desktop), phone: await openItem("phone", only.phone) };
  await unmount("a", "c");
  record("round 1: drives A and C unmounted", { "/mnt/drive-a": fs.readdirSync("/mnt/drive-a"), "/mnt/drive-c": fs.readdirSync("/mnt/drive-c") });
  for (const v of ["desktop", "phone"]) {
    record(`round 1: Play ${only[v]} (only on drive A), ${v}`, await pressPlay(open[v], v, "2-play-only-version-offline"));
    await open[v].close();
  }
  record("round 1: Play Paper Mountain (1080p on A, 720p on B), Auto version, desktop", await play("desktop", "Paper Mountain", "3-play-other-version-online"));
  record("round 1: Play Silver Canyon (1080p on A, 720p on B), Auto version, phone", await play("phone", "Silver Canyon", "3-play-other-version-online"));
  const glass = await openItem("desktop", "Glass Valley");
  await glass.getByRole("button", { name: /^Version/ }).first().click();
  await glass.waitForTimeout(400);
  await glass.getByRole("button", { name: /1080p/ }).last().click();
  await glass.waitForTimeout(400);
  record("round 1: Play Glass Valley with the 1080p version picked", await pressPlay(glass, "desktop", "4-play-picked-version-offline"));
  await glass.close();
  record("round 1: Play Linked River (folder is a link into drive A)", await play("desktop", "Linked River", "5-play-linked-offline"));
  record("round 1: Play Winter Signal (library root is drive C's mount point)", await play("desktop", "Winter Signal", "6-play-empty-root"));
  fs.rmSync("/mnt/drive-b/Movies/Quiet Orchard (2005)/Quiet Orchard (2005) - 1080p.mp4");
  record("round 1: Play Quiet Orchard (its file was deleted from drive B, which is online)", await play("desktop", "Quiet Orchard", "7-play-deleted-file"));
  record("round 1: Play Blue Kite (on drive B, online)", await play("desktop", "Blue Kite", "8-play-healthy"));
  record("round 1: after those plays, drives still offline", await state());
  mount("a", "c");
  await sleep(2000);
  record("round 1: drives back, no scan yet", { ...(await state()), scans_since_unmount: scanCount() - scansBefore });
  for (const v of ["desktop", "phone"]) {
    const page = await openItem(v, only[v]);
    record(`round 1: drives back, no scan: ${only[v]} title page, ${v}`, { play_button_enabled: await playButton(page).isEnabled().catch(() => "no button") });
    await shot(page, v, "9-title-page-after-drive-returns");
    await page.close();
  }
  for (const t of ["Harbor Lights", "Paper Mountain", "Quiet Orchard"]) record(`round 1: drives back, no scan: Play ${t}`, await play("desktop", t, t === "Harbor Lights" ? "10-play-after-drive-returns" : ""));

  // Not played here: a saved position would add a resume prompt to round 2.
  for (const t of ["Linked River", "Winter Signal"]) {
    const page = await openItem("desktop", t);
    record(`round 1: drives back, no scan: ${t} title page, desktop`, { play_button_enabled: await playButton(page).isEnabled().catch(() => "no button") });
    await page.close();
  }

  record("recovery scan", { scans: await scanAll(), ...(await state()) });

  // Round 2: the same, and a scan runs while the drives are out.
  await unmount("a", "c");
  for (const t of ["Cedar Lane", "Linked River", "Winter Signal"]) record(`round 2: Play ${t}`, await play("desktop", t, ""));
  record("round 2: scan while the drives are offline", { scans: await scanAll(), ...(await state()) });
  await libraryShot("11-library-after-offline-scan");
  await libraryShot("12-linked-library-after-offline-scan", "Linked Films");
  mount("a", "c");
  await sleep(2000);
  record("round 2: drives back, no scan yet", await state());
  await libraryShot("13-library-after-drive-returns");
  for (const t of ["Cedar Lane", "Linked River", "Winter Signal"]) record(`round 2: drives back, no scan: Play ${t}`, await play("desktop", t, ""));
  record("round 2: scan with the drives back", { scans: await scanAll(), ...(await state()) });
} catch (e) {
  errors.push(e.stack ?? String(e));
  log(`FAILED ${e.stack}`);
} finally {
  await browser?.close();
  steps.push({ name: "log lines", lines: logLines(0) });
  save();
  const md = [`### ${rev} (${sha})`, ""];
  for (const s of steps) md.push(`**${s.name}**`, "", "```json", JSON.stringify({ ...s, name: undefined }, null, 1), "```", "");
  if (errors.length) md.push("**Errors**", "", ...errors.map((e) => `- ${e.split("\n")[0]}`));
  fs.writeFileSync(path.join(out, "summary.md"), md.join("\n") + "\n");
}
process.exit(errors.length ? 1 : 0);
