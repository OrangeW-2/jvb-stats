# Just Volleyball Stats

Static analytics site for Just Volleyball (`4v4` and `5v5`, at most 1 CPU per team). Computes Elo, Bradley-Terry MMR, Box BPM, Markov EPA, Rally RAPM, VPM, V-WAR, and role ratings (Libero, Setter, Spiker, Server, Blocker) across Simple and Full views.

Current role models:

- **Setter S-Eff:** latent-archetype empirical-Bayes blend of 50% standardized set-delivery delta and 50% Attackable Set% (K=2), with a pre-event style prior. The legacy delivery rating remains visible as a secondary field.
- **Spiker A-Eff:** existing context-centered attack EPA headline. **A-Arch** adds the archetype-EB predictive blend (K=5) as an auxiliary rating and chart/table option.
- Both archetype ratings use 5-fold session-grouped out-of-fold event values and affine display scaling to preserve the legacy rating ranges.

Live site: https://orangew-2.github.io/jvb-stats/

## Repository Structure

- `src/`: Python ingestion, Bronze archive (`bronze_archive.py`), Silver SQLite compaction (`corpus_db.py`), Gold split exporter (`gold_export.py`), role/extra metric computation, R2 sync (`r2_sync.py`), and static site builder (`build_site.py`).
- `web/`: Frontend HTML template, CSS, and dashboard JavaScript modules bundled into `index.html` or split Gold output (`_site/`).
- `scripts/`: Standalone tools (`collect_just_volleyball_data.bat` player collector and `monitor_refreshes.py` refresh watcher).
- `worker/`: Cloudflare Worker (`index.js`, `wrangler.toml`) for browser `.zip` uploads, R2 storage, and GitHub Actions dispatch.
- `tests/`: Automated Python (`pytest`) and Node (`node --test`) verification suites.
- `data/`: Local/submitted `.zip` bundles (`data/submissions/`) and local PBP archive (`data/pbp_archive.json.gz`, gitignored).
- `.cache/`: Local parser caches and refresh monitor state/log (gitignored).
- `index.html`, `favicon.svg`: Built standalone static site output.

## Submitting Player Data

The live site triggers an automatic rebuild on each new upload (2-minute dispatch debounce, capped at 8 auto-rebuilds per hour) and falls back to a scheduled rebuild every 4 hours.

**Option 1 (browser folder upload):**

1. Open https://orangew-2.github.io/jvb-stats/ and click **Upload Data**.
2. Copy `%APPDATA%\Godot\app_userdata\volleyball` and open or drop the `volleyball` folder (select the full `volleyball` folder, not just `data`, so `.vbr` replays are included for play-by-play).
3. Your browser strips chat logs, cosmetic configs, settings, Steam tokens, and 3D replay pose frames locally before uploading the resulting `.zip`.

**Option 2 (Windows `.bat` collector):**

Run [`scripts/collect_just_volleyball_data.bat`](scripts/collect_just_volleyball_data.bat) (`v1.1`, also checks `Documents` save backups) to produce a scrubbed `JustVolleyball_Data_*.zip`, then upload that `.zip` through the **Upload Data** dialog or send it directly to OrangeW.

## Play-by-Play Sources

Play-by-play (PBP) rallies come from `.vbr` replay contact events reconstructed by `src/vbr_pbp.py` (`"src": "vbr"`) alongside historical contact-only rallies preserved in the PBP archive.

Both the browser uploader and collector `v1.1` keep only contact events in `replays/vbr_replays.json` (no 3D ball positions or pose frames). Blocker metrics ignore `src == "vbr"` rallies because ~25-30% of non-combo blocks have no slot ID.

## Local Build and Tests

Requirements: Python 3.12+ with dependencies from [`requirements.txt`](requirements.txt) (`numpy`, `scipy`, `scikit-learn`, `zstandard`, `boto3`), plus Node.js 20+ for `src/r2_sync.py verify` and JS tests.

```powershell
pip install -r requirements.txt
```

Build standalone `index.html` from local Godot userdata (`%APPDATA%\Godot\app_userdata\volleyball`), `data/pbp_archive.json.gz`, and any bundles in `data/submissions/`:

```powershell
python src/build_site.py
```

Build Gold split output (`_site/index.html` + `data/*.json`) strictly from `data/submissions/` and `data/pbp_archive.json.gz` without local userdata:

```powershell
python src/build_site.py --no-local --split --out _site/index.html
```

Verify inline/split JavaScript syntax, privacy scrubbing, match floors, and OOF role-delta centering:

```powershell
python src/r2_sync.py verify --html index.html
```

Run the test suites:

```powershell
pytest -q
node --test tests/test_worker.mjs tests/test_upload_client.mjs
```

## Upload Worker and Lakehouse CI Pipeline

- `worker/index.js`: Cloudflare Worker that enforces origin checks, IP and per-SID hourly rate limits, global pending-inbox caps, ZIP structural/local-header/overlap checks, `manifest.json` count and timestamp validation, SHA-256 deduplication (`dedupe/`), hashed-SID R2 keys under `submissions/`, and conditional ETag CAS + 2-minute cooldown dispatch to `.github/workflows/rebuild.yml` (`meta/dispatch_state.json`).
- **Recommended R2 lifecycle rules:** configure automatic object expiration on `dedupe/` (e.g. 30-90 days) and `rejected/` (e.g. 14-30 days) so deduplication markers and quarantined bundles do not grow unbounded.
- **Medallion lakehouse (`src/r2_sync.py`, `src/bronze_archive.py`, `src/corpus_db.py`, `src/gold_export.py`):**
  - **Bronze (`archive/`):** immutable content-addressed raw submission archive.
  - **Silver (`corpus/jvb.sqlite.zst`):** zstd-compressed SQLite corpus compacted incrementally from validated pending `submissions/`, with `validate-inbox` quarantining invalid uploads to `rejected/` prior to site build.
  - **Gold (`_site/`):** split static JSON buckets (`data/summary.json`, `data/matches_index.json`, `data/players/`, `data/matches/`) + shell `index.html`.
- `.github/workflows/rebuild.yml`: runs on push to `main` (ignoring docs/worker/test-only edits), Worker dispatch, 4-hour schedule, or manual dispatch to pull R2 state, run `validate-inbox`, build Gold split `_site/`, run `src/r2_sync.py verify`, compact into Silver SQLite, and deploy to GitHub Pages.
- `.github/workflows/ci.yml`: runs `pytest`, `node --test`, and the `< 1,000`-line source check on pushes and pull requests to `main`.
