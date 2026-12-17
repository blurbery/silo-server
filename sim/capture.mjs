// Signs in as the administrator, screenshots Admin > Libraries, and, when a
// library shows the unreachable-root warning, presses its Check Mount button
// and screenshots the result.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { base, state, rev, out, label } = args;
const { admin } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });

const browser = await chromium.launch();
const notes = [];
let failed = false;
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "dark" });
  const page = await context.newPage();
  const shot = (name) => page.screenshot({ path: path.join(out, `${rev}-${label}-${name}.png`), fullPage: true });
  try {
    await page.goto(base + "/login", { waitUntil: "networkidle" });
    await page.fill("#username", admin.username);
    await page.fill("#password", admin.password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    await page.waitForLoadState("networkidle");
    const skipTour = async () => {
      const skip = page.getByRole("button", { name: "Skip tour" });
      if (await skip.isVisible().catch(() => false)) {
        await skip.click();
        await page.waitForTimeout(500);
      }
    };
    await page.goto(base + "/admin/libraries", { waitUntil: "networkidle" });
    if (new URL(page.url()).pathname.startsWith("/profiles")) {
      await page.getByText(admin.username, { exact: true }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
    }
    await skipTour();
    if (!new URL(page.url()).pathname.startsWith("/admin/libraries")) {
      await page.goto(base + "/admin/libraries", { waitUntil: "networkidle" });
      await skipTour();
    }
    await page.getByText("Christmas Movies").first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(1500);
    await shot("libraries");

    const checkMount = page.getByRole("button", { name: "Check Mount" });
    if ((await checkMount.count()) > 0) {
      notes.push(`${label}: Admin > Libraries shows ${await checkMount.count()} Check Mount button(s)`);
      const started = Date.now();
      await checkMount.first().click();
      await page
        .getByText(/Mount check (passed|failed|found unreachable roots)/)
        .first()
        .waitFor({ timeout: 90000 });
      notes.push(`${label}: Check Mount answered after ${((Date.now() - started) / 1000).toFixed(1)} s`);
      await page.waitForTimeout(500);
      await shot("check-mount");
    } else {
      notes.push(`${label}: Admin > Libraries shows no unreachable-root warning`);
    }
  } catch (err) {
    failed = true;
    notes.push(`${label}: capture FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
    await shot("failure").catch(() => {});
  }
  await context.close();
} finally {
  await browser.close();
  fs.appendFileSync(path.join(out, "capture-notes.md"), notes.map((n) => `- ${n}`).join("\n") + "\n");
}
process.exit(failed ? 1 : 0);
