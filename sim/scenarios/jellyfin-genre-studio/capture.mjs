// Opens a film's details page in Jellyfin Web and follows its genre, studio and director links.
export default async function capture(web) {
  const { film, genre, studio, genreCount, studioCount } = web.data;
  for (const size of ["desktop", "phone"])
    await web.session({ name: "links", size, user: "casey", app: "jellyfin" }, async (page) => {
      const answers = [];
      page.on("response", (r) => {
        const url = new URL(r.url());
        if (/\/Items(\/[0-9a-f-]+)?$/i.test(url.pathname) && r.request().method() === "GET") answers.push([url, r]);
      });
      const cards = () => page.locator(".itemsContainer .card:visible").count();
      const spinning = () => page.locator(".docspinner.mdlSpinnerActive, .mdl-spinner.is-active, .mdlSpinnerActive").count();

      const details = async (film) => {
        await web.jellyfinLibrary(page, "Movies");
        const found = (await web.jellyfinApi(page, `/Items?userId={user}&recursive=true&includeItemTypes=Movie&searchTerm=${encodeURIComponent(film)}`)).Items.find((i) => i.Name === film);
        await web.jellyfinOpen(page, `/details?id=${found.Id}&serverId=${found.ServerId}`);
        await page.locator(".detailsGroupItem a:visible").first().waitFor({ timeout: 30000 });
        await page.locator(".detailsGroupItem a:visible").first().scrollIntoViewIfNeeded();
        await page.waitForTimeout(800);
      };
      const follow = async (kind, name, param, wanted, title = film, shot = kind) => {
        await details(title);
        if (shot !== "studio") await web.shot(page, shot === "genre" ? "0-details" : `${shot}-details`);
        const link = page.locator(".detailsGroupItem a:visible", { hasText: new RegExp(`^\\s*${name}\\s*$`) }).first();
        const id = new URLSearchParams((await link.getAttribute("href")).split("?")[1]).get(param);
        answers.length = 0;
        const began = Date.now();
        await link.click();
        await page.waitForURL((u) => u.hash.startsWith("#/list"), { timeout: 10000 });
        await page.mouse.move(0, 0);
        await page.waitForTimeout(2000);
        for (let n = 0; n < 13 && !(await cards()); n++) await page.waitForTimeout(1000);
        await page.waitForTimeout(1500);
        for (const [url, r] of answers) {
          if (url.pathname.endsWith(id)) web.note(`${size}, ${kind}: Jellyfin Web sent GET /Users/{user}/Items/{${kind} id}, answered ${r.status()}`);
          else if ([...url.searchParams.keys()].some((k) => k.toLowerCase() === param.toLowerCase() + "s"))
            web.note(`${size}, ${kind}: then GET /Users/{user}/Items?${param}s={${kind} id}&IncludeItemTypes=${url.searchParams.get("IncludeItemTypes") ?? ""}, answered ${r.status()} with ${(await r.json()).TotalRecordCount} titles`);
        }
        web.note(`${size}, ${kind} ${name}: ${await cards()} titles on the page ${((Date.now() - began) / 1000).toFixed(0)} s after the click, spinner ${(await spinning()) ? "still turning" : "gone"}`);
        if (wanted) web.expect(`${size}: the ${name} page lists the ${wanted} titles the database has`, (await cards()) === wanted, String(await cards()));
        await web.shot(page, shot);
      };
      await follow("genre", genre, "genreId", genreCount);
      await follow("studio", studio, "studioId", studioCount);
      await follow("studio", "007", "studioId", 1, "The Seventh Ledger", "studio-007");
      const director = (await (async () => { await details(film); return page.locator(".detailsGroupItem", { hasText: "Director" }).locator("a:visible").first().innerText(); })()).trim();
      await page.locator(".detailsGroupItem a:visible", { hasText: director }).first().click();
      await page.mouse.move(0, 0);
      await page.waitForTimeout(6000);
      web.note(`${size}, director ${director}: ${web.where(page).split("?")[0]} shows ${await page.locator(".card:visible").count()} cards`);
      await web.shot(page, "director");
    });
}
