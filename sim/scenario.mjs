// Opens Home and a library page of an unmodified Silo server while a full
// metadata refresh of its movie library runs, and records what the web app
// asks for and when each row first shows its cards. Then it checks a dismissal
// during the refresh, the last event of a burst and a lone event.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { randomBytes, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const { SIM_BASE: base, SIM_REV: rev, SIM_OUT: out, SIM_SHA: sha, SIM_CONTROL: control, SIM_DSN: dsn } = process.env;
fs.mkdirSync(out, { recursive: true });
const GENRES = ["Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family", "Fantasy", "History", "Horror", "Musical", "Mystery", "Romance", "Short", "Sport", "Superhero", "Suspense", "Thriller", "War", "Western"];
const TITLES = GENRES.length * 30;
const REFRESH_SECONDS = 80;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const log = (...parts) => console.log(new Date().toISOString().slice(11, 23), ...parts);
const sql = (query) => execFileSync("psql", [dsn, "-tAc", query], { encoding: "utf8" }).trim();
const seconds = (ms) => (ms == null ? null : Math.round(ms / 100) / 10);
const results = { rev, sha, cases: {} };
const save = () => fs.writeFileSync(path.join(out, `${rev}-results.json`), JSON.stringify(results, null, 1));
const failures = [];

// API ------------------------------------------------------------------------

const admin = { username: "admin", password: `Sim-${randomBytes(10).toString("hex")}-Aa9!` };
const device = { "X-Silo-Device-Id": randomUUID(), "X-Silo-Device-Name": "sim" };
let bearer = "";
let profile = "";

async function send(method, url, body, extra = {}) {
  const headers = { Accept: "application/json", ...device, ...extra };
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (profile) headers["X-Profile-Id"] = profile;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(base + url, { method, headers, body: body && JSON.stringify(body) });
  const text = await res.text();
  let json = text;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    // Not JSON; report it as it is.
  }
  return { status: res.status, json };
}

async function api(method, url, body) {
  let answer = await send(method, url, body);
  if (answer.status === 401 && bearer) {
    bearer = "";
    bearer = (await send("POST", "/api/v2/auth/login", admin)).json.access_token;
    answer = await send(method, url, body);
  }
  if (answer.status < 200 || answer.status >= 300)
    throw new Error(`${method} ${url} answered ${answer.status} ${JSON.stringify(answer.json)}`);
  return answer.json;
}

let library;

async function setup() {
  for (let i = 0; ; i++) {
    try {
      if ((await fetch(base + "/api/v1/health")).ok) break;
    } catch {
      // Not listening yet.
    }
    if (i > 300) throw new Error("the server never became healthy");
    await sleep(1000);
  }
  bearer = (
    await api("POST", "/api/v2/auth/setup", {
      ...admin,
      email: "admin@example.test",
      create_default_profile: true,
      default_profile_name: "Viewer",
    })
  ).access_token;
  profile = (await api("GET", "/api/v2/profiles")).items[0].id;
  await api("POST", "/api/v2/libraries", {
    name: "Movies", type: "movies", paths: ["/mnt/media/MOVIES"], realtime_monitoring: false, trailer_kinds: [],
  });
  library = sql("SELECT id FROM media_folders LIMIT 1");
  // The titles are made up, so only the built-in NFO provider reads them. The
  // folder is empty until the chain is saved.
  const chain = await api("GET", `/api/v2/libraries/${library}/providers`);
  const levels = chain.levels.map((level) => ({
    content_level: level.content_level,
    entries: level.entries.filter((e) => e.local).map(({ local, provider_slug, ...entry }) => entry),
  }));
  await api("PUT", `/api/v2/libraries/${library}/providers`, { levels });
  await sleep(5000);
  fs.renameSync(path.join(process.env.SIM_BACKING, "READY"), path.join(process.env.SIM_BACKING, "MOVIES"));
  await sleep(1000);
  await api("POST", "/api/v2/scan", { library_id: library });
  for (let i = 0; ; i++) {
    const [all, ready] = sql("SELECT count(*), count(*) FILTER (WHERE status = 'matched' AND coalesce(poster_path, '') <> '' AND coalesce(tmdb_id, '') <> '') FROM media_items").split("|").map(Number);
    if (i % 10 === 0) log(`library: ${ready} of ${all} titles matched with an ID and a poster`);
    if (ready === TITLES) break;
    if (i > 140) log(sql("SELECT row_to_json(t) FROM (SELECT content_id, title, status, tmdb_id, poster_path, refresh_failures FROM media_items LIMIT 3) t"));
    if (i > 140) throw new Error(`the library settled at ${ready} of ${TITLES} titles`);
    await sleep(3000);
  }
  let position = 100;
  for (const scope of ["home", "library"])
    for (const genre of GENRES)
      await api("POST", "/api/v2/admin/sections", {
        scope,
        ...(scope === "library" ? { library_id: library } : {}),
        position: position++,
        section_type: "custom_filter",
        title: `${genre} Movies`,
        item_limit: 20,
        enabled: true,
        config: {
          match: "all",
          media_scope: "movie",
          groups: [{ match: "all", rules: [{ field: "genre", op: "is", value: genre }] }],
          sort: { field: "title", order: "asc" },
        },
      });
  const watching = sql("SELECT content_id FROM media_items WHERE title IN ('Amber Wagon', 'Autumn Wagon', 'Broken Wagon') ORDER BY title").split("\n");
  await api("POST", "/api/v2/sync/progress", {
    items: watching.map((id) => ({ media_item_id: id, position_ms: 1200_000, duration_ms: 5400_000, force_overwrite: true })),
  });
  const layout = await api("GET", "/api/v2/home/layout");
  results.home_layout = layout.sections.map((s) => `${s.title}${s.featured ? " (featured)" : ""}`);
  log("home layout", results.home_layout);
}

