// Signs in as the administrator, opens one title and screenshots its page and
// its Edit Metadata dialog (General, then Dates & Ratings, which holds the
// ratings) at desktop and phone width. It changes nothing.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { base, state, rev, out, label, title } = args;
const { admin, ids } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });
const url = `${base}/item/${encodeURIComponent(ids[title])}`;

const browser = await chromium.launch();
const notes = [];
let failed = false;
const sizes = {
  desktop: { viewport: { width: 1440, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};
for (const [size, options] of Object.entries(sizes)) {
  const context = await browser.newContext({ ...options, colorScheme: "dark" });
  const page = await context.newPage();
  const shot = (name) => page.screenshot({ path: path.join(out, `${rev}-${label}-${name}-${size}.png`) });
  try {
    await page.goto(`${base}/login`, { waitUntil: "networkidle" });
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
    await page.goto(url, { waitUntil: "networkidle" });
    if (new URL(page.url()).pathname.startsWith("/profiles")) {
      await page.getByText(admin.username, { exact: true }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
    }
    await skipTour();
    if (page.url() !== url) await page.goto(url, { waitUntil: "networkidle" });
    await skipTour();
    const more = page.getByRole("button", { name: "More actions" }).first();
    await more.waitFor({ timeout: 30000 });
    await page.waitForTimeout(1500);
    await shot("page");
    notes.push(`${label} ${size}: page heading "${(await page.locator("h1").allInnerTexts()).join(" / ")}"`);

    await more.click();
    const manage = page.getByRole("menuitem", { name: "Manage" }).first();
    if (await manage.isVisible().catch(() => false)) await manage.click();
    await page.getByRole("menuitem", { name: "Edit Metadata" }).first().click();
    const dialog = page.getByRole("dialog");
    await dialog.getByText("Edit Metadata").first().waitFor({ timeout: 15000 });
    await page.waitForTimeout(700);
    await shot("dialog");
    notes.push(`${label} ${size}: dialog title field "${await dialog.getByLabel("Title", { exact: true }).first().inputValue()}"`);
    await dialog.getByText("Dates & Ratings").first().click();
    await page.waitForTimeout(500);
    const imdb = dialog.getByText("IMDb", { exact: false }).first();
    if (await imdb.count()) await imdb.scrollIntoViewIfNeeded();
    await page.waitForTimeout(300);
    await shot("dialog-ratings");
  } catch (err) {
    failed = true;
    notes.push(`${label} ${size}: capture FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
    await shot("failure").catch(() => {});
  }
  await context.close();
}
await browser.close();
fs.appendFileSync(path.join(out, "capture-notes.md"), notes.map((n) => `- ${n}`).join("\n") + "\n");
console.log(notes.join("\n"));
process.exit(failed ? 1 : 0);
