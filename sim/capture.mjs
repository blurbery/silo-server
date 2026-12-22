// Screenshots the Movies library and the Watchlist at desktop and phone
// width, signed in as the profile both devices use.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { state, rev, out } = args;
const { base, admin, library } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });

const browser = await chromium.launch();
const notes = [];
let failed = false;
for (const [size, viewport] of [["desktop", { width: 1440, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  const context = await browser.newContext({ viewport, colorScheme: "dark", deviceScaleFactor: 2 });
  const page = await context.newPage();
  const settle = async () => {
    if (new URL(page.url()).pathname.startsWith("/profiles")) {
      // The app may leave the picker by itself first; the URL wait decides.
      await page.getByText("Viewer", { exact: true }).first().click({ timeout: 5000 }).catch(() => {});
      await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
    }
    const skip = page.getByRole("button", { name: "Skip tour" });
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
    for (const [label, url] of [["library", `/library/${library}?tab=library`], ["watchlist", "/watchlist"]]) {
      const name = `${rev}-${label}-${size}`;
      await page.goto(base + url, { waitUntil: "networkidle" });
      await settle();
      if (new URL(page.url()).pathname !== url.split("?")[0]) await page.goto(base + url, { waitUntil: "networkidle" });
      await page.getByText("Night of the Living Dead").first().waitFor({ timeout: 30000 });
      // Sherlock Jr is watched on both builds, so the library always has a badge.
      if (label === "library") await page.locator("[data-watched-indicator]").first().waitFor({ timeout: 30000 });
      await page.waitForTimeout(3000);
      await page.screenshot({ path: path.join(out, `${name}.png`) });
      const seen = await page.evaluate(() => {
        const cards = {};
        for (const link of document.querySelectorAll('main a[href*="/item/"]')) {
          const title = (link.textContent || link.getAttribute("aria-label") || "").trim();
          let card = link;
          while (card.parentElement && new Set([...card.parentElement.querySelectorAll('a[href*="/item/"]')].map((a) => a.getAttribute("href"))).size === 1) card = card.parentElement;
          const id = link.getAttribute("href");
          cards[id] = { title: title || cards[id]?.title, watched: !!card.querySelector("[data-watched-indicator]") };
        }
        return Object.values(cards).map((c) => `${c.title}${c.watched ? " [watched]" : ""}`);
      });
      notes.push(`${name}: ${seen.join(" / ")}`);
    }
  } catch (err) {
    failed = true;
    notes.push(`${rev}-${size}: capture FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
    await page.screenshot({ path: path.join(out, `${rev}-${size}-failure.png`) }).catch(() => {});
  }
  await context.close();
}
await browser.close();
fs.appendFileSync(path.join(out, `${rev}-capture-notes.md`), notes.map((n) => `- ${n}`).join("\n") + "\n");
console.log(notes.join("\n"));
process.exit(failed ? 1 : 0);
