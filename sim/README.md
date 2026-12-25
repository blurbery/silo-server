# Before/after simulations

Runs one scenario against two builds of Silo, side by side, on free GitHub-hosted
runners: a real server with PostgreSQL and Redis, the web app, the Jellyfin API with
Jellyfin Web, and the Audiobookshelf API. Everything in the libraries is made on the
runner, and no metadata provider is contacted.

## Start a run

1. Branch from `sim/audit-harness` as `sim/audit-<name>`.
2. Add `sim/scenarios/<name>/` with a `setup.py`, a `capture.mjs`, or both.
3. Name it in `sim/run.json`:

   ```json
   { "scenario": "<name>", "before": "238544dc3", "after": "fix/my-branch" }
   ```

   A ref is a branch, tag or commit that is on the fork. `before` defaults to
   `238544dc3`. Optional: `"sides": ["after"]` runs one side while you iterate.
4. Commit and push the branch. Each push starts a run and cancels that branch's
   previous one.
5. Get the results: `gh run download <run id> --repo <fork> -p '<name>-*' -D results`. Each side has one
   artifact, `<scenario>-before` and `<scenario>-after`, with the screenshots, videos,
   `notes.md` and `silo.log`. The notes are on the run's summary page too.

A branch ref is resolved when the run starts. Push again (an empty commit will do) after
the fix branch moves. Runs, logs and artifacts are public: do not push a ref that must stay
private, and do not note tokens or passwords.

## What is there

| Library | Content |
| --- | --- |
| Movies | 250 films. 240 have an NFO with 2 to 4 genres, a studio, year, rating, director and cast; 10 have none and stay unmatched. 1080p H.264, 720p H.264 and 4K HEVC. |
| Shows | *Harbour Semaphore* (2 seasons of 6), *The Quiet Foundry* (3 of 4) |
| Ebooks | Two folders, `ebooks` and `ebooks-second`. *The Glass Causeway* has an EPUB and a PDF; five more books are EPUB, two of them in the second folder. |
| Audiobooks | *The Lamp Keeper* (one-hour M4B, 10 chapters), *Three Bells* (3 MP3 files) |

*The Long Tramway* is the film to play: ten minutes, H.264, English and French audio (440 Hz
and 1000 Hz tones) and English subtitles. The other films and the episodes last one minute at
one frame a second. Files are under `/mnt/media`, writable by the scenario.

Accounts: `admin` (profile Admin) and `casey` (an ordinary account, profile Casey). Passwords
are random for each run.

The setup wizard is left unfinished, which keeps online marker lookups off, and real-time
monitoring is off (`SILO_SCANNER_REALTIME_MONITORING=false`): scan with `sim.scan`.

Silo listens on `127.0.0.1:8080`, Jellyfin on `8096`, Audiobookshelf on `13378`.

## setup.py

Define `setup(sim)`. It runs once, before the capture. An exception fails the side.

```python
def setup(sim):
    book = sim.item("The Glass Causeway")
    r = sim.raw("GET", f"/api/v2/ebooks/{book}/progress", user="casey")
    sim.expect("a new book has no saved place", "progress" not in r.json(), str(r.status))
    sim.data["book"] = book          # capture.mjs reads web.data.book
```

| Call | Does |
| --- | --- |
| `sim.api(method, path, body=None, user="admin", profile=None, headers=None, timeout=60)` | Native API request; returns the JSON, raises `SimError` unless 2xx. `profile` is a name, or `False` for none. |
| `sim.raw(…same…)` | The same, but returns a `Response` (`status`, `headers`, `body`, `text`, `seconds`, `json()`) whatever the status. |
| `sim.jf(method, path, body=None, user="admin", profile=None, headers=None, timeout=60)` | Jellyfin API; `Response`. `{user}` in the path becomes the user id. |
| `sim.abs(method, path, body=None, user="admin", headers=None, timeout=60)` | Audiobookshelf API; `Response`. |
| `sim.http(method, url, body=None, headers=None, timeout=60)` | Any request, without credentials; `Response`, status 0 when nothing answered. |
| `sim.login(user="admin")` | Signs in again and returns the access token. |
| `sim.psql(sql)` | Runs SQL; rows as lists of strings. |
| `sim.item(title)`, `sim.library(name)` | Ids. `sim.items()` is every `{title: id}`. |
| `sim.create_user(name, profile=None, role="user", extra_profiles=())` | An account that every helper can then use by name. |
| `sim.create_profile(name, user="admin", **fields)` | Another profile, for example with `pin="2468"`. |
| `sim.create_library(name, kind, *paths)` | A library that reads local files only. |
| `sim.settings(**values)` | Changes server settings; `__` stands for `.`, as in `sim.settings(scanner__realtime_monitoring="true")`. |
| `sim.scan(library, path=None, timeout=300)` | Scans and waits; returns `(status, result)`. |
| `sim.wait_scans(timeout=300)` | Waits until no scan is queued or running. |
| `sim.wait_for(check, timeout=60, what="…", every=0.5)` | Polls until `check()` is truthy and returns that value. |
| `sim.restart(env=None, sig=SIGTERM)`, `sim.stop()`, `sim.start(env=None)` | The server. `env` adds variables and stays for later starts; `None` as a value drops one. |
| `sim.log_offset()`, `sim.log_lines(regex, since=0)` | Server log lines. |
| `sim.note(text)`, `sim.expect(what, ok, detail="")` | A line in `notes.md`; `expect` writes PASS or FAIL and never stops the run, so the same check can fail on `before`. |
| `sim.side`, `sim.sha`, `sim.media`, `sim.out`, `sim.work`, `sim.data` | `sim.work` is scratch space; files in `sim.out` are uploaded. |

