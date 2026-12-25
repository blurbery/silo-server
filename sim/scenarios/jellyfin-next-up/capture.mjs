// Jellyfin Web's Home with the default 365 days for Next Up, then with 500 and with 7.
export default async function capture(web) {
  for (const size of ["desktop", "phone"])
    await web.session({ name: "next-up", size, user: null }, async (page) => {
      const sent = [];
      page.on("response", (r) => {
        const url = new URL(r.url());
        if (url.pathname.endsWith("/Shows/NextUp")) sent.push([url, r]);
      });
      const section = page.locator(".verticalSection:visible", { has: page.locator(".sectionTitle", { hasText: "Next Up" }) }).first();
      // The page keeps answers in the browser, so the request shows once for each number of days.
      const home = async (name, days) => {
        if (page.url() === "about:blank") await web.jellyfinSignIn(page, "casey");
        else await web.jellyfinOpen(page, "/home");
        await page.locator(".verticalSection .card:visible").first().waitFor({ timeout: 30000 });
        await page.waitForTimeout(2500);
        for (const [url, r] of sent) {
          const cutoff = [...url.searchParams].find(([k]) => k.toLowerCase() === "nextupdatecutoff");
          web.note(`${size}, ${days} days: Jellyfin Web sent GET /Shows/NextUp with ${cutoff ? `${cutoff[0]}=${cutoff[1]}` : "no cutoff"}, answered ${r.status()}`);
        }
        if (!sent.length) web.note(`${size}, ${days} days: no request to /Shows/NextUp was seen`);
        sent.length = 0;
        const shown = await section.isVisible().catch(() => false);
        const titles = shown ? await section.locator(".card").evaluateAll((all) => all.map((c) => [...c.querySelectorAll(".cardText")].map((t) => t.innerText.trim()).filter(Boolean).join(", "))) : [];
        web.note(`${size}, ${days} days: Next Up shows ${JSON.stringify(titles)}`);
        if (shown) await section.evaluate((el) => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 140));
        await page.mouse.move(0, 0);
        await page.waitForTimeout(1200);
        await web.shot(page, name);
        return titles.join("; ");
      };
      const setDays = async (days) => {
        const me = await page.evaluate(() => JSON.parse(localStorage.getItem("jellyfin_credentials")).Servers[0].UserId);
        await web.jellyfinOpen(page, `/mypreferencesdisplay?userId=${me}`);
        const field = page.locator('input[name="maxDaysForNextUp"]');
        await field.waitFor({ timeout: 30000 });
        const before = await field.inputValue();
        await field.fill(String(days));
        await page.getByRole("button", { name: "Save", exact: true }).click();
        await page.waitForTimeout(5000); // past the "Settings saved" toast
        web.note(`${size}: Settings, Display, "${await page.locator("label", { hasText: /Next Up/ }).first().innerText()}" changed from ${before} to ${days}`);
      };
      const usual = await home("365-days", 365);
      web.expect(`${size}: the show last watched 400 days ago has left Next Up`, !usual.includes("Harbour Semaphore"));
      web.expect(`${size}: the show watched 20 days ago is in Next Up`, usual.includes("The Quiet Foundry"));
      await setDays(500);
      const long = await home("500-days", 500);
      web.expect(`${size}: with 500 days both shows are in Next Up`, long.includes("Harbour Semaphore") && long.includes("The Quiet Foundry"));
      await setDays(7);
      const short = await home("7-days", 7);
      web.expect(`${size}: with 7 days neither show is in Next Up`, !short.includes("Harbour Semaphore") && !short.includes("The Quiet Foundry"));
    });
}
