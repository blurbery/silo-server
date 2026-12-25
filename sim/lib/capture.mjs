// Runs a scenario's capture.mjs with the browser helper.
import path from "node:path";
import { pathToFileURL } from "node:url";
import { Web } from "./simweb.mjs";

const web = await Web.start();
let failed = false;
try {
  await (await import(pathToFileURL(path.resolve(process.argv[2])))).default(web);
} catch (error) {
  failed = true;
  web.note(`capture FAILED: ${String(error.message ?? error).split("\n")[0]}`);
  console.error(error);
}
await web.close();
process.exit(failed || web.failed ? 1 : 0);
