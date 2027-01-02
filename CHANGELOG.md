# What's New

## 2027-01-02 — Fairer Match EPA & MVP

- **Spikes that beat defenders or force scrambles now count properly in Match EPA:** Previously, **Match EPA** (the single-game points-added score on Match Recaps) only rewarded clean untouched kills and gave almost the exact same small penalty to every other swing, whether your spike scored off a diving digger, tool-blocked for a point, forced a wild out-of-system scramble, got cleanly dug, or got stuffed. Match EPA now scores each swing by what actually happened next: scoring off a failed dig or block touch earns real positive credit, forcing scrambles and overpasses hurts much less than getting cleanly dug, and getting stuff-blocked hurts more than a dug spike. Serves that shank off the receiver and soft blocks that set up a clean dig or force a missed cover now earn proper credit too.
- **High-level games stop dragging down Spikers and padding simple sets:** Before, Match EPA judged every touch against casual public-lobby averages, which pulled spikers negative in strong lobbies where defense is much tighter while giving setters and non-setter emergency sets easy free points. Match EPA now measures each kind of play against how that play normally goes at the same lobby level (keeping regular sets, 2nd-touch tips and attacks, and non-setter sets separate). In tough lobbies, **Match EPA** and **MVP** picks now reflect who actually swung the match instead of favoring setters by default, and the Match EPA hover breakdown notes this right in the header.

## 2027-01-01 — 100-Scale Ratings, Top Players & Contributor Badges

![Simple role ratings before and now on one shared 100-point scale](changelog/2027-01-01-norm-scale.svg)

- **One shared 100-point scale across all Simple role ratings:** Previously, **Spiker Eff** (overall hitting rating), **Setter Eff** (setting rating), **Libero Eff** (overall defense rating), **Serve Eff** (serving rating), and **Block Eff** (blocking rating) all had different score ranges, so a top setter's `+3.7` looked much smaller than a top spiker's `+10.8`, and most servers sat below `0.0`. In Simple mode, every role rating (plus **Receives**, **Digs**, **Disrupt** for how hard received serves knock passing off balance, **Compare**, **Player Card** role bars, hexagon hover numbers, and 14-day role trends) now uses one shared scale where **100** is an average qualified player in that role, **~117+** is Elite, and **~125+** is top 5%. Advanced mode still shows the raw per-100-play numbers.
- **Color-coded score pills & 5-role snapshot on Player Cards:** Role ratings now share one clean color scale (**130+** gold standout, **115–129** green, **95–114** neutral, **85–94** muted amber, below **85** soft red, and dashed gray for small samples) across Role Leaderboards, Compare, and Player Card skill bars (which now also mark the `100` average line and sort strongest roles first). Player Cards also show a compact 5-role snapshot strip (`SPK`, `SET`, `LIB`, `SRV`, `BLK`) right under the hexagon.
- **Cleaner Top Players leaderboard in Simple mode:** Replaced the near-duplicate `RAPM` column with **Offense** and **Defense** (which add up directly to **VPM**), renamed `EPA / 100R` to **Per-Touch** on the same shared `100`-point color scale, pulled **MMR** into its own sortable column, colored **VPM** with the 5-step tier scale instead of all bright green, and clarified the leaderboard toggle labels (**impact**, **skill rating**, **ranked**).
- **Replay Contributor badges (15+ uploads):** Players who have uploaded 15 or more replay bundles now get a green-glow Player Card banner, a **Contributor** badge, and a small green upload icon next to their name on leaderboards (Supporters who also upload 15+ keep their gold banner and show both badges).

## 2026-12-31 — True-to-Game Ball Physics & Aim-Snap Tracking

- **Ball landing physics now match the real game:** Match Recaps now track how spikes, float serves, topspin jump serves, tips, dumps, and curved shots actually fly and drop in Just Volleyball, instead of using rough curve guesses. Libero and defender reach grades on Match Recaps are now much sharper on hard floaters, curving cross spikes, fast jump serves, and short tips, and player jump dust on the floor can no longer overwrite where the ball actually landed.
- **Better contact snapshots on new replay uploads:** Replays uploaded through the browser now grab the frame right after contact so side-spin on spikes and serves is recorded reliably, and save each player's aim spot on hits and serves to help catch cursor-snap macros across community games (without uploading full match video or player animations).

