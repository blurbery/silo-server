// A host and a guest, each in a browser of their own, sit in one Watch Party until after both sign-in tokens ran out.
import fs from "node:fs";
import path from "node:path";

const FILM = "The Long Tramway";
const LIFETIME = 120_000;
// The host's lobby prints the room's join link below this line.
const ABOVE_INVITE = { clip: { x: 0, y: 0, width: 1440, height: 372 } };

export default async (web) => {
  web.silo = "http://localhost:8080";
  /** Writes down one browser's token refreshes, socket tickets and room sockets. Room ids are left out, and no header or body is written. */
  const watch = (page, who, log) => {
    const state = { issued: 0, others: 0 };
    const add = (text) => log.lines.push({ at: Date.now(), who, text });
    const where = (url) => new URL(url).pathname.replace(/\/rooms\/[^/]+/, "/rooms/{room}").replace(/[0-9a-f]{8}-[0-9a-f-]{27}/, "{session}");
    page.on("response", (response) => {
      const at = where(response.url());
      if (!at.startsWith("/api/v2/")) return;
      const signedIn = /\/auth\/(login|refresh)$/.test(at) && response.ok();
      if (signedIn) state.issued = Date.now();
      if (signedIn || /\/auth\/|ws-ticket$/.test(at) || response.status() === 401) add(`${response.request().method()} ${at} ${response.status()}`);
      else state.others += 1;
    });
    page.on("websocket", (socket) => {
      const at = where(socket.url());
      if (!at.includes("/watch-together/")) return;
      add(`socket ${at} opened`);
      socket.on("close", () => add(`socket ${at} closed`));
    });
    return state;
  };

  const party = async (name, size, fn) => {
    const log = { lines: [] };
    const began = Date.now();
    const context = { permissions: ["clipboard-read", "clipboard-write"] };
    await web.session({ name: `${name}-host`, size, user: `host-${size}`, context }, (host) =>
      web.session({ name: `${name}-guest`, size, user: `guest-${size}`, context }, async (guest) => {
        const tokens = [watch(host, "host", log), watch(guest, "guest", log)];
        try {
          await web.openItem(host, FILM);
          await host.getByRole("button", { name: "More actions" }).first().click();
          await host.getByText("Start a Watch Party", { exact: true }).first().click();
          const created = host.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/watch-together/rooms"));
          await host.getByRole("button", { name: /Create party/ }).click();
          const { room } = await (await created).json();
          await host.waitForURL(/\/rooms\/./, { timeout: 20000 });
          await web.open(guest, "/rooms");
          await guest.locator("#watch-room-code").fill(room.code);
          await guest.getByRole("button", { name: "Join Watch Party" }).click();
          await guest.waitForURL(/\/rooms\/./, { timeout: 20000 });
          await guest.getByRole("button", { name: "I'm ready" }).waitFor({ timeout: 20000 });
          await fn(host, guest, tokens);
        } finally {
          const lines = log.lines.sort((a, b) => a.at - b.at).map((l) => `${String(((l.at - began) / 1000).toFixed(1)).padStart(6)}s  ${l.who.padEnd(5)}  ${l.text}`);
          fs.writeFileSync(path.join(web.out, `requests-${name}.txt`), lines.join("\n") + "\n");
        }
      }),
    );
  };

  /** Waits until both tokens are 15 seconds past their end. */
  const expire = async (page, tokens, name) => {
    const held = Math.max(...tokens.map((t) => t.issued));
    const left = held + LIFETIME + 15_000 - Date.now();
    web.note(`${name}: waits ${Math.round(left / 1000)}s, until 15s after the later token has run out`);
    await page.waitForTimeout(Math.max(left, 0));
  };
  const says = async (page) => (await page.locator("body").innerText()).replace(/\s+/g, " ").slice(0, 420).replace(/\S*token=\S*/g, "{join link}");
  const inRoom = async (page) => /^\/rooms\/./.test(new URL(page.url()).pathname) && !/You don't have access|has ended|no longer active/.test(await page.locator("body").innerText());
  const both = async (name, step, host, guest) => {
    if (name === "play" && host.sim.size === "desktop")
      for (const page of [host, guest]) {
        // A moved pointer brings up the player's controls.
        await page.mouse.move(700, 400);
        await page.mouse.move(720, 420, { steps: 4 });
        await page.waitForTimeout(500);
      }
    await web.shot(host, `${name}-${step}-host`, name === "lobby" && host.sim.size === "desktop" ? ABOVE_INVITE : {});
    await web.shot(guest, `${name}-${step}-guest`);
  };

  const lobby = (size) =>
    party(`lobby-${size}`, size, async (host, guest, tokens) => {
      await host.waitForTimeout(8000); // the "link copied" message goes away
      await both("lobby", "1-before-expiry", host, guest);
      await expire(host, tokens, `lobby, ${size}`);
      await both("lobby", "2-after-expiry", host, guest);
      web.note(`lobby, ${size}, host after expiry at ${new URL(host.url()).pathname.replace(/\/rooms\/.+/, "/rooms/{room}")}: ${await says(host)}`);
      web.note(`lobby, ${size}, guest after expiry: ${await says(guest)}`);
      web.expect(`lobby, ${size}: the host is still in the party`, await inRoom(host));
      web.expect(`lobby, ${size}: the guest is still in the party`, await inRoom(guest));
      const ready = guest.getByRole("button", { name: "I'm ready" });
      const canPress = await ready.isVisible().catch(() => false);
      if (canPress) await ready.click();
      const heard = await host.getByRole("button", { name: /Start for everyone/ }).filter({ hasText: /1\s*\/\s*1|1 of 1/ }).first().waitFor({ timeout: 8000 }).then(() => true, () => false);
      web.expect(`lobby, ${size}: the guest presses I'm ready after the expiry and the host sees it`, canPress && heard);
      await both("lobby", "3-guest-ready", host, guest);
    });

  const seconds = (page) => page.evaluate(() => document.querySelector("video")?.currentTime ?? null).catch(() => null);
  const play = (size) =>
    party(`play-${size}`, size, async (host, guest, tokens) => {
      await guest.getByRole("button", { name: "I'm ready" }).click();
      await host.waitForTimeout(1500);
      await host.getByRole("button", { name: /Start for everyone/ }).click();
      for (const page of [host, guest]) await page.waitForFunction(() => (document.querySelector("video")?.currentTime ?? 0) > 5, null, { timeout: 60000 });
      await both("play", "1-before-expiry", host, guest);
      web.note(`play, ${size}, before expiry: host at ${await seconds(host)}s, guest at ${await seconds(guest)}s`);
      await expire(host, tokens, `play, ${size}`);
      await both("play", "2-after-expiry", host, guest);
      const [a, b] = [await seconds(host), await seconds(guest)];
      const at = (page) => new URL(page.url()).pathname.replace(/\/(rooms|watch|item)\/.+/, "/$1/{id}");
      web.note(`play, ${size}, after expiry: host at ${a}s on ${at(host)}, guest at ${b}s on ${at(guest)}`);
      web.expect(`play, ${size}: the host is still watching in the party`, a !== null);
      web.expect(`play, ${size}: the guest is still watching in the party`, b !== null);
    });

  await Promise.all([lobby("desktop"), lobby("phone")]);
  await Promise.all([play("desktop"), play("phone")]);

  // Unchanged: a party its host ends is over for the guest.
  await party("ended", "desktop", async (host, guest) => {
    await host.getByRole("button", { name: /^End( room)?$/ }).first().click();
    const confirm = host.getByRole("dialog").or(host.getByRole("alertdialog")).getByRole("button", { name: /^End/ });
    await confirm.first().click({ timeout: 5000 }).catch(() => {});
    await guest.waitForTimeout(3000);
    web.expect("a party the host ends is over for the guest", !(await inRoom(guest)), await says(guest));
    await web.shot(guest, "ended-guest");
  });
};
