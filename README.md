<div align="center">

<a href="https://orangew-2.github.io/jvb-stats/">
  <img src="og-image.png" alt="Just Volleyball Stats" width="760" />
</a>

# Just Volleyball Stats

**Unofficial community analytics dashboard for Just Volleyball (`4v4` & `5v5`, up to 1 CPU per team).**

[![Live Site](https://img.shields.io/badge/Live_Site-orangew--2.github.io-45d05e?style=flat-square&logo=githubpages&logoColor=white)](https://orangew-2.github.io/jvb-stats/)
[![Discord](https://img.shields.io/badge/Discord-Just_Volleyball_Stats-5865F2?style=flat-square&logo=discord&logoColor=white)](https://discord.gg/3jnJx8TZR7)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support-ff5e5b?style=flat-square&logo=ko-fi&logoColor=white)](https://ko-fi.com/orangew0518)
[![Rebuild and Deploy](https://github.com/OrangeW-2/jvb-stats/actions/workflows/rebuild.yml/badge.svg)](https://github.com/OrangeW-2/jvb-stats/actions/workflows/rebuild.yml)
[![CI](https://github.com/OrangeW-2/jvb-stats/actions/workflows/ci.yml/badge.svg)](https://github.com/OrangeW-2/jvb-stats/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Cloudflare Workers & R2](https://img.shields.io/badge/Cloudflare-Workers_%26_R2-f38020?style=flat-square&logo=cloudflare&logoColor=white)](worker/index.js)

[Live Dashboard](https://orangew-2.github.io/jvb-stats/) · [Discord](https://discord.gg/3jnJx8TZR7) · [Ko-fi](https://ko-fi.com/orangew0518) · [Submit Data](#submitting-player-data) · [Analytics](#analytics--role-models) · [Architecture](#architecture) · [Local Setup](#local-development--testing)

</div>

---

## Analytics & Role Models

All leaderboards, match histories, and role evaluations are built from `4v4` and `5v5` matches with at most `1` CPU per team across **Simple** and **Advanced** views.

| Category | Metrics & Models | Notes |
| :--- | :--- | :--- |
| **Overall Impact & Ratings** | Elo, Bradley-Terry MMR, Box BPM, Markov EPA, Rally RAPM, VPM, V-WAR | Match timelines, 24h-30d rating sparklines, pinned Player Cards, 5-role radar, Simple/Advanced Match Recaps, head-to-head comparison, and formula sandbox |
| **Setter** (`S-Eff`) | Threat-aware contact ANOVA empirical-Bayes rating in win-prob pts/100 ([`src/setter_model.py`](src/setter_model.py)) | Adjusts for incoming pass threat and replay cohort (`is_vbr`, `has_snap`), credits 2nd-touch offense (`dump`, `attack`, `tip`) and direct set winners (`S_win`), splits opponent-blocked tight sets out of overpasses, and keeps `Pure Set`, `2T`, and `Ast/Set %` visible separately |
| **Spiker** (`A-Eff`, `A-RAPM`) | Full attack-outcome ladder (`A-Eff`) + pure-outcome causal Attack RAPM (`A-RAPM`) ([`src/attack_grade.py`](src/attack_grade.py)) | Distinguishes clean/deflected kills, digs, block covers, and direct/stuffed errors with cohort-aware adjustment; excludes 2nd-touch setter dumps (`attack`, `tip`); charges stuff-blocked swings as errors in `TrueHit%`/`TmHit%` |
| **Libero** (`L-Eff`, `L-RAPM`) | `50%` Two-Way `OAA` (phase-stratified pass quality + saves above expected + non-setter 2nd touch) + `50%` Prior-Informed `Def-RAPM` ([`src/libero_metrics.py`](src/libero_metrics.py)) | Multivariate-EB stabilized `SR-OAA`/`Dig-OAA` splits; neutralizes on-side opponent blocks off clean first contacts; tracked Match Recaps use a pure-NumPy biomechanical competing-risks oracle ([`src/libero_spatial.py`](src/libero_spatial.py)) |
| **Server** (`SP-Eff`, `SP-RAPM`) | Independent Rao-Blackwellized serve pressure (`RB-SR-Eq`) + opponent- and teammate-adjusted Serve-RAPM ([`src/serve_metrics.py`](src/serve_metrics.py)) | Graded independently of Libero pass-neutrality rules; tracks `Ace%`, `Err%`, `SetRcv%` (forcing opposing setter onto 1st contact), and `NonSet2T%` |
| **Blocker** (`Blk-Eff`) | Centered Block EPA/100 blocks, `Stuff%`, `Touch%`, `Err%`, and Breakpoint Serve RAPM | Uses `.vbr` v10 rising-edge + stun-spike block slot attribution (`block_ok`) with broken-block burst deduplication (only legacy `.vbr` rallies without `block_ok` are excluded); tracked Match Recaps use speed-adjusted Block EPA and gated near-blocker drop handoffs ([`src/vbr_block_spatial.py`](src/vbr_block_spatial.py)) |

> [!NOTE]
> Role baselines use 5-fold session-grouped out-of-fold models with zero-centered human residuals verified at build time, running purely on Python + NumPy ([`src/fast_ml.py`](src/fast_ml.py), zero `scipy`/`sklearn`/`numba` in production).

---

## Submitting Player Data

Uploading new match history triggers an automatic site rebuild (debounced with a 2-minute cooldown, capped at `8` auto-rebuilds per hour), with a scheduled fallback every `4` hours that skips building when no new R2 uploads are pending.

### Option 1: In-Browser Folder Upload

1. Open the [Live Dashboard](https://orangew-2.github.io/jvb-stats/) and click **Upload Data**.
2. Paste `%APPDATA%\Godot\app_userdata\volleyball` (or open your Proton userdata folder on Steam Deck / Linux) and drop the **`volleyball`** folder.
3. Click upload. The dashboard packages and validates your bundle right in the browser.

> [!TIP]
> Select the full **`volleyball`** folder rather than only `data` so `.vbr` replays are included for play-by-play role stats. Parallel Web Workers ([`web/app_vbr_parser.js`](web/app_vbr_parser.js) + pure-JS inflate [`web/app_vbr_inflate.js`](web/app_vbr_inflate.js)) parse `.vbr` replays locally without freezing the page, extracting contacts, base-game coordinates, `blk_attr` block slot attribution, and compact key-moment `snaps` while stripping chat logs, cosmetic configs, settings, keybinds, Steam tokens, raw 30 fps pose frames, and `P[25]` animation clip dumps before sending anything.

### Option 2: Windows `.bat` Collector

Download and run [`scripts/collect_just_volleyball_data.bat`](scripts/collect_just_volleyball_data.bat) (`v1.2`, which also checks `Documents` save backups) to produce a scrubbed `JustVolleyball_Data_*.zip`, then upload that `.zip` through the **Upload Data** dialog or share it in the [Just Volleyball Stats Discord](https://discord.gg/3jnJx8TZR7). Frame `snaps` and `blk_attr` extraction are browser/Python-only.

> [!NOTE]
> Have questions about uploading, want update alerts, or want to report a bug? Join the [Just Volleyball Stats Discord](https://discord.gg/3jnJx8TZR7).

### Play-by-Play Data Sources

Play-by-play (PBP) rallies come from `.vbr` replay contact events reconstructed by [`src/vbr_pbp.py`](src/vbr_pbp.py) (`"src": "vbr"`) alongside historical contact-only rallies preserved in the PBP archive. Both the browser uploader and collector `v1.2` keep contact events plus base-game coordinates (`p`, `d`, `a`, `vy`, `vz`, `gust`, `fsquash`, `crack`, `t`, `hv`) in `replays/vbr_replays.json`. The browser uploader and Python reader also run `.vbr` v10 block slot attribution (`blk_attr=1` in the browser, `blk_attr=2` in Python with broken-block burst deduplication) and extract compact key-moment `snaps` with ball/player positions and derived state (`airborne`, `block_hit`, `block_hit_ot`, `dive_locked`, `stamina`, `spin`), paired locally with the replay coordinate sidecar ([`data/coord_sidecar.json.gz`](data/coord_sidecar.json.gz)). `.vbtsess` mod telemetry, full raw 30 fps pose frames, and `P[25]` animation clip dumps remain excluded.

---

## Architecture

The project runs on a `$0` serverless Medallion lakehouse backed by Cloudflare Workers, Cloudflare R2, and GitHub Pages.

```mermaid
flowchart LR
  U["Browser Uploader / Collector .bat"] -->|"Scrubbed .zip (<=15 MB)"| W["Cloudflare Worker (worker/index.js)"]
  W -->|"Rate limit, ZIP & manifest checks"| R2In["R2 submissions/"]
  W -->|"workflow_dispatch (8/hr, 2m cooldown)"| GH["GitHub Actions (rebuild.yml)"]
  R2In -->|"1. pull & validate-inbox"| Q["Poison-pill quarantine -> R2 rejected/"]
  R2In -->|"2. build_site.py --split"| Gold["Gold split JSON + hashed assets (_site/)"]
  Gold -->|"3. r2_sync.py verify"| Pages["GitHub Pages Deploy"]
  R2In -->|"4. compact (ETag CAS)"| Silver["Silver SQLite + History (corpus/)"]
  R2In -->|"4. archive (If-None-Match)"| Bronze["Bronze Archive (archive/YYYY-MM/)"]
```

| Layer | R2 Prefix / Output | Responsibility |
| :--- | :--- | :--- |
| **Bronze** | `archive/YYYY-MM/` | Immutable content-addressed raw submission archive written with `If-None-Match: *` |
| **Silver** | `corpus/jvb.sqlite.zst`, `corpus/player_history.json.gz` | Normalized, zstd-compressed SQLite corpus (with daily `corpus/snapshots/`) and rolling 24h-30d player rating history, both updated via ETag CAS |
| **Gold** | `_site/` (`index.html`, `data/`, `assets/`, `ranks/`) | Split bucketed JSON (`summary.json`, `players/`, `matches/`, `matches_index.json`), strict CSP, content-hashed JS/CSS, rank badge SVGs, and static/SEO assets |

<details>
<summary><strong>Worker Safeguards, R2 Lifecycle Rules & CI/CD</strong></summary>

- **Upload Worker ([`worker/index.js`](worker/index.js), [`worker/wrangler.toml`](worker/wrangler.toml)):** Enforces strict `Origin` checks, `3/60s` per-IP and `4/hr` per-SteamID rate limits, global pending-inbox caps (`250` objects / `500 MB`), ZIP limits (`<= 15 MB` compressed, `<= 200` entries, `<= 120 MB` uncompressed) with local-header/overlap/manifest-count validation, SHA-256 deduplication (`dedupe/`), hashed-SID object keys under `submissions/`, and conditional ETag dispatch state (`meta/dispatch_state.json`). Because `rebuild.yml` ignores `worker/**`, Worker changes deploy manually via `npx wrangler deploy` from `worker/`.
- **Recommended R2 lifecycle rules:** Processed `submissions/` objects are deleted immediately after compaction, and full replays overwrite shorter partial copies inside `corpus/jvb.sqlite.zst` (no raw pose-frame blobs are stored). Configure automatic expiration on `dedupe/` (`30-90` days) and `rejected/` (`14-30` days), and prune old `corpus/snapshots/` and `archive/` objects if approaching the free-tier 10 GB cap.
- **CI/CD ([`rebuild.yml`](.github/workflows/rebuild.yml), [`ci.yml`](.github/workflows/ci.yml)):** `rebuild.yml` runs on pushes to `main` (ignoring docs/worker/test-only edits), Worker dispatches, a 4-hour cron fallback (`--skip-if-no-work`), or manual triggers. It runs monotonic floor checks against the previous Silver SQLite DB (`verify --prev-db`) and posts Discord webhook build summaries. `ci.yml` runs `pytest`, `node --test`, and a `< 1,000`-line source check on pushes and PRs.

</details>

---

## Repository Structure

| Path | Description |
| :--- | :--- |
| [`src/`](src/) | Python ingestion (`ingest.py`, `pbp_ingest.py`), allowlist sanitization (`sanitize.py`), `.vbr` parsing & spatial extraction (`vbr_reader.py`, `vbr_pbp.py`, `vbr_spatial.py`, `vbr_block_spatial.py`), pure-NumPy ML & role models (`fast_ml.py`, `pbp_arrays.py`, `pbp_model.py`, `role_metrics.py`, `attack_grade.py`, `setter_model.py`, `libero_metrics.py`, `libero_spatial.py`, `serve_metrics.py`, `extra_metrics.py`), rolling history (`player_history.py`), Bronze/Silver/Gold lakehouse modules (`bronze_archive.py`, `corpus_db.py`, `r2_sync.py`, `r2_pipeline.py`, `gold_export.py`), and [`build_site.py`](src/build_site.py) |
| [`web/`](web/) | HTML shell ([`template.html`](web/template.html)), stylesheets (`app_base.css`, `app_simple.css`, `app_match_modal.css`), and modular dashboard/uploader JS (`app_*.js`, including pure-JS `.vbr` inflate/Web Worker parser, Match Recap modal, Player Card, pinned profiles, and changelog modal) |
| [`worker/`](worker/) | Cloudflare Worker upload endpoint ([`index.js`](worker/index.js), [`wrangler.toml`](worker/wrangler.toml)) |
| [`scripts/`](scripts/) | Windows data collector ([`collect_just_volleyball_data.bat`](scripts/collect_just_volleyball_data.bat)) and refresh watcher ([`monitor_refreshes.py`](scripts/monitor_refreshes.py)) |
| [`ranks/`](ranks/) | Rank badge SVGs (`novice.svg` through `national.svg`) copied into `_site/ranks/` |
| [`tests/`](tests/) | Python (`pytest`) and Node (`node --test`) automated verification suites |
| [`data/`](data/) | Local/submitted `.zip` bundles (`data/submissions/`, gitignored), replay snapshot coordinate sidecar (`data/coord_sidecar.json.gz`), and local PBP archive (`data/pbp_archive.json.gz`, gitignored) |
| [`.github/workflows/`](.github/workflows/) | GitHub Actions rebuild/deploy and CI workflows |
| Root static files | Standalone [`index.html`](index.html), [`CHANGELOG.md`](CHANGELOG.md), [`changelog-demo.webp`](changelog-demo.webp), [`favicon.svg`](favicon.svg), [`og-image.png`](og-image.png), [`apple-touch-icon.png`](apple-touch-icon.png), [`robots.txt`](robots.txt), [`sitemap.xml`](sitemap.xml), [`manifest.webmanifest`](manifest.webmanifest) |

---

## Local Development & Testing

**Prerequisites:** Python `3.12+` (`numpy`, `zstandard`, `boto3` only) and Node.js `20+` (for `verify` and JS tests).

Install Python dependencies from [`requirements.txt`](requirements.txt) (add `pytest` if running the Python test suite):

```powershell
pip install -r requirements.txt
pip install pytest
```

Build standalone [`index.html`](index.html) using local Godot userdata (`%APPDATA%\Godot\app_userdata\volleyball`), `data/pbp_archive.json.gz`, and `data/submissions/`:

```powershell
python src/build_site.py
```

Build production-style Gold split output (`_site/index.html` + `data/*.json` + `assets/*`) strictly from `data/submissions/` and `data/pbp_archive.json.gz`:

```powershell
python src/build_site.py --no-local --split --out _site/index.html
```

Verify JavaScript syntax, privacy scrubbing, schema integrity, match floors, and OOF role-delta centering:

```powershell
python src/r2_sync.py verify --html index.html
python src/r2_sync.py verify --html _site/index.html
```

Run the Python and Node test suites:

```powershell
pytest -q
node --test tests/test_worker.mjs tests/test_upload_client.mjs
```

Deploy Cloudflare Worker changes manually (since [`.github/workflows/rebuild.yml`](.github/workflows/rebuild.yml) ignores `worker/**`):

```powershell
Push-Location worker; npx wrangler deploy; Pop-Location
```

### Updating the Changelog

Whenever shipping user-visible changes (new features, UI updates, stat or rating adjustments, or bug fixes), update [`CHANGELOG.md`](CHANGELOG.md) so the in-app **What's New** popup stays current and re-shows for returning visitors:

- **Write for the average, non-technical player:** Use plain, everyday English without internal file names, code symbols, or math jargon. For each bullet, explain **what changed** and **its practical impact on an everyday user** (what they will see, click, or notice differently on the dashboard).
- **Re-trigger the "What's New" popup:** At build time, [`src/gold_export.py`](src/gold_export.py) parses [`CHANGELOG.md`](CHANGELOG.md) and computes each entry's ID as `YYYY-MM-DD-<slug>` using the first 32 characters of the slugified heading title. [`web/app_changelog.js`](web/app_changelog.js) automatically re-opens the popup for returning visitors whenever the **topmost** `## YYYY-MM-DD — Title` entry's ID differs from their browser's saved `jv_changelog_seen` value in `localStorage`.
  - Prepend a new `## YYYY-MM-DD — Short Title` section at the top of [`CHANGELOG.md`](CHANGELOG.md), or change the date or first 32 slugified characters of the top heading if revising a release that should re-show.
  - Use `- ` bullets (supporting `**bold**` and `` `code` ``) and an optional first `![alt](image)` line. If you add a new image asset, also add it to `STATIC_ROOT_ASSETS` and the standalone copy list in [`src/gold_export.py`](src/gold_export.py).
  - Rebuild or push to `main`: `CHANGELOG.md` is not listed in [`.github/workflows/rebuild.yml`](.github/workflows/rebuild.yml)'s `paths-ignore`, so pushing it automatically triggers a site rebuild and deploy.

---

<sub>Unofficial fan project by OrangeW. Portions of this codebase were written with AI coding assistance.</sub>