// The library refresh ---------------------------------------------------------

const listingDelay = (ms) => fs.writeFileSync(path.join(control, "ms_per_listing"), String(ms));

async function startRefresh() {
  const job = await api("POST", `/api/v2/libraries/${library}/refresh-metadata`, { mode: "full" });
  return { id: job.id, at: Date.now() };
}
const jobStatus = (job) => sql(`SELECT status FROM admin_jobs WHERE id = '${job.id}'`);

async function waitRefresh(job, limit = 600_000) {
  while (Date.now() - job.at < limit) {
    const status = jobStatus(job);
    if (status === "completed") return Date.now();
    if (status === "failed" || status === "cancelled") throw new Error(`the refresh ${status}`);
    await sleep(200);
  }
  throw new Error("the refresh did not finish");
}

// A title's refresh lists its folder. Each listing is slowed by a fixed time,
// which stands in for the answer of a metadata provider, so that refreshing
// the library takes about REFRESH_SECONDS.
async function calibrate() {
  const times = {};
  for (const ms of [0, 100]) {
    listingDelay(ms);
    const job = await startRefresh();
    times[ms] = (await waitRefresh(job, 240_000)) - job.at;
  }
  const perMs = (times[100] - times[0]) / 100;
  const chosen = Math.max(0, Math.round((REFRESH_SECONDS * 1000 - times[0]) / Math.max(perMs, 1)));
  listingDelay(chosen);
  results.refresh = { titles: TITLES, seconds_without_delay: seconds(times[0]), seconds_with_100ms: seconds(times[100]), listing_delay_ms: chosen };
  log("refresh speed", results.refresh);
  save();
}

// The browser -----------------------------------------------------------------

const browser = await chromium.launch();
const DESKTOP = { viewport: { width: 1440, height: 900 } };
const PHONE = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true };

// Runs in the page before the app: notes when each row's heading first has
// title cards below it, and when each wanted text first appears or leaves.
function watchRows() {
  window.__rows = {};
  window.__loading = {};
  const look = () => {
    for (const section of document.querySelectorAll("section")) {
      const heading = section.querySelector("h2")?.textContent?.trim();
      if (!heading) continue;
      const key = section.querySelector('a[href*="/item/"]') ? "__rows" : "__loading";
      window[key][heading] ??= performance.timeOrigin + performance.now();
    }
  };
  setInterval(look, 50);
}

// Presses a button that may still be moving or partly covered on a phone.
const press = (button) => button.evaluate((el) => el.click());

async function openContext(size, video) {
  const context = await browser.newContext({
    ...size,
    colorScheme: "dark",
    ...(video ? { recordVideo: { dir: path.join(out, "video"), size: size.viewport } } : {}),
  });
  await context.addInitScript(watchRows);
  const page = await context.newPage();
  const opened = Date.now();
  try {
    await signIn(page);
  } catch (err) {
    await shot(page, "sign-in-failure").catch(() => {});
    await context.close();
    throw err;
  }
  return { context, page, opened };
}

