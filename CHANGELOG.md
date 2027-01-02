# What's New

## 2027-01-02 — Character Portraits, Cheater Blacklist & Fairer EPA

![Plays now score by what happens next](changelog/2027-01-02-play-ladder.svg)

- **Cheater blacklist & red shame profiles:** Confirmed cheaters are now permanently removed from all leaderboards, role podiums, and Match **MVP** awards. Their profiles stay up in red with a public warning banner and a **CHEATER** tag across Search and **Match Recaps**.
- **Latest character portraits on profiles:** Uploading your `volleyball` folder now includes your character's portrait images (flat images only, never your skin config or import code, with an opt-out checkbox in the upload window). Once you have 5+ recorded matches, your latest character shows up on your **Player Card**, **Pinned Home Card**, **Head-to-Head**, **Home #1 spotlights**, **Top Players**, **Role Leaders**, **Match Recaps**, and **Search**, and updates automatically whenever you save a new look in the Locker and re-upload.
- **Short games under 15 rallies excluded:** Leaderboards, **MMR**, role ratings, and **Match Recaps** now require at least 15 rallies. Tiny custom games and short late-join replay snippets no longer swing ratings or attach half-empty box scores and **MVP** badges to full matches (keep uploading normally; fuller copies from anyone else in the lobby still count).
- **Spikes off digs and blocks now count:** **Match EPA**, **Per-Touch** (`V-Eff`, overall per-touch rating), and **Block Eff** (`Blk-Eff`, net blocking rating) now score plays by what happens next instead of lumping non-kills together. Scoring off a failed dig or block earns real credit, forcing scrambles hurts less than clean digs, and stuffs hurt more.
- **Fairer Blocking and tough-lobby balance:** **Match EPA**, **MVP**, `V-Eff`, `Blk-Eff`, and `BlkEPA/100R` (blocking points per 100 rallies) now judge every play against your lobby's level instead of casual averages. Soft blocks that force an error or set up an easy dig now earn positive credit, and Player Card **Block EPA** bars match the new scale.
- **Top Players Per-Touch column fixed:** The Simple **Top Players** table and **Compare** view were accidentally showing per-rally points instead of per-touch (`V-Eff`), favoring high-touch setters. Every role is now compared per touch.
- **Player Card Hexagon fixes & JVB refresh:** Restyled both hexagon charts to match the rest of the site with a rounded stepped shape, flat JVB yellow and blue fills, role-colored corner dots, and bold lowercase labels. Also fixed a bug showing Spiking `True Hit %` 100x too small (like `0.3%` instead of `27.9%`), made it count kills off failed digs or blocks, matched **team** mode tooltips to the `100`-point scale underneath, and updated Advanced mode labels (including `A-RAPM`, overall hitting impact).

## 2027-01-01 — 100-Scale Ratings, Top Players & Contributor Badges

![Simple role ratings before and now on one shared 100-point scale](changelog/2027-01-01-norm-scale.svg)

- **One 100-point scale for all Simple roles:** Every Simple role rating (plus **Receives**, **Digs**, **Disrupt**, **Compare**, Player Card bars, and 14d trends) now shares one scale: **100** is average, **117+** is Elite, and **125+** is top 5%. Advanced mode keeps raw per-100-play numbers.
- **Shared color pills & 5-role snapshot:** Role pills now share one color scale (**130+** gold, **115–129** green, **95–114** neutral, **85–94** amber, below **85** red, dashed gray for small samples). Player Cards sort strongest roles first with a `100` line and add a 5-role strip (`SPK · SET · LIB · SRV · BLK`).
- **Cleaner Simple Top Players table:** Replaced duplicate `RAPM` with **Offense** and **Defense** (which add up to **VPM**, overall impact), put **Per-Touch** on the `100` scale, gave **MMR** its own column, and added 5-step color pills on **VPM**.
- **Contributor badges for 15+ uploads:** Players with 15+ replay uploads get a green-glow Player Card banner, **Contributor** badge, and upload icon on leaderboards (Supporters keep their gold banner and show both).

## 2026-12-31 — True-to-Game Ball Physics & Aim-Snap Tracking

![Ball flight paths now match the real game](changelog/2026-12-31-ball-physics.svg)

- **Ball landings match real game physics:** Match Recaps now model how spikes, float serves, topspin jump serves, tips, dumps, and curved shots actually fly and drop. Defender reach grades are sharper, and player jump dust no longer fakes ball landings.
- **Richer snapshots on new uploads:** Browser uploads now grab the frame right after contact for side-spin and save aim spots on hits and serves to help catch cursor-snap macros (no video or animations uploaded).

## 2026-12-30 — Fairer Setter 2nd-Touch Scoring, Hexagon & Whiffs

![6-sided Player Card hexagon comparing team and pct modes](changelog/2026-12-30-hexagon.svg)

