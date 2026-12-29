export default async (web) => {
  const d = web.data;
  const params = new URLSearchParams({
    tab: "library", "groups[0][match]": "all", "groups[0][rules][0][field]": "added_at",
    "groups[0][rules][0][op]": "between", "groups[0][rules][0][value][0]": "2024-11-03",
    "groups[0][rules][0][value][1]": "2024-11-03",
  });
  for (const size of ["desktop", "phone"]) {
    for (const user of ["casey", "admin"]) {
      await web.session({ name: user, size, user, context: { timezoneId: "America/New_York" } }, async (page) => {
        const shot = async (name, url, focus) => {
          try {
            await web.open(page, url);
            if (focus) {
              const target = focus.first();
              await target.waitFor({ state: "visible", timeout: 9000 });
              await target.evaluate((el) => el.scrollIntoView({ block: "center", behavior: "instant" }));
              if (size === "phone" && focus === preview) {
                // Make room above the count for the two date fields.
                await target.evaluate((el) => {
                  for (let parent = el.parentElement; parent; parent = parent.parentElement) {
                    if (parent.scrollTop > 0) {
                      parent.scrollBy({ top: -240, behavior: "instant" });
                      break;
                    }
                  }
                });
              }
              await web.settle(page, 600);
            }
            await web.shot(page, name);
            web.note(name + " " + size + ": " + (await page.locator("body").innerText()).replace(/\s+/g, " ").slice(-480));
          } catch (err) {
            web.failed = true;
            web.note(name + " " + size + ": " + err.message.split("\n")[0]);
            await web.shot(page, "failed-" + name);
          }
        };
        const preview = page.locator('section[aria-busy="false"] p[aria-live="polite"] b');
        if (user === "admin") {
          await shot("admin", "/admin/collections/" + d.admin + "/edit", preview);
          return;
        }
        await shot("preview", "/collections/" + d.movies + "/edit", preview);
        await shot("after-rule", "/collections/" + d.after + "/edit", preview);
        await shot("latest", "/collections/" + d.latest + "/edit", preview);
        await shot("episode-preview", "/collections/" + d.episodes + "/edit", preview);
        await shot("watched", "/collections/" + d.watched + "/edit", preview);
        await shot("collection", "/collections/" + d.movies + "?title=Added+on+November+3");
        await shot("episodes", "/collections/" + d.episodes + "?title=Episodes+added+on+November+3");
        await shot("advanced", "/library/" + web.library("Movies") + "?" + params);
        await shot("home", "/", page.getByText("Movies added on November 3", { exact: true }));
      });
    }
  }
  if (web.side === "after" && !d.checks) throw new Error("A fixed-server check failed");
};