async function signIn(page) {
  await page.goto(`${base}/login`, { waitUntil: "networkidle" });
  await page.fill("#username", admin.username);
  await page.fill("#password", admin.password);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
  // An account with one profile passes the profile picker by itself.
  const pastPicker = (timeout) => page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout });
  await pastPicker(8000).catch(async () => {
    await press(page.getByRole("button", { name: /^Viewer/ }).first());
    await pastPicker(30000);
  });
  const skip = page.getByRole("button", { name: "Skip tour" });
  await skip.waitFor({ timeout: 5000 }).catch(() => {});
  if (await skip.isVisible().catch(() => false)) await press(skip);
  await page.waitForTimeout(1500);
}

function record(page) {
  const seen = { requests: [], events: [] };
  const rowOf = (url) => new URL(url).pathname.match(/\/sections\/([^/]+)\/items$/)?.[1];
  const live = new Map();
  page.on("request", (r) => {
    const row = rowOf(r.url());
    if (!row) return;
    const entry = { row, start: Date.now() };
    live.set(r, entry);
    seen.requests.push(entry);
  });
  page.on("requestfinished", (r) => live.has(r) && Object.assign(live.get(r), { end: Date.now(), how: "answered" }));
  page.on("requestfailed", (r) =>
    live.has(r) && Object.assign(live.get(r), { end: Date.now(), how: r.failure()?.errorText === "net::ERR_ABORTED" ? "aborted" : r.failure()?.errorText }),
  );
  page.on("websocket", (ws) =>
    ws.on("framereceived", ({ payload }) => {
      if (typeof payload === "string" && payload.includes('"catalog.item.changed"')) seen.events.push(Date.now());
    }),
  );
  return seen;
}

async function delayNetwork(context, page, latency) {
  if (!latency) return;
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", { offline: false, latency, downloadThroughput: -1, uploadThroughput: -1 });
}

const shot = (page, name) => page.screenshot({ path: path.join(out, `${rev}-${name}.png`) });
const toBottom = (page) => page.evaluate(() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "instant" }));

// Opens one page cold, with or without a refresh running, and watches it.
async function watchPage(name, { size, latency, url, refresh = true, video = false, shotsAt = [], watch = 25 }) {
  log(`case ${name}`);
  const { context, page, opened } = await openContext(size, video).catch((err) => {
    failures.push(`${name}: sign in: ${String(err).split("\n")[0]}`);
    log("sign in FAILED", err);
    return {};
  });
  if (!page) return;
  try {
    await page.goto(`${base}/settings`, { waitUntil: "networkidle" });
    let job = null;
    if (refresh) {
      job = await startRefresh();
      const started = Date.now();
      while (Number(sql(`SELECT count(*) FROM media_items WHERE last_refreshed >= to_timestamp(${job.at / 1000})`)) < 10) {
        if (Date.now() - started > 60_000) throw new Error("the refresh wrote nothing");
        await sleep(200);
      }
    }
    await delayNetwork(context, page, latency);
    const seen = record(page);
    const t0 = Date.now();
    await page.goto(base + url, { waitUntil: "commit" });
    await page.getByText(`${GENRES.at(-1)} Movies`, { exact: true }).first().waitFor({ timeout: 60000 }).catch(() => {});
    if (video || shotsAt.length) {
      await sleep(2500);
      await toBottom(page);
    }
    for (const at of shotsAt) {
      await sleep(Math.max(0, t0 + at * 1000 - Date.now()));
      await toBottom(page);
      await sleep(300);
      await shot(page, `${name}-${at}s`);
    }
    let jobEnd = null;
    if (job) {
      jobEnd = await waitRefresh(job);
      await sleep(watch * 1000);
    } else await sleep(20_000);
    const { rows, loading } = await page.evaluate(() => ({ rows: window.__rows, loading: window.__loading }));
    const during = seen.requests.filter((r) => !jobEnd || r.start <= jobEnd);
    const count = (list, how) => list.filter((r) => r.how === how).length;
    const wanted = GENRES.map((genre) => `${genre} Movies`);
    const shown = Object.fromEntries(wanted.map((title) => [title, rows[title] ? seconds(rows[title] - t0) : null]));
    const lastEvent = seen.events.at(-1);
    const result = {
      network_delay_ms: latency,
      refresh_running_for_s: jobEnd && seconds(jobEnd - t0),
      catalog_events: seen.events.length,
      longest_gap_between_events_s: seconds(Math.max(0, ...seen.events.slice(1).map((at, i) => at - seen.events[i]))),
      rows_requested: new Set(seen.requests.map((r) => r.row)).size,
      requests_while_refreshing: during.length,
      answered: count(during, "answered"),
      aborted: count(during, "aborted"),
      requests_after_refresh: seen.requests.length - during.length,
      last_event_s: lastEvent ? seconds(lastEvent - t0) : null,
      last_round_after_last_event_s: lastEvent && seen.requests.at(-1).start > lastEvent
        ? seconds(seen.requests.find((r) => r.start >= lastEvent - 100)?.start - lastEvent) : null,
      rows_shown_while_refreshing: wanted.filter((t) => rows[t] && (!jobEnd || rows[t] <= jobEnd)).length,
      rows_wanted: wanted.length,
      last_row_shown_s: Object.values(shown).some((v) => v == null) ? null : Math.max(...Object.values(shown)),
      row_shown_s: shown,
      still_loading_at_end: Object.keys(loading).filter((t) => !rows[t]),
    };
    results.cases[name] = result;
    fs.writeFileSync(path.join(out, `${rev}-${name}-requests.json`), JSON.stringify(seen.requests.map((r) => ({ row: r.row.slice(0, 8), start_s: seconds(r.start - t0), end_s: r.end && seconds(r.end - t0), how: r.how ?? "pending" }))));
    log(name, JSON.stringify(result));
    if (video) results.video = { ...(results.video ?? {}), [name]: { skip_s: (t0 - opened) / 1000 } };
  } catch (err) {
    failures.push(`${name}: ${String(err).split("\n")[0]}`);
    log(`case ${name} FAILED`, err);
    await shot(page, `${name}-failure`).catch(() => {});
  }
  const recorded = page.video();
  await context.close();
  if (recorded) fs.renameSync(await recorded.path(), path.join(out, `${rev}-${name}.webm`));
  save();
}

