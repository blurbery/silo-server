// Ticks filters in the movie library's filter panel, and compares the titles with the database.
const LISTS = ["genres", "years", "filters", "sortby", "sortorder"];

export default async function capture(web) {
  const wanted = (where) => web.psql(`SELECT title FROM media_items WHERE type = 'movie' AND ${where} ORDER BY title`).map((r) => r[0]);
  for (const size of ["desktop", "phone"])
    await web.session({ name: "filters", size, user: "casey", app: "jellyfin" }, async (page) => {
      let last = null;
      page.on("response", async (r) => {
        const url = new URL(r.url());
        if (!/\/Items$/i.test(url.pathname) || ![...url.searchParams.keys()].some((k) => k.toLowerCase() === "parentid")) return;
        const body = await r.json().catch(() => null);
        if (body?.Items) last = { query: [...url.searchParams].filter(([k]) => LISTS.includes(k.toLowerCase())).map(([k, v]) => `${k}=${v}`).join("&") };
      });
      const quiet = async () => {
        await page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => {});
        await page.waitForTimeout(900);
      };
      const panel = async (ticks) => {
        await page.getByRole("button", { name: "Filter", exact: true }).first().click();
        for (const [section, names] of ticks) {
          const summary = page.locator(`[aria-controls="filters${section}-content"]`);
          await summary.waitFor({ timeout: 15000 });
          if ((await summary.getAttribute("aria-expanded")) !== "true") await summary.click();
          for (const name of names) {
            const box = page.locator(`.MuiPopover-paper:visible input[type="checkbox"][value="${name}"]`);
            await box.scrollIntoViewIfNeeded();
            await box.click();
            await quiet();
          }
        }
        return async () => {
          await page.keyboard.press("Escape");
          await page.locator(".MuiPopover-paper:visible").first().waitFor({ state: "hidden", timeout: 10000 });
          await page.mouse.move(0, 0);
          await page.waitForTimeout(500);
        };
      };
      const onPage = () => page.locator(".card:visible").evaluateAll((all) => all.map((c) => c.querySelector(".cardText")?.innerText.trim()));
      const check = async (what, where, name) => {
        const [shown, want] = [await onPage(), wanted(where)];
        web.note(`${size}, ${what}: the page sent ${last?.query}`);
        web.note(`${size}, ${what}: ${shown.length} titles: ${shown.join(", ")}`);
        web.expect(`${size}, ${what}: the titles are the ${want.length} the database has`, JSON.stringify([...shown].sort()) === JSON.stringify([...want].sort()), `expected ${want.join(", ")}`);
        if (name) await web.shot(page, name);
      };
      const fresh = async () => {
        await page.evaluate(() => Object.keys(localStorage).filter((k) => !/credential|deviceId/i.test(k)).forEach((k) => localStorage.removeItem(k)));
        await page.goto("about:blank");
        await web.jellyfinOpen(page, "/home");
        last = null;
        await web.jellyfinLibrary(page, "Movies");
        await quiet();
      };

      await fresh();
      let close = await panel([["Genres", ["Western"]]]);
      await close();
      await check("one genre (Western)", "'Western' = ANY(genres)", "1-one-genre");
      close = await panel([["Genres", ["Musical"]]]);
      await web.shot(page, "2-two-genres-panel");
      await close();
      await check("two genres (Western, Musical)", "genres && '{Western,Musical}'", "2-two-genres");
      close = await panel([["Years", ["1951", "1953"]]]);
      await web.shot(page, "3-genres-and-years-panel");
      await close();
      await check("two genres and two years (1951, 1953)", "genres && '{Western,Musical}' AND year IN (1951, 1953)", "3-genres-and-years");

      await fresh();
      close = await panel([["Years", ["1951", "1953"]]]);
      await close();
      await check("two years (1951, 1953)", "year IN (1951, 1953)", "4-two-years");

      await fresh();
      close = await panel([["Status", ["IsPlayed", "IsFavorite"]]]);
      await close();
      await check("Played and Favorite", "title = 'A Musical in Spring'", "5-played-favorites");

      if (size !== "desktop") return;
      // Sorting, which must stay the same: every choice in the menu, both ways.
      const sortBy = async (label) => {
        last = null;
        await page.getByRole("button", { name: "Sort", exact: true }).first().click();
        await page.getByRole("menuitem", { name: label, exact: true }).click();
        await quiet();
        await page.keyboard.press("Escape");
        await page.locator(".MuiPopover-paper:visible").first().waitFor({ state: "hidden", timeout: 10000 });
        await page.waitForTimeout(300);
      };
      const sorts = async (what) => {
        await page.getByRole("button", { name: "Sort", exact: true }).first().click();
        const labels = (await page.getByRole("menuitem").allInnerTexts()).map((t) => t.trim()).filter((t) => t !== "Random");
        await page.keyboard.press("Escape");
        await page.locator(".MuiPopover-paper:visible").first().waitFor({ state: "hidden", timeout: 10000 });
        for (const label of labels)
          for (let turn = 0; turn < 2; turn++) {
            await sortBy(label);
            web.note(`sort, ${what}, ${label}: ${last?.query ?? "no request, answered before"} gives ${(await onPage()).slice(0, 5).join(", ")}`);
          }
      };
      await fresh();
      close = await panel([["Genres", ["Western"]]]);
      await close();
      await sorts("Western");
      await fresh();
      close = await panel([["Status", ["IsPlayed"]]]);
      await close();
      await sorts("Played");
      await fresh();
      for (const turn of [1, 2]) {
        await sortBy("Name");
        web.note(`sort, whole library, Name, ${turn}: ${last?.query ?? "no request, answered before"} gives ${(await onPage()).slice(0, 5).join(", ")}`);
      }
      for (const turn of [1, 2]) {
        await sortBy("Date Added");
        web.note(`sort, whole library, Date Added, ${turn}: ${last?.query ?? "no request, answered before"} gives ${(await onPage()).slice(0, 5).join(", ")}`);
      }
      await page.mouse.move(0, 0);
      await web.shot(page, "6-date-added");
    });
}
