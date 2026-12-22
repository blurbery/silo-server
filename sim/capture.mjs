// Signs in, opens one profile's Settings > Watch Providers page, and
// screenshots it at desktop and phone width.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { state, rev, out, label, profile } = args;
const { base, admin } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });

const browser = await chromium.launch();
const notes = [];
let failed = false;
const capture = async ([size, viewport]) => {
  const context = await browser.newContext({ viewport, colorScheme: "dark", deviceScaleFactor: 2 });
  const page = await context.newPage();
  const name = `${rev}-${label}-${size}`;
  const target = "/settings/watch-providers";
  try {
    await page.goto(base + "/login", { waitUntil: "networkidle" });
    await page.fill("#username", admin.username);
    await page.fill("#password", admin.password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    for (let i = 0; i < 4 && new URL(page.url()).pathname !== target; i++) {
      await page.waitForLoadState("networkidle");
      if (new URL(page.url()).pathname.startsWith("/profiles")) {
        await page.getByText(profile, { exact: true }).first().click();
        await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
        await page.waitForLoadState("networkidle");
      }
      const skip = page.getByRole("button", { name: "Skip tour" });
      if (await skip.isVisible().catch(() => false)) await skip.click();
      await page.goto(base + target, { waitUntil: "networkidle" });
    }
    await page.getByText("Simkl").first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(1500);
    await page.screenshot({ path: path.join(out, `${name}.png`) });
    const text = await page.locator("main").first().innerText();
    notes.push(`${name} at ${new Date().toISOString().slice(11, 19)}Z: ${text.replace(/\s*\n\s*/g, " | ")}`);
  } catch (err) {
    failed = true;
    notes.push(`${name}: capture FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
    await page.screenshot({ path: path.join(out, `${name}-failure.png`) }).catch(() => {});
  }
  await context.close();
};
await Promise.all([["desktop", { width: 1440, height: 900 }], ["phone", { width: 390, height: 844 }]].map(capture));
await browser.close();
fs.appendFileSync(path.join(out, `${rev}-capture-notes.md`), notes.map((n) => `- ${n}`).join("\n") + "\n");
console.log(notes.join("\n"));
process.exit(failed ? 1 : 0);
