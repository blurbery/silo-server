// The film's resume point on Home, on its page and in the webhook log, around a five-second play on Jellyfin.
const SIZES = ["desktop", "phone"];

export default async (web) => {
  const { item, title, connection, webhook, payload } = web.data;

  const stop = async (seconds, completed) => {
    const response = await fetch(new URL(webhook, web.silo), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...payload,
        timestamp: new Date().toISOString().replace("Z", "0000Z"),
        playback: { ...payload.playback, position_ticks: seconds * 1e7, played_to_completion: completed },
      }),
    });
    const [log] = web.psql(`SELECT outcome, summary FROM webhook_sync_event_logs WHERE connection_id = '${connection}' ORDER BY id DESC LIMIT 1`);
    const [now] = web.psql(`SELECT position_seconds, completed FROM user_watch_progress WHERE media_item_id = '${item}'`);
    const [[plays]] = web.psql(`SELECT count(*) FROM user_watch_history WHERE media_item_id = '${item}'`);
    web.note(`Jellyfin PlaybackStop at ${seconds}s${completed ? ", played to completion" : ""}: HTTP ${response.status}; delivery "${log?.join(": ")}"; saved position ${now?.[0]}s, completed ${now?.[1]}; ${plays} history entries`);
    return { position: Number(now?.[0]), completed: now?.[1] === "t", plays: Number(plays) };
  };

  const look = (step) =>
    Promise.all(
      SIZES.map((size) =>
        web.session({ name: step, size, user: "casey" }, async (page) => {
          await web.open(page, "/");
          const card = page.locator("main a[href*='/item/'], main [data-testid]").filter({ hasText: title }).first();
          web.note(`${size}, ${step}: Home ${(await card.count()) ? "lists the film" : "does not list the film"}`);
          await web.shot(page, `${step}-home`);
          await web.openItem(page, title);
          const buttons = await page.getByRole("button", { name: /resume|play|start/i }).allInnerTexts();
          web.note(`${size}, ${step}: buttons on the film's page: ${JSON.stringify(buttons)}`);
          await web.shot(page, `${step}-page`);
        }),
      ),
    );

  const log = (step) =>
    Promise.all(
      SIZES.map((size) =>
        web.session({ name: `log-${step}`, size, user: "casey" }, async (page) => {
          await web.open(page, "/settings/webhook-sync");
          const heading = page.getByText("Recent deliveries", { exact: true }).first();
          await heading.waitFor({ timeout: 15000 });
          await heading.evaluate((element) => element.scrollIntoView({ block: "start" }));
          await page.evaluate(() => window.scrollBy(0, -90));
          await page.waitForTimeout(800);
          web.note(`${size}, ${step}: deliveries shown: ${JSON.stringify(await page.locator("table tbody tr").allInnerTexts())}`);
          await web.shot(page, `${step}-log`);
        }),
      ),
    );

  await look("1-hour");
  const short = await stop(5, false);
  web.expect("a five-second play keeps the resume point at an hour", short.position === 3600, `${short.position}s`);
  await look("2-short");
  await log("2-short");
  const done = await stop(5990, true);
  web.expect("a finished play marks the film watched", done.completed);
  await look("3-finished");
};
