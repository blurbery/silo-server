// Admin > Server > Backups on a server that keeps user data in SQLite.
export default async (web) => {
  for (const size of ["desktop", "phone"])
    await web.session({ name: "backups", size }, async (page) => {
      await web.open(page, "/admin/backups");
      const main = (await page.locator("main").innerText()).replace(/\s+/g, " ");
      web.note(`${size}: the page reads "${main.slice(0, 900)}"`);
      const button = page.getByRole("button", { name: /^Back up now$/i }).first();
      web.expect(`${size}: Back up now is off`, await button.isDisabled().catch(() => false) || (await button.getAttribute("aria-disabled").catch(() => null)) === "true");
      await web.shot(page, "backups");
    });
};
