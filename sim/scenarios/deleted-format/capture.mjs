// Reads a book in its EPUB, deletes that file, and looks at the book again.
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
const TITLE = "The Glass Causeway";
const here = path.dirname(fileURLToPath(import.meta.url));

export default async (web) => {
  const { files, other } = web.data;

  /** The place the server holds for a book. */
  function saved(user, title = TITLE) {
    const profile = Object.values(web.accounts[user].profiles)[0];
    const [row] = web.psql(`SELECT f.container, round((p.progress * 100)::numeric, 1), p.location, p.updated_at FROM ebook_reader_progress p JOIN media_files f ON f.id = p.file_id WHERE p.profile_id = '${profile}' AND p.content_id = '${web.items[title]}'`);
    return row ? { format: row[0], percent: Number(row[1]), location: row[2], at: row[3], text: `${row[0].toUpperCase()} at ${row[1]}%` } : { text: "none" };
  }
  const read = async (page, title, fileId, percent) => {
    await web.openReader(page, title, { fileId, panel: false });
    await page.waitForTimeout(1000);
    await page.getByRole("slider", { name: "Reading progress" }).fill(String(percent));
    await page.waitForTimeout(2500);
  };
  const bookPage = async (user, size, name) => {
    let action;
    await web.session({ name, size, user }, async (page) => {
      await web.openItem(page, TITLE);
      for (const label of ["Continue", "Read"])
        if (!action && (await page.getByRole("link", { name: label, exact: true }).first().isVisible().catch(() => false))) action = label;
      await web.shot(page, name);
    });
    return action;
  };

  const readers = { casey: "desktop", wren: "phone" };
  const finished = { lee: "desktop", robin: "phone" };
  const before = {};
  for (const user of [...Object.keys(readers), ...Object.keys(finished)])
    await web.session({ name: `read-${user}`, user }, async (page) => {
      await read(page, TITLE, files.epub, readers[user] ? 40 : 100);
      before[user] = saved(user);
      web.note(`${user}: reading the EPUB leaves the place at ${before[user].text}`);
      if (user === "casey") {
        await read(page, other, undefined, 60);
        before.other = saved(user, other);
      }
    });
  for (const [user, size] of Object.entries(readers)) web.note(`${size}: before the deletion the book page offers ${await bookPage(user, size, "1-book-page-both-formats")}`);
  for (const [user, size] of Object.entries(finished)) await bookPage(user, size, "4-finished-both-formats");

  console.log(execFileSync("python3", [path.join(here, "delete_epub.py")], { encoding: "utf8" }));

  for (const [user, size] of Object.entries(readers)) {
    const now = saved(user);
    web.expect(`${size}: the place survives`, now.format === "pdf" && now.percent === before[user].percent && now.at === before[user].at, now.text);
    const action = await bookPage(user, size, "2-book-page-epub-deleted");
    web.expect(`${size}: the book page offers Continue`, action === "Continue", action);
    await web.session({ name: `reopen-${user}`, size, user }, async (page) => {
      await web.openItem(page, TITLE);
      await page.getByRole("link", { name: action, exact: true }).first().click();
      await page.locator("foliate-view iframe").first().waitFor({ state: "attached", timeout: 30000 });
      await page.waitForTimeout(3000);
      const close = page.getByRole("button", { name: "Close reader panel", exact: true });
      if (await close.isVisible()) await close.click();
      await page.waitForTimeout(1500);
      const percent = Number(await page.getByRole("slider", { name: "Reading progress" }).inputValue());
      web.expect(`${size}: the PDF opens near the same place`, Math.abs(percent - before[user].percent) <= 10, `${percent}%`);
      await web.shot(page, "3-reopened");
    });
  }
  for (const [user, size] of Object.entries(finished)) {
    const now = saved(user);
    web.expect(`${size}: a finished book stays finished`, now.percent === before[user].percent && now.at === before[user].at, now.text);
    await bookPage(user, size, "5-finished-epub-deleted");
  }
  const kept = saved("casey", other);
  web.expect("Unchanged: the place in another book", kept.location === before.other.location && kept.at === before.other.at && kept.text !== "none", kept.text);
};
