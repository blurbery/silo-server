// The library that holds one show with three scene-named season folders.
export default async function capture(web) {
  await Promise.all(
    ["desktop", "phone"].map((size) =>
      web.session({ name: "scene", size }, async (page) => {
        await web.open(page, `/library/${web.library("Scene TV")}?tab=library`);
        await web.shot(page, "library");
        web.note(`${size}: the library shows ${await page.locator('main a[href*="/item/"]').count()} title links`);
        await page.locator('main a[href*="/item/"]:visible').first().click();
        await web.settle(page);
        await web.shot(page, "show");
      }),
    ),
  );
}
