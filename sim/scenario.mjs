// Drives a real Silo server and its web app through a profile switch while an
// audiobook or a film plays. Two profiles share one account and each has its
// own saved position in the same titles. For every case it records what the
// browser sent after the switch, both saved positions and the live sessions.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { randomBytes, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const { SIM_BASE: base, SIM_REV: rev, SIM_OUT: out, DATABASE_URL: dsn, SIM_SHA: sha } = process.env;
fs.mkdirSync(out, { recursive: true });
const ONE = "Reader One";
const TWO = "Reader Two";
const PIN = "4821";
const BOOK_SECONDS = 7200;
const FILM_SECONDS = 3600;
const saved = {
  book: { [ONE]: 3600, [TWO]: 600 },
  film: { [ONE]: 1800, [TWO]: 300 },
};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const log = (...parts) => console.log(new Date().toISOString().slice(11, 19), ...parts);
const sql = (query) => execFileSync("psql", [dsn, "-tAc", query], { encoding: "utf8" }).trim();

const admin = { username: "admin", password: `Sim-${randomBytes(10).toString("hex")}-Aa9!` };
const device = { "X-Silo-Device-Id": randomUUID(), "X-Silo-Device-Name": "sim" };
let bearer = "";
const profiles = {};
const profileTokens = {};

async function send(method, url, body, profile) {
  const headers = { Accept: "application/json", ...device };
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (profile) headers["X-Profile-Id"] = profiles[profile];
  if (profile && profileTokens[profile]) headers["X-Profile-Token"] = profileTokens[profile];
  const res = await fetch(base + url, { method, headers, body: body && JSON.stringify(body) });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = text;
  }
  return { status: res.status, json };
}

async function api(method, url, body, profile) {
  const answer = await send(method, url, body, profile);
  if (answer.status < 200 || answer.status >= 300)
    throw new Error(`${method} ${url} answered ${answer.status} ${JSON.stringify(answer.json)}`);
  return answer.json;
}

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
      default_profile_name: ONE,
    })
  ).access_token;
  const primary = (await api("GET", "/api/v2/profiles")).items[0];
  profiles[ONE] = primary.id;
  profiles[TWO] = (await api("POST", "/api/v2/profiles", { name: TWO }, ONE)).id;
  for (const [name, type, folder] of [
    ["Audiobooks", "audiobooks", "audiobooks"],
    ["Movies", "movies", "movies"],
  ])
    await api("POST", "/api/v2/libraries", {
      name,
      type,
      paths: [`${process.env.SIM_MEDIA}/${folder}`],
      realtime_monitoring: false,
      trailer_kinds: [],
    });
  let book = "";
  let film = "";
  for (let i = 0; i < 180 && !(book && film); i++) {
    await sleep(1000);
    book = sql("SELECT content_id FROM media_items WHERE type = 'audiobook' LIMIT 1");
    film = sql("SELECT content_id FROM media_items WHERE type = 'movie' LIMIT 1");
  }
  if (!book || !film) throw new Error(`the scan found book=${book} film=${film}`);
  await sleep(8000);
  log("items", sql("SELECT content_id, type, title, status FROM media_items"));
  return { book, film };
}

let ids;

async function savePositions(kind) {
  for (const who of [ONE, TWO])
    await api(
      "POST",
      "/api/v2/sync/progress",
      {
        items: [
          {
            media_item_id: ids[kind],
            position_ms: saved[kind][who] * 1000,
            duration_ms: (kind === "book" ? BOOK_SECONDS : FILM_SECONDS) * 1000,
            force_overwrite: true,
          },
        ],
      },
      who,
    );
}

async function positions(kind) {
  const found = {};
  for (const who of [ONE, TWO]) {
    const list = await api("GET", "/api/v2/progress?status=in_progress&limit=50", undefined, who);
    const entry = list.items.find((item) => item.media_item_id === ids[kind]);
    found[who] = entry ? Math.round(entry.position_seconds) : null;
  }
  return found;
}

async function sessions(known = []) {
  const list = await api("GET", "/api/v2/profiles/household/sessions", undefined, ONE);
  return list.items
    .filter((item) => !known.includes(item.id))
    .map((item) => ({
      id: item.id,
      profile: item.profile_name,
      title: item.media_title,
      position: Math.round(item.position_seconds),
      paused: item.is_paused,
    }));
}

const browser = await chromium.launch({ channel: "chrome", args: ["--mute-audio"] });
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

async function skipTour(page) {
  const skip = page.getByRole("button", { name: "Skip tour" });
  await skip.waitFor({ timeout: 2500 }).catch(() => {});
  if (await skip.isVisible().catch(() => false)) {
    await skip.click();
    await page.waitForTimeout(500);
  }
}

async function choose(page, who) {
  await page.waitForURL((url) => url.pathname.startsWith("/profiles"), { timeout: 30000 });
  await page.getByRole("button", { name: new RegExp(`^${who}( \\(PIN protected\\))?$`) }).click();
  if (who === ONE && profileTokens[ONE]) {
    await page.getByLabel("PIN", { exact: true }).fill(PIN);
    await page.getByRole("button", { name: "Confirm" }).click();
  }
  await page.waitForURL((url) => !url.pathname.startsWith("/profiles"), { timeout: 30000 });
}

