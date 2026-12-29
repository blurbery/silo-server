// What a scenario's capture.mjs gets as `web`: pages signed in to Silo or to
// Jellyfin Web, screenshots, videos and notes.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

export const SIZES = {
  desktop: { viewport: { width: 1440, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};
const visible = (locator) => locator.first().isVisible().catch(() => false);

export class Web {
  silo = "http://127.0.0.1:18400";
  jellyfin = "http://127.0.0.1:18401";
  audiobookshelf = "http://127.0.0.1:18402";
  side = process.env.SIM_SIDE;
  sha = process.env.SIM_SHA;
  out = process.env.SIM_OUT;
  failed = false;

  static async start() {
    const web = new Web();
    Object.assign(web, JSON.parse(fs.readFileSync(path.join(process.env.SIM_WORK, "state.json"), "utf8")));
    web.browser = await chromium.launch({ channel: "chrome", args: ["--mute-audio", "--autoplay-policy=no-user-gesture-required"] });
    return web;
  }

  async close() {
    await this.browser.close();
  }

  log(...parts) {
    console.log(new Date().toISOString().slice(11, 19), ...parts);
  }

  /** Adds a line to notes.md in the results. */
  note(text) {
    this.log(`note: ${text}`);
    fs.appendFileSync(path.join(this.out, "notes.md"), `- ${text}\n`);
  }

  /** Notes a check as pass or fail without stopping the run. */
  expect(what, ok, detail = "") {
    this.note(`${ok ? "PASS" : "FAIL"}: ${what}${detail ? ` (${detail})` : ""}`);
    return Boolean(ok);
  }

  /** Runs SQL and returns the rows as arrays of strings. */
  psql(sql) {
    const text = execFileSync("psql", [process.env.DATABASE_URL, "-qtAXF", "\x1f", "-R", "\x1e", "-v", "ON_ERROR_STOP=1", "-c", sql], { encoding: "utf8" }).replace(/\n$/, "");
    return text ? text.split("\x1e").map((row) => row.split("\x1f")) : [];
  }

  /** A library's id by name. */
  library(name) {
    if (!this.libraries[name]) throw new Error(`no library named ${name}`);
    return this.libraries[name];
  }

  /**
   * Opens a browser context, signs in, runs fn(page) and closes it. A failure
   * is noted and screenshotted, and marks the run failed after the other sessions ran.
   * size: "desktop" or "phone". user: an account, or null to stay signed out.
   * profile: a profile name, the account's first by default. app: "silo" or
   * "jellyfin". video: a file name to record the session, from after sign-in, to.
   */
  async session({ name = "session", size = "desktop", user = "admin", profile, app = "silo", video, context: extra } = {}, fn) {
    const options = { ...SIZES[size], colorScheme: "dark", locale: "en-US", ...extra };
    let context = await this.browser.newContext(options);
    let page = await context.newPage();
    page.sim = { size, profile };
    try {
      if (user && app === "jellyfin") await this.jellyfinSignIn(page, user, profile);
      else if (user) await this.signIn(page, user, profile);
      if (video) {
        // Sign-in stays out of the video: carry the session to a recorded context.
        const dir = path.join(process.env.SIM_WORK, `video-${video}-${size}`);
        const storageState = await context.storageState({ indexedDB: true });
        const session = await page.evaluate(() => Object.entries(sessionStorage));
        const url = page.url();
        await context.close();
        context = await this.browser.newContext({ ...options, storageState, recordVideo: { dir, size: options.viewport } });
        await context.addInitScript((entries) => {
          for (const [key, value] of entries) if (sessionStorage.getItem(key) === null) sessionStorage.setItem(key, value);
        }, session);
        page = await context.newPage();
        page.sim = { size, profile, user };
        if (user) await page.goto(url);
        if (user && app === "silo") await this.settle(page);
      }
      return await fn(page);
    } catch (error) {
      this.failed = true;
      this.note(`${name} (${size}) FAILED at ${this.where(page)}: ${String(error.message ?? error).split("\n")[0]}`);
      console.error(error);
      await page.screenshot({ path: path.join(this.out, `failure-${name}-${size}.png`) }).catch(() => {});
    } finally {
      const recording = page.video();
      await context.close();
      if (recording && video)
        execFileSync("ffmpeg", ["-nostdin", "-y", "-loglevel", "error", "-i", await recording.path(), "-c:v", "libx264", "-crf", "24", "-pix_fmt", "yuv420p",
          "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-movflags", "+faststart", path.join(this.out, `${video}-${size}.mp4`)]);
    }
  }

  where(page) {
    const url = new URL(page.url());
    return url.pathname + url.search + url.hash;
  }

  /** Saves <name>-<size>.png in the results. options go to page.screenshot, for example { fullPage: true }. */
  async shot(page, name, options = {}) {
    await page.screenshot({ path: path.join(this.out, `${name}-${page.sim?.size ?? "desktop"}.png`), ...options });
  }

  // Silo -----------------------------------------------------------------------

  /** Signs in on a signed-out page and ends on Home, past the profile chooser and the tour. */
  async signIn(page, user = "admin", profile) {
    await page.goto(`${this.silo}/login`, { waitUntil: "domcontentloaded" });
    await page.locator("#username").waitFor({ timeout: 30000 });
    await page.fill("#username", user);
    await page.fill("#password", this.accounts[user].password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    page.sim = { ...page.sim, user, profile };
    await page.mouse.move(0, 0); // away from the cards, which lift under the pointer
    await this.settle(page);
  }

  /** Waits for the page to go quiet, chooses the profile if asked, and closes a tour. */
  async settle(page, quiet = 1000) {
    const idle = () => page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => {});
    await idle();
    if (new URL(page.url()).pathname.startsWith("/profiles") && (await page.getByRole("button", { name: "Admin" }).first().isVisible())) {
      const user = page.sim?.user ?? "admin";
      await this.chooseProfile(page, page.sim?.profile ?? Object.keys(this.accounts[user].profiles)[0]);
      await idle();
    }
    const skip = page.getByRole("button", { name: "Skip tour" });
    await skip.waitFor({ timeout: page.sim?.toured ? 300 : 2500 }).catch(() => {});
    if (page.sim) page.sim.toured = true;
    if (await visible(skip)) {
      await skip.first().dispatchEvent("click");
      await skip.first().waitFor({ state: "hidden", timeout: 10000 }).catch(() => {});
    }
    await page.waitForTimeout(quiet);
  }

  /** Picks a profile on the profile chooser, which must be open. */
  async chooseProfile(page, profile, pin) {
    await page.getByRole("button", { name: new RegExp(`^${profile}( \\(PIN protected\\))?$`) }).first().click();
    if (pin) {
      await page.getByLabel("PIN", { exact: true }).fill(pin);
      await page.getByRole("button", { name: "Confirm", exact: true }).click();
    }
    await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
    if (page.sim) page.sim.toured = false; // each profile has its own tour
  }

  /** Opens a path of the Silo web app and waits for it to settle. */
  async open(page, url) {
    await page.goto(this.silo + url, { waitUntil: "domcontentloaded" });
    await page.mouse.move(0, 0);
    await this.settle(page);
  }

  /** Opens a title's page by title. */
  async openItem(page, title) {
    if (!this.items[title]) throw new Error(`no item titled ${title}`);
    await this.open(page, `/item/${encodeURIComponent(this.items[title])}`);
  }

  /**
   * Opens a book in the reader by title and waits for its text. fileId picks a
   * format. On a phone the side panel, open by default, covers the text and is
   * closed unless panel is true.
   */
  async openReader(page, title, { fileId, panel = page.sim?.size !== "phone" } = {}) {
    await this.open(page, `/reader/ebook/${encodeURIComponent(this.items[title])}${fileId ? `?file_id=${fileId}` : ""}`);
    await page.locator("foliate-view").waitFor({ state: "attached", timeout: 30000 });
    if (!panel) await page.getByRole("button", { name: "Close reader panel" }).click();
    await page.waitForTimeout(2500);
  }

  // Jellyfin Web ---------------------------------------------------------------

  /** Signs in to Jellyfin Web through its own form and ends on its home page. */
  async jellyfinSignIn(page, user = "admin", profile) {
    await page.goto(`${this.jellyfin}/web/`, { waitUntil: "domcontentloaded" });
    const form = page.locator("#txtManualName:visible");
    const manual = page.locator(".btnManual:visible");
    await form.or(manual).first().waitFor({ timeout: 60000 });
    if (!(await visible(form))) await manual.first().click();
    await form.fill(profile ? `${user}#${profile}` : user);
    await page.fill("#txtManualPassword", this.accounts[user].password);
    await page.locator("#txtManualPassword").press("Enter");
    await page.waitForURL((u) => /#\/home/.test(u.hash), { timeout: 30000 });
    await page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(1500);
  }

  /** Calls the Jellyfin API as the page's signed-in user, with "{user}" in the path as the user id. */
  jellyfinApi(page, url) {
    return page.evaluate(async (wanted) => {
      const server = JSON.parse(localStorage.getItem("jellyfin_credentials")).Servers[0];
      const response = await fetch(wanted.replace("{user}", server.UserId), { headers: { Authorization: `MediaBrowser Token="${server.AccessToken}"` } });
      return response.ok ? response.json() : { status: response.status };
    }, url);
  }

  /** Opens a Jellyfin Web route, for example "/movies?topParentId=…". */
  async jellyfinOpen(page, route) {
    await page.goto(`${this.jellyfin}/web/#${route}`);
    await page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(2000);
  }

  /** Opens a library in Jellyfin Web by its name. */
  async jellyfinLibrary(page, name) {
    const views = (await this.jellyfinApi(page, "/UserViews?userId={user}")).Items;
    const view = views.find((v) => v.Name === name);
    if (!view) throw new Error(`Jellyfin lists no library named ${name}: ${views.map((v) => v.Name)}`);
    const route = { movies: "movies", tvshows: "tv" }[view.CollectionType] ?? "list";
    await this.jellyfinOpen(page, route === "list" ? `/list?parentId=${view.Id}` : `/${route}?topParentId=${view.Id}&collectionType=${view.CollectionType}`);
    return view;
  }
}
