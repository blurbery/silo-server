// Screenshots the finished film's page and the Movies library at desktop and
// phone width, signed in as the profile both devices use.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { state, rev, out } = args;
const { base, admin, film, library } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });

const browser = await chromium.launch();
const notes = [];
let failed = false;
for (const [size, viewport] of [["desktop", { width: 1440, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  const context = await browser.newContext({ viewport, colorScheme: "dark", deviceScaleFactor: 2 });
  const page = await context.newPage();
  const settle = async () => {
    if (new URL(page.url()).pathname.startsWith("/profiles")) {
      await page.getByText("Viewer", { exact: true }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
    }
    const skip = page.getByRole("button", { name: "Skip tour" });
    if (await skip.isVisible().catch(() => false)) await skip.click();
  };
  try {
    await page.goto(base + "/login", { waitUntil: "networkidle" });
    await page.fill("#username", admin.username);
    await page.fill("#password", admin.password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    await page.waitForLoadState("networkidle");
    await settle();
    for (const [label, url] of [["film", `/item/${film}`], ["library", `/library/${library}?tab=library`]]) {
      const name = `${rev}-${label}-${size}`;
      await page.goto(base + url, { waitUntil: "networkidle" });
      await settle();
      if (new URL(page.url()).pathname !== url.split("?")[0]) await page.goto(base + url, { waitUntil: "networkidle" });
      await page.getByText("Charade").first().waitFor({ timeout: 30000 });
      await page.waitForTimeout(2500);
      await page.screenshot({ path: path.join(out, `${name}.png`) });
      const seen = await page.evaluate(() =>
        [...document.querySelectorAll("button,[aria-label],[data-watched-indicator]")]
          .filter((e) => e.getClientRects().length)
          .map((e) => (e.getAttribute("aria-label") || e.textContent || "").trim())
          .filter((s) => /watched|resume|play|minutes|left/i.test(s)),
      );
      notes.push(`${name}: ${[...new Set(seen)].join(" / ")}`);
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
