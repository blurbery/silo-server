import { Web } from "./simweb.mjs";

const web = await Web.start();
try {
  const shows = "/library/" + web.library("Shows");
  for (const size of ["desktop", "phone"]) {
    await web.session({ name: "dates", size }, async page => {
      for (const [name, route] of [
        ["home", "/"],
        ["for-you", shows + "?tab=recommended"],
        ["series", shows + "?tab=library&sort=latest_episode_added&order=desc"],
        ["episodes", shows + "?tab=library&type=episode&sort=added_at&order=desc"],
      ]) {
        await web.open(page, route);
        if (name === "home" || name === "for-you") {
          const recent = page.getByText(/Recently Added/i).first();
          if (await recent.isVisible()) {
            await recent.evaluate(el => el.scrollIntoView({ block: "center" }));
            await web.settle(page);
          }
        }
        await web.shot(page, "catalog-" + name);
        const titles = (await page.locator("body").innerText()).match(/Blue Orchard|Copper Shore|Golden Vale|Silver Kite/g);
        web.note(name + " " + size + " titles in page text: " + JSON.stringify(titles));
      }
    });
  }
} finally {
  await web.close();
}
if (web.failed) process.exitCode = 1;
