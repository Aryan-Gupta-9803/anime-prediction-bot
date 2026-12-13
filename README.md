# Anime Prediction Bot

Discord bot for the weekly top-10 anime chart prediction game. Members guess the chart, hosts enter
the real result, and the bot scores everyone and posts standings. It replaces the manual Excel
workbook. Data lives in a small SQLite file on the host, and the bot posts a backup copy of that file
to a private Discord channel after changes. If the host ever loses its disk, a fresh start restores
itself from the newest backup, and `/restore` lets a host roll back by hand.

## How a season runs

1. **`/setup`** (once): pick the announcements channel and the picks channel.
2. **`/start [rule]`**: paste the season's anime titles (10 or more, one per line) and optionally choose a season rule
   (below). The list and the rule are posted in announcements.
3. **Open a week**: `/event-template` (saved points such as Standard 2/1), `/new-event` (custom points;
   `save_as` keeps them as a template).
4. **Members `/pick`**: fill in the `rank-1` to `rank-10` fields (titles are suggested as you type). A rank you leave
   out keeps the member's current pick, or their last picks from an earlier week, so `/pick rank-3: Bleach` changes
   only that rank (see below). Valid picks are posted in the picks channel and updated in place when changed. Picks
   are public by design.
5. **`/lock`** when you're ready. Nothing closes automatically. `/unlock` undoes it (not after `/end-season`).
6. **`/end-week`**: enter the real top 10 in a two-step form (or fix single ranks with the `rank-` fields). Everyone is scored;
   results and season standings are posted, and a backup is saved. Run it again to correct a mistake.
7. Repeat 3 to 6 each week.
8. **`/end-season`** when the season is over: posts the full final leaderboard with the champion(s), locks everything
   and stops new weeks from opening. Then **`/reset`** (backs up first, asks to confirm) and `/start` the next one.

`/help` explains the game to members, with live status for the open event. `/help-admin` is the host guide: a
setup checklist (including backup status), the lifecycle, a command list and how to fix mistakes.

## Commands

| Command | Who | What |
|---|---|---|
| `/pick [rank-1 ... rank-10]` | anyone | Submit or change your picks with the rank fields; with none filled in it shows your current picks |
| `/my-score [week]` | anyone | Your points with a per-pick breakdown (private) |
| `/leaderboard [week]` | anyone | Season or per-event standings with your rank (private) |
| `/anime-list` | anyone | The titles you can pick from (private) |
| `/help` | anyone | How to play and what's open right now |
| `/help-admin` | host | Setup checklist, lifecycle, commands, fixing mistakes |
| `/setup` | host | Choose announcements and picks channels; warns about missing bot permissions |
| `/start [rule]` | host | New season: paste the valid titles and optionally pick a season rule (refused if a season is already running) |
| `/season-rule rule` | host | Set or change the season's rule mid-season (applies to weeks scored from then on) |
| `/add-anime` `/remove-anime` | host | Adjust the title list mid-season |
| `/event-template template [type] [note] [rank_multipliers]` | host | Open a week with a saved scoring template (type: standard, special, ups and downs, or gear 5) |
| `/new-event exact_points partial_points [type] [note] [save_as] [rank_multipliers]` | host | Open a week with custom scoring (same types) |
| `/set-points exact_points partial_points [week] [rank_multipliers]` | host | Change a ranked week's scoring (then `/end-week` to re-score) |
| `/list-templates` | host | Show saved scoring templates |
| `/lock` `/unlock` | host | Close or reopen picks (posts a notice in announcements) |
| `/end-week [week]` | host | Enter the real chart (ten-box form or rank fields), score everyone, post results, back up |
| `/end-season` | host | Post the final leaderboard, lock the season, stop new weeks (asks first if a week is unscored) |
| `/backup` | host | Post a backup file to the backup channel right now |
| `/restore [file]` | host | Replace all data from the newest backup, or from a file you attach (asks to confirm) |
| `/export` | host | Get everything as an Excel file (private to you) |
| `/reset` | host | Back up, then clear the season for a new one (asks to confirm) |
| `/santa-help` `/santa-status` | anyone | Secret Santa: the guide, and your own progress (private) |
| `/santa-start announcements welcome forum` `/santa-admin` `/santa-gift [member] [anime] [note]` `/santa-reroll member` `/santa-remove member` `/santa-restore [file]` | owner | Secret Santa (below) |