- **6-sided Player Card hexagon (team vs pct):** Replaced the 5-role pentagon with **Spiking, Setting, Blocking, Serving, Digging, and Receiving**. Gold **team** mode shows what you carry for your team; blue **pct** mode shows your global per-touch rank (`1st`–`99th`), guarded by minimum action floors.
- **Recent form windows & career outline:** Switch the hexagon between **7d**, **14d**, **1m**, or **all** in either mode, with a dashed outline showing your all-time shape behind recent games. Hover or tap any corner for share, efficiency, and key rates.
- **Fairer Setter 2nd-touch scoring:** **Setter Eff** (`S-Eff`, overall setting rating), `2T EPA` (2nd-touch scoring), `S-VPM` (setting impact per 100 rallies), and Match Recaps now weigh how tough the defense is on dumps and tips. Scoring on two against tough defenses moves you up; easy corner tips in softer lobbies no longer inflate scores.

![Teammate misses move off setters and passers](changelog/2026-12-30-blame-transfer.svg)

- **Spiker whiffs move onto the spiker:** On new uploads, when a spiker jumps and whiffs a hittable set, the setter takes zero penalty. The missed swing and error move onto the whiffing spiker's **Attacks** and **Err**.
- **Open-net pops stop punishing passers:** High, playable first balls left untouched now give the passer zero Match EPA penalty. When a nearby teammate backs off or watches it drop, the lost point moves to them as a **dropped ball** (hustlers from far away are never blamed).
- **Fixed very long 3-set replays:** Browser uploads past ~19.5 minutes no longer attach late blocks or touches to the wrong player.

## 2026-12-29 — Match Recap Roles, Serve Aces, Setter & Burnout Drops

![Team roles and complete simple box score in Match Recaps](changelog/2026-12-29-roles.svg)

- **Smarter team roles & complete box scores:** Match Recaps now assign roles across each whole team (**2 spikers, 1 libero, 1 setter** in 4v4; **2 liberos** in 5v5) so short games stop stamping three liberos. Simple box scores now show every player's attacks, sets, and assists.

![Tough-lobby aces and steady pass disruption in SP-RAPM](changelog/2026-12-29-serve-aces.svg)

- **Tough-lobby aces earn equal Serve credit:** Aces are much harder against strong passers, so `SP-RAPM` (overall serve rating) now gives equal credit for aces in tough lobbies and puts slightly more weight on `Disr-RAPM` (knocking passes out of system).

![Fairer Setter grades on untouched drops and spiker whiffs](changelog/2026-12-29-setter-drops.svg)

- **Setters stop taking full blame for missed swings:** `S-Eff` (overall setting rating) and **Pure Set** cut the penalty roughly in half on untouched dropped or wide sets, while keeping full blame on clear rule faults (antenna, line, or four-touch).
- **Spiker whiff breakdown & steadier Set scores:** New uploads split dropped sets in Advanced **Set** hovers into **spiker whiffs**, **bad sets**, and **faults**. One or two missed swings no longer tank a setter's Match Recap, and the **err** tooltip reads **set drop/faults**.

![Open-net pops separated from shanks in Match EPA and Def](changelog/2026-12-29-open-drops.svg)

- **Open-net pops split from shanks:** High playable pops left untouched cut Match EPA blame in half instead of scoring like shanks, and **Def** / **Pass & dig** hovers separate **open drops** from **lost** shanks.
- **Stamina burnouts count on missed drops:** On tracked Match Recaps, burning all your stamina and lying stuck on the floor no longer shifts untouched drops in your zone onto teammates.

## 2026-12-28 — Fairer Serving, 14d Trends, Minimums & EPA Breakdown

![Serving now counts disruption alongside aces](changelog/2026-12-28-serve.svg)

- **Serve ratings weigh disruption alongside aces:** **Serve Eff** and `SP-RAPM` (overall serve rating) now reward knocking receivers off balance right alongside aces and faults, adjusted for receiver strength.
- **Better tough-pass tracking & Disrupt %:** Serves earn credit for shanks, overpasses, forcing the setter to pass first, non-setter sets, deep 11m+ passes, 2+ dives, or 4.5m+ sprints (clean setter 2nd-touch hits no longer count). Added `Disr-RAPM` (pure serve disruption) and a cleaner **Disrupt %**.

![Last 14d Role Trends example card](changelog/2026-12-28-trends.svg)

- **14-day progress in every role:** Open **Player Card → Roles** to compare your last 14 days against earlier games across all five roles, plus quick **14d** arrow badges on sidebar cards once you have enough plays.

![Higher role leaderboard minimums: Before vs Now](changelog/2026-12-28-minimums.svg)

- **Higher Spiker, Setter & Libero minimums:** Main leaderboards now require **200 attacks / 750 rallies** (Spiker), **300 setting actions / 600 rallies** (Setter), and **200 passes / 750 rallies** (Libero) to keep short hot streaks off the top. Smaller samples stay viewable via **Include <600R / <750R**.

![Match Recap EPA Breakdown example hover card](changelog/2026-12-28-epa-breakdown.svg)

