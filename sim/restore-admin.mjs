import { chromium } from "playwright";
import { join } from "node:path";
const {BASE_URL, SIM_USER, SIM_PASS, SIM_BACKUP, OUT, REV} = process.env;
const browser = await chromium.launch({channel:"chrome"});
try {
  for (const [layout, width, height] of [["desktop",1366,768],["mobile",390,844]]) {
    const mobile = layout === "mobile";
    const ctx = await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,
      colorScheme:"dark",locale:"en-US",reducedMotion:"reduce"});
    let stage = "login";
    try {
      const page = await ctx.newPage();
      page.setDefaultTimeout(18000);
      await page.goto(BASE_URL+"/login");
      await page.locator("#username").fill(SIM_USER);
      await page.locator("#password").fill(SIM_PASS);
      await page.locator('form button[type="submit"]').click();
      await page.waitForURL(url=>!["/login","/profiles"].includes(url.pathname));
      stage = "users section";
      await page.goto(BASE_URL+"/admin/backups/"+encodeURIComponent(SIM_BACKUP)+"/restore");
      const section = page.locator("#restore-section-users");
      await section.waitFor();
      await page.evaluate(()=>document.fonts.ready);
      await section.evaluate(el=>el.scrollIntoView({block:"center"}));
      const selectable = await section.locator("#restore-section-users-all").isVisible();
      stage = "capture";
      await section.screenshot({path:join(OUT,REV+"-"+layout+".png"),
        mask:[section.locator('[title="editor@example.test"]')],maskColor:"#64748b",animations:"disabled"});
      console.log("screen",layout,"users selectable",selectable);
      if (selectable !== (REV==="before")) process.exitCode = 1;
    } catch(e) {
      console.log("screen",layout,"failed during",stage,e.name);
      process.exitCode = 1;
    } finally {
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
