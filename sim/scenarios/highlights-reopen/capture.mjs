// Highlights a passage in two chapters of an EPUB, closes the book, opens it again
// and looks at what is drawn on the page.
const TITLE = "The Glass Causeway";
const CHAPTERS = [1, 5];

const button = (page, name) => page.getByRole("button", { name, exact: true });
const phone = (page) => page.sim.size === "phone";

/** The frame that holds a chapter's text. */
async function frameOf(page, chapter) {
  for (let i = 0; i < 40; i++) {
    for (const frame of page.frames())
      if (frame !== page.mainFrame() && (await frame.evaluate(() => document.querySelector("h1")?.textContent).catch(() => "")) === `Chapter ${chapter}`) return frame;
    await page.waitForTimeout(250);
  }
  throw new Error(`Chapter ${chapter} is not loaded`);
}

/** Highlights drawn over a chapter, and how many of them are on screen. */
async function drawn(page, chapter) {
  const frame = await frameOf(page, chapter);
  return frame.evaluate(() => {
    const marks = [...window.frameElement.parentElement.querySelectorAll("svg > g")];
    const { innerWidth: w, innerHeight: h } = window.top;
    return { marks: marks.length, visible: marks.map((m) => m.getBoundingClientRect()).filter((r) => r.width > 0 && r.right > 0 && r.left < w && r.bottom > 0 && r.top < h).length };
  });
}

async function openTab(page, name) {
  if (await button(page, "Open reader panel").isVisible()) await button(page, "Open reader panel").click();
  await button(page, name).click();
}

/** Goes to a chapter from the Contents panel, which on a phone is closed again. */
async function goChapter(page, chapter) {
  await openTab(page, "Table of contents");
  await button(page, `Chapter ${chapter}`).click();
  if (phone(page)) await button(page, "Close reader panel").click();
  await page.waitForTimeout(2000);
}

/** Drags over the first words of a paragraph, as a reader would, and returns them. */
async function select(page, chapter, paragraph = 0, words = 24) {
  const frame = await frameOf(page, chapter);
  const [from, to] = await frame.evaluate(([n, count]) => {
    const text = document.querySelectorAll("p")[n].firstChild;
    const end = text.data.split(" ").slice(0, count).join(" ").length;
    const at = (a, b) => {
      const range = document.createRange();
      range.setStart(text, a);
      range.setEnd(text, b);
      return range.getBoundingClientRect();
    };
    const outer = window.frameElement.getBoundingClientRect();
    const first = at(0, 1), last = at(end - 1, end);
    return [{ x: outer.left + first.left + 1, y: outer.top + first.top + first.height / 2 }, { x: outer.left + last.right - 1, y: outer.top + last.top + last.height / 2 }];
  }, [paragraph, words]);
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 12 });
  await page.mouse.up();
  await page.waitForTimeout(500);
  return frame.evaluate(() => document.getSelection().toString());
}

async function highlight(page, chapter, paragraph, words) {
  const text = await select(page, chapter, paragraph, words);
  await button(page, "Highlight selection").click();
  await page.waitForTimeout(1500);
  await page.mouse.move(0, 0);
  return text;
}

async function read(web, page, size) {
  const say = (state) => `${state.marks} drawn, ${state.visible} on screen`;
  await web.openItem(page, TITLE);
  await page.getByRole("link", { name: "Read", exact: true }).click();
  await page.locator("foliate-view").waitFor({ state: "attached", timeout: 30000 });
  if (phone(page)) await button(page, "Close reader panel").click();
  await page.waitForTimeout(2500);

  for (const chapter of CHAPTERS) {
    await goChapter(page, chapter);
    const text = await highlight(page, chapter);
    const state = await drawn(page, chapter);
    web.expect(`${size}: a new highlight in chapter ${chapter} is drawn at once`, state.visible === 1, `${say(state)}; ${text.split(/\s+/).length} words`);
  }
  await openTab(page, "Annotations and bookmarks");
  await page.waitForTimeout(500);
  if (!phone(page)) await web.shot(page, "1-just-highlighted");
  else {
    await button(page, "Close reader panel").click();
    await page.waitForTimeout(500);
    await web.shot(page, "1-just-highlighted");
  }

  await goChapter(page, 1);
  let state = await drawn(page, 1);
  web.expect(`${size}: the chapter 1 highlight is still drawn after going to chapter 5 and back`, state.visible === 1, say(state));
  await goChapter(page, 5);

  await page.getByRole("link", { name: "Back", exact: true }).click();
  await page.waitForURL(/\/item\//);
  await page.mouse.move(page.viewportSize().width / 2, 5); // off the sidebar, which opens under the pointer
  await web.settle(page);
  await page.getByRole("link", { name: "Continue", exact: true }).click();
  await page.locator("foliate-view").waitFor({ state: "attached", timeout: 30000 });
  if (phone(page)) await button(page, "Close reader panel").click();
  await page.waitForTimeout(3000);

  await openTab(page, "Annotations and bookmarks");
  await page.waitForTimeout(500);
  const listed = await page.locator("aside button[aria-label='Delete annotation']").count();
  web.expect(`${size}: Notes lists both highlights after reopening`, listed === 2, String(listed));
  if (phone(page)) {
    await web.shot(page, "2-notes-after-reopen");
    await button(page, "Close reader panel").click();
    await page.waitForTimeout(700);
  }
  state = await drawn(page, 5);
  web.expect(`${size}: the chapter 5 highlight is drawn after reopening`, state.visible === 1, say(state));
  await web.shot(page, "3-reopened-chapter-5");

  await goChapter(page, 1);
  state = await drawn(page, 1);
  web.expect(`${size}: the chapter 1 highlight is drawn after reopening`, state.visible === 1, say(state));
  if (!phone(page)) await openTab(page, "Annotations and bookmarks");
  await page.waitForTimeout(700);
  await web.shot(page, "4-reopened-chapter-1");

  // What must not change: a highlight made now shows at once, and deleting it takes it off the page.
  const kept = (await drawn(page, 1)).marks;
  await highlight(page, 1, 1, 8);
  state = await drawn(page, 1);
  web.expect(`${size}: a third highlight, made after reopening, is drawn`, state.marks === kept + 1, say(state));
  await openTab(page, "Annotations and bookmarks");
  await button(page, "Delete annotation").first().click(); // newest first
  await page.waitForTimeout(1200);
  if (phone(page)) await button(page, "Close reader panel").click();
  state = await drawn(page, 1);
  web.expect(`${size}: deleting it in Notes takes it off the page at once`, state.marks === kept, say(state));
  await goChapter(page, 5);
  await goChapter(page, 1);
  state = await drawn(page, 1);
  web.expect(`${size}: it stays gone after changing chapter and back`, state.marks <= 1, say(state));

  if (!phone(page)) {
    // The book's PDF gets the same highlights, though they were made in the EPUB.
    await web.openReader(page, TITLE, { fileId: web.data.pdf });
    const marks = await page.locator("foliate-view svg > g").count();
    web.note(`${size}: ${marks} highlights are drawn on the first page of the same book's PDF`);
    await web.shot(page, "5-pdf");
  }
}

export default async (web) => {
  await Promise.all([
    web.session({ name: "highlights", size: "desktop", user: "casey" }, (page) => read(web, page, "desktop")),
    web.session({ name: "highlights", size: "phone", user: "robin" }, (page) => read(web, page, "phone")),
  ]);
};
