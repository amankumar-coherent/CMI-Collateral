# Google AI Mode: settings, browsers and the CAPTCHA solver

This explains how the event check uses Google AI Mode, where its settings come from, and how the CAPTCHA solver extension in [`extensions/captcha-raptor/`](../extensions/captcha-raptor/README.md) is loaded.

For page-by-page block handling (CAPTCHA, "Try again later", sign-in wall, quota, profile reset) and how a search is sent and its answer read, see [GOOGLE_AI_MODE_AND_FACTCHECK.md](GOOGLE_AI_MODE_AND_FACTCHECK.md), sections 1–3.

---

## 1. What runs where

```
runall\run_events.bat run --browsers 20 --slot-start 81
  └─ event_check.py run            (packs the questions, see PIPELINE.md section 4)
       └─ 20 × event_check.py worker --slot 81..100     (one process = one browser)
            └─ runall\google_ai_mode.py   (copy of Coherent-Quadrant's client)
                 └─ patchright Chromium  +  CAPTCHA Raptor extension
                      └─ https://www.google.com/search?q=<question>&udm=50&hl=en
```

AI Mode has no API, so a real browser opens Google's AI Mode tab (`udm=50`), sends the question as the search text, and reads the rendered answer. The browser is driven by **patchright**, a patched Playwright; plain Playwright gets an instant CAPTCHA.