"Host" means anyone with the Manage Server permission or the role named by `ADMIN_ROLE_NAME` (default `Event Host`).

### Validation

Members' rank fields and the host's results form follow the same rules. **A rank may be left empty, but anything
filled in must be a title from the season list, and no title may appear twice.** If any filled field is wrong the whole
submission is refused and nothing is saved (an earlier pick stays untouched); mistakes get a "Did you mean...?" hint and
name the rank. Matching ignores case, spacing, curly quotes and a leading `1.`. At least one rank must remain filled.
In the host's two-step results form the first step is checked immediately, the halves are checked against each other at
the end, and "Save, keep 6-10 as they are" skips the second form for small edits.

The host's real chart is held to the same rule, so a typo can't reach the leaderboard. If a title genuinely charted
but isn't on the list, run `/add-anime` and then `/end-week` again. Empty chart spots are allowed (nobody can score on
them) and are reported back.

Discord allows at most five text boxes in one form, which is why the results form has two steps.

### Quick edit

`/pick` and `/end-week` also have ten optional fields, `rank-1` to `rank-10`. Click a field and start typing: matching
titles are suggested (any part of the title, any case, 25 at a time) along with `(leave empty)`. Fill in only the
ranks you want to change and the rest keep their title, taken from the member's pick this week, or their last picks
if they haven't picked yet (for `/end-week`: the saved results). Placing a title that is already at another rank moves
it and leaves the old rank empty; the private reply lists what changed and what moved. The same validation applies
(every filled field must be a listed title, no repeats, at least one rank must remain), so a typo refuses the whole
edit. `/pick` with no fields shows the member's current picks and how the fields work; `/end-week` with no fields opens
the two-step results form, pre-filled with the saved results.

### Remembered picks

Each member's most recent picks are remembered, separately from the season, so a new week (and the week after a
`/reset`) starts from them: any rank you leave out of `/pick` keeps that title. Titles that are no longer on the list
are left blank, and `/pick` names each one and its rank. This week's own pick always wins over the remembered one.

### Scoring

Each week is two flat numbers: points for an exact position match and points for a title that is on the chart but
in a different spot. This is the same arithmetic as the original workbook. Two templates ship, read from the real
Summer 2026 sheet:

| Template | Exact | Wrong spot |
|---|---|---|
| Standard | 2 | 1 |
| First Week Advantage | 5 | 2 |

### Points by rank and Gear 5

Every week scores two numbers: points for an exact spot and points if the title is on the chart elsewhere. Pass
`rank_multipliers` to `/new-event`, `/event-template` or `/set-points` to make chosen ranks pay more: `5:5` makes
rank 5 pay 5x, and `5:5, 1:2` sets two ranks (`rank:factor`, ranks 1-10, factor 0-100 as a whole number). With 2 and 1 as
the base numbers, `5:5` means an exact rank 5 pick earns 10 and one that is on the chart in another spot earns 5. A
rank's points belong to the slot a member picked it in, and the announcement lists the weighted ranks under "Points by
rank". Templates only store the two base numbers. `/set-points` replaces the whole matrix (it says so if it resets
one), so repeat `rank_multipliers` there to keep it. The Minority Multiplier only ever touches ranks 1-3.

**Gear 5** (`week_type: gear 5`) is a ready-made version: rank 5 pays 5x, with its own announcement line. It combines
with `rank_multipliers` (what you type wins for that rank) and `/set-points` keeps rank 5 at 5x. In code it is an
event type with `position_multipliers`, so a new weighted event is one entry in `event_types.py`.

### Ups and Downs weeks

An event type for a one-off week: open it with `/event-template` or `/new-event` and `type: ups and downs`. Members make
their normal ranked picks **and** guess how many titles will climb (`ups`) and how many will fall (`downs`) compared
with the previous week's chart: `/pick rank-1: Title ... ups: 3 downs: 4`. Each guess is worth 5 points when exact, 4 if
off by 1, 3 if off by 2, and so on down to 0, separately for ups and for downs. The ranked picks score as usual (the
template's points, plus the season rule if one is set) and the Ups and Downs points are added on top.

- **What counts:** a title is an *up* if it sits at a better rank than on last week's chart and a *down* if it sits at a
  worse one; it has to be on both charts. New entries and titles that dropped off don't count (two switches at the top of
  the Ups and Downs section in `scoring.py` change that, and the announcement text follows them).