`sim/lib/media.py` makes the files. Import `epub`, `pdf`, `picture` or `ffmpeg` from `media` for
more of them (`from media import epub`).

## capture.mjs

Export a default async function. It gets `web`.

```js
export default async (web) => {
  for (const size of ["desktop", "phone"])
    await web.session({ name: "library", size, user: "casey" }, async (page) => {
      await web.open(page, `/library/${web.library("Movies")}?tab=library`);
      await web.shot(page, "library");             // library-desktop.png, library-phone.png
    });
};
```

| Call | Does |
| --- | --- |
| `web.session({ name, size, user, profile, app, video, context }, async (page) => …)` | Opens a browser, signs in, runs the function, closes. `size` is `desktop` (1440x900) or `phone` (390x844, 2x). `user: null` stays signed out. `app: "jellyfin"` signs in to Jellyfin Web. `video: "clip"` saves `clip-<size>.mp4`, starting after sign-in. A failure is noted and screenshotted, the other sessions still run, and the side ends red. |
| `web.open(page, path)` | Opens a page of the web app, waits, passes the profile chooser and skips the tour. |
| `web.openItem(page, title)`, `web.openReader(page, title, { fileId, panel })` | A title's page; a book in the reader. The reader's side panel covers the text on a phone, so it is closed there unless `panel: true`. |
| `web.settle(page, quiet = 1000)` | The same waiting after a click that navigates. |
| `web.shot(page, name, options = {})` | Saves `<name>-<size>.png`. `{ fullPage: true }` for the whole page. |
| `web.signIn(page, user, profile)`, `web.chooseProfile(page, profile, pin)` | For sessions opened with `user: null`. |
| `web.jellyfinLibrary(page, name)`, `web.jellyfinOpen(page, route)` | A library; any route, for example `/details?id=…`. |
| `web.jellyfinApi(page, path)` | Jellyfin GET as the page's user; JSON. |
| `web.library(name)`, `web.items[title]`, `web.psql(sql)`, `web.data`, `web.accounts` | Ids and state from `setup.py`. |
| `web.note(text)`, `web.expect(what, ok, detail)` | As in `setup.py`. |

`page` is a Playwright page, so anything else is plain Playwright. Sessions may run at once with
`Promise.all`.

## How a run works

`plan` resolves the refs. `build` builds each commit no earlier run has built, while `simulate`
already makes the media. Builds, the Go build cache, the web app and Jellyfin Web are kept as
artifacts for 30 days and reused by every `sim/audit-*` branch: Actions caches cannot be read
from a sibling branch. Jellyfin Web is installed by Silo's own installer, through its admin API,
the first time and restored after that.

The smoke scenario took 3 min 10 s with both builds kept, 3 min 26 s with one new commit whose
web app and Go modules were unchanged, and 7 min 23 s when Jellyfin Web had to be installed. A run
from nothing was not timed end to end; its parts add up to about 12 minutes. A change under `web/`
rebuilds the web app, which was not timed with a kept Go cache.

## Limits

- ffmpeg is Ubuntu 24.04's, not the patched build in the Silo image, and there is no GPU. A
  scenario about exact ffmpeg output should say so.
- The browser is desktop Chrome; `phone` is a Chrome viewport with touch, not a phone browser.
- One node only: no separate proxy or transcode node.
- Home lists recently added titles in scan order, so its first row can differ between sides.
- Books have no metadata provider and stay `pending` in the catalog; they open and read normally.
