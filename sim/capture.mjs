// Signs in to the web app as the administrator and screenshots the made-up
// series' request page at a desktop and a phone-width viewport. Also records
// the cast the request detail API returned.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []),
);
const { base, state, rev, sha, out } = args;
const { admin } = JSON.parse(fs.readFileSync(state, "utf8"));
fs.mkdirSync(out, { recursive: true });

const viewports = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
};
const titleURL = "/title/series/900001";

// The page loads artwork straight from image.tmdb.org. The made-up series has
// none there, so each image is answered with a flat placeholder.
function placeholder(url) {
  const person = /sim-person-(\d+)/.exec(url);
  const hue = person ? (Number(person[1]) * 47) % 360 : 210;
  const body = person
    ? `<circle cx="150" cy="170" r="70" fill="hsl(${hue},35%,72%)"/><rect x="50" y="270" width="200" height="220" rx="90" fill="hsl(${hue},35%,72%)"/>`
    : `<text x="50%" y="50%" fill="hsl(${hue},30%,80%)" font-family="sans-serif" font-size="28" text-anchor="middle">Harbour Street</text>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 450" preserveAspectRatio="xMidYMid slice"><rect width="300" height="450" fill="hsl(${hue},30%,32%)"/>${body}</svg>`;
}

const browser = await chromium.launch();
const summary = [`### ${rev} (${sha})`, ""];
let failed = false;
try {
  for (const [vpName, viewport] of Object.entries(viewports)) {
    const context = await browser.newContext({ viewport, colorScheme: "dark" });
    await context.route(/^https:\/\/image\.tmdb\.org\//, (route) =>
      route.fulfill({ status: 200, contentType: "image/svg+xml", body: placeholder(route.request().url()) }),
    );
    const page = await context.newPage();
    const shot = (name, opts = {}) =>
      page.screenshot({ path: path.join(out, `${rev}-${name}-${vpName}.png`), fullPage: true, ...opts });
    let detail = null;
    page.on("response", async (res) => {
      if (res.url().includes("/api/v2/requests/detail/series/900001") && res.status() === 200) {
        detail = await res.json().catch(() => null);
      }
    });
    try {
      await page.goto(base + "/login", { waitUntil: "networkidle" });
      await page.fill("#username", admin.username);
      await page.fill("#password", admin.password);
      await page.click('button[type="submit"]');
      await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
      await page.waitForLoadState("networkidle");
      await page.goto(base + titleURL, { waitUntil: "networkidle" });
      if (new URL(page.url()).pathname.startsWith("/profiles")) {
        // The profile picker: choose the administrator's only profile.
        await page.getByRole("button", { name: admin.username, exact: true }).click();
        await page.waitForURL((u) => !u.pathname.startsWith("/profiles"), { timeout: 30000 });
        await page.waitForLoadState("networkidle");
        if (new URL(page.url()).pathname !== titleURL) {
          await page.goto(base + titleURL, { waitUntil: "networkidle" });
        }
      }
      await page.getByText("Harbour Street").first().waitFor({ timeout: 30000 });
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(2000);
      await shot("title");
      const cast = (detail?.cast ?? []).map((c) => `${c.order}. ${c.name} as ${c.character ?? "(none)"}`);
      summary.push(`- title page (${vpName}): cast in the API response: ${cast.length}`);
      if (vpName === "desktop") {
        fs.writeFileSync(
          path.join(out, `${rev}-detail-cast.json`),
          JSON.stringify({ cast: detail?.cast ?? null, creators: detail?.creators ?? null }, null, 2) + "\n",
        );
        summary.push("", "```", ...(cast.length ? cast : ["(no cast)"]), "```", "");
      }
    } catch (err) {
      failed = true;
      summary.push(`- ${vpName}: FAILED at ${page.url().replace(base, "")}: ${String(err).split("\n")[0]}`);
      await shot("failure").catch(() => {});
      fs.writeFileSync(path.join(out, `${rev}-failure-${vpName}.txt`), await page.locator("body").innerText().catch(() => ""));
    }
    await context.close();
  }
} finally {
  await browser.close();
  fs.writeFileSync(path.join(out, "summary.md"), summary.join("\n") + "\n");
}
process.exit(failed ? 1 : 0);