- **Last week must be scored first.** The week it compares with is the event right before it. Starting the event, and
  `/end-week`, both refuse until that week has results, and the announcement shows that chart for reference. If you
  correct that earlier chart after the Ups and Downs week is scored, `/end-week` tells you to re-score the later week.
- **`/pick`:** Discord can't hide options, so `ups` and `downs` are always listed (0-10, optional). In an ordinary week
  they're refused; in this week both are needed the first time, and after that a member can change either on its own.
  Together they can't exceed 10. They aren't carried over to other weeks.
- The results post lists which titles went up, down, stayed, are new or dropped off, and `/my-score` shows each guess
  against the actual count.

### Season rules

`/start` takes an optional **rule** that applies to every week of that season (`/reset` clears it). It's announced with
the list, shown on each week's announcement and in `/help`, and used whenever a week is scored or re-scored. Rules live
in `season_rules.py`: add a scoring function and one entry in `RULES` and it appears in `/start` by itself.

**Minority Multiplier** (the first one): each player's own top 3 picks (ranks 1-3) can earn a bonus multiplier from
how few players had that same title in their own top 3. 40% of players or more: 1x. Only one player: 3x. In between
it slides in a straight line, rounded to the nearest 0.5x; with 10 players that is 1 player 3x, 2 players 2.5x,
3 players 1.5x, 4 or more 1x. The multiplier applies to the points that pick earns (exact spot or wrong spot) and is
not rounded, so a score can have a half point (a 1-point wrong-spot match at 1.5x is 1.5). It never touches
penalties, picks that earn nothing, or ranks 4-10, and a title in someone's ranks 4-10 doesn't count toward its
popularity. Weeks with fewer than 5 players have no multipliers. The results post lists each title that earned a bonus
and its multiplier, and `/my-score` shows it on the rows it changed. The knobs (`MAX_MULTIPLIER`, `CROWD_SHARE`,
`BONUS_RANKS`, `MIN_PLAYERS`) are at the top of the Minority Multiplier section in `scoring.py`.

`/season-rule` changes the rule mid-season (it posts the new rule in announcements). Weeks already scored keep their
scores until you re-run `/end-week week:<id>` for them; weeks scored from then on use the new rule.

Not built: the joker weeks and the unused "RESERVED" upper/lower-half idea from the original workbook. The awards
ballot was removed (git history has it, up to commit `fc01656`); its database tables stay so old backups restore.

## Secret Santa

A second event in the same bot. Members sign up on one pinned hub message with a secret alias. After the shuffle each
Santa sees who they're gifting, sends **one anime**, and the owner posts it, signed with the Santa's alias, into the
receiver's forum thread. The receiver rates it and guesses who their Santa is. Santas stay anonymous until the reveal.

**Points:** a Santa earns the rating their anime was given (1 to 10). A receiver earns 5 for guessing their Santa. An
unrated or unposted gift scores nothing.

**Stepping in for a quiet Santa:** `/santa-gift` lists who still has no anime (receivers only, never their Santas).
Choose a `member` to see their list link and tastes, then add an `anime` (and a note) to give it. Once the threads are
open it is posted at once; before that it goes out with everyone's. The post says the host is standing in and still shows
the Santa's alias, so the receiver can guess them for 5 points. The host's pick earns the Santa nothing. Until it is
posted you can change it, and the Santa's own gift replaces it; a gift a Santa has already sent can't be overridden.

**Already seen it:** `/santa-reroll member:` (the member is the receiver) DMs their Santa to send a different anime.
What the Santa sends goes into the receiver's thread at once and clears the old rating, so the new one is rated and
scored instead. Until then the old post stays, `/santa-gift` lists them, and you can give one yourself. The old anime is refused.

**For everyone** (answers are private): `/santa-help` explains the event, and `/santa-status` shows your own sign-up,
who you're gifting, your gift and your thread. Before the reveal it never says who your Santa is, or whether they have
sent anything that isn't in your thread yet. Every message a member sees ends with who to DM about problems
(`CONTACT` in `santa_ui.py`).

**Only the bot's owner** (the account that owns its Discord application) can run the other commands and the panel. The
Event Host role and Manage Server don't grant them. The owner organises and isn't meant to play.

**Starting:** `/santa-start announcements:#channel welcome:#channel forum:#forum` posts and pins the hub in the
announcements channel. Each new sign-up is welcomed in the welcome channel with one of ten random messages that tags
them (the list is `WELCOMES` in `santa_ui.py`). Notices and the reveal go to announcements, watch threads to the forum.

