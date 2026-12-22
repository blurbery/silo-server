// Screenshots the five places at desktop and phone width for the profile that
// watched shows, and Home and the Plays sort for a profile that watched nothing.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { state, rev, out } = args;
const { base, admin, tv, movies, gems, forgotten } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });
const rule = `groups[0][match]=all&groups[0][rules][0][field]=in_progress&groups[0][rules][0][op]=is&groups[0][rules][0][value]=true`;
const home = ["home", "/"];
const row = (id, title) => `/catalog?${new URLSearchParams({ source: "section", scope: "home", section_id: id, title })}`;
const plays = ["tv-plays", `/library/${tv}?tab=library&sort=plays&order=desc`];
const PAGES = {
  Viewer: [
    home,
    ["hidden-gems", row(gems, "Hidden Gems")],
    ["forgotten-favorites", row(forgotten, "Forgotten Favorites")],
    plays,
    ["tv-progress", `/library/${tv}?tab=library&sort=progress&order=desc`],
    ["tv-in-progress", `/library/${tv}?tab=library&${rule}`],
    ["movies-plays", `/library/${movies}?tab=library&sort=plays&order=desc`],
    ["movies-progress", `/library/${movies}?tab=library&sort=progress&order=desc`],
  ],
  Newcomer: [["hidden-gems", row(gems, "Hidden Gems")], plays],
};

const browser = await chromium.launch();
const notes = [];
let failed = false;
for (const [size, options] of [
  ["desktop", { viewport: { width: 1440, height: 1000 } }],
  ["phone", { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true }],
]) {
  for (const [profile, pages] of Object.entries(PAGES)) {
    const context = await browser.newContext({ ...options, colorScheme: "dark" });
    const page = await context.newPage();
    const settle = async () => {
      if (new URL(page.url()).pathname.startsWith("/profiles")) {
        await page.getByRole("button", { name: new RegExp(`^${profile}`) }).first().click({ timeout: 10000 });
        await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
        await page.waitForLoadState("networkidle");
        await page.waitForTimeout(2000);
      }
      const skip = page.getByRole("button", { name: "Skip tour" });
      await skip.waitFor({ timeout: 2000 }).catch(() => {});
      if (await skip.isVisible().catch(() => false)) {
        await skip.dispatchEvent("click");
        await skip.waitFor({ state: "hidden", timeout: 15000 });
      }
    };
    try {
      await page.goto(base + "/login", { waitUntil: "networkidle" });
      await page.fill("#username", admin.username);
      await page.fill("#password", admin.password);
      await page.click('button[type="submit"]');
      await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(3000);
      await settle();
      for (const [label, url] of pages) {
        const name = `${rev}-${profile === "Viewer" ? "" : "newcomer-"}${label}-${size}`;
        await page.goto(base + url, { waitUntil: "networkidle" });
        await settle();
        await page.waitForTimeout(2500);
        await page.screenshot({ path: path.join(out, `${name}.png`), fullPage: label === "home" || size === "phone" });
        const seen = await page.evaluate(() => {
          const cards = [];
          for (const link of document.querySelectorAll('main a[href*="/item/"]')) {
            const title = (link.textContent || link.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ");
            if (title && cards.at(-1) !== title) cards.push(title);
          }
          return cards.length ? cards : [document.querySelector("main")?.innerText.trim().replace(/\s+/g, " ").slice(0, 300)];
        });
        notes.push(`${name} at ${page.url().replace(base, "")}: ${seen.join(" / ")}`);
      }
    } catch (err) {
      failed = true;
      notes.push(`${rev}-${profile}-${size}: capture FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
      await page.screenshot({ path: path.join(out, `${rev}-${profile}-${size}-failure.png`) }).catch(() => {});
    }
    await context.close();
  }
}
await browser.close();
fs.writeFileSync(path.join(out, `${rev}-capture-notes.md`), notes.map((n) => `- ${n}`).join("\n") + "\n");
console.log(notes.join("\n"));
process.exit(failed ? 1 : 0);
