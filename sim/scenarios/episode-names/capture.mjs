// The two shows whose episodes go missing, and the admin list that reports them.
export default async function capture(web) {
  await Promise.all(
    ["desktop", "phone"].map((size) =>
      web.session({ name: "episodes", size }, async (page) => {
        await web.openItem(page, "Iron Lantern");
        await web.shot(page, "own-folder");
        await web.openItem(page, "Harbour Kids");
        await web.shot(page, "attached");
        await web.open(page, "/admin/libraries?tab=health");
        await page.getByRole("tab", { name: /Unlinked Episode Files/ }).click();
        await web.settle(page);
        await web.shot(page, "unlinked");
      }),
    ),
  );
}