**Command center:** `/santa-admin` shows a private panel with the status and a button for everything: Shuffle, Post Now,
Set Time, Cancel Time, Remind, Check DMs, Reveal, Reset, and a menu to remove someone before the shuffle. It asks before
anything that can't be undone, only offers what the current stage allows, and hides its buttons while it works.

| Step | Owner does | Members do |
|---|---|---|
| 1. Sign-ups | `/santa-start` | **Register**: alias, AniList/MAL link (or, with neither, their top 10 anime), likes, dislikes (editable until the shuffle) |
| 2. Matching | **Shuffle** (3 or more people) | **View My Match**, then **Submit Gift** (hub) or **Send Gift** (DM) |
| 3. Watching | **Post Now** or **Set Time** | **Rate** and **Guess My Santa** in their own thread |
| 4. Reveal | **Reveal** | See every Santa, rating, guess and the leaderboard |

**Testing first:** start with test channels and a test forum, rehearse with three people, press Reset, then run
`/santa-start` again with the real ones. **Reset** sends you a backup, erases the sign-ups, closes the hub and forgets
the channels; old threads stay, with dead buttons, so delete them yourself. Running `/santa-start` with a different
announcements channel or forum while people are signed up moves the event and keeps them, after asking. Once threads are
open the forum can't change (unless it was deleted).

**Channel permissions for the bot:** View Channel, Send Messages and Embed Links in announcements (Pin Messages to pin
the hub); View Channel and Send Messages in the welcome channel; in the forum View Channel, Send Messages (this creates
posts), Send Messages in Threads and Embed Links. Turn off "require tags" there, or `/santa-start` refuses it.

**Direct messages:** the bot messages a member when they sign up, sends each Santa their match after the shuffle, tells
them when their gift goes up, and on **Remind** nudges Santas who owe a gift and receivers who haven't rated. Every DM
carries the member's card and a **Send Gift** button. Closed DMs stop nothing: the hub buttons show the same things, and
the panel lists who can't be reached (**Check DMs** retries them).

**Nothing is posted in the forum by itself.** Press **Post Now**, or **Set Time** and type a time in India time
(`20:00` for the next 20:00, or `24-12 20:00` as day-month). One time can be set at once; a new one replaces it, and
**Cancel Time** or posting now clears it. A time that passed while the bot was off is posted at the next start. If a
set-time posting gets nowhere (Discord refusing, say), the bot sets it again 10 minutes later until it works or you
cancel, and DMs you once about it.

- Each run gives **every participant** a thread named after them, and posts every waiting gift. Someone whose Santa
  hasn't sent one gets an "on its way" post; the gift lands in that thread on a later run. A deleted thread is made
  again on the next run. The owner sees which Santas are missing before confirming.
- The first run pings every participant in the announcements channel. Each receiver is also mentioned in their thread.
- A gift can be changed until it is posted. A rating and a guess can change until the reveal. Only the receiver can use
  the buttons in their thread.
- **Reveal:** every alias and Santa, ratings, guesses and the leaderboard go to the announcements channel, and each
  thread is told its Santa. If it stops partway, the panel says how much is already visible; revealing again posts the
  whole list.
- **Someone left the server** before the shuffle: `/santa-remove`, then type their name and choose the suggestion. The
  bot doesn't notice leavers by itself.
- **Anonymity:** reading a thread is invisible, but commenting, reacting or following it shows your name, so Santas who
  want to stay hidden should only read. Whoever has the server's files or the backup DMs can read every match.

**Data and backups:** Secret Santa lives in its own file, `data/santa.db`. `/backup`, `/restore`, `/export` and
`/reset` don't include it, because backup-channel readers would see the matches. Instead the bot **DMs the file to the
owner** after the shuffle, each posting and the reveal, on shutdown, and at most hourly after other changes.

**Restoring:** `/santa-restore` brings back the newest of those DMed backups that has sign-ups, or the file you attach.
It asks first, DMs you a backup of what is there now, replaces the event, clears any saved posting time and rewrites the
hub (run `/santa-start` if that hub message is gone). Anything posted after the backup was made may be posted again.

