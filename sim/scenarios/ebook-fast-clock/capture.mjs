// Reads an EPUB in a browser whose clock is ahead of the server, leaves and reopens it.
const TITLE = "The Glass Causeway";
const PAGES = 8;
const button = (page, name) => page.getByRole("button", { name, exact: true });

export default async (web) => {
  const row = (user) => {
    const profile = Object.values(web.accounts[user].profiles)[0];
    const [found] = web.psql(`SELECT round((progress * 100)::numeric, 1), location, round(extract(epoch FROM updated_at - now())::numeric) FROM ebook_reader_progress WHERE profile_id = '${profile}'`);
    return found ? { percent: Number(found[0]), location: found[1], ahead: Number(found[2]) } : null;
  };

  /** Percent and the chapter at the top left of the page. */
  async function shown(page) {
    const area = await page.locator("foliate-view").boundingBox();
    const at = { x: area.x + area.width * 0.25, y: area.y + area.height / 2 };
    let chapter = "no chapter found";
    for (const frame of page.frames()) {
      if (frame === page.mainFrame()) continue;
      const found = await frame.evaluate((p) => {
        const r = window.frameElement.getBoundingClientRect();
        return r.left <= p.x && r.right >= p.x && r.top <= p.y && r.bottom >= p.y ? document.documentElement.textContent.match(/Chapter \d+/)?.[0] : null;
      }, at).catch(() => null);
      if (found) chapter = found;
    }
    return `${await page.getByRole("slider", { name: "Reading progress" }).inputValue()}%, ${chapter}`;
  }

  /** Sets the browser's clock ahead; it keeps running from there. */
  async function setClock(page, seconds) {
    if (seconds) await page.context().clock.install({ time: Date.now() + seconds * 1000 });
  }
  const offset = async (page) => Math.round((await page.evaluate(() => Date.now()) - Date.now()) / 1000);

  async function openBook(page) {
    const link = page.getByRole("link", { name: /^(Read|Continue)$/ }).first();
    const label = (await link.innerText()).trim();
    await link.click();
    await page.locator("foliate-view iframe").first().waitFor({ state: "attached", timeout: 30000 });
    // The panel covers the text on a phone. Beside the text, closing it lays the pages out again, so it stays.
    if (page.sim.size === "phone") await button(page, "Close reader panel").click();
    await page.waitForTimeout(3000);
    return label;
  }

  async function read(page) {
    for (let i = 0; i < PAGES; i++) {
      await button(page, "Next page").click();
      await page.waitForTimeout(1500); // longer than the 0.8 s the reader waits before it saves
    }
  }

  async function leave(page) {
    await page.getByRole("link", { name: "Back", exact: true }).click();
    await page.waitForURL(/\/item\//);
    await page.mouse.move(page.viewportSize().width / 2, 5); // off the sidebar, which opens under the pointer
    await web.settle(page);
  }

  async function run(page, { clock, size, seconds, name, kept }) {
    const user = `${clock}-${size}`;
    const saves = [];
    page.on("response", async (r) => {
      if (r.request().method() !== "PUT" || !/\/ebooks\/[^/]+\/progress$/.test(new URL(r.url()).pathname)) return;
      const save = { status: r.status() };
      saves.push(save);
      if (r.status() >= 400) save.text = await r.text().catch(() => "");
    });
    const say = () => Object.entries(saves.reduce((n, s) => ({ ...n, [s.status]: (n[s.status] ?? 0) + 1 }), {})).map(([s, n]) => `${n} answered ${s}`).join(", ") || "none";

    await setClock(page, seconds);
    await web.openItem(page, TITLE);
    await openBook(page);
    await read(page);
    const at = await shown(page);
    web.note(`${name}, ${size}: the browser's clock is ${await offset(page)} s ahead; after ${PAGES} page turns the reader shows ${at}`);
    const reading = saves.slice();
    web.expect(`${name}, ${size}: ${kept ? "every save is accepted" : "every save is refused"}`, reading.length >= PAGES && reading.every((s) => (kept ? s.status === 200 : s.status >= 400)), say());
    const refused = reading.find((s) => s.text);
    if (refused) {
      const problem = JSON.parse(refused.text);
      web.note(`${name}, ${size}: the refusal says ${JSON.stringify(problem.errors ?? problem.detail)}`);
    }
    const saved = row(user);
    web.note(`${name}, ${size}: the server holds ${saved ? `${saved.percent}%` : "no place"}`);
    if (clock === "fast") await web.shot(page, "1-last-page-read");
    await leave(page);
    if (clock === "fast") await web.shot(page, "2-book-page");
    const label = await openBook(page);
    const again = await shown(page);
    web.expect(`${name}, ${size}: the book reopens ${kept ? "where it was left" : "at the start, its place not kept"}`, kept ? again === at : again !== at, `button "${label}"; left at ${at}, reopened at ${again}`);
    await web.shot(page, { fast: "3-reopened", far: "4-five-minutes-reopened", right: "5-right-clock-reopened" }[clock]);
    if (clock === "right" && size === "desktop") {
      await button(page, "Close reader panel").click();
      await page.waitForTimeout(2000);
      web.note(`${name}, ${size}: closing the side panel then shows ${await shown(page)}`);
    }
  }

  // The fast case is what changes; "kept" is what should happen with the fix.
  const cases = [
    { clock: "fast", seconds: 30, name: "30 s ahead", kept: true },
    { clock: "far", seconds: 300, name: "5 min ahead", kept: false },
    { clock: "right", seconds: 0, name: "Right clock", kept: true },
  ];
  for (const one of cases)
    await Promise.all(["desktop", "phone"].map((size) => web.session({ name: one.clock, size, user: `${one.clock}-${size}` }, (page) => run(page, { ...one, size }))));

  // Clearing the book's history while its saved time is still ahead of the server. The web
  // History page lists no books, so this asks the API and looks at Continue Reading.
  await web.session({ name: "history", user: "history" }, async (page) => {
    await setClock(page, 90);
    await web.openItem(page, TITLE);
    await openBook(page);
    await read(page);
    await leave(page);
    if (!row("history")) return web.note("Clearing history, 90 s ahead: nothing was saved, so there is nothing to clear");
    const cards = async () => {
      await web.open(page, `/library/${web.library("Ebooks")}`);
      return page.getByRole("link", { name: `Read ${TITLE}` }).count();
    };
    const listed = await cards();
    const account = web.accounts.history;
    const call = (path, body, headers) => fetch(web.silo + path, { method: "POST", headers: { "Content-Type": "application/json", "X-Silo-Device-Id": account.device, "X-Silo-Device-Name": "sim", ...headers }, body: JSON.stringify(body) });
    const { access_token } = await (await call("/api/v2/auth/login", { username: "history", password: account.password })).json();
    const { ahead } = row("history");
    const { status } = await call("/api/v2/history/remove", { targets: [{ content_id: web.items[TITLE], scope: "item" }] }, { Authorization: `Bearer ${access_token}`, "X-Profile-Id": Object.values(account.profiles)[0] });
    const after = await cards();
    web.expect("Clearing history, 90 s ahead: the book leaves Continue Reading", status === 204 && ahead > 0 && listed > 0 && after === 0, `answered ${status} with the saved time still ${ahead} s ahead; cards ${listed}, then ${after}`);
  });
};
