// Reads one book in its EPUB and its PDF, and looks at where each opens.
const TITLE = "The Glass Causeway";
const button = (page, name) => page.getByRole("button", { name, exact: true });

export default async (web) => {
  const { files } = web.data;

  /** The place the server holds: format, percent and exact location. */
  function saved(user) {
    const profile = Object.values(web.accounts[user].profiles)[0];
    const [row] = web.psql(`SELECT f.container, round((p.progress * 100)::numeric, 1), p.location FROM ebook_reader_progress p JOIN media_files f ON f.id = p.file_id WHERE p.profile_id = '${profile}'`);
    return row ? { format: row[0], percent: Number(row[1]), location: row[2], text: `${row[0].toUpperCase()} at ${row[1]}%` } : { text: "none" };
  }

  /** What the reader shows: format, percent and the chapters on the left and right half of the page. */
  async function shown(page) {
    const area = await page.locator("foliate-view").boundingBox();
    const points = [0.25, 0.75].map((part) => ({ x: area.x + area.width * part, y: area.y + area.height / 2 }));
    const chapters = new Set();
    for (const point of points)
      for (const frame of page.frames()) {
        if (frame === page.mainFrame()) continue;
        const found = await frame.evaluate((at) => {
          const r = window.frameElement.getBoundingClientRect();
          return r.left <= at.x && r.right >= at.x && r.top <= at.y && r.bottom >= at.y ? document.documentElement.textContent.match(/Chapter \d+/)?.[0] : null;
        }, point).catch(() => null);
        if (found) chapters.add(found);
      }
    const format = (await page.locator("header .text-xs").first().innerText()).trim();
    const percent = Number(await page.getByRole("slider", { name: "Reading progress" }).inputValue());
    const chapter = [...chapters].join(" and ") || "no chapter found";
    return { format, percent, chapter, text: `${format}, ${percent}%, ${chapter}` };
  }

  const loaded = async (page) => {
    await page.locator("foliate-view iframe").first().waitFor({ state: "attached", timeout: 30000 });
    await page.waitForTimeout(3000); // longer than the 0.8 s the reader waits before it saves
  };
  const choose = async (page, format) => {
    await page.getByLabel("Reader file").selectOption(files[format]);
    await loaded(page);
  };
  const scrub = async (page, percent) => {
    await page.getByRole("slider", { name: "Reading progress" }).fill(String(percent));
    await page.waitForTimeout(2500);
  };
  const open = async (page, format) => {
    await web.openReader(page, TITLE, { fileId: files[format], panel: false });
    await page.waitForTimeout(1000);
  };
  const resume = async (page) => {
    await page.getByRole("link", { name: "Back", exact: true }).click();
    await page.waitForURL(/\/item\//);
    await page.mouse.move(page.viewportSize().width / 2, 5); // off the sidebar, which opens under the pointer
    await web.settle(page);
    await page.getByRole("link", { name: "Continue", exact: true }).click();
    await loaded(page);
    await button(page, "Close reader panel").click();
    await page.waitForTimeout(1500);
  };
  const near = (a, b) => Math.abs(a - b) <= 10;

  // EPUB at 40%, on to the PDF, one page turned, and back.
  const epubToPdf = async (page) => {
    await open(page, "epub");
    await scrub(page, 40);
    const place = saved("casey");
    web.note(`EPUB to PDF: reading the EPUB leaves the place at ${place.text}`);
    await web.shot(page, "a1-epub-at-40");
    await choose(page, "pdf");
    let now = await shown(page);
    web.expect("EPUB to PDF: the PDF opens near the same place", near(now.percent, 40), now.text);
    web.note(`EPUB to PDF: before a page is turned the saved place is ${saved("casey").text}`);
    await web.shot(page, "a2-pdf-opened");
    await button(page, "Next page").click();
    await page.waitForTimeout(2500);
    now = await shown(page);
    web.note(`EPUB to PDF: after one page turn the PDF shows ${now.text}, saved ${saved("casey").text}`);
    const turned = now.percent;
    await choose(page, "epub");
    now = await shown(page);
    web.expect("EPUB to PDF: back in the EPUB, reading goes on from there", near(now.percent, turned) && now.percent > 30, now.text);
    web.note(`EPUB to PDF: the saved place is then ${saved("casey").text}`);
    await web.shot(page, "a3-back-in-epub");
  };

  // PDF at 40%, a look at the EPUB without turning a page, and back.
  const pdfToEpub = async (page) => {
    await open(page, "pdf");
    await scrub(page, 40);
    const place = saved("sasha");
    web.note(`PDF to EPUB: reading the PDF leaves the place at ${place.text}, ${(await shown(page)).text}`);
    await web.shot(page, "b1-pdf-at-40");
    await choose(page, "epub");
    let now = await shown(page);
    web.expect("PDF to EPUB: the EPUB opens near the same place", near(now.percent, 40), now.text);
    let kept = saved("sasha");
    web.expect("PDF to EPUB: only looking at the EPUB keeps the saved place", kept.format === "pdf" && kept.location === place.location, kept.text);
    await web.shot(page, "b2-epub-opened");
    await choose(page, "pdf");
    now = await shown(page);
    kept = saved("sasha");
    web.expect("PDF to EPUB: back in the PDF, the place is still there", near(now.percent, 40), `${now.text}; saved ${kept.text}`);
    await web.shot(page, "b3-back-in-pdf");
  };

  // The place is in the PDF; the book is then opened from its Continue Reading card in the library.
  const home = async (user, size) => {
    let place;
    await web.session({ name: "home-place", size: "desktop", user }, async (page) => {
      await open(page, "pdf");
      await scrub(page, 40);
      place = saved(user);
    });
    await web.session({ name: "home", size, user }, async (page) => {
      await web.open(page, `/library/${web.library("Ebooks")}`);
      const card = page.getByRole("link", { name: `Read ${TITLE}` }).first();
      await card.scrollIntoViewIfNeeded();
      const href = await card.getAttribute("href");
      await web.shot(page, "c1-continue-reading");
      await card.click({ force: true });
      await loaded(page);
      const close = button(page, "Close reader panel");
      if (await close.isVisible()) await close.click();
      await page.waitForTimeout(1500);
      const now = await shown(page);
      web.expect(`Continue Reading card, ${size}: the book opens in the PDF at its place`, now.format === "PDF" && near(now.percent, 40), `${now.text}; the card links to ${href.replace(/\/ebook\/[^?]+/, "/ebook/…")}`);
      const kept = saved(user);
      web.expect(`Continue Reading card, ${size}: opening it keeps the saved place`, kept.format === "pdf" && kept.location === place.location, kept.text);
      await web.shot(page, "c2-opened-from-card");
    });
  };

  // Scrolled flow: EPUB at 40%, the PDF opened and left alone, then Continue.
  const scrolled = async (page) => {
    await web.openReader(page, TITLE, { fileId: files.epub });
    await button(page, "Reader settings").click();
    await page.getByLabel("Flow", { exact: true }).selectOption("scrolled");
    await page.waitForTimeout(1500);
    await button(page, "Close reader panel").click();
    await scrub(page, 40);
    const place = saved("toni");
    const at = await shown(page);
    web.note(`Scrolled: the EPUB's place is ${place.text}, ${at.text}`);
    await web.shot(page, "d1-epub-at-40");
    await choose(page, "pdf");
    await page.waitForTimeout(2000);
    let now = await shown(page);
    web.expect("Scrolled: the PDF opens near the same place", near(now.percent, 40), now.text);
    await web.shot(page, "d2-pdf-opened");
    const kept = saved("toni");
    web.expect("Scrolled: opening the PDF without moving keeps the EPUB's place", kept.format === "epub" && kept.location === place.location, kept.text);
    await resume(page);
    now = await shown(page);
    web.expect("Scrolled: Continue opens the EPUB at its exact place", now.format === "EPUB" && now.chapter === at.chapter && Math.abs(now.percent - at.percent) <= 1, now.text);
    await web.shot(page, "d3-continue");
  };

  // Unchanged: one format closed and opened again.
  const same = async (page, format) => {
    await open(page, format);
    await scrub(page, 60);
    const at = await shown(page);
    await resume(page);
    const now = await shown(page);
    web.expect(`Unchanged: the ${format.toUpperCase()} reopens where it was left`, now.text === at.text, `${at.text}, then ${now.text}`);
    if (format === "epub") await web.shot(page, "e1-epub-reopened");
  };

  await Promise.all([
    web.session({ name: "epub-to-pdf", user: "casey" }, epubToPdf),
    web.session({ name: "pdf-to-epub", user: "sasha" }, pdfToEpub),
    web.session({ name: "scrolled", user: "toni" }, scrolled),
  ]);
  await Promise.all([
    home("robin", "desktop"),
    home("wren", "phone"),
    web.session({ name: "same", user: "lee" }, async (page) => {
      await same(page, "epub");
      await same(page, "pdf");
    }),
  ]);
};