**Updating from the first version** (three to five picks): the database is carried over on the first start, and the old
file is kept as `data/santa-before-update.db`. Sign-ups, matches, threads and guesses stay; the pick that was showing
becomes the gift and waits to be posted again, so press **Post Now** once (this also renames the old threads, whose names
showed aliases; archived ones are reopened for it, and the panel says if a rename fails). A Santa whose picks had all
been seen sends a new one. Run `/santa-start` once to choose the welcome
channel; until then welcomes go to announcements. Old Accept / Already Seen It buttons just say they're out of date.

- **If it can't start** (a damaged file, say), the console says so and the prediction game runs without it.
- **Limits:** one event at a time. After the shuffle nobody can be added or removed.

## Backups

- **What:** a consistent copy of the whole database, posted as a file (`prediction-backup-YYYYMMDD-HHMMSS.db`) to the
  channel in `BACKUP_CHANNEL_ID`. It's a normal SQLite file. For something you can open in Excel, use `/export`.
- **When:** the moments that matter, plus a weekly safety net. A backup is posted when a week is scored
  (`/end-week`), at `/end-season`, before `/reset` and `/restore`, on `/backup`, on a clean shutdown, and **once every
  7 days** if anything else changed since the last one (`BACKUP_EVERY_DAYS`). Check `/help-admin` for the last backup
  and when the next is due, or a `[todo]` if the channel can't be written to.
- **Kept:** the newest 50 automatic backups (`BACKUP_KEEP`). Backups from `/backup`, `/end-season`, `/reset` and
  `/restore` are never deleted automatically.
- **Restore by hand:** `/restore` uses the newest backup that has data in it (so it skips the empty one posted after a
  `/reset`). To roll back further, download an older file from the channel and run `/restore` with it attached. A
  damaged or unrelated file is refused, and what you're replacing is saved first, so a restore can itself be undone.
  Run `/backup` once you're happy, so the restored data becomes the newest backup.
- **Restore automatically:** if the bot starts with no database (a new host, or the disk was wiped), it restores the
  newest backup before doing anything else. If it can't read the channel or download that file at that moment it refuses
  to start (and tries again on the next start) rather than running empty or falling back to older data.
- **Only the bot's own files are picked automatically.** A backup someone else uploads to the channel (an edited copy,
  say) is ignored unless a host attaches it to `/restore`. The same applies after moving to a new bot account: attach
  the newest file once.
- **The trade-off of a weekly schedule:** everything is safe once a week is scored, but picks and edits made since the
  last backup exist only on the host's disk. If the disk is lost mid-week, they are gone (a week at most; less if you
  ran `/backup`). Set `BACKUP_EVERY_DAYS=1` for a daily safety net.
- **Keep the channel private.** Backups contain usernames, Discord IDs and everyone's picks.

## Setup

You need Python 3.10 or newer.

