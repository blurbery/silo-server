// The library of six shows, and one whose files only partly name its year.
export default async function capture(web) {
  await Promise.all(
    ["desktop", "phone"].map((size) =>
      web.session({ name: "mixed", size }, async (page) => {
        await web.open(page, `/library/${web.library("Mixed year TV")}?tab=library`);
        await web.shot(page, "library");
        await web.openItem(page, "Velvet Remedy");
        await web.shot(page, "show");
      }),
    ),
  );
}