// What must keep working -------------------------------------------------------

const waitText = async (page, text, present, limit) => {
  const start = Date.now();
  while (Date.now() - start < limit) {
    const there = await page.evaluate((t) => [...document.querySelectorAll('a[href*="/item/"], h3, p, span')].some((e) => e.textContent.trim() === t), text);
    if (there === present) return Date.now();
    await sleep(50);
  }
  return null;
};
const idOf = (title) => sql(`SELECT content_id FROM media_items WHERE title = '${title}'`);
const rename = (title, to) => api("PATCH", `/api/v2/admin/items/${encodeURIComponent(idOf(title))}/metadata`, { title: to });

async function behaviours(latency) {
  log("case behaviours");
  const { context, page } = await openContext(DESKTOP, false);
  const result = { network_delay_ms: latency };
  try {
    await delayNetwork(context, page, latency);
    const job = await startRefresh();
    await sleep(3000);
    const seen = record(page);
    await page.goto(`${base}/`, { waitUntil: "commit" });
    const row = page.locator("section", { has: page.getByRole("heading", { name: "Continue Watching" }) }).first();
    await row.getByText("Amber Wagon").first().waitFor({ timeout: 60000 });
    await sleep(8000);

    await shot(page, "dismiss-1-before-click");
    const cards = async () => ["Amber", "Autumn", "Broken"].filter((_, i, all) => text.includes(`${all[i]} Wagon`)).length;
    let text = await row.innerText();
    result.dismiss = { cards_before: await cards() };
    await row.locator("a[href*='/item/'], a[href*='/watch/']").first().hover({ force: true });
    await row.getByRole("button", { name: "More actions" }).first().click();
    const entry = page.getByRole("menuitem", { name: "Remove from Continue Watching" });
    await entry.waitFor({ timeout: 10000 });
    // Dismiss while no row is being read, if such a moment comes, so that the
    // reads after the click are the dismissal's own.
    const quietBy = Date.now() + 15000;
    const quiet = () => seen.requests.every((r) => r.end) && Date.now() - Math.max(...seen.requests.map((r) => r.end ?? 0)) > 800;
    while (!quiet() && Date.now() < quietBy) await sleep(50);
    result.dismiss.rows_idle_at_click = quiet();
    const label = (await row.innerText()).match(/(Amber|Autumn|Broken) Wagon/)[0];
    const clicked = Date.now();
    await entry.click();
    while ((await row.innerText().catch(() => "")).includes(label) && Date.now() - clicked < 30000) await sleep(30);
    const gone = Date.now();
    await sleep(700);
    text = await row.innerText();
    const next = seen.requests.find((r) => r.start > clicked + latency && r.start >= gone - 1000);
    Object.assign(result.dismiss, {
      title: label,
      refresh_still_running: jobStatus(job) === "running",
      card_gone_after_s: seconds(gone - clicked),
      rows_read_again_after_s: next ? seconds(next.start - clicked) : null,
      cards_after: await cards(),
    });
    await shot(page, "dismiss-2-after-click");
    await sleep(14000);
    const firstRow = seen.requests[0].row;
    result.dismiss.first_row_reads_around_click_s = seen.requests
      .filter((r) => r.row === firstRow && Math.abs(r.start - clicked) < 13000)
      .map((r) => seconds(r.start - clicked));
    log("dismiss", JSON.stringify(result.dismiss));

    // The last event of the burst: rename a title on screen as the refresh ends.
    await page.getByText("Amber Anchor", { exact: true }).first().waitFor({ timeout: 90000 });
    await waitRefresh(job);
    const renamed = Date.now();
    await rename("Amber Anchor", "Amber Anchor Restored");
    const at = await waitText(page, "Amber Anchor Restored", true, 60000);
    result.last_event_of_burst = { shown_after_s: at && seconds(at - renamed) };
    log("last event", JSON.stringify(result.last_event_of_burst));

    // A lone change to an idle Home.
    await sleep(20000);
    const lone = Date.now();
    await rename("Autumn Anchor", "Autumn Anchor Restored");
    const loneAt = await waitText(page, "Autumn Anchor Restored", true, 60000);
    result.lone_event = { shown_after_s: loneAt && seconds(loneAt - lone) };
    log("lone event", JSON.stringify(result.lone_event));
  } catch (err) {
    failures.push(`behaviours: ${String(err).split("\n")[0]}`);
    log("case behaviours FAILED", err);
    await shot(page, "behaviours-failure").catch(() => {});
  }
  results.behaviours = result;
  await context.close();
  save();
}