## 2026-12-30 — Fairer Setter 2nd-Touch Scoring, Hexagon & Whiffs

- **Fairer Setter rankings on 2nd-touch tips and attacks:** Dumping or tipping on the second touch drops for easy points much more often against weaker backcourts, CPUs, or open 4v4 corners than against tough defenses or crowded 5v5 courts. **Setter Eff** (`S-Eff`, overall setting rating), `2T EPA` (2nd-touch scoring), `S-VPM` (setting impact per 100 rallies), and **Match Recap** setting scores now weigh how strong the opposing defense is on second-touch attacks, tips, and dumps, while leaving regular sets untouched. Setters who score on two against tough defenses move up, while piling up easy corner tips in softer lobbies no longer mega-boosts a setter's rating.
- **6-sided Player Card hexagon with distinct team role shape vs. global rank:** Replaced the old 5-role pentagon with a 6-sided hexagon covering **Spiking, Setting, Blocking, Serving, Digging, and Receiving**. In **team** (gold) mode, your shape shows the roles you actually carry for your team, combining your share of the team's workload with how efficiently you play each role (and your serving impact vs. teammates on Serving, with no raw aces). Flip to **pct** (blue) mode for your per-touch global percentile rank (`1st`–`99th`) on every skill, now guarded by minimum action floors so a single off-role game never spikes a skill to the 99th percentile.
- **7d / 14d / 1m / all windows & career outline in both modes:** Switch between your last **7 days**, **14 days**, **1 month**, or **all-time** games in either **team** or **pct** mode right in the chart header. On recent windows, a faint dashed outline shows your all-time shape behind your recent form, and hovering (or tapping on mobile) any point shows your team share, efficiency vs. teammates and all-time average, and key rate (True Hit %, Attackable %, Stuff %, Disrupt %, or Pass-to-atk %).
- **Confirmed spiker whiffs move from the setter to the spiker:** On new replay uploads, Match Recaps now catch both right-on-time whiffs and mistimed or mis-approached jumps on hittable sets. When a spiker jumps and whiffs a hittable set, the setter no longer takes a Match EPA penalty or a set error; instead, the missed swing and error move onto the whiffing spiker's **Attacks** and **Err** line.
- **High open-net pops no longer punish the passer:** When a passer pops up a high, playable first ball in bounds and teammates let it drop untouched, the passer now takes zero Match EPA penalty instead of half the blame. On replays with court snapshots, when a healthy teammate steps right under the ball and backs off or watches it hit the floor, that lost point moves onto that teammate (shown as a **dropped ball**), while teammates who hustled from far away are never penalized.
- **Cleaner long-match replays:** Fixed a browser replay bug where very long 3-set matches (past ~19.5 minutes) could attach a late block or deflection to the wrong player using an earlier frame.

## 2026-12-29 — Match Recap Roles, Serve Aces, Setter & Burnout Drops

![Team roles and complete simple box score in Match Recaps](changelog/2026-12-29-roles.svg)

