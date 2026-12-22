// Drives two tabs of one browser profile against an unmodified Silo server and
// web build. For every step it records who each tab shows, whose sign-in and
// profile its requests carried, how the server answered, and which profile a
// favourite was saved to. The same steps run on both builds.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { randomBytes, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const { SIM_BASE: base, SIM_REV: rev, SIM_OUT: out, SIM_SHA: sha, SIM_DSN: dsn, SIM_MEDIA: media, SIM_STATE: stateFile, SIM_PHASE: phase } = process.env;
fs.mkdirSync(out, { recursive: true });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const log = (...parts) => console.log(new Date().toISOString().slice(11, 23), ...parts);
const sql = (query) => execFileSync("psql", [dsn, "-tAc", query], { encoding: "utf8" }).trim();
const TITLES = ["Amber Harbour", "Copper Lantern", "Silver Orchard", "Winter Signal"];
const failures = [];
const results = [];

// Setup ----------------------------------------------------------------------

async function send(method, url, { body, bearer, profile } = {}) {
  const headers = { Accept: "application/json", "X-Silo-Device-Id": randomUUID(), "X-Silo-Device-Name": "sim" };
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (profile) headers["X-Profile-Id"] = profile;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(base + url, { method, headers, body: body && JSON.stringify(body) });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${url} answered ${res.status} ${text.slice(0, 400)}`);
  return text ? JSON.parse(text) : null;
}

async function healthy() {
  for (let i = 0; i < 300; i++) {
    try {
      if ((await fetch(base + "/api/v1/health")).ok) return;
    } catch {
      // Not listening yet.
    }
    await sleep(1000);
  }
  throw new Error("the server never became healthy");
}

const password = () => `Sim-${randomBytes(10).toString("hex")}-Aa9!`;

async function setup() {
  const accounts = { admin: password(), laura: password(), sam: password(), carol: password() };
  const { access_token: bearer } = await send("POST", "/api/v2/auth/setup", {
    body: { username: "admin", email: "admin@example.test", password: accounts.admin, create_default_profile: true, default_profile_name: "Admin" },
  });
  const profile = (await send("GET", "/api/v2/profiles", { bearer })).items[0].id;
  const as = { bearer, profile };
  await send("POST", "/api/v2/libraries", { ...as, body: { name: "Movies", type: "movies", paths: [path.join(media, "MOVIES")], realtime_monitoring: false, trailer_kinds: [] } });
  const library = sql("SELECT id FROM media_folders LIMIT 1");
  // The titles are made up, so only the built-in NFO provider reads them.
  const chain = await send("GET", `/api/v2/libraries/${library}/providers`, as);
  const levels = chain.levels.map((level) => ({
    content_level: level.content_level,
    entries: level.entries.filter((e) => e.local).map(({ local, provider_slug, ...entry }) => entry),
  }));
  await send("PUT", `/api/v2/libraries/${library}/providers`, { ...as, body: { levels } });
  await sleep(5000);
  TITLES.forEach((title, n) => {
    const name = `${title} (2021)`;
    const dir = path.join(media, "MOVIES", name);
    fs.mkdirSync(dir, { recursive: true });
    fs.copyFileSync(path.join(media, "ART/sample.mkv"), path.join(dir, `${name}.mkv`));
    fs.copyFileSync(path.join(media, `ART/poster${n}.jpg`), path.join(dir, "poster.jpg"));
    fs.copyFileSync(path.join(media, `ART/fanart${n}.jpg`), path.join(dir, "fanart.jpg"));
    fs.writeFileSync(path.join(dir, "movie.nfo"), `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie><title>${title}</title><year>2021</year><plot>A synthetic title for a test library.</plot><genre>Drama</genre><uniqueid type="tmdb" default="true">${99910001 + n}</uniqueid></movie>
`);
  });
  await send("POST", "/api/v2/scan", { ...as, body: { library_id: library } });
  for (let i = 0; Number(sql("SELECT count(*) FROM media_items WHERE status = 'matched' AND coalesce(poster_path, '') <> ''")) < TITLES.length; i++) {
    if (i > 100) throw new Error(`the library did not settle: ${sql("SELECT string_agg(title || ' ' || status, ', ') FROM media_items")}`);
    await sleep(2000);
  }
  const names = { users: { [sql("SELECT id FROM users WHERE username = 'admin'")]: "admin" }, profiles: { [profile]: "Admin" } };
  for (const [username, name] of [["laura", "Alex"], ["sam", "Sam"], ["carol", "Carol"]]) {
    await send("POST", "/api/v2/admin/users", {
      ...as,
      body: { username, email: `${username}@example.test`, password: accounts[username], role: "user", create_default_profile: true, default_profile_name: name },
    });
    names.users[sql(`SELECT id FROM users WHERE username = '${username}'`)] = username;
    const own = await send("POST", "/api/v2/auth/login", { body: { username, password: accounts[username] } });
    const first = (await send("GET", "/api/v2/profiles", { bearer: own.access_token })).items[0].id;
    names.profiles[first] = name;
    if (username !== "laura") continue;
    for (const extra of [{ name: "Bea" }, { name: "Parent", pin: "2468" }])
      names.profiles[(await send("POST", "/api/v2/profiles", { bearer: own.access_token, profile: first, body: extra })).id] = extra.name;
  }
  const items = Object.fromEntries(sql("SELECT title, content_id FROM media_items").split("\n").map((row) => row.split("|")));
  fs.writeFileSync(stateFile, JSON.stringify({ accounts, names, items }));
}

let accounts, names, items;
const userId = (name) => Object.keys(names.users).find((id) => names.users[id] === name);
const favourites = () =>
  sql("SELECT u.username, f.profile_id, m.title FROM user_favorites f JOIN users u ON u.id = f.user_id JOIN media_items m ON m.content_id = f.media_item_id ORDER BY 1, 2, 3")
    .split("\n").filter(Boolean).map((row) => row.split("|")).map(([user, profile, title]) => `${title} -> ${user}/${names.profiles[profile] ?? "?"}`);
const resetFavourites = () => sql("DELETE FROM user_favorites");

// The browser ----------------------------------------------------------------

const browser = await chromium.launch();
const SIZES = {
  desktop: { viewport: { width: 1440, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};
const press = (button) => button.first().evaluate((el) => el.click());
const visible = (locator) => locator.first().isVisible().catch(() => false);

/** Whose sign-in a request carried, from the token's own claims. Never logs the token. */
function bearerOf(request) {
  const token = request.headers().authorization?.split(" ")[1]?.split(".")[1];
  if (!token) return "none";
  const claims = JSON.parse(Buffer.from(token, "base64url").toString());
  const user = names.users[claims.user_id] ?? `user ${claims.user_id}`;
  return claims.impersonator_user_id ? `${user} (viewed by ${names.users[claims.impersonator_user_id]})` : user;
}

/** Everything one tab sends to the native API, without credentials. */
function record(page) {
  page.sent = [];
  page.on("response", (response) => {
    const request = response.request();
    const { pathname } = new URL(request.url());
    if (!pathname.startsWith("/api/v2/")) return;
    const profile = request.headers()["x-profile-id"];
    page.sent.push({
      at: Date.now(), method: request.method(), path: pathname.slice(7), status: response.status(),
      as: bearerOf(request), profile: profile ? (names.profiles[profile] ?? "?") : null,
    });
  });
}

/** Who the tab shows, from the page alone. */
async function shows(page) {
  const { pathname } = new URL(page.url());
  if (await visible(page.locator("#username"))) return "the sign-in page";
  const viewing = (await visible(page.getByRole("button", { name: "End impersonation session" }))) ? ", with the Viewing as banner" : "";
  if (pathname.startsWith("/profiles")) return `the profile picker${viewing}`;
  const label = await page.evaluate(() => {
    const found = [...document.querySelectorAll("[aria-label]")].map((e) => e.getAttribute("aria-label"));
    const name = found.map((l) => l.match(/^(.+) (?:menu|settings)$/)?.[1]).find((n) => n && !/^(Open|Close|Admin)$/.test(n));
    return name ?? null;
  });
  if (pathname.startsWith("/admin")) return `the admin area${viewing}`;
  return `${label ?? "an unnamed page"}${viewing}`;
}

async function settle(page) {
  await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
  await sleep(1500);
  const skip = page.getByRole("button", { name: "Skip tour" });
  if (await visible(skip)) {
    await press(skip);
    await sleep(800);
  }
}

async function signIn(page, username, profile) {
  if (!(await visible(page.locator("#username")))) await page.goto(`${base}/login`, { waitUntil: "networkidle" });
  await page.fill("#username", username);
  await page.fill("#password", accounts[username]);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
  if (profile) await pick(page, profile);
  await settle(page);
}

async function pick(page, profile, pin) {
  if (!new URL(page.url()).pathname.startsWith("/profiles")) await page.goto(`${base}/profiles`, { waitUntil: "networkidle" });
  await sleep(1000);
  const button = page.getByRole("button", { name: pin ? `${profile} (PIN protected)` : profile, exact: true });
  await button.waitFor({ timeout: 15000 });
  await press(button);
  if (pin) {
    await page.getByLabel("PIN", { exact: true }).fill(pin);
    await page.getByRole("button", { name: "Confirm", exact: true }).click();
  }
  await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 20000 });
  await settle(page);
}

const open = async (page, url) => {
  await page.goto(base + url, { waitUntil: "networkidle" });
  await settle(page);
};
const openItem = (page, title) => open(page, `/item/${encodeURIComponent(items[title])}`);

/** Presses the item page's favourite button; false when the tab no longer has one. */
async function toggleFavourite(page) {
  const direct = page.getByRole("button", { name: /^(Add to|Remove from) favorites$/ });
  if (await visible(direct)) {
    await press(direct);
  } else {
    const more = page.getByRole("button", { name: "More actions" });
    if (!(await visible(more))) return false;
    await press(more);
    await sleep(400);
    const entry = page.getByRole("menuitem", { name: /^(Add to|Remove from) favorites$/ });
    if (!(await visible(entry))) return false;
    await press(entry);
  }
  await sleep(2500);
  return true;
}

async function profileMenu(page) {
  let menu = page.locator('button[aria-label$=" menu"]:not([aria-label="Open menu"])');
  if (!(await visible(menu))) {
    await press(page.getByRole("button", { name: "Open menu" }));
    await sleep(600);
  }
  await menu.last().click();
  await sleep(500);
}

async function signOut(page) {
  await profileMenu(page);
  await press(page.getByRole("menuitem", { name: "Logout" }));
  await page.locator("#username").waitFor({ timeout: 15000 });
}

const viewDialog = (page) => page.locator('[role="dialog"], [role="alertdialog"]');

async function openViewAs(page) {
  await press(page.getByRole("button", { name: "View as user", exact: true }));
  await viewDialog(page).waitFor({ timeout: 10000 });
  await sleep(1000);
}

async function viewAs(page, username) {
  const dialog = viewDialog(page);
  if (!(await visible(dialog))) await openViewAs(page);
  await press(dialog.getByRole("button", { name: "View as user", exact: true }));
  await page.getByRole("button", { name: "End impersonation session" }).waitFor({ timeout: 20000 });
  await sleep(2500);
  if (new URL(page.url()).pathname.startsWith("/profiles")) await pick(page, names.profiles && { sam: "Sam", carol: "Carol" }[username]);
  await settle(page);
}

async function endViewing(page) {
  await press(page.getByRole("button", { name: "End impersonation session" }));
  await sleep(5000);
}

/** The server answers this tab's next refresh, and the answer is held on its way back. */
async function holdRefresh(page) {
  let release;
  let answered;
  const gate = new Promise((resolve) => (release = resolve));
  const status = new Promise((resolve) => (answered = resolve));
  let held = false;
  await page.route("**/api/v2/auth/refresh", async (route) => {
    if (held) return route.continue();
    held = true;
    const response = await route.fetch();
    answered(response.status());
    await gate;
    await route.fulfill({ response });
  });
  return { status, release };
}

// Cases ----------------------------------------------------------------------

async function run(name, sizes, body) {
  for (const size of sizes) {
    log(`case ${name} (${size})`);
    resetFavourites();
    const context = await browser.newContext({ ...SIZES[size], colorScheme: "dark" });
    const tab = {};
    for (const n of [1, 2]) {
      tab[n] = await context.newPage();
      tab[n].setDefaultTimeout(20000);
      record(tab[n]);
    }
    const steps = [];
    let mark = Date.now();
    const note = async (what, extra = {}) => {
      const step = { step: what };
      for (const n of [1, 2]) {
        const page = tab[n];
        if (page.url() === "about:blank") continue;
        step[`tab ${n} shows`] = await shows(page);
        const sent = page.sent.filter((r) => r.at >= mark);
        const own = sent.filter((r) => r.as !== "none" && !r.path.startsWith("/auth/"));
        const by = [...new Set(own.map((r) => `${r.as}${r.profile ? ` as ${r.profile}` : ""}`))];
        if (by.length) step[`tab ${n} sent requests as`] = by.join("; ");
        const refused = own.filter((r) => r.status >= 400).map((r) => `${r.method} ${r.path.replace(/[0-9a-f-]{16,}/g, "{id}")} ${r.status}`);
        const writes = own.filter((r) => r.path.startsWith("/favorites/") && r.method !== "GET").map((r) => `${r.method} ${r.status}`);
        if (writes.length) step[`tab ${n} favourite writes`] = writes.join(", ");
        if (refused.length) step[`tab ${n} was refused`] = [...new Set(refused)].slice(0, 6).join("; ");
      }
      Object.assign(step, extra);
      steps.push(step);
      log(JSON.stringify(step));
      mark = Date.now();
    };
    const shot = (n, label) => tab[n].screenshot({ path: path.join(out, `${rev}-${name}-${size}-${label}.png`) });
    try {
      await body({ one: tab[1], two: tab[2], note, shot, size, context });
    } catch (err) {
      failures.push(`${name} (${size}): ${String(err).split("\n")[0]}`);
      log("FAILED", err);
      for (const n of [1, 2]) await shot(n, `failure-tab${n}`).catch(() => {});
      await note("where it failed").catch(() => {});
    }
    results.push({ case: name, size, steps });
    await context.close();
  }
}

const BOTH = ["desktop", "phone"];
const wide = (size) => size === "desktop";

async function mainPhase() {
  // One tab on Alex, the other picks Bea. The Alex tab saves a favourite.
  await run("two-profiles", BOTH, async ({ one, two, note, shot, size }) => {
    await signIn(one, "laura", "Alex");
    await openItem(one, "Amber Harbour");
    await pick(two, "Bea");
    await note("tab 1 opened a film as Alex, then tab 2 picked Bea");
    await toggleFavourite(one);
    if (wide(size)) await profileMenu(one).catch(() => {});
    await shot(1, "1-tab1-after-favourite");
    await note("tab 1, still on Alex, added the film to favourites", { "saved favourites": favourites() });
    await open(two, "/catalog?source=favorites");
    await shot(2, "2-tab2-bea-favourites");
    await note("tab 2 opened Bea's Favorites");
  });

  // The same, with a PIN on the other tab's profile.
  await run("pin-profile", BOTH, async ({ one, two, note, shot }) => {
    await signIn(one, "laura", "Alex");
    await openItem(one, "Copper Lantern");
    await pick(two, "Parent", "2468");
    await open(two, "/catalog?source=favorites");
    await note("tab 1 opened a film as Alex, then tab 2 picked Parent with its PIN");
    await toggleFavourite(one);
    await sleep(2000);
    await shot(1, "1-tab1-after-favourite");
    await note("tab 1, on Alex, added the film to favourites", { "saved favourites": favourites() });
    await two.reload({ waitUntil: "networkidle" });
    await settle(two);
    await shot(2, "2-tab2-after-reload");
    await note("tab 2 was reloaded");
  });

  // Laura in both tabs; tab 2 signs out and Sam signs in there.
  await run("other-account", BOTH, async ({ one, two, note, shot, size }) => {
    await signIn(one, "laura", "Alex");
    await openItem(one, "Silver Orchard");
    await open(two, "/");
    await signOut(two);
    await sleep(3000);
    await note("tab 2 signed out");
    await signIn(two, "sam");
    await sleep(3000);
    await note("Sam signed in in tab 2");
    const pressed = await toggleFavourite(one);
    if (wide(size)) await profileMenu(one).catch(() => {});
    await shot(1, "1-tab1-after-favourite");
    await note(pressed ? "tab 1 pressed the favourite button of the film it had open" : "tab 1 no longer had the film open", { "saved favourites": favourites() });
  });

  // #3316: tab 1 is reloading, and the answer to its refresh arrives late.
  for (const [name, next] of [["late-refresh-sign-in", "sam"], ["late-refresh-sign-out", null]])
    await run(name, BOTH, async ({ one, two, note, shot }) => {
      await signIn(one, "laura", "Alex");
      await open(two, "/");
      const held = await holdRefresh(one);
      await one.reload({ waitUntil: "commit" });
      const status = await held.status;
      await signOut(two);
      if (next) await signIn(two, next);
      await note(`tab 1 reloaded; tab 2 signed out${next ? " and Sam signed in there" : ""} before the refresh answer (${status}) reached tab 1`);
      held.release();
      await sleep(6000);
      await note("the refresh answer reached tab 1");
      await two.reload({ waitUntil: "networkidle" });
      await sleep(3000);
      await shot(2, "tab2-after-reload");
      await one.reload({ waitUntil: "networkidle" });
      await sleep(2000);
      await note("both tabs were reloaded");
    });

  // An open admin tab, while another one views as a user.
  await run("admin-page", BOTH, async ({ one, two, note, shot }) => {
    await signIn(one, "admin");
    await open(one, `/admin/users/${userId("carol")}`);
    await open(two, `/admin/users/${userId("sam")}`);
    await viewAs(two, "sam");
    await note("tab 1 had Carol's account open, then tab 2 started viewing as Sam");
    await openViewAs(one).catch(() => {});
    await sleep(5000);
    await shot(1, "1-tab1-after-press");
    await note((await visible(viewDialog(one))) ? "tab 1 pressed View as user and the dialog opened" : "tab 1 pressed View as user and no dialog was open afterwards");
    await one.reload({ waitUntil: "networkidle" });
    await settle(one);
    await note("tab 1 was reloaded");
  });

  // Both admin tabs view as a user. In between, tab 1 picks the administrator's
  // profile again from the menu: before the fix that is what gets its admin
  // pages working again after tab 2 started viewing. No page is reloaded.
  await run("view-as-twice", BOTH, async ({ one, two, note, shot }) => {
    await signIn(one, "admin");
    await open(one, `/admin/users/${userId("carol")}`);
    await open(two, `/admin/users/${userId("sam")}`);
    await viewAs(two, "sam");
    await note("tab 2 started viewing as Sam");
    await follow(one, "/");
    await profileMenu(one);
    await press(one.getByRole("menuitem", { name: "Switch Profile" }));
    await pick(one, "Admin");
    await follow(one, "/admin");
    await follow(one, "/admin/users");
    await follow(one, `/admin/users/${userId("carol")}`);
    await note("tab 1 picked the Admin profile again and opened Carol's account");
    await viewAs(one, "carol");
    await note("tab 1 started viewing as Carol");
    await endViewing(one);
    await note("tab 1 pressed End session");
    await one.reload({ waitUntil: "networkidle" });
    await settle(one);
    await shot(1, "1-tab1-after-end-and-reload");
    await note("tab 1 was reloaded");
    if (await visible(two.getByRole("button", { name: "End impersonation session" }))) await endViewing(two);
    await two.reload({ waitUntil: "networkidle" });
    await one.reload({ waitUntil: "networkidle" });
    await settle(two);
    await settle(one);
    await shot(1, "2-tab1-after-both-ended");
    await shot(2, "3-tab2-after-both-ended");
    await note("tab 2 pressed End session and both tabs were reloaded");
  });

  // Must not change: a sign-out reaches the other tab.
  await run("sign-out", BOTH, async ({ one, two, note, shot }) => {
    await signIn(one, "laura", "Alex");
    await openItem(two, "Winter Signal");
    await note("both tabs are signed in as Laura, on Alex");
    await signOut(one);
    await sleep(5000);
    await shot(2, "1-tab2-5s-after");
    await note("tab 1 signed out");
    const pressed = await toggleFavourite(two);
    await sleep(2000);
    await note(pressed ? "tab 2 pressed the favourite button" : "tab 2 had no page left to use", { "saved favourites": favourites() });
    await two.reload({ waitUntil: "networkidle" });
    await sleep(2000);
    await shot(2, "2-tab2-after-reload");
    await note("tab 2 was reloaded");
  });

  // Must not change: one tab on its own.
  await run("single-tab", BOTH, async ({ one, note, shot, context, two }) => {
    await two.close();
    await signIn(one, "laura", "Alex");
    await openItem(one, "Amber Harbour");
    await toggleFavourite(one);
    await note("signed in, picked Alex and added a favourite", { "saved favourites": favourites() });
    await pick(one, "Parent", "2468");
    await one.reload({ waitUntil: "networkidle" });
    await settle(one);
    await note("picked Parent with its PIN and reloaded");
    await signOut(one);
    await one.reload({ waitUntil: "networkidle" });
    await sleep(1500);
    await note("signed out and reloaded");
    await signIn(one, "admin");
    await open(one, `/admin/users/${userId("sam")}`);
    await viewAs(one, "sam");
    await note("signed in as the administrator and started viewing as Sam");
    await endViewing(one);
    await one.reload({ waitUntil: "networkidle" });
    await settle(one);
    await shot(1, "after-view-as");
    await note("pressed End session and reloaded");
    void context;
  });
}

/** Follows a link of the page, or of its phone menu, without loading the page again. */
async function follow(page, href) {
  const link = page.locator(`a[href="${href}"]`);
  if (!(await visible(link))) {
    for (const name of ["Open menu", "Open admin navigation"]) {
      const menu = page.getByRole("button", { name });
      if (await visible(menu)) await press(menu);
    }
    await sleep(700);
  }
  await link.first().waitFor({ state: "attached", timeout: 10000 });
  await press(link);
  await sleep(2500);
}

const refreshes = (page, since) => page.sent.filter((r) => r.path === "/auth/refresh" && r.at >= since).map((r) => r.status);

async function shortPhase() {
  // Must not change: two tabs of one sign-in, across several token lifetimes.
  await run("shared-login", ["desktop"], async ({ one, two, note }) => {
    await signIn(one, "laura", "Alex");
    await openItem(one, "Amber Harbour");
    await openItem(two, "Copper Lantern");
    const start = Date.now();
    let presses = 0;
    for (let i = 0; i < 6; i++) {
      await sleep(12000);
      const pressed = await Promise.all([toggleFavourite(one), toggleFavourite(two)]);
      presses += pressed.filter(Boolean).length;
    }
    const seconds = Math.round((Date.now() - start) / 1000);
    await note(`both tabs pressed a favourite button 6 times over ${seconds} s with a 15 s access token`, {
      presses, "refresh answers, tab 1": refreshes(one, start), "refresh answers, tab 2": refreshes(two, start), "saved favourites": favourites(),
    });
    // Both refreshes in flight at once, then both answers.
    await sleep(16000);
    const held = [await holdRefresh(one), await holdRefresh(two)];
    const pressing = Promise.all([toggleFavourite(one), toggleFavourite(two)]);
    const statuses = await Promise.all(held.map((h) => h.status));
    held.forEach((h) => h.release());
    await pressing;
    await sleep(1500);
    await note("both tabs refreshed at the same moment", { "refresh answers": statuses, "saved favourites": favourites() });
    await Promise.all([one, two].map((page) => page.reload({ waitUntil: "networkidle" })));
    await sleep(1500);
    await note("both tabs were reloaded");
  });

  // An open admin tab beside one that views as a user, past the token's end.
  await run("admin-beside-view-as", BOTH, async ({ one, two, note, shot }) => {
    await signIn(one, "admin");
    await open(one, "/admin/users");
    await open(two, `/admin/users/${userId("sam")}`);
    await viewAs(two, "sam");
    await note("tab 2 started viewing as Sam");
    await sleep(17000);
    const link = one.locator(`a[href="/admin/users/${userId("carol")}"]`);
    const there = await visible(link);
    if (there) await press(link);
    await sleep(5000);
    await shot(1, "1-tab1-after-token-end");
    await note(there ? "tab 1's access token ran out and it opened Carol's account from the list" : "tab 1's access token ran out; it no longer showed the list");
    await endViewing(two);
    await sleep(3000);
    await note("tab 2 pressed End session");
    await one.reload({ waitUntil: "networkidle" });
    await settle(one);
    await note("tab 1 was reloaded");
  });
}

function summary() {
  const lines = [`## ${rev} (${sha}), ${phase === "main" ? "default access token lifetime" : "15 s access token"}`, ""];
  for (const { case: name, size, steps } of results) {
    lines.push(`### ${name}, ${size}`, "");
    for (const { step, ...facts } of steps) {
      lines.push(`- ${step}`);
      for (const [key, value] of Object.entries(facts)) lines.push(`  - ${key}: ${Array.isArray(value) ? value.join(", ") || "none" : value}`);
    }
    lines.push("");
  }
  for (const failure of failures) lines.push(`- FAILED ${failure}`);
  fs.writeFileSync(path.join(out, `${rev}-${phase}.md`), lines.join("\n") + "\n");
  fs.writeFileSync(path.join(out, `${rev}-${phase}.json`), JSON.stringify(results, null, 1));
}

try {
  await healthy();
  if (phase === "main") await setup();
  ({ accounts, names, items } = JSON.parse(fs.readFileSync(stateFile, "utf8")));
  await (phase === "main" ? mainPhase() : shortPhase());
} catch (err) {
  failures.push(String(err).split("\n")[0]);
  log("FAILED", err);
} finally {
  await browser.close();
  summary();
}
if (failures.length) {
  console.log(failures.join("\n"));
  process.exit(1);
}
