import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const {BASE_URL, SIM_PASS, SIDE, OUT, RUNNER_TEMP}=process.env;
const {targets}=JSON.parse(readFileSync(join(OUT,SIDE+".json")));
const log=[];
const browser=await chromium.launch({channel:"chrome",args:["--autoplay-policy=no-user-gesture-required"]});
try {
  for (const [size,width,height] of [["desktop",1440,900],["phone",390,844]]) {
    const viewport={width,height};
    const exports=[];
    const context=await browser.newContext({viewport,hasTouch:size==="phone",isMobile:size==="phone",locale:"en-US",
      colorScheme:"dark",recordVideo:{dir:join(RUNNER_TEMP,"recordings",SIDE,size),size:viewport}});
    // Only export captures of the player, on pages opened after sign-in.
    const login=await context.newPage();
    await login.goto(BASE_URL+"/login");
    await login.locator("#username").fill("Editor");
    await login.locator("#password").fill(SIM_PASS);
    await login.locator('form button[type="submit"]').click();
    await login.waitForURL(u=>!["/login","/profiles"].includes(u.pathname));
    const skipTour=login.getByRole("button",{name:"Skip tour"}).first();
    if (await skipTour.isVisible() || await skipTour.waitFor({timeout:4000}).then(()=>true,()=>false)) {
      await skipTour.click();
      await skipTour.waitFor({state:"hidden"});
    }
    for (const [code,begin,finish] of [["coast-s1e12",331.6,360.6],["coast-s2e15",19.7,106.6]]) {
      const id=targets[code].stored.id;
      const label=[SIDE,code,size].join("-");
      const entry={code,size};
      log.push(entry);
      const page=await context.newPage();
      const recording=page.video();
      page.setDefaultTimeout(19000);
      const waitPosition=async seconds=>page.waitForFunction(t=>{
        const v=document.querySelector("video");
        return v && !v.paused && !v.seeking && v.readyState>=2 && v.currentTime>=t;
      },seconds);
      try {
        await page.goto(BASE_URL+"/watch/"+code+"?fileId="+id+"&t="+(begin-3));
        await page.mouse.move(2,2);
        const video=page.locator("video").first();
        await video.waitFor({state:"attached"});
        await waitPosition(begin-1.2);
        const skip=page.getByRole("button",{name:/Skip Intro/i}).first();
        entry.visibleBeforeStart=await skip.isVisible();
        await waitPosition(begin+1.3);
        entry.seconds=await video.evaluate(v=>v.currentTime);
        entry.visibleInside=await skip.isVisible();
        await page.screenshot({path:join(OUT,label+".png")});
        if (entry.visibleInside) {
          await skip.click();
          await waitPosition(finish-0.3);
          entry.afterClick=await video.evaluate(v=>v.currentTime);
          await waitPosition(finish+1.5);
        } else {
          await waitPosition(begin+4.5);
        }
        entry.ok=!entry.visibleBeforeStart && Math.abs(entry.seconds-begin)<3 &&
          (SIDE==="before" ? !entry.visibleInside : entry.visibleInside && Math.abs(entry.afterClick-finish)<1);
      } catch (e) {
        entry.ok=false;
        entry.error=e.name;
        entry.phase=String(e.message).split(":")[0].replace(/[^A-Za-z.]/g,"").slice(0,45);
        entry.route=new URL(page.url()).pathname.split("/")[1];
        if (entry.route==="watch") {
          entry.screen=(await page.locator("body").innerText()).slice(0,280);
          await page.screenshot({path:join(OUT,label+"-debug.png")}).catch(()=>{});
        }
      } finally {
        await page.close();
        if (entry.ok) exports.push({label,recording});
        console.log(label,entry.ok?"OK":"incomplete",entry.seconds,entry.visibleInside,entry.afterClick,entry.phase||"");
        writeFileSync(join(OUT,SIDE+"-playback.json"),JSON.stringify(log,null,2));
      }
    }
    await context.close();
    for (const {label,recording} of exports) {
      const path=join(RUNNER_TEMP,label+".webm");
      await recording.saveAs(path);
      execFileSync("ffmpeg",["-nostdin","-loglevel","error","-i",path,"-c:v","libx264","-crf","19",
        "-pix_fmt","yuv420p","-movflags","+faststart",join(OUT,label+".mp4")],{stdio:"inherit"});
    }
  }
} finally {
  await browser.close();
}
if (log.length!==4 || log.some(x=>!x.ok)) process.exitCode=1;
