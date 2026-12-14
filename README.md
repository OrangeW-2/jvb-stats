# Just Volleyball Stats

Static analytics site for Just Volleyball (`4v4` and `5v5`, at most 1 CPU per team). Computes Elo, Bradley-Terry MMR, Box BPM, Markov EPA, Rally RAPM, VPM, V-WAR, and role ratings (Libero, Setter, Spiker, Server, Blocker) across Simple and Full views.

Current role models:

- **Setter S-Eff:** latent-archetype empirical-Bayes blend of 50% standardized set-delivery delta and 50% Attackable Set% (K=2), with a pre-event style prior. The legacy delivery rating remains visible as a secondary field.
- **Spiker A-Eff:** existing context-centered attack EPA headline. **A-Arch** adds the archetype-EB predictive blend (K=5) as an auxiliary rating and chart/table option.
- Both archetype ratings use 5-fold session-grouped out-of-fold event values and affine display scaling to preserve the legacy rating ranges.

Live site: https://orangew-2.github.io/jvb-stats/

## Repository Structure

- `src/`: Python ingestion, role/extra metric computation, R2 sync (`r2_sync.py`), and static site builder (`build_site.py`).
- `web/`: Frontend HTML template, CSS, and dashboard JavaScript modules bundled into `index.html`.
- `scripts/`: Standalone tools (`collect_just_volleyball_data.bat` player collector, `vbr_pbp_bench.py`, `monitor_refreshes.py`).
- `worker/`: Cloudflare Worker for browser `.zip` uploads, R2 storage, and GitHub Actions dispatch.
- `data/`: Local/submitted `.zip` bundles (`data/submissions/`) and local PBP archive (`data/pbp_archive.json.gz`, gitignored).
- `.cache/`: Local parser caches and refresh monitor state/log (gitignored).
- `index.html`, `favicon.svg`: Built standalone static site output.

## Submitting Player Data

The live site triggers an automatic rebuild on each new upload (usually live in ~2 minutes, capped at 8 auto-rebuilds per hour) and falls back to a scheduled rebuild every 4 hours.

**Option 1 (browser folder upload):**

1. Open https://orangew-2.github.io/jvb-stats/ and click **Upload Data**.
2. Copy `%APPDATA%\Godot\app_userdata\volleyball` and open or drop the `volleyball` folder (select the full `volleyball` folder, not just `data`, so `.vbr` replays are included for play-by-play).
3. Your browser strips chat logs, cosmetic configs, settings, Steam tokens, and 3D replay pose frames locally before uploading the resulting `.zip`.

**Option 2 (Windows `.bat` collector):**

Run [`scripts/collect_just_volleyball_data.bat`](scripts/collect_just_volleyball_data.bat) (`v1.1`, also checks `Documents` save backups) to produce a scrubbed `JustVolleyball_Data_*.zip`, then upload that `.zip` through the **Upload Data** dialog or send it directly to OrangeW.

## Play-by-Play Sources

Play-by-play (PBP) rallies come from two sources:

1. `.vbtsess` VBT recordings (full contact telemetry). A `.vbtsess` recording always wins for a given `match_seed`.
2. `.vbr` replay contact events, reconstructed by `src/vbr_pbp.py` when no `.vbtsess` recording exists (`"src": "vbr"`).

Both the browser uploader and collector `v1.1` keep only contact events in `replays/vbr_replays.json` (no 3D ball positions or pose frames). Blocker metrics ignore `src == "vbr"` rallies because ~25-30% of non-combo blocks have no slot ID.

Check `.vbr` reconstruction against local `.vbtsess` recordings:

```powershell
python scripts/vbr_pbp_bench.py                                 # Gate 1: correlation table
python scripts/vbr_pbp_bench.py --collector-zip <bundle.zip>    # Gate 2: v1.1 round-trip
```

## Local Build

Requirements: Python 3 with `numpy`, `scipy`, `scikit-learn`, `zstandard` (plus `boto3` for S3-mode R2 sync and Node.js for `src/r2_sync.py verify`).

```powershell
pip install numpy scipy scikit-learn zstandard
```

Build `index.html` from local Godot userdata (`%APPDATA%\Godot\app_userdata\volleyball`), `data/pbp_archive.json.gz`, and any bundles in `data/submissions/`:

```powershell
python src/build_site.py
```

Build strictly from `data/submissions/` and `data/pbp_archive.json.gz` without local userdata:

```powershell
python src/build_site.py --no-local
```

Verify inline JavaScript syntax, privacy scrubbing, match floors, and OOF role-delta centering:

```powershell
python src/r2_sync.py verify --html index.html
```

## Upload Worker and CI Pipeline

- `worker/index.js`: Cloudflare Worker that validates uploaded `.zip` bundles (`<= 15 MB`, path allowlist, `manifest.json` checks, SHA-256 deduplication), stores them in R2 under `submissions/`, and triggers `.github/workflows/rebuild.yml` via `GITHUB_DISPATCH_TOKEN` (capped at 8/hour via `meta/dispatch_state.json`).
- `src/r2_sync.py`: seeds baseline data (`seed`), pulls `baseline/`, `corpus/community_corpus.json.gz`, and pending `submissions/` (`pull`), compacts processed uploads into `corpus/community_corpus.json.gz` (`compact`), and runs post-build checks (`verify`).
- `.github/workflows/rebuild.yml`: runs on push to `main`, Worker upload dispatch, 4-hour fallback schedule, or manual dispatch to pull from R2, build `_site/index.html`, run `src/r2_sync.py verify`, compact new uploads, and deploy to GitHub Pages.
