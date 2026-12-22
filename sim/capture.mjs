// Signs in as the administrator and screenshots Admin > Maintenance and
// Admin > Logs at desktop and phone width. Writes the text of each page too.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { base, creds, label, out } = args;
const admin = JSON.parse(fs.readFileSync(creds, "utf8"));
fs.mkdirSync(out, { recursive: true });

const browser = await chromium.launch();
let failed = false;
for (const [size, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["phone", { width: 390, height: 844 }],
]) {
  const context = await browser.newContext({ viewport, colorScheme: "dark", timezoneId: "UTC", isMobile: size === "phone", hasTouch: size === "phone" });
  const page = await context.newPage();
  const file = (name, ext) => path.join(out, `${label}-${name}-${size}.${ext}`);
  try {
    await page.goto(base + "/login", { waitUntil: "load" });
    await page.fill("#username", admin.username);
    await page.fill("#password", admin.password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    const open = async (route) => {
      await page.goto(base + route, { waitUntil: "load" });
      await page.waitForTimeout(2000);
      if (new URL(page.url()).pathname.startsWith("/profiles")) {
        await page.getByText(admin.username, { exact: true }).first().click();
        await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
        await page.goto(base + route, { waitUntil: "load" });
        await page.waitForTimeout(2000);
      }
      const skip = page.getByRole("button", { name: "Skip tour" });
      if (await skip.isVisible().catch(() => false)) {
        await skip.click();
        await page.waitForTimeout(500);
      }
    };
    await open("/admin/maintenance");
    const history = page.getByRole("heading", { name: "Job History" }).first();
    await history.waitFor({ timeout: 20000 });
    await page.waitForTimeout(2500);
    await page.screenshot({ path: file("maintenance", "png"), fullPage: true });
    await history.scrollIntoViewIfNeeded();
    const card = history.locator("xpath=ancestor::div[contains(@class,'rounded-lg')][1]");
    await card.screenshot({ path: file("job-history", "png") });
    fs.writeFileSync(file("job-history", "txt"), await card.innerText());
    await open("/admin/logs?level=error");
    await page.waitForTimeout(3000);
    await page.screenshot({ path: file("logs", "png") });
    fs.writeFileSync(file("logs", "txt"), await page.locator("main").first().innerText().catch(() => ""));
  } catch (err) {
    failed = true;
    fs.writeFileSync(file("failure", "txt"), `${page.url().replace(base, "")}\n${err}`);
    await page.screenshot({ path: file("failure", "png") }).catch(() => {});
  }
  await context.close();
}
await browser.close();
process.exit(failed ? 1 : 0);
