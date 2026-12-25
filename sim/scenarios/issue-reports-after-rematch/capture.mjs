// Casey reports a wrongly matched film, the administrator answers and corrects the match, and Casey opens the report again.
const SIZES = ["desktop", "phone"];
const OTHER = "Amber Harbour";

export default async (web) => {
  const { film, wrong, right, words, reply } = web.data;

  /** Reports a title from its own page, as a viewer does. */
  const report = async (page, open, text) => {
    await open();
    await page.getByRole("button", { name: "More actions" }).first().click();
    await page.getByText(/^Report an issue$/i).first().click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: "Details or artwork" }).click();
    await dialog.locator("textarea").fill(text);
    const sent = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/v2/issues"));
    await dialog.getByRole("button", { name: /^Report issue$/i }).click();
    const response = await sent;
    if (!response.ok()) throw new Error(`the report answered ${response.status()}`);
    return (await response.json()).id;
  };

  let mine, other;
  await web.session({ name: "report", user: "casey" }, async (page) => {
    mine = await report(page, () => web.open(page, `/item/${wrong}`), words);
    other = await report(page, () => web.openItem(page, OTHER), "The poster belongs to another film.");
  });

  if (!mine || !other) throw new Error("the reports were not made");

  const look = async (step) => {
    for (const size of SIZES)
      await web.session({ name: step, size, user: "casey" }, async (page) => {
        await web.open(page, "/issues");
        web.note(`${size}, ${step}: the list reads ${JSON.stringify((await page.locator("main ul li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ")))}`);
        await web.shot(page, `${step}-list`);
        await web.open(page, `/issues/${mine}`);
        const text = await page.locator("main").innerText();
        await web.shot(page, `${step}-report`);
        const link = await page.locator("main h1 a").getAttribute("href", { timeout: 1000 }).catch(() => null);
        web.note(`${size}, ${step}: the report shows its words ${text.includes(words)}, the reply ${text.includes(reply)}, a link to ${link}`);
        if (step === "2-corrected") {
          web.expect(`${size}: Casey still sees the report's words and the reply`, text.includes(words) && text.includes(reply));
          web.expect(`${size}: the report links to the corrected film`, Boolean(link?.includes(right)), String(link));
          if (link) {
            await page.locator("main h1 a").click();
            await web.settle(page);
            await web.shot(page, `${step}-link`);
          }
        }
        await web.open(page, `/issues/${other}`);
        web.expect(`${size}, ${step}: a report on another film is unchanged`, (await page.locator("main").innerText()).includes("The poster belongs to another film."));
        if (step === "2-corrected") await web.shot(page, `${step}-other-report`);
      });
  };

  await web.session({ name: "reply", user: "admin" }, async (page) => {
    const [[issue]] = web.psql(`SELECT issue_id FROM media_issue_reports WHERE id::text = '${mine}'`);
    await web.open(page, `/admin/issues`);
    await web.shot(page, "admin-queue-1-reported");
    await page.getByText(words).first().click().catch(() => {});
    await web.settle(page);
    web.note(`the administrator opens the issue (${issue ? "found" : "missing"})`);
    const box = page.getByPlaceholder("Reporters are notified of your reply");
    await box.fill(reply);
    await web.shot(page, "admin-reply-form");
    const sent = page.waitForResponse((r) => r.request().method() === "POST" && r.url().includes("/replies"));
    await page.getByRole("button", { name: "Send reply" }).click();
    web.note(`the administrator's reply answered ${(await sent).status()}`);
  });
  await look("1-reported");

  await web.session({ name: "match", user: "admin" }, async (page) => {
    await web.open(page, `/item/${wrong}`);
    await page.getByRole("button", { name: "More actions" }).first().click();
    await page.getByText("Manage", { exact: true }).last().click();
    await page.getByText(/^Match Item$/i).last().click();
    const dialog = page.getByRole("dialog");
    await dialog.locator("#match-year").fill("2014");
    await dialog.getByRole("button", { name: "Search", exact: true }).click();
    await dialog.getByTestId("match-candidate").first().click();
    await page.waitForTimeout(500);
    await web.shot(page, "admin-match-item");
    const applied = page.waitForResponse((r) => r.url().includes("/match/apply"), { timeout: 60000 });
    await dialog.getByTestId("apply-match").click();
    const response = await applied;
    web.note(`Match Item with the 2014 film answered ${response.status()}: ${JSON.stringify(await response.json().catch(() => null))}`);
    await web.settle(page);
    await web.shot(page, "admin-after-match");
  });
  web.note(`films titled ${film}: ${JSON.stringify(web.psql(`SELECT content_id, year FROM media_items WHERE title = '${film}'`))}; the issue points at ${JSON.stringify(web.psql(`SELECT target_content_id FROM media_issues ORDER BY created_at`))}`);
  await look("2-corrected");
};
