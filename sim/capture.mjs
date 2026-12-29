import { Web } from "./simweb.mjs";

const web = await Web.start();
try {
  const route = "/library/" + web.library("Shows") + "?tab=library&sort=title&order=asc";
  for (const size of ["desktop", "phone"]) {
    await web.session({ name: "shows", size }, async page => {
      await web.open(page, route);
      await web.shot(page, web.side + "-library");
      const titles = (await page.locator("body").innerText()).match(/Copper Shore|Silver Kite|Extras/g);
      web.note(web.side + " library " + size + " titles: " + JSON.stringify(titles));
      await web.openItem(page, "Copper Shore");
      const sections = page.getByRole("heading", {level: 2});
      web.note(web.side + " details " + size + " headings: " + JSON.stringify(await sections.allInnerTexts()));
      const target = page.getByRole("heading", {name: /^(Extras|Cast.*Crew|Cast)$/i}).first();
      if (await target.count()) {
        await target.evaluate(el => {
          el.scrollIntoView({block: "start", behavior: "instant"});
          let scroller = el.parentElement;
          while (scroller && scroller.scrollHeight <= scroller.clientHeight) scroller = scroller.parentElement;
          if (scroller) scroller.scrollBy({top: -120, behavior: "instant"});
        });
        await web.settle(page);
      }
      await web.shot(page, web.side + "-details");
      await web.shot(page, web.side + "-whole", {fullPage:true});
    });
  }
} finally {
  await web.close();
}
if (web.failed) process.exitCode = 1;