### 1. Discord bot
1. In the [Developer Portal](https://discord.com/developers/applications), create an application, add a Bot, copy its
   token. No privileged intents are needed.
2. Invite it with this link (replace `YOUR_APP_ID`); it asks for View Channels, Send Messages, Embed Links, Attach
   Files and Read Message History:
   `https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot%20applications.commands&permissions=117760`
3. Give your hosts the `Event Host` role (or Manage Server).
4. Create a **private** channel (for example `#bot-backups`) that only hosts and the bot can see. Make sure the bot
   has View Channel, Send Messages, Attach Files and Read Message History there.
5. Turn on Developer Mode (Settings, Advanced), then right-click your server and the backup channel and choose Copy ID.

### 2. Configure and run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in the three IDs/tokens
python bot.py
```
`.env` needs `DISCORD_TOKEN`, `GUILD_ID` (the bot only works in that one server) and `BACKUP_CHANNEL_ID`.
`DATA_DIR` (default `./data`) is where the database file lives; `BACKUP_EVERY_DAYS` (default 7) sets the weekly safety net. The bot logs what it did at startup, e.g.
`Fresh install with no backups yet: starting empty` or `Synced 31 slash commands to the server`.

### 3. First-run checklist (in a test server or channel)
1. `/setup`, then `/help-admin`: everything under Setup status should read `[ok]` except the anime list.
2. `/start` with 10 or more titles, then `/event-template Standard`.
3. `/pick` with a deliberate typo (expect rejection), then correctly (expect a post in the picks channel).
4. `/pick rank-1: ...` again with just one field (the other ranks stay, and the post should update, not duplicate), `/lock`, `/end-week`.
5. `/end-week` already posted a backup of the scored week to the backup channel; run `/backup` for another. `/help-admin` shows the last one.
6. `/export` for the Excel copy, then `/reset` and `/restore` to see the round trip.

## Deploying (Wispbyte, or any host that runs one Python file)

1. Create the server with Python 3.10 or newer, upload [`hosting/wispbyte_start.py`](hosting/wispbyte_start.py) as
   `start.py` and set it as the main file.
2. Add a `.env` file there with `DISCORD_TOKEN`, `GUILD_ID` and `BACKUP_CHANNEL_ID` (and optionally the other settings
   in `.env.example`).
3. Start it. On every start the launcher resets the server's code to the newest commit on GitHub's `main` branch,
   installs the pinned packages in `requirements.txt` and runs the bot. `.env`, `data/` and the server's `start.py` are
   left alone; an edit made on the server to any file that is in the repo is overwritten. A push goes live at the next
   restart. If GitHub can't be reached, the console says "Could not update from GitHub" and the old code runs. (The
   launcher is stored under another name on purpose: a tracked `start.py` would be overwritten by a push, and deleted by
   a rollback.)
4. If the host's disk is wiped, the bot restores from the backup channel on the next start.
5. If Discord is refusing the server's address at startup (error 429, which happens on shared hosts), the bot waits 10
   minutes and tries again instead of quitting. Leave it running.

Run exactly one instance, and stop any copy on your own machine first. Two instances would each keep their own
database and both post backups.

## Adding to the bot later

**A new field on `/pick`** (for example a "hot take" title in a special week):
1. Declare it as a `PickField` in `event_types.py` and list it in `fields=` of the event type(s) that use it. A field has
   a name, a label, a one-line help text and a kind: a whole `int` (with min and max), a season `title`, one of a fixed
   list of `choice`s, or free `text`. It can be required (needed the first time a member picks in that event) or optional.
2. Add a parameter with the same name to `/pick` in `cogs/user.py`, with a matching type (`app_commands.Range[int, lo, hi]`
   for a number, `str` for the rest). Discord needs every option written into the command, so this one line can't be
   skipped; its description, title suggestions and fixed choices come from the declaration.

Everything else is automatic: checking what the member typed (the whole `/pick` is refused if anything is wrong), keeping
a value when they edit something else, saving it, showing it on their post and in the bare-`/pick` guide, and refusing it
in weeks that don't use it. The values live in one generic table (`pick_extras`), so a new field never needs a database
change, and older backups still restore. `tests/test_pick_fields.py` fails if the declarations and `/pick` disagree.
Discord allows 25 options on a command; `/pick` has the ten ranks plus the extra fields.

**A new event type** (an `EventType` in `event_types.py`): its name, its fields, and optional hooks for a rule across
fields (`check`), reasons it can't start or be scored yet (`start_problem`, `score_problem`), extra announcement text
(`announce`) and extra points plus a results-post section (`score`). It then shows up in `/event-template` and
`/new-event` by itself. `tests/test_pick_fields.py` has a made-up "Bonus Round" event doing all of this as a template.

**A new season rule** goes in `season_rules.py` (see Season rules above).

## Check-in DMs (is the bot alive?)

The bot DMs its owner (whoever owns its Discord application; set `ALERT_USER_ID` for someone else) when it starts, every
24 hours after that, and when it shuts down cleanly (a stop signal from the host). Each message says how long it's been up,
what event is open with how many submissions, and when the last backup was. A bot can't report that it has died, so the
real warning is a check-in that doesn't arrive: no message for a day means the bot or its host is down. A crash or a
host that kills the process won't send the goodbye, which is exactly when the missing check-in matters. Discord must
allow DMs from server members for it to arrive; `/help-admin` shows when the last one was sent or why one failed, and
`HEARTBEAT_DM=off` turns it off. To find out within minutes instead of a day, an outside uptime monitor is needed.

## Limits worth knowing

- One server, one season at a time. Two hosts opening a week in the same instant could both succeed.
- Discord must be answered within 3 seconds when a form opens; the database is local, so this isn't a concern.
- Backups are limited by the server's upload size (10 MB or more). A season is a few hundred KB.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```
The suite runs offline against a temporary database and fake Discord objects: full ranked seasons,
backups, pruning, restore (by command and automatic on a wiped host), reset, permissions, the Excel export, and
Discord's size limits.

GitHub runs the same tests on Python 3.11 after each push (`.github/workflows/tests.yml`). It only reports: the host
takes the newest `main` at its next restart either way, so check for the green tick before restarting.