function summary() {
  const rows = [
    `### ${rev} (${sha})`, "",
    `${TITLES} titles; a full refresh of the library takes ${results.refresh?.seconds_without_delay} s without and is slowed to about ${REFRESH_SECONDS} s with a ${results.refresh?.listing_delay_ms} ms delay on each folder listing.`, "",
    "| Case | Network delay | Refresh ran for | Catalog events | Row requests during it | Aborted | Genre rows shown during it | Last row shown |",
    "|---|---|---|---|---|---|---|---|",
    ...Object.entries(results.cases).map(([name, c]) =>
      `| ${name} | ${c.network_delay_ms} ms | ${c.refresh_running_for_s ?? "no refresh"} s | ${c.catalog_events} | ${c.requests_while_refreshing} | ${c.aborted} | ${c.rows_shown_while_refreshing} of ${c.rows_wanted} | ${c.last_row_shown_s ?? "never"} s |`),
    "", "```json", JSON.stringify(results.behaviours, null, 1), "```",
    ...failures.map((f) => `- FAILED ${f}`), "",
  ];
  fs.writeFileSync(path.join(out, "summary.md"), rows.join("\n"));
}

try {
  await setup();
  await calibrate();
  const SLOW = 560;
  const only = (process.env.SIM_CASES ?? "").split(",").filter(Boolean);
  const wanted = (name) => only.length === 0 || only.includes(name);
  const openDuring = (name, options) => (wanted(name) ? watchPage(name, options) : undefined);
  await openDuring("home-idle", { size: DESKTOP, latency: SLOW, url: "/", refresh: false });
  await openDuring("home-0ms", { size: DESKTOP, latency: 0, url: "/" });
  await openDuring("home-165ms", { size: DESKTOP, latency: 165, url: "/" });
  await openDuring("home-560ms", { size: DESKTOP, latency: SLOW, url: "/", shotsAt: [30] });
  await openDuring("home-video", { size: DESKTOP, latency: SLOW, url: "/", video: true, watch: 5 });
  await openDuring("home-phone", { size: PHONE, latency: SLOW, url: "/", shotsAt: [30] });
  await openDuring("library-560ms", { size: DESKTOP, latency: SLOW, url: `/library/${library}`, shotsAt: [30] });
  if (wanted("behaviours")) await behaviours(SLOW);
} catch (err) {
  failures.push(String(err).split("\n")[0]);
  log("FAILED", err);
} finally {
  await browser.close();
  save();
  summary();
}
if (failures.length) {
  console.log(failures.join("\n"));
  process.exit(1);
}