- **Hover Match EPA for play-by-play breakdown:** Hover or tap any player's **EPA** on a Match Recap to see exact numbers from Attacks, 2nd-touch plays, Sets, Blocks, Serves, and Pass & dig.
- **Full guided tour across Simple tabs:** The welcome tour now walks through Home, Player Card, Role Leaders, Head-to-Head, and profile pinning, without showing the What's New popup to brand-new visitors first.

## 2026-12-27 — Cleaner Blocker Rankings & More Complete Match Recaps

![Higher Blocker cutoffs and cleaner Match Recaps](changelog/2026-12-27-blocker-min.svg)

- **Higher Blocker minimum & steadier scores:** Blocker rankings now require **50 blocks & 250 rallies** (up from 15 / 100), and `Blk-Eff` (blocking impact per 100 blocks) leans more on proven volume so lucky `Stuff%` (instant point blocks) streaks stop jumping to the top.
- **Fairer per-rally blocking stats:** `Blocks / 100R` and `BlkEPA/100R` (blocking impact per 100 rallies) now count only rallies with block tracking, stopping older replays from dragging down longtime players.
- **More complete Match Recaps:** Back-to-back rematches stay separate, duplicate uploads merge into one game, and unfinished early-disconnect replays are skipped.
- **Cleaner Home layout & Supporters list:** Home shows the 3 latest matches by default (click **show more matches** to expand) and adds a **Supporters** list above **Top 3 by Role**.

## 2026-12-26 — Fairer Player Ratings, Errors Column & Recap Fixes

![New Errors column on Match Recaps](changelog/2026-12-26-err-col.svg)

- **New Errors (err) column on Match Recaps:** Simple box scores now show **err** next to **pts** for unforced mistakes (bad serves, hits out or into the net, bad sets, and handling faults), with a breakdown on hover. Stuffs and missed digs stay separate.
- **Smarter Spiker, Setter & Server scores:** Spikes now separate tools, clean digs, and stuffs, adding `A-RAPM` (overall hitting impact) and free-ball rate. Setters earn tough-pass credit and direct set wins, and Serving gets its own `SP-RAPM` (overall serve rating) plus setter-forced rates.
- **Steadier Receive & Dig splits:** Overall Libero scores stay on the same scale, while Receive and Dig splits swing much less game to game.
- **Sharper Pass, Block & player matching:** Tracked Match Recaps account for low stamina, dive lockouts, and unsaveable spikes; blockers stop losing points on spikes past them or slow tips; and late subs or shared names match to the right profile.

## 2026-12-24 — Redesigned Match Recaps, Player Card & Role Splits

![Full-screen Match Recaps and true box score](changelog/2026-12-24-recap-layout.svg)

- **Full-screen Simple & Advanced Match Recaps:** Matches now open in a clean Simple layout with team averages, upset tags, role bars, and a gold MVP marker, plus an **Advanced** toggle for full tables and fill-ins.
- **True scoreboard & dedicated Block column:** Simple Match Recaps mirror the in-game scoreboard (`EPA · pts · attack · blk · set · ast · def`) with team play bars, hover breakdowns, and a separate **Block** column.
- **Fairer Block & Libero recaps:** Fixed double-counted block breaks, blended pass quality with saves and nearby drops on tracked replays, added speed-adjusted Block EPA, and improved tip and floater landing paths.
- **Pure Set vs 2nd-Touch split & trimmed replays:** Setter stats break out regular sets from dumps and 2nd-touch hits alongside assists, and trimmed replays place late fill-ins on the right team.
- **Redesigned Player Card & role icons:** Combined rating movement, trend graph, last 10 games, filters, role cards, pentagon, and consistent role icons into one clean header.
- **Cleaner play styles & snapshot uploads:** Sharpened block detection and prepared browser uploads to save compact court snapshots (positions and ball flight only).

## 2026-12-18 — Ranked Stats, Badges, Block Credit & Pinning

![Pin your player profile and see your stats move between updates](changelog/demo.webp)

- **Fairer Overall Impact (VPM):** Automatically balances team results and individual plays so strong players in tough lobbies stop getting dragged down.
- **Ranked-only leaderboards & profiles:** Switch Home or any Player Card to **ranked** to filter win rate, rating, and impact strictly to ranked games.
- **New rank badges & cleaner cards:** Added custom icons from Novice through National and removed placeholder initials avatars.
- **Better block credit on standard replays:** Standard game replays now detect which player made each block, unlocking far more blocking stats.
- **Pin your profile (24h movement):** Save your Player Card in your browser with no sign-in to track your 24-hour movement in one click.
- **Faster uploads & mobile fixes:** Large replay folders upload without freezing the browser, and Player Card buttons fit cleanly on phones.
- **Clearer role pages & Discord link:** Added setter 2nd-touch win rates, kept blocking focused on spikers/blockers, and linked the Discord in About and the footer.

## 2026-12-13 — Simpler Role Pages

- **Plain-English role tables:** Cleaned up Simple Mode Spiker, Setter, and Libero columns so you can scan them at a glance.
- **Cleaner match syncing:** Improved matching of shared replays across players to prevent duplicate games.