- **Smarter team roles and complete simple box score in Match Recaps:** Match Recaps and player match histories now pick roles across each whole team instead of one player at a time, aiming for **2 spikers, 1 libero, and 1 setter in 4v4** (**2 spikers, 2 liberos, and 1 setter in 5v5**). Short or one-sided games will no longer stamp three liberos onto the same team, and the simple box score and **Match EPA** breakdown now show all attacks, sets, and assists for every player on the court (including non-setter sets/assists and setters' regular swings).

![Tough-lobby aces and steady pass disruption in SP-RAPM](changelog/2026-12-29-serve-aces.svg)

- **Tough-lobby aces and steady pass disruption matter more for Servers:** Aces drop sharply against strong passers compared to casual lobbies, so `SP-RAPM` (overall serve rating) now grades aces on a tough-lobby scale where scoring an ace against strong receivers counts just as much as piling up aces in easier lobbies, and puts slightly more weight on knocking passes out of system (`Disr-RAPM`, pure serve disruption).

![Fairer Setter grades on untouched drops and spiker whiffs](changelog/2026-12-29-setter-drops.svg)

- **Setters stop taking full blame for missed swings:** When a set goes untouched and drops in bounds or drifts past the sideline, a spiker missed or mistimed their jump more than half the time. **Setter Eff** (`S-Eff`, overall setting impact) and **Pure Set** now cut the penalty roughly in half on untouched dropped or wide sets, while keeping the full penalty on clear setter mistakes like hitting outside the antenna, line faults, or four-touch calls.
- **Spiker whiff breakdown on new replay uploads:** Replays uploaded through the browser now save a quick court snapshot right when an untouched second-touch set or high first-touch pop reaches hitting height. On those games, hovering a setter's **Set** score in the Advanced Match Recap splits dropped sets into **spiker whiffs** (a teammate jumped right on the ball and missed), **bad sets**, and **antenna/rule faults**.
- **Steadier single-match Setter scores & clearer labels:** One or two missed swings by a teammate no longer tank a setter's Match Recap score as hard, and the **err** tooltip now labels these as **set drop/faults** instead of **bad sets**.

![Open-net pops separated from shanks in Match EPA and Def](changelog/2026-12-29-open-drops.svg)

- **Fairer Match EPA and Pass & Dig counts on open-net pops:** When a setter (or defender) pops up a high, playable free ball or first-touch set and teammates hesitate or forget to attack it, **Match EPA** (`Pass & dig`) now cuts the blame in half instead of charging the whole lost point like a shank. Match Recap **Def** and **Pass & dig** hover details now separate those **open drops** from actual **lost** shanks.
- **Running out of stamina on the floor no longer excuses missed drops:** On Match Recaps with court snapshots, if a defender burns through all their stamina and gets stuck lying on the floor, they now take their full share of blame when an untouched spike or serve lands in their zone instead of shifting that drop onto teammates. New replay uploads also track being burnt out on the floor separately from normal dives and running on low stamina.

## 2026-12-28 — Fairer Serving, 14d Trends, Minimums & EPA Breakdown

![Serving now counts disruption alongside aces](changelog/2026-12-28-serve.svg)

- **Disruption now counts right alongside aces in tough lobbies:** Before, strong servers mostly got judged on aces, which naturally gave a big boost to players facing weaker passers. Now **Serve Eff** and `SP-RAPM` (overall serve rating) weigh knocking the other team off balance right alongside aces and faults, and adjust for how strong the opposing receivers are.
- **Better track of tough passes (now with dive & sprint tracking):** Serves get proper credit when they force a low shank, a tight overpass, the enemy setter to take the first ball, a non-setter to step in and set, a wild high-charge rescue set, or a deep pass past 11 m (worth even more when the passer has to dive). On replays with court snapshots, forcing **two or more defenders to dive or roll** or making the receiver **cover 4.5 m+ to reach the serve** now earns extra disruption credit too. A clean second-touch attack or tip by the setter counts against the server instead of looking like disruption.
- **New pure Disruption score and cleaner Disrupt %:** The Server leaderboard now shows `Disr-RAPM` / **Disrupt** (how much a serve disrupts passing even without scoring an ace) and an updated **Disrupt %** (how often a received serve stops a clean pass and set).

![Last 14d Role Trends example card](changelog/2026-12-28-trends.svg)

- **See your recent progress in every role:** Open any player's **Player Card → Roles** tab to compare their **last 14 days** straight against their own earlier games for Spiker, Setter, Libero, Server, and Blocker, along with everyday stats like kill %, error %, attackable %, serve passing, digging, ace %, fault %, and stuff %.
- **Quick 14d trend badges:** Your **matches** sidebar role cards (offense, setting, libero) and the **Advanced → Players** summary now show a short **14d** arrow badge only once you have enough recent plays, so improving players stand out even when all-time totals move slowly.

![Higher role leaderboard minimums: Before vs Now](changelog/2026-12-28-minimums.svg)

- **Higher minimums for Spiker, Setter, and Libero:** To stop short hot streaks from jumping near the top, main leaderboards now require at least **200 attacks & 750 rallies** for Spiker, **300 setting actions & 600 rallies** for Setter, and **200 first-contact passes & 750 rallies** for Libero. Smaller samples stay viewable with **Include <600R** or **Include <750R**.

![Match Recap EPA Breakdown example hover card](changelog/2026-12-28-epa-breakdown.svg)

- **See what drove your Match EPA:** Hover over (or tap on mobile) any player's **EPA** score in either the Simple or Advanced Match Recap to open a breakdown across Attacks, 2nd-touch plays, Sets, Blocks, Serves, and Pass & dig. Every row shows play counts, key moments like kills, errors, aces, stuffs, or assists, a quick bar, and numbers that add up exactly to your total EPA.
- **Guided tour across every Simple tab:** The welcome tour now walks through Home, Player Card, Role Leaders, Head-to-Head, and the top-bar tools, letting first-time visitors search for themselves right from Home, try out **Matches**, **Roles**, and **Duos** live, and pin their profile in one click. New visitors no longer get hit with the **What's new** popup before seeing the site (replay the tour anytime from **About** or **Quick guide** in the footer).

## 2026-12-27 — Cleaner Blocker Rankings & More Complete Match Recaps

- **Higher minimum and steadier Blk-Eff scores:** Players now need at least **50 blocks and 250 rallies** (up from 15 blocks and 100 rallies) to qualify for the Blocker leaderboard, and `Blk-Eff` (blocking impact per 100 blocks) leans more toward proven block volume so short lucky stretches stop jumping to the top of `Stuff%` (how often a block wins the point right away).
- **Fairer per-rally blocking stats:** `Blocks / 100R` and `BlkEPA/100R` (blocking impact per 100 rallies) now only count rallies where blocks were actually tracked, so longtime players with older replays are no longer penalized next to newer players.
- **More complete Match Recaps:** Back-to-back Rematch games now each keep their own play-by-play Match Recap instead of overwriting one another. Duplicate matches caused by slight computer clock differences or mid-match team swaps are now merged into one entry, and unfinished replays from early disconnects no longer clutter match history with empty recaps.
- **Home page updates:** Recent matches now show the 3 latest games by default (click **show more matches** to expand), and a new **Supporters** list sits at the top of the right column above **Top 3 by Role** with randomized supporter order and an orange owner star.

## 2026-12-26 — Fairer Player Ratings, Errors Column & Recap Fixes

- **Spiker scores make more sense:** Spikes that score off a block, get cleanly dug, or get stuffed now count differently instead of getting lumped together. You will also see `A-RAPM` (attack rating adjusted for how strong the defenders were) and how often a spiker sends over a free ball on 3rd touch.
- **Fairer Setter & Server scores:** Setter ratings now give proper credit for handling tough passes, count direct set points in your favor, and separate tight blocked sets from normal overpasses. Serving got its own scoring separate from Libero pass rules, adding `SP-RAPM` (serve rating adjusted for opposing receivers) along with how often a serve forces the enemy setter to pass first or a non-setter to set second.
- **Steadier Receive & Dig splits:** Overall Libero scores stay on the same scale, while separate Serve-Receive and Dig numbers jump around much less from one match to the next.
- **New Errors column on Match Recaps:** Simple box scores now show an **err** column next to **pts** counting each player's own unforced mistakes (bad serves, hits out or into the net, bad sets, and 4-touch or ball-handling faults), with a full breakdown on hover and cleaner team score banners. Getting stuff-blocked or failing to dig a hard spike stays separate.
- **More accurate names, Pass & Block recaps:** On replays with snapshots, Pass scores recognize low stamina, dive lockouts, and unsaveable rockets; blockers stop getting docked when a spike flies past them or a slow tip drops nearby; players who subbed in late on long trimmed replays or share a common name now link to their real profile; and same-second matches no longer merge into one oversized recap.

## 2026-12-24 — Redesigned Match Recaps, Player Card & Role Splits

- **Full-screen Simple & Advanced Match Recaps:** Opening any match now gives a clean Simple layout with team rating averages, an upset indicator, color-coded Spike/Set/Pass/Block bars, role-matched lineups, and a gold MVP marker. Toggle **Advanced** for full tables, team totals, and mid-match fill-ins.
- **True box score & new Block column:** Simple Match Recaps mirror the in-game scoreboard (`EPA · pts · attack · blk · set · ast · def`) with green/red `X / Y on plays` team bars, separated serves and setter 2nd-touch hits, hover breakdowns, and a dedicated **Block** column kept separate from Libero and Setter stats.
- **Fairer blocking & Libero recaps:** Fixed double-counting on broken blocks in standard replays, removed the bonus that skewed match-by-match Libero grades, and on matches with replay snapshots blended defender pass quality with own saves and nearby drops, speed-adjusted Block EPA, and shifted close missed-block drops off teammates' Pass scores onto the jumping blocker. Landing projections now model apex drop on tips/dumps and air drag on float serves.
- **Setter Pure Set vs 2nd-Touch Offense split:** Setter tables and Match Recaps break out regular sets from dumps and setter attacks alongside assists, with a quiet `*` marker on small-sample 2T rates under 10 plays. Fixed trimmed replays so missing 4th players and mid-match fill-ins show up on the right team (with `[CPU]` only for real bots).
- **Redesigned Player Card, Home banner & role icons:** Rating movement, a 24h to 30d trend graph, last 10 results, win rate, overall impact, points per game, and match count now live in one header with unified All/Ranked/Last 20/4v4/5v5 filters, scannable match rows, visual Offense/Setting/Libero cards beside the 5-role pentagon, and consistent role icons across the site.
- **Cleaner ratings & snapshot-ready uploads:** Removed outdated power and recency inputs from play-style groupings, sharpened block contact detection, and prepared replay uploads to capture compact key-moment court snapshots (positions and ball flight only).

## 2026-12-18 — Ranked Stats, Badges, Block Credit & Pinning

![Pin your player profile and see your stats move between updates](changelog/demo.webp)

- **Fairer Overall Impact (VPM):** Overall Impact now automatically picks the best balance between team results (adjusted for who you played against) and individual play scores each update, so strong players who face tougher lobbies stop getting dragged down.
- **Ranked-only leaderboards & player stats:** Switch the Home top-players toggle or a Player Card to **ranked** to see ranked win rate, skill rating, and impact scores built strictly from ranked matches. (Ranked samples are smaller, so expect bigger swings.)
- **New rank badges & cleaner cards:** Player Cards now display simplified custom badge icons for every tier from Novice through National. Placeholder initials avatars are gone from Player Cards, Duos, and pinned cards.
- **More accurate block credit:** Standard game replays now recognize which player made each block or deflection, unlocking far more blocking stats across the site.
- **Pin your profile (24-hour view):** Save your player card (or a friend's) in your browser for one-click access with no sign-in needed. Pinned cards now default to your combined movement over the past 24 hours.
- **Faster uploads & mobile fix:** Uploading big folders of replays runs much faster in your browser without freezing the page, and Player Card buttons now fit cleanly on narrow phone screens.
- **Clearer role pages & community links:** Setter tables now show how often surprise setter attacks (tips and dumps) win the point, blocking stats stay focused on spikers and blockers, and you can jump into the Discord from the About page or footer.

## 2026-12-13 — Simpler Role Pages

- **Plain-English role tables:** Cleaned up the Simple Mode columns so you can scan Spiker, Setter, and Libero stats at a glance without digging through advanced numbers.
- **More accurate match syncing:** Improved how shared replays from different players get matched up, keeping player histories cleaner and avoiding duplicate games.
