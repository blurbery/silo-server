// The two Catalog Health lists, as an administrator sees them.
export default async function capture(web) {
  await Promise.all(
    ["desktop", "phone"].map((size) =>
      web.session({ name: "health", size }, async (page) => {
        await web.open(page, "/admin/libraries?tab=health");
        await page.getByRole("tab", { name: /Ambiguous Roots/ }).click();
        await web.settle(page);
        await page.locator("main").getByRole("combobox").first().click();
        await page.getByRole("option", { name: "Scene films" }).click();
        await web.settle(page);
        await web.shot(page, "ambiguous");
        await page.getByRole("tab", { name: /Troubleshooting/ }).click();
        await web.settle(page);
        await web.shot(page, "troubleshooting");
      }),
    ),
  );
}
