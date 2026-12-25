export default async (web) => {
  await Promise.all(["desktop", "phone"].map((size) =>
    web.session({ name: "sports", size }, async (page) => {
      await web.open(page, `/library/${web.library("Sports")}?tab=library`);
      await page.waitForTimeout(3000);
      await web.shot(page, "sports-library");
      await web.openItem(page, "AEW");
      await page.waitForTimeout(3000);
      await web.shot(page, "aew");
    })));
};
