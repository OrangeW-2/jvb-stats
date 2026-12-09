# Just Volleyball Stats

Static analytics site for Just Volleyball. Computes Elo, Bradley-Terry MMR, Box BPM, Markov EPA, Rally RAPM, VPM, V-WAR, and others.

Live site: https://orangew-2.github.io/jvb-stats/

## Requirements

- Python 3
- `numpy`, `scipy`, `scikit-learn`, `zstandard`

```powershell
pip install numpy scipy scikit-learn zstandard
```

## Usage

Build `index.html` from local Godot userdata (`%APPDATA%\Godot\app_userdata\volleyball`) and any `.zip` bundles in `submissions/`:

```powershell
python build_site.py
```

Build strictly from `submissions/` without local userdata:

```powershell
python build_site.py --no-local
```

## Play-by-Play Sources

Play-by-play (PBP) rallies come from two sources:

1. `.vbtsess` VBT recordings (full contact telemetry). A `.vbtsess` rally always wins for one `match_seed`.
2. `.vbr` replay events, reconstructed by `vbr_pbp.py` when no `.vbtsess` recording exists. These rallies carry `"src": "vbr"`.

Collector `v1.1` keeps only contact events in `replays/vbr_replays.json` (no 3D pose frames, no 3D ball positions). Blocker metrics ignore `src == "vbr"` rallies, because about 25-30% of non-combo blocks have no slot ID.

Check the reconstruction against local `.vbtsess` recordings:

```powershell
python vbr_pbp_bench.py                                 # Gate 1: correlation table
python vbr_pbp_bench.py --collector-zip <bundle.zip>    # Gate 2: v1.1 round-trip
```

## Collecting Player Data

Option 1 (script):

Run `collect_just_volleyball_data.bat` on Windows to package a player's Just Volleyball data into a `.zip`, then drop the `.zip` into OrangeW's DMs.

Option 2 (manual):

Open `%APPDATA%\Godot\app_userdata\volleyball`, zip the `replays` and `data` folders (zipping `replays` alone works for match records; including `data\profiles.json` adds Steam IDs and box-score stats), and send the `.zip` to be placed in `submissions/`.
