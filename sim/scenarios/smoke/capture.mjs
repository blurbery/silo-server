// Opens the movie library, the ebook reader and Jellyfin Web's movie library.
export default async function capture(web) {
  const sizes = ["desktop", "phone"];
  await Promise.all([
    ...sizes.map((size) =>
      web.session({ name: "silo", size }, async (page) => {
        await web.shot(page, "home");
        await web.open(page, `/library/${web.library("Movies")}?tab=library`);
        await web.shot(page, "movies");
        web.note(`${size}: the movie library shows ${await page.locator('main a[href*="/item/"]').count()} title links`);
        await web.openReader(page, "The Glass Causeway");
        await web.shot(page, "reader");
      }),
    ),
    ...sizes.map((size) =>
      web.session({ name: "jellyfin", size, app: "jellyfin" }, async (page) => {
        await web.jellyfinLibrary(page, "Movies");
        await web.shot(page, "jellyfin-movies");
        web.note(`${size}: Jellyfin Web shows ${await page.locator(".card:visible").count()} movie cards`);
      }),
    ),
  ]);
  await web.session({ name: "pdf", user: null }, async (page) => {
    await page.goto(`${web.silo}/login`);
    await web.signIn(page, "robin", "Wren");
    await web.openReader(page, "The Glass Causeway", { fileId: web.data.pdf });
    await web.shot(page, "reader-pdf");
    await page.goto(`${web.silo}/profiles`, { waitUntil: "networkidle" });
    await web.chooseProfile(page, "Finch", "2468");
    await web.settle(page);
    await web.shot(page, "pin-profile");
  });
  await web.session({ name: "play", user: "casey", video: "play" }, async (page) => {
    await web.openItem(page, "The Long Tramway");
    await page.getByRole("button", { name: /^(Resume|Play)$/ }).first().click();
    await page.waitForFunction(() => (document.querySelector("video")?.currentTime ?? 0) > 4, null, { timeout: 60000 });
    web.note("casey plays The Long Tramway in the browser");
  });
}
