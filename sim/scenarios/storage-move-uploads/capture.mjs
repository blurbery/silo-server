// Uploaded posters before and after artwork storage moves to another folder with "Preserve personal uploads".
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SIZES = ["desktop", "phone"];
const slug = (title) => title.toLowerCase().replaceAll(" ", "-");

export default async (web) => {
  const { films, collection } = web.data;
  const look = async (step) => {
    for (const size of SIZES)
      await web.session({ name: step, size, user: "casey" }, async (page) => {
        for (const film of films) {
          await web.openItem(page, film);
          await web.shot(page, `${step}-${slug(film)}`);
        }
        await web.open(page, "/collections");
        await web.shot(page, `${step}-collections`);
      });
  };
  await look("1-uploaded");
  // The move and the restart, in move.py next to this file.
  const here = path.dirname(fileURLToPath(import.meta.url));
  execFileSync("python3", [path.join(here, "move.py")], { stdio: "inherit" });
  await look("2-moved");
};