async function signIn(who, viewport) {
  const context = await browser.newContext({
    viewport,
    colorScheme: "dark",
    isMobile: viewport === PHONE,
    hasTouch: viewport === PHONE,
    deviceScaleFactor: viewport === PHONE ? 2 : 1,
  });
  const page = await context.newPage();
  await page.goto(base + "/login", { waitUntil: "networkidle" });
  await page.fill("#username", admin.username);
  await page.fill("#password", admin.password);
  await page.click('button[type="submit"]');
  await choose(page, who);
  await skipTour(page);
  return { context, page };
}

const failures = [];
const shot = (page, name) => page.screenshot({ path: path.join(out, `${rev}-${name}.png`) });

const mediaTime = (page, tag) =>
  page.evaluate((name) => document.querySelector(name)?.currentTime ?? null, tag);

async function startPlaying(page, kind) {
  await page.goto(`${base}/item/${ids[kind]}`, { waitUntil: "networkidle" });
  await skipTour(page);
  await page
    .getByRole("button", { name: kind === "book" ? /^Resume/ : /^(Resume|Play)$/ })
    .first()
    .click();
  const choice = page.getByRole("button", { name: /^Resume at/ });
  await choice.waitFor({ timeout: 2500 }).catch(() => {});
  if (await choice.isVisible().catch(() => false)) await choice.click();
  const tag = kind === "book" ? "audio" : "video";
  await page.waitForFunction(
    (name) => {
      const el = document.querySelector(name);
      return el && !el.paused && el.currentTime > 0 && el.readyState >= 3;
    },
    tag,
    { timeout: 60000 },
  );
  const from = await mediaTime(page, tag);
  await page.waitForFunction(
    ([name, start]) => (document.querySelector(name)?.currentTime ?? 0) > start + 12,
    [tag, from],
    { timeout: 60000 },
  );
  if (kind === "film") {
    await page.mouse.move(700, 400);
    await page.mouse.move(720, 420);
    await page.getByRole("button", { name: "Minimize player" }).click();
    await page.getByRole("button", { name: "Stop playback" }).waitFor({ timeout: 15000 });
  }
  return tag;
}

async function profileMenu(page, item) {
  await page.getByRole("button", { name: `${ONE} menu` }).click();
  await page.getByRole("menuitem", { name: item }).click();
}

const results = [];

async function runCase(name, { kind, via, capture }) {
  log(`== ${name}`);
  await savePositions(kind);
  const known = (await sessions()).map((session) => session.id);
  const before = await positions(kind);
  const { context, page } = await signIn(ONE, DESKTOP);
  const sent = [];
  const who = (id) => Object.keys(profiles).find((key) => profiles[key] === id) ?? "no profile";
  let switched = false;
  page.on("requestfinished", async (request) => {
    const url = new URL(request.url());
    const wanted =
      (request.method() === "POST" && url.pathname.endsWith("/progress")) ||
      (request.method() === "DELETE" && /\/playback\/[^/]+$/.test(url.pathname));
    if (!wanted || !switched) return;
    const response = await request.response();
    const body = request.postDataJSON() ?? {};
    let problem = "";
    if (response.status() >= 400) problem = (await response.json().catch(() => ({}))).detail ?? "";
    sent.push({
      request: `${request.method()} ${url.pathname.replace(/playback\/[^/]+/, "playback/{session}")}`,
      profile: who(request.headers()["x-profile-id"]),
      profile_token_sent: Boolean(request.headers()["x-profile-token"]),
      position: body.items ? body.items[0].position_ms / 1000 : (body.position ?? null),
      status: response.status(),
      ...(problem ? { problem } : {}),
    });
  });
  const result = { name, positions_before: before };
  results.push(result);
  try {
    const tag = await startPlaying(page, kind);
    if (via === "settings") {
      await profileMenu(page, "Settings");
      await page.getByRole("link", { name: `Current profile: ${ONE}` }).first().click();
      await page.waitForURL((url) => url.pathname === "/profiles");
      await page.getByRole("button", { name: TWO, exact: true }).waitFor();
      await page.waitForTimeout(3000);
    }
    result.sessions_while_playing = await sessions(known);
    result.positions_while_playing = await positions(kind);
    result.media_clock_at_switch = Math.round((await mediaTime(page, tag)) ?? -1);
    switched = true;
    if (via === "settings") {
      await choose(page, TWO);
    } else if (via === "sidebar") {
      await profileMenu(page, "Switch Profile");
      await choose(page, TWO);
    } else {
      await page.getByRole("button", { name: "Close player" }).click();
    }
    await page.waitForTimeout(6000);
    result.sent_after_switch = sent;
    result.positions_after = await positions(kind);
    result.sessions_after = await sessions(known);
    result.media_still_mounted = (await mediaTime(page, tag)) !== null;
    if (capture) await captures(page, name, kind);
  } catch (error) {
    failures.push(`${name}: ${String(error).split("\n")[0]}`);
    result.error = String(error).split("\n")[0];
    await shot(page, `${name}-failure`).catch(() => {});
  }
  await context.close();
  log(JSON.stringify(result, null, 1));
  return { known };
}