The client is [`runall/google_ai_mode.py`](../runall/google_ai_mode.py), a copy of Coherent-Quadrant's `src/vendor_intel/scraping/google_ai_mode.py` taken on 2026-11-27, so this repo runs on its own. Only two things were changed:
- its repo-root paths (`.env`, `data\`, `extensions\`) point at this repo;
- the optional WireGuard switch (`ip_rotate`), which this pipeline does not use, is skipped when it is not installed.

It needs only `patchright` and `python-dotenv` ([requirements.txt](../requirements.txt)). `run_events.bat` uses this repo's `.venv` when it exists, and otherwise Coherent-Quadrant's venv.

The site lists that are not accepted as evidence (research publishers, directories, estimate sites, employee-review sites) are in [`config/`](../config), also copied from Coherent-Quadrant.

A test on 2026-11-27, slot 81, asked when the FDA first approved Keytruda. The browser loaded Raptor, and the answer was `2014-09-04` with Merck's press release as the source.

What one worker does (`event_check.worker()`):

1. Loads the settings (section 2).
2. Sets its own browser profile and browser:
   - `GOOGLE_AI_MODE_PROFILE_DIR = AI_MODE_DATA\ai_mode_batch_<slot>`, so the browser uses the folder `ai_mode_batch_<slot>_chromium`. `AI_MODE_DATA` defaults to `CQ_ROOT\data` when that folder exists (the profiles used so far), and otherwise to this repo's `data\`.
   - `GOOGLE_AI_MODE_BROWSER = chromium`, because Chromium is the build that honours `--load-extension`;
   - `GOOGLE_AI_MODE_ENABLED = true`.
3. For every job, sends `aim.chat_json(system, user, require_key="results")`.
   - The system instruction and the numbered items go in one URL, which must stay under about 8 KB. The pipeline packs to 6,800 characters.
   - The answer must be compact JSON, `{"results":[{"n":1,...}]}`, and is matched back to the items by `n`.
4. Saves every answer to `events\out_<N>.json` as soon as it arrives.
5. Waits for the internet (up to 30 minutes) when it drops, and never skips a job.
6. Closes its browser when its job list is done (`aim.close_session()`).

**Slots.** This pipeline uses slots **81–100**: 20 profile folders, so 20 browsers can run side by side without touching any other project's profiles. Each folder holds Google cookies, so never copy another person's `data\ai_mode_*` folders.

---

## 2. Where the settings come from

| Order | Source | What is read |
|---|---|---|
| 1 | The process environment (`set NAME=...`) | anything; it always wins |
| 2 | **This repo's `.env`** (copy [`.env.example`](../.env.example)) | `CQ_ROOT`, `AI_MODE_DATA`, `VPN_DIR`, `GOOGLE_AI_MODE_*`, `PG*` |
| 3 | **Coherent-Quadrant's `.env`** (`CQ_ROOT\.env`), only if it exists | any `GOOGLE_AI_MODE_*` / `VPN_DIR` not set above |
| 4 | Defaults in `google_ai_mode.py` | everything else |

Steps 2 and 3 are done by `factcheck_collaterals._dotenv()` / `_load_cq_env()`. Only those keys are read: the DeepSeek key and other secrets in Coherent-Quadrant's `.env` are **not** used by this pipeline. `.env` is in `.gitignore`; only `.env.example` is committed.

### Settings used during the full run

| Setting | Value | Meaning |
|---|---|---|
| `GOOGLE_AI_MODE_ENABLED` | `true` | AI Mode on |
| `GOOGLE_AI_MODE_HEADLESS` | `false` | A visible window; a CAPTCHA can only be solved there |
| `GOOGLE_AI_MODE_BROWSER` | `chrome` (the workers override it to `chromium`) | Which browser build to use |
| `GOOGLE_AI_MODE_QUERY_DELAY` | `10` | Seconds between two searches of one browser, plus 0–5 s random |
| `GOOGLE_AI_MODE_PROFILE_DIR` | `data/ai_mode_chrome_profile` (the workers override it per slot) | Browser profile folder |
| `GOOGLE_AI_MODE_EXTENSIONS` | path to `captcha-raptor` | CAPTCHA solver to load |
| `GOOGLE_AI_MODE_BUNDLED_EXTENSIONS` | `false` | Do not also load the `extensions\` folder, so Raptor is not loaded twice. A new PC can instead set `true` and leave `GOOGLE_AI_MODE_EXTENSIONS` empty: this repo's `extensions\captcha-raptor` then loads by itself. |
| `VPN_DIR` | `distributor-intelligence\data\vpn` | Shared VPN folder: `PAUSE`, `state.json`, `blocks.log` (see `vpn/README.md`) |

Optional settings (defaults in brackets):
- `GOOGLE_AI_MODE_CAPTCHA_WAIT` (120 s): how long a browser stays open on a block page, so Raptor (or you) can solve it.
- `GOOGLE_AI_MODE_MAX_RESETS` (3): recoveries allowed per search.
- `GOOGLE_AI_MODE_SORRY_COOLOFF` (60 s), `GOOGLE_AI_MODE_QUOTA_COOLOFF` (0): cool-offs after a block or quota page.
- `GOOGLE_AI_MODE_IP_BACKOFF` (0, off): the shared pause for all browsers. The VPN guard handles blocks instead.
- `GOOGLE_AI_MODE_FORCE_CHROMIUM` (true): use Chromium whenever an extension is configured.
- `GOOGLE_AI_MODE_PROXY`: one proxy, or a comma list shared out between the browsers.
- `GOOGLE_AI_MODE_KEEP_ARCHIVED_PROFILES` (false): keep a reset profile folder instead of deleting it.

---

## 3. The CAPTCHA solver: CAPTCHA Raptor

[`extensions/captcha-raptor/`](../extensions/captcha-raptor/README.md) is the **Free AI ReCaptcha Solver by Raptor**, MIT licence. It is the exact copy the run used, from `C:\Users\aman.kumar\chrome-scraper-extensions\captcha-raptor`.

- It solves **3×3 and 4×4 image reCAPTCHAs** on the device with two ONNX models (`models/type.onnx`, `models/grid.onnx`, run by `libs/onnxruntime-web`).
- It first checks a bundled SQLite cache of known image hashes (`db/captcha.sqlite`).
- It needs **no API key and no account**.
- It opens the reCAPTCHA checkbox itself and solves without any click.
- `ws-addon/` is optional (WebSocket remote control) and is **not** used by this pipeline.

**How it is loaded.** `google_ai_mode.install_extension()` copies the unpacked folder next to the browser profile, into `<profile>_extensions\`, so a profile reset never loses it. It is then loaded with `--load-extension`. Real Chrome ignores that flag under company policy, which is why the workers use **Chromium**.

To check that it loads, run from this repo:

```bat
.venv\Scripts\python.exe runall\google_ai_mode.py doctor
```

`doctor` should print `extensions loaded: ['Free AI ReCaptcha Solver by Raptor ...']`.

**What it cannot do.** It cannot clear Google's `/sorry/` **"Try again later"** page (that page has no puzzle to solve), the **"Sign in to continue"** wall, or the AI-response quota page. Those mean the IP is flagged. The browser then records a block in `VPN_DIR\blocks.log`, and the **VPN guard** moves the PC to a new server (see [`vpn/README.md`](../vpn/README.md)). The browsers pause on the `PAUSE` file and continue on fresh profiles.

---

## 4. Setting up a new PC

1. Clone this repo and create its venv. Coherent-Quadrant is not needed.

   ```bat
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   .venv\Scripts\python.exe -m patchright install chromium
   ```
2. Copy `.env.example` to `.env`. Set:
   - `AI_MODE_DATA`, or remove `CQ_ROOT`, so the browser profiles go to this repo's `data\`;
   - `GOOGLE_AI_MODE_BUNDLED_EXTENSIONS=true`, which loads `extensions\captcha-raptor`;
   - `VPN_DIR`;
   - `PGPASSWORD`.
3. Run `doctor` (section 3).
4. Proton VPN app: kill switch **OFF**. Start **one** VPN guard (see `vpn/README.md`).
5. Smoke test on one collateral, then the full run:

   ```bat
   runall\run_events.bat run --reports F2-203
   runall\run_events.bat run --browsers 20 --slot-start 81
   ```
