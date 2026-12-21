// Signs in once at desktop and once at phone width, then takes a screenshot of
// each page the scenario asks for by writing <shots>/<name>.json.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const shots = process.argv[2];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
while (!fs.existsSync(path.join(shots, "login.json"))) {
  if (fs.existsSync(path.join(shots, "quit"))) process.exit(0);
  await sleep(500);
}
await sleep(500);
const { base, admin, out } = JSON.parse(fs.readFileSync(path.join(shots, "login.json"), "utf8"));

const browser = await chromium.launch();
const viewports = { desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } };
const pages = {};
for (const [name, viewport] of Object.entries(viewports)) {
  const context = await browser.newContext({ viewport, colorScheme: "dark", isMobile: name === "phone", hasTouch: name === "phone" });
  const page = await context.newPage();
  pages[name] = page;
  try {
    await page.goto(base + "/login", { waitUntil: "networkidle" });
    await page.fill("#username", admin.username);
    await page.fill("#password", admin.password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    await page.waitForLoadState("networkidle");
    if (new URL(page.url()).pathname.startsWith("/profiles")) {
      await page.getByText(admin.username, { exact: true }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
    }
    await sleep(1500);
    const skip = page.getByRole("button", { name: "Skip tour" });
    if (await skip.isVisible().catch(() => false)) await skip.click();
  } catch (err) {
    console.log(`${name}: sign-in problem at ${page.url()}: ${String(err).split("\n")[0]}`);
    await page.screenshot({ path: path.join(out, `signin-${name}-failure.png`) }).catch(() => {});
  }
}
fs.writeFileSync(path.join(shots, "ready"), "");

while (!fs.existsSync(path.join(shots, "quit"))) {
  for (const file of fs.readdirSync(shots).filter((f) => f.endsWith(".json") && f !== "login.json")) {
    const done = path.join(shots, file.replace(/\.json$/, ".done"));
    if (fs.existsSync(done)) continue;
    const { name, path: target } = JSON.parse(fs.readFileSync(path.join(shots, file), "utf8"));
    const results = await Promise.all(
      Object.entries(pages).map(async ([view, page]) => {
        try {
          await page.goto(base + target, { waitUntil: "load", timeout: 20000 });
          await page.waitForLoadState("networkidle", { timeout: 6000 }).catch(() => {});
          await sleep(1200);
          const skip = page.getByRole("button", { name: "Skip tour" });
          if (await skip.isVisible().catch(() => false)) {
            await skip.click();
            await sleep(400);
          }
          await page.screenshot({ path: path.join(out, `${name}-${view}.png`) });
          fs.writeFileSync(path.join(out, `${name}-${view}.txt`), await page.evaluate(() => document.body.innerText));
          return `${view} ok`;
        } catch (err) {
          return `${view} ${String(err).split("\n")[0]}`;
        }
      }),
    );
    fs.writeFileSync(done, `${new Date().toISOString()} ${results.join(", ")}`);
  }
  await sleep(200);
}
await browser.close();