async function showContinueRow(page) {
  await page.goto(base + "/", { waitUntil: "networkidle" });
  await skipTour(page);
  const row = page.getByText("Continue Listening", { exact: true }).first();
  await row.waitFor({ timeout: 15000 });
  await row.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await page.waitForTimeout(1500);
}

async function captures(page, name, kind) {
  for (const [label, viewport] of [
    ["desktop", DESKTOP],
    ["phone", PHONE],
  ]) {
    const own = await signIn(ONE, viewport);
    try {
      await own.page.goto(base + "/settings/profiles", { waitUntil: "networkidle" });
      await skipTour(own.page);
      await own.page.waitForTimeout(1500);
      await own.page.screenshot({
        path: path.join(out, `${rev}-${name}-streams-${label}.png`),
        fullPage: true,
      });
    } catch (error) {
      failures.push(`${name} streams ${label}: ${String(error).split("\n")[0]}`);
      await shot(own.page, `${name}-streams-${label}-failure`).catch(() => {});
    }
    await own.context.close();
    if (kind !== "book") continue;
    const other = await signIn(TWO, viewport);
    try {
      await showContinueRow(other.page);
      await shot(other.page, `${name}-home-${label}`);
      await other.page.goto(`${base}/item/${ids.book}`, { waitUntil: "networkidle" });
      await skipTour(other.page);
      await other.page.waitForTimeout(1500);
      await shot(other.page, `${name}-book-${label}`);
    } catch (error) {
      failures.push(`${name} captures ${label}: ${String(error).split("\n")[0]}`);
      await shot(other.page, `${name}-${label}-failure`).catch(() => {});
    }
    await other.context.close();
  }
}

async function watchLeftover(known) {
  const started = Date.now();
  while (Date.now() - started < 12 * 60000) {
    if ((await sessions(known)).length === 0) return Math.round((Date.now() - started) / 1000);
    await sleep(5000);
  }
  return null;
}

try {
  ids = await setup();
  await runCase("audiobook-closed-without-a-switch", { kind: "book" });
  const first = await runCase("audiobook-switch-through-settings", {
    kind: "book",
    via: "settings",
    capture: true,
  });
  await runCase("audiobook-switch-through-the-sidebar", { kind: "book", via: "sidebar" });
  await runCase("film-switch-through-settings", { kind: "film", via: "settings", capture: true });
  await runCase("film-switch-through-the-sidebar", { kind: "film", via: "sidebar" });
  await api("PATCH", `/api/v2/profiles/${profiles[ONE]}`, { pin: PIN }, ONE);
  profileTokens[ONE] = (
    await api("POST", `/api/v2/profiles/${profiles[ONE]}/verify-pin`, { pin: PIN })
  ).profile_token;
  await runCase("audiobook-with-a-pin-switch-through-settings", { kind: "book", via: "settings" });
  await runCase("audiobook-with-a-pin-switch-through-the-sidebar", { kind: "book", via: "sidebar" });
  const leftover = await watchLeftover(first.known);
  results.push({ name: "sessions-left-at-the-end", gone_after_seconds: leftover });
  log("leftover sessions gone after", leftover);
} catch (error) {
  failures.push(String(error).split("\n")[0]);
} finally {
  await browser.close();
}

const pair = (value) => (value ? `${value[ONE]} / ${value[TWO]}` : "-");
const lines = [`### ${rev} (${sha})`, ""];
lines.push(`Saved positions are \`${ONE} / ${TWO}\`, in seconds.`, "");
lines.push("| Case | Positions before | At the switch | After | Live sessions after |");
lines.push("|---|---|---|---|---|");
for (const r of results.filter((entry) => entry.positions_before))
  lines.push(
    `| ${r.name} | ${pair(r.positions_before)} | ${pair(r.positions_while_playing)} | ${pair(r.positions_after)} | ${r.sessions_after?.map((s) => `${s.profile}: ${s.title}`).join("; ") || "none"} |`,
  );
lines.push("", "Requests sent after the switch:", "", "```");
for (const r of results.filter((entry) => entry.sent_after_switch)) {
  lines.push(r.name);
  for (const s of r.sent_after_switch)
    lines.push(
      `  ${s.request} as ${s.profile} at ${s.position}: ${s.status}${s.problem ? ` ${s.problem}` : ""}`,
    );
}
lines.push("```", "");
const last = results.find((entry) => entry.name === "sessions-left-at-the-end");
if (last) lines.push(`Every session was gone ${last.gone_after_seconds} s after the last case.`);
for (const failure of failures) lines.push(`- FAILED: ${failure}`);
fs.writeFileSync(path.join(out, "summary.md"), lines.join("\n") + "\n");
fs.writeFileSync(path.join(out, `${rev}-results.json`), JSON.stringify(results, null, 2));
console.log(lines.join("\n"));
process.exit(failures.length ? 1 : 0);
