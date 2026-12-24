<div align="center">

<a href="https://orangew-2.github.io/jvb-stats/">
  <img src="og-image.png" alt="Just Volleyball Stats" width="760" />
</a>

# Just Volleyball Stats

**Unofficial community analytics dashboard for Just Volleyball (`4v4` & `5v5`, up to 1 CPU per team).**

[![Live Site](https://img.shields.io/badge/Live_Site-orangew--2.github.io-45d05e?style=flat-square&logo=githubpages&logoColor=white)](https://orangew-2.github.io/jvb-stats/)
[![Discord](https://img.shields.io/badge/Discord-Just_Volleyball_Stats-5865F2?style=flat-square&logo=discord&logoColor=white)](https://discord.gg/3jnJx8TZR7)
[![Rebuild and Deploy](https://github.com/OrangeW-2/jvb-stats/actions/workflows/rebuild.yml/badge.svg)](https://github.com/OrangeW-2/jvb-stats/actions/workflows/rebuild.yml)
[![CI](https://github.com/OrangeW-2/jvb-stats/actions/workflows/ci.yml/badge.svg)](https://github.com/OrangeW-2/jvb-stats/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Cloudflare Workers & R2](https://img.shields.io/badge/Cloudflare-Workers_%26_R2-f38020?style=flat-square&logo=cloudflare&logoColor=white)](worker/index.js)

[Live Dashboard](https://orangew-2.github.io/jvb-stats/) · [Discord](https://discord.gg/3jnJx8TZR7) · [Submit Data](#submitting-player-data) · [Analytics](#analytics--role-models) · [Architecture](#architecture) · [Local Setup](#local-development--testing)

</div>

---

## Analytics & Role Models

All leaderboards, match histories, and role evaluations are built from `4v4` and `5v5` matches with at most `1` CPU per team across **Simple** and **Full** views.

| Category | Metrics & Models | Notes |
| :--- | :--- | :--- |
| **Overall Impact & Ratings** | Elo, Bradley-Terry MMR, Box BPM, Markov EPA, Rally RAPM, VPM, V-WAR | Full match timelines, head-to-head comparison, and formula sandbox |
| **Setter** (`S-Eff`) | Latent-archetype empirical-Bayes blend (`50%` standardized set-delivery delta + `50%` Attackable Set%, `K=2`) | Uses a pre-event style prior; legacy delivery rating stays visible as a secondary field |
| **Spiker** (`A-Eff`, `A-Arch`) | Context-centered attack EPA (`A-Eff`) + archetype-EB predictive blend (`A-Arch`, `K=5`) | Excludes 2nd-touch setter dumps (`attack`, `tip`); stuff-blocked swings count as errors |
| **Libero** (`L-Eff`) | Pass efficiency & defensive RAPM (`OAA` + `Def-RAPM`) | Neutralizes opponent blocks off clean first contacts as missed jumpsets |
| **Server & Blocker** (`SP-Eff`, `Blk-Eff`) | Jump/float serve pressure, ace/error rates, stuff/in-play blocking EPA | Blocker excludes `.vbr`-only rallies (`~25-30%` of non-combo blocks lack slot IDs) |

> [!NOTE]
> Both **Setter `S-Eff`** and **Spiker `A-Arch`** use 5-fold session-grouped out-of-fold event values with affine display scaling so legacy rating ranges remain comparable.

---

## Submitting Player Data

Uploading new match history triggers an automatic site rebuild (debounced with a 2-minute cooldown, capped at `8` auto-rebuilds per hour), with a scheduled fallback every `4` hours.

### Option 1: In-Browser Folder Upload

1. Open the [Live Dashboard](https://orangew-2.github.io/jvb-stats/) and click **Upload Data**.
2. Paste `%APPDATA%\Godot\app_userdata\volleyball` (or open your Proton userdata folder on Steam Deck / Linux) and drop the **`volleyball`** folder.
3. Click upload. The dashboard packages and validates your bundle right in the browser.

> [!TIP]
> Select the full **`volleyball`** folder rather than only `data` so `.vbr` replays are included for play-by-play role stats. Your browser strips chat logs, cosmetic configs, settings, keybinds, Steam tokens, raw 30 fps pose frames, and animation clip dumps locally before sending anything (only contact events, coordinates, compact key-moment snapshots, and derived gameplay state like airborne/dive-lock/stamina/block-hit/spin are kept).

### Option 2: Windows `.bat` Collector

Download and run [`scripts/collect_just_volleyball_data.bat`](scripts/collect_just_volleyball_data.bat) (`v1.2`, which also checks `Documents` save backups) to produce a scrubbed `JustVolleyball_Data_*.zip`, then upload that `.zip` through the **Upload Data** dialog or share it in the [Just Volleyball Stats Discord](https://discord.gg/3jnJx8TZR7).

> [!NOTE]
> Have questions about uploading, want update alerts, or want to report a bug? Join the [Just Volleyball Stats Discord](https://discord.gg/3jnJx8TZR7).

### Play-by-Play Data Sources

Play-by-play (PBP) rallies come from `.vbr` replay contact events reconstructed by [`src/vbr_pbp.py`](src/vbr_pbp.py) (`"src": "vbr"`) alongside historical contact-only rallies preserved in the PBP archive. Both the browser uploader and collector `v1.2` keep contact events plus base-game coordinates (`p`, `d`, `a`, `vy`, `vz`, `gust`, `fsquash`, `crack`, `t`, `hv`) in `replays/vbr_replays.json`; the browser uploader also adds compact key-moment `snaps` with ball/player positions and derived state (`airborne`, `block_hit`, `block_hit_ot`, `dive_locked`, `stamina`, `spin`). `.vbtsess` mod telemetry, full raw 30 fps pose frames, and `P[25]` animation clip dumps remain excluded.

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
  R2In -->|"4. compact (ETag CAS)"| Silver["Silver SQLite (corpus/jvb.sqlite.zst)"]
  R2In -->|"4. archive (If-None-Match)"| Bronze["Bronze Archive (archive/YYYY-MM/)"]
```

| Layer | R2 Prefix / Output | Responsibility |
| :--- | :--- | :--- |
| **Bronze** | `archive/YYYY-MM/` | Immutable content-addressed raw submission archive written with `If-None-Match: *` |
| **Silver** | `corpus/jvb.sqlite.zst` | Normalized, zstd-compressed SQLite corpus updated via ETag CAS + daily snapshots (`corpus/snapshots/`) |
| **Gold** | `_site/` (`index.html`, `data/`, `assets/`) | Split bucketed JSON (`summary.json`, `players/`, `matches/`, `matches_index.json`), hashed JS/CSS, and SEO assets |

<details>
<summary><strong>Worker Safeguards & Recommended R2 Lifecycle Rules</strong></summary>

- **Upload Worker ([`worker/index.js`](worker/index.js), [`worker/wrangler.toml`](worker/wrangler.toml)):** Enforces strict `Origin` checks, `3/60s` per-IP and `4/hr` per-SteamID rate limits, global pending-inbox caps (`250` objects / `500 MB`), ZIP local-header/overlap/manifest-count validation, SHA-256 deduplication (`dedupe/`), hashed-SID object keys under `submissions/`, and conditional ETag dispatch state (`meta/dispatch_state.json`).
- **Recommended R2 lifecycle rules:** Processed `submissions/` objects are deleted immediately after compaction, and full replays overwrite shorter partial copies inside `corpus/jvb.sqlite.zst` (no raw pose-frame blobs are stored). Configure automatic expiration on `dedupe/` (`30-90` days) and `rejected/` (`14-30` days), and prune old `corpus/snapshots/` and `archive/` objects if approaching the free-tier 10 GB cap.
- **CI/CD ([`rebuild.yml`](.github/workflows/rebuild.yml), [`ci.yml`](.github/workflows/ci.yml)):** `rebuild.yml` runs on pushes to `main` (ignoring docs/worker/test-only edits), Worker dispatches, a 4-hour cron fallback, or manual triggers. `ci.yml` runs `pytest`, `node --test`, and a `< 1,000`-line source check on pushes and PRs.

</details>

---

## Repository Structure

| Path | Description |
| :--- | :--- |
| [`src/`](src/) | Python ingestion, allowlist sanitization (`sanitize.py`), binary `.vbr` parser (`vbr_reader.py`), Bronze/Silver/Gold lakehouse modules, role metrics, and [`build_site.py`](src/build_site.py) |
| [`web/`](web/) | HTML shell ([`template.html`](web/template.html)), base/simple stylesheets, and modular dashboard JS (`app_*.js`) |
| [`worker/`](worker/) | Cloudflare Worker upload endpoint ([`index.js`](worker/index.js), [`wrangler.toml`](worker/wrangler.toml)) |
| [`scripts/`](scripts/) | Windows data collector ([`collect_just_volleyball_data.bat`](scripts/collect_just_volleyball_data.bat)) and refresh watcher ([`monitor_refreshes.py`](scripts/monitor_refreshes.py)) |
| [`tests/`](tests/) | Python (`pytest`) and Node (`node --test`) automated verification suites |
| [`data/`](data/) | Local/submitted `.zip` bundles (`data/submissions/`) and local PBP archive (`data/pbp_archive.json.gz`, gitignored) |
| [`.github/workflows/`](.github/workflows/) | GitHub Actions rebuild/deploy and CI workflows |
| Root static files | Standalone [`index.html`](index.html), [`CHANGELOG.md`](CHANGELOG.md), [`favicon.svg`](favicon.svg), [`og-image.png`](og-image.png), [`apple-touch-icon.png`](apple-touch-icon.png), [`robots.txt`](robots.txt), [`sitemap.xml`](sitemap.xml), [`manifest.webmanifest`](manifest.webmanifest) |

---

## Local Development & Testing

**Prerequisites:** Python `3.12+` and Node.js `20+` (for `verify` and JS tests).

Install Python dependencies from [`requirements.txt`](requirements.txt):

```powershell
pip install -r requirements.txt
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

### Updating the Changelog

Whenever shipping user-visible changes (new features, UI updates, stat or rating adjustments, or bug fixes), update [`CHANGELOG.md`](CHANGELOG.md) so the in-app **What's New** popup stays current and re-shows for returning visitors:

- **Write for the average, non-technical player:** Use plain, everyday English without internal file names, code symbols, or math jargon. For each bullet, explain **what changed** and **its practical impact on an everyday user** (what they will see, click, or notice differently on the dashboard).
- **Re-trigger the "What's New" popup:** At build time, [`src/gold_export.py`](src/gold_export.py) parses [`CHANGELOG.md`](CHANGELOG.md) and computes each entry's ID as `YYYY-MM-DD-<slug>` using the first 32 characters of the slugified heading title. [`web/app_changelog.js`](web/app_changelog.js) automatically re-opens the popup for returning visitors whenever the **topmost** `## YYYY-MM-DD — Title` entry's ID differs from their browser's saved `jv_changelog_seen` value in `localStorage`.
  - Prepend a new `## YYYY-MM-DD — Short Title` section at the top of [`CHANGELOG.md`](CHANGELOG.md), or change the date or first 32 slugified characters of the top heading if revising a release that should re-show.
  - Use `- ` bullets (supporting `**bold**` and `` `code` ``) and an optional first `![alt](image)` line. If you add a new image asset, also add it to `STATIC_ROOT_ASSETS` and the standalone copy list in [`src/gold_export.py`](src/gold_export.py).
  - Rebuild or push to `main`: `CHANGELOG.md` is not listed in [`.github/workflows/rebuild.yml`](.github/workflows/rebuild.yml)'s `paths-ignore`, so pushing it automatically triggers a site rebuild and deploy.

---

<sub>Unofficial fan project by OrangeW. Portions of this codebase were written with AI coding assistance.</sub>
