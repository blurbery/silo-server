// Signs in as the administrator and screenshots the dashboard's Watch
// providers widget at desktop and phone width.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { state, rev, out, label } = args;
const { base, admin } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });

const browser = await chromium.launch();
const notes = [];
let failed = false;
for (const [size, viewport] of [["desktop", { width: 1440, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  const context = await browser.newContext({ viewport, colorScheme: "dark", deviceScaleFactor: 2 });
  const page = await context.newPage();
  const name = `${rev}-${label}-${size}`;
  try {
    await page.goto(base + "/login", { waitUntil: "networkidle" });
    await page.fill("#username", admin.username);
    await page.fill("#password", admin.password);
    await page.click('button[type="submit"]');
    await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
    await page.waitForLoadState("networkidle");
    const settle = async () => {
      if (new URL(page.url()).pathname.startsWith("/profiles")) {
        await page.getByText("Viewer", { exact: true }).first().click();
        await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
        await page.waitForLoadState("networkidle");
      }
      const skip = page.getByRole("button", { name: "Skip tour" });
      if (await skip.isVisible().catch(() => false)) {
        // The card animates in, so press the button without waiting for it to settle.
        await skip.dispatchEvent("click");
        await skip.waitFor({ state: "hidden", timeout: 10000 });
      }
    };
    await settle();
    await page.goto(base + "/admin", { waitUntil: "networkidle" });
    await settle();
    if (!new URL(page.url()).pathname.startsWith("/admin")) await page.goto(base + "/admin", { waitUntil: "networkidle" });
    await page.getByText("MDBList").first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(2500);
    await page.screenshot({ path: path.join(out, `${name}.png`) });
    const text = await page.locator("body").innerText();
    for (const line of text.split("\n")) if (/Simkl|MDBList|Floppy|crobbling/.test(line)) notes.push(`${name}: ${line.trim()}`);
  } catch (err) {
    failed = true;
    notes.push(`${name}: capture FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
    await page.screenshot({ path: path.join(out, `${name}-failure.png`) }).catch(() => {});
  }
  await context.close();
}
await browser.close();
fs.appendFileSync(path.join(out, `${rev}-capture-notes.md`), notes.map((n) => `- ${n}`).join("\n") + "\n");
console.log(notes.join("\n"));
process.exit(failed ? 1 : 0);
