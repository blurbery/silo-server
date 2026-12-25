// Ticks titles in a long history, scrolls, and removes them.
const button = (page, name) => page.getByRole("button", { name, exact: true });
const selectedBar = (page) => page.getByText(/^\d+ selected$/);

/** Scrolls by hand until the title's tick box is there, and ticks it. */
async function tick(page, title) {
  const box = button(page, `Select ${title}`);
  for (let i = 0; i < 200; i++) {
    if (await box.isVisible().catch(() => false)) {
      await box.click();
      await button(page, `Deselect ${title}`).waitFor();
      return;
    }
    await page.evaluate(() => window.scrollBy(0, innerHeight * 0.6));
    await page.waitForTimeout(150);
  }
  throw new Error(`never reached ${title}`);
}

async function bottom(page, title) {
  for (let i = 0; i < 200; i++) {
    if (await button(page, `Select ${title}`).isVisible().catch(() => false)) break;
    await page.evaluate(() => window.scrollBy(0, innerHeight * 0.6));
    await page.waitForTimeout(150);
  }
  await page.waitForTimeout(1500);
}

async function top(page) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.mouse.move(0, 0);
  await page.waitForTimeout(1500);
}

function left(web, user, films) {
  const profile = Object.values(web.accounts[user].profiles)[0];
  const ids = new Set(web.psql(`SELECT DISTINCT media_item_id FROM user_watch_history WHERE profile_id = '${profile}'`).map(([id]) => id));
  return { total: ids.size, ticked: films.filter((f) => ids.has(f.id)).map((f) => f.title) };
}

/** Presses Remove Selected and Remove; returns the titles the request named. */
async function remove(web, page, shot) {
  await button(page, "Remove Selected").click();
  const dialog = page.getByRole("alertdialog").or(page.getByRole("dialog"));
  await dialog.waitFor();
  await page.waitForTimeout(600);
  const words = (await dialog.innerText()).replace(/\s+/g, " ");
  if (shot) await web.shot(page, shot);
  const sent = page.waitForRequest((r) => r.url().includes("/history/remove"));
  await dialog.getByRole("button", { name: "Remove", exact: true }).click();
  const request = await sent;
  const status = (await request.response()).status();
  const names = new Map(web.data.films.map((f) => [f.id, f.title]));
  await dialog.waitFor({ state: "hidden" });
  await page.locator("[data-sonner-toast]").first().waitFor({ state: "hidden", timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(6000);
  return { words, status, targets: request.postDataJSON().targets.map((t) => names.get(t.content_id)) };
}

async function start(web, page) {
  await web.open(page, "/catalog?source=history");
  await button(page, "Select").click();
  await page.waitForTimeout(300);
}

async function far(web, page, size, user) {
  const films = web.data.films;
  const pick = (...n) => n.map((i) => films[i - 1]);
  await start(web, page);

  // Only titles from far down the list.
  const low = pick(200, 203);
  for (const film of low) await tick(page, film.title);
  await top(page);
  const enabled = await button(page, "Remove Selected").isEnabled();
  web.expect(`${size}: with two titles from the fourth page ticked, Remove Selected can be pressed`, enabled, await selectedBar(page).innerText());
  await web.shot(page, "1-two-far-down");
  await button(page, "Clear").click();

  // Titles from the first, second and fourth page.
  const chosen = pick(2, 4, 63, 66, 200, 203);
  for (const film of chosen) await tick(page, film.title);
  await page.waitForTimeout(800);
  await web.shot(page, "2-ticked-far-down");
  await top(page);
  const bar = await selectedBar(page).innerText();
  const done = await remove(web, page, "3-dialog");
  web.note(`${size}: the bar said "${bar}", the dialog said "${done.words}"`);
  web.expect(`${size}: the request names all six titles`, done.targets.length === 6, `${done.status}, ${done.targets.length} sent: ${done.targets.join(", ")}`);
  const after = left(web, user, chosen);
  web.expect(`${size}: none of the six is left in the history`, after.ticked.length === 0, `${after.total} titles left; still there: ${after.ticked.join(", ") || "none"}`);
  await web.open(page, "/catalog?source=history");
  await bringUp(page, films[198].title);
  await web.shot(page, "4-fourth-page-after");
}

/** Brings the title's card to the upper part of the window. */
async function bringUp(page, title) {
  const card = page.locator("main").getByRole("link", { name: title, exact: true }).first();
  for (let i = 0; i < 200; i++) {
    if (await card.isVisible().catch(() => false)) break;
    await page.evaluate(() => window.scrollBy(0, innerHeight * 0.6));
    await page.waitForTimeout(150);
  }
  for (let i = 0; i < 3; i++) {
    await card.evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().top - 110));
    await page.waitForTimeout(600);
  }
  await page.waitForTimeout(1200);
}

async function near(web, page) {
  const films = web.data.films;
  const chosen = [2, 4, 63, 66].map((i) => films[i - 1]);
  await start(web, page);
  for (const film of chosen) await tick(page, film.title);
  await bottom(page, films[films.length - 2].title);
  const box = await button(page, "Remove Selected").boundingBox();
  web.note(`desktop, first and second page: at the end of the list the Remove Selected button is ${box && box.y + box.height > 0 ? "on screen" : "scrolled off the top"}, ${(await button(page, "Remove Selected").isEnabled()) ? "enabled" : "disabled"}`);
  await top(page);
  const done = await remove(web, page);
  web.expect("desktop: four titles from the first and second page are all removed after scrolling to the end and back", done.targets.length === 4 && left(web, "sasha", chosen).ticked.length === 0, `${done.status}, ${done.targets.length} sent, ${left(web, "sasha", chosen).total} titles left`);
  await web.shot(page, "5-near-after");
  // One title on its own.
  await start(web, page);
  await tick(page, films[9].title);
  const one = await remove(web, page);
  web.expect("desktop: one title on its own is removed", one.targets.length === 1 && left(web, "sasha", [films[9]]).ticked.length === 0, `${left(web, "sasha", []).total} titles left; dialog: ${one.words}`);
  // Select Loaded, with one title from the fourth page already ticked.
  await start(web, page);
  await tick(page, films[202].title);
  await top(page);
  await button(page, "Select Loaded").click();
  const all = await selectedBar(page).innerText();
  await button(page, "Remove Selected").click();
  const dialog = page.getByRole("alertdialog").or(page.getByRole("dialog"));
  const words = (await dialog.innerText()).match(/\d+ selected items?/)?.[0];
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await button(page, "Clear").click();
  web.note(`desktop: one title ticked on the fourth page, then Select Loaded at the top: the bar says "${all}", the dialog "${words}"; after Clear the bar says "${await selectedBar(page).innerText()}"`);
}

export default async (web) => {
  await Promise.all([
    web.session({ name: "far", size: "desktop", user: "casey" }, (page) => far(web, page, "desktop", "casey")),
    web.session({ name: "far", size: "phone", user: "robin" }, (page) => far(web, page, "phone", "robin")),
    web.session({ name: "near", size: "desktop", user: "sasha" }, (page) => near(web, page)),
  ]);
};
