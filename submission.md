# Project 5 — Mixtape Bug Hunt — Submission

## 1. AI Usage

I first skimmed through the whole codebase on my own to get a rough feel for how it was laid
out — `app.py`, `models.py`, the `routes/` and the `services/` folders. Then for each bug I
started from the user's report, used the example they gave of how it happened, and tried to
reproduce and test it myself before deciding anything.

Some of the bugs were pretty obvious once I read the code with the report in mind — for
example Issue #1, the streak resetting, was clearly the weekday check for Sunday, and Issue
#5 was the slice that cut off the last song. For those I already knew what was wrong and
mainly used the AI to confirm my reading and to explain the exact Python behavior (like
`datetime.weekday()` returning 6 for Sunday) so my root cause writeup was precise.

Some were not obvious. Issue #3, the duplicate search results, was the one I leaned on the
AI for most. I could tell it was a conditional problem — some songs duplicated and some
didn't — but I couldn't pin down exactly why. I gave the AI two or three example searches
and cases, and it helped me identify that the `outerjoin` to the `song_tags` table was
fanning a song out into one row per tag, which is why songs with more tags duplicated more.

**Where I verified or the AI's first answer was incomplete:** I didn't take explanations at
face value. For every bug I wrote a small reproduction script or ran the test suite to
actually see the wrong behavior before and the correct behavior after the fix. Issue #3 was
a good example of the AI's first explanation being incomplete — the "duplicates" didn't even
show up when I hit the endpoint live (it returned the song once), which was confusing. On a
closer look we found the duplicate rows were really being produced by the query but were
getting silently collapsed by SQLAlchemy's older query API, so the fix was to remove the
useless join at the source rather than just trusting that it "worked." I used AI as a tool
to explain code, trace call chains, and check my reasoning, but I confirmed every fix myself
by running it.

## 2. Codebase Map

Mixtape is a Flask **JSON API** (no HTML pages) for a social music app: friends share
songs, build collaborative playlists, rate songs, and track listening streaks. It uses
Flask + Flask-SQLAlchemy over a SQLite database (`instance/mixtape.db`).

### 2.1 Main files and what each one does

| File | Responsibility |
|------|----------------|
| `app.py` | **App factory.** `create_app()` builds the Flask app, configures the SQLite DB, initializes SQLAlchemy, registers the four blueprints under their URL prefixes (`/songs`, `/playlists`, `/users`, `/feed`), and calls `db.create_all()`. (I also added a dev-only `GET /` route that lists all endpoints — not part of the bug hunt.) |
| `models.py` | **The data model.** Defines 7 SQLAlchemy models and 3 association tables (detailed below). Every model has a `to_dict()` that produces the JSON the API returns. |
| `routes/*.py` | **HTTP layer (thin).** One Blueprint per domain. Routes only parse input (`request.args`, `request.get_json()`), call exactly one service function, and format the response / map errors to HTTP status codes. No business logic. |
| `services/*.py` | **Business logic (where the bugs live).** One module per feature area. Services talk to the DB, enforce rules, and raise `ValueError` on bad input/missing records. |
| `seed_data.py` | Wipes and repopulates the DB with test data (5 users, 13 songs, 3 playlists, 10 tags, plus friendships, listening events, ratings). |
| `tests/` | pytest suites for streaks, search, and playlists. |

### 2.2 The data model (models.py)

**7 models:** `User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, `Notification`.
All primary keys are **UUID strings** (`generate_uuid()` default), not integers.

**3 association (join) tables:**
- `friendships` — many-to-many, self-referential on `User` (`user_id` ↔ `friend_id`). Friendship is modeled as symmetric but stored as directed rows.
- `song_tags` — many-to-many between `Song` and `Tag`.
- `playlist_entries` — many-to-many between `Playlist` and `Song`, **and it carries extra columns**: `position` (Integer, NOT NULL), `added_by` (FK → user), `added_at`. This is the key structural detail: **songs in a playlist have an explicit ordered position**, not just insertion order. Ordering and "who added it" are properties of the *membership*, not of the song.

**Per-model notes:**
- **`User`** — columns: `username`, `email`, `listening_streak`, `last_listened_at`, `created_at`. Relationships: `shared_songs`, `ratings`, `listening_events`, `notifications`, `playlists`, and self-referential `friends` (`lazy="dynamic"`). The `listening_streak` / `last_listened_at` pair is the state the streak feature reads and writes.
- **`Song`** — `title`, `artist`, `album`, `genre`, `shared_by` (FK → the user who shared it), `shared_at`, `share_note`. Relationships: `ratings`, `listening_events`, `tags`.
- **`ListeningEvent`** — one row per listen: `user_id`, `song_id`, `listened_at`. This is the event log that both the streak logic and the feeds read from.
- **`Rating`** — `user_id`, `song_id`, `score` (1–5), `rated_at`. Has a `UniqueConstraint(user_id, song_id)` → **one rating per user per song** (re-rating updates the existing row). There is a dedicated Rating table — ratings are *not* stored on the Song.
- **`Playlist`** — `name`, `created_by`, `is_collaborative`. `songs` relationship goes through `playlist_entries`.
- **`Notification`** — `user_id` (recipient), `notification_type`, `body`, `read` (bool), `created_at`. Note: `to_dict()` exposes `notification_type` as the key `"type"`.

### 2.3 Data flow — sharing/adding a song triggers a notification

**Feature: a friend adds one of your songs to a playlist, and you get notified.**

```
POST /playlists/<playlist_id>/songs   { song_id, added_by }
        │
        ▼
routes/playlists.py :: add_song()
    - parses song_id + added_by from JSON body
    - 400 if either is missing
    - calls notification_service.add_to_playlist(playlist_id, song_id, added_by)
        │
        ▼
services/notification_service.py :: add_to_playlist()
    1. Loads Song, adder (User), Playlist — raises ValueError (→ 404/400) if any missing
    2. Appends the song to playlist.songs (via the playlist_entries join) and commits
    3. If song.shared_by != added_by:            # don't notify yourself
           calls create_notification(
               user_id = song.shared_by,          # the ORIGINAL sharer is notified
               notification_type = "song_added_to_playlist",
               body = "<adder> added your song '<title>' to the playlist '<name>'.")
        │
        ▼
services/notification_service.py :: create_notification()
    - inserts a Notification row for the recipient and commits
```

The recipient later reads it via `GET /users/<user_id>/notifications` →
`notification_service.get_notifications()`, which returns their notifications newest-first.

**A second, parallel flow — rating a song:** `POST /songs/<id>/rate` →
`routes/songs.py :: rate()` → `notification_service.rate_song()`, which validates the
score (1–5), then either updates the user's existing `Rating` row or inserts a new one
(honoring the unique constraint). *(Per the issue tracker, this rating flow is expected
to also create a "song_rated" notification for the sharer — that behavior is part of the
bug investigation, documented in the Root Cause Analysis section.)*

### 2.4 Patterns I noticed in how the app is organized

1. **Strict route → service delegation.** Every route does the same three things: parse
   input, call one service function, format the response. All business logic lives in
   `services/`. If an endpoint misbehaves, the cause is in its service, not its route.
2. **Errors flow via `ValueError`.** Services raise `ValueError("... not found")`; routes
   wrap the call in `try/except ValueError` and translate it to a `404` (missing entity)
   or `400` (bad input). No exceptions leak as 500s for expected cases.
3. **App-factory + blueprints.** `create_app()` enables clean test setup; each domain is a
   Blueprint mounted at a URL prefix, so routes stay grouped by feature.
4. **`to_dict()` serialization on every model** is the single source of truth for JSON
   shape — the API never hand-builds entity dicts, it calls `to_dict()`.
5. **UUID string PKs everywhere**, generated app-side via a `default=generate_uuid`.
6. **Meaningful join tables.** `playlist_entries` proves the pattern of putting data
   (`position`, `added_by`, `added_at`) *on the relationship*, not on either endpoint model.
7. **Timezone-aware UTC timestamps** (`datetime.now(timezone.utc)`) are the convention,
   though some stored values come back naive and get normalized on read.

---

## 3. Root Cause Analysis

### Bug #1 — My listening streak keeps resetting

**How I reproduced it**

Kenji said his streak dropped from 12 to 1 on a Sunday morning even though he listened
every day. Before touching any code I wrote a small script that calls
`update_listening_streak(user, now)` directly with fixed dates so I didn't have to wait
for a real Sunday. I set a fake user with `listening_streak = 12` and
`last_listened_at =` Saturday 2026-01-10 (a real Saturday), then called the function with
`now =` Sunday 2026-01-11. Expected the streak to go to 13. It came back **1**. Then I ran
it again with Monday and got **2**, which matched kenji's "it started counting again from
2." So the bug was confirmed before I changed anything.

**How I found the root cause**

I started from the route the user hit. `GET /users/<id>/streak` in `routes/users.py` just
reads the stored number, so the number must be getting set wrong when a listen is recorded.
The listen route is `POST /songs/<id>/listen` → `record_listening_event()` in
`services/streak_service.py`, which calls `update_listening_streak()`. I read that function
line by line. The only branch that increments the streak is:

```python
elif days_since_last == 1 and today.weekday() != 6:
```

The moment I saw `today.weekday() != 6` I was sure. Streaks are supposed to depend only on
whether days are consecutive — the day of the week should not matter at all. And `6` is
Sunday. That one extra condition lines up exactly with "it only happens on Sundays."

**The root cause**

Python's `datetime.weekday()` numbers days Monday=0 … Sunday=6. The increment branch had an
extra check, `and today.weekday() != 6`, meaning "only add to the streak if today is not
Sunday." So when kenji listened on Sunday one day after Saturday, `days_since_last` was 1
(correct, consecutive), but `today.weekday() != 6` was `False`, so the whole `elif` was
`False` and the code fell through to the `else` branch, which resets the streak to 1. Every
Sunday listen threw the streak away, no matter how many days in a row he had going.

**My fix and side-effect check**

I removed the `and today.weekday() != 6` part so the branch is just:

```python
elif days_since_last == 1:
    user.listening_streak += 1
```

Now the streak only cares about consecutive calendar days, which is what the docstring says
it should do. After the change I reran my repro script: Sunday gave 13 and Monday gave 14,
correct. I ran `pytest tests/test_streaks.py` and all 5 passed, and the full suite showed no
new failures from this change (the only 2 failing tests are the separate playlist bug #5).
I also re-checked the other branches by hand: first-ever listen still sets 1, same-day
listen still does nothing, and a gap of 2+ days still resets to 1. Nothing else touched that
condition, so removing it can't affect those paths.

**Commit:** `fix: remove Sunday check that reset listening streak`

---

### Bug #3 — The same song keeps showing up twice in search

**How I reproduced it**

Simone said searching "Anthem" returned "Crown Heights Anthem" by Borough Kings three
times, while other songs showed up once. I first hit the endpoint,
`GET /songs/search?q=Anthem`. Oddly, it came back with count 1, not 3 — so at first it
looked like there was no bug. I didn't stop there. I ran the raw SQL query that the search
does (the `Song` table joined to `song_tags`) and counted the rows: it returned **3 rows**
for that one song. So the duplication is really happening in the query — it was just being
hidden before it reached me (explained below). I also saw the test file has
`test_search_no_duplicates_multi_tag_song` with a comment literally saying "bug causes it
to be 3", which confirmed the multi-tag song is the trigger.

**How I found the root cause**

Path: `routes/songs.py` `search()` → `services/search_service.py` `search_songs()`. The
route just passes the query through, so the query builder in `search_songs()` is the only
place it can happen. I read that query and saw it does
`.outerjoin(song_tags, Song.id == song_tags.c.song_id)`. That was the moment it clicked:
`song_tags` has one row per tag, so joining to it makes one result row per tag on the song.
Three tags means three rows. And the search filter only looks at title and artist — it
never uses tags — so that join has no reason to be there in the first place.

**The root cause**

The search query joined `Song` to the `song_tags` association table for no reason. A join
returns one row for every match on the right side, and `song_tags` holds one row per tag,
so a song with 3 tags got fanned out into 3 identical result rows, a song with 1 tag into
1 row, and a song with 0 tags stayed at 1 row (because it's an outer join). That is exactly
why "some songs show up once, others two or three times" — the count of duplicates equals
the number of tags on the song. The reason the live endpoint still showed 1 is that this
app uses the old `db.session.query()` API, and SQLAlchemy's legacy Query automatically
removes duplicate ORM objects by their id before returning them. So the bad rows were being
silently collapsed. That is fragile — the duplicates would come straight back if the query
were ever rewritten in the newer SQLAlchemy `select()` style, which does not auto-dedupe.

**My fix and side-effect check**

I deleted the `.outerjoin(song_tags, ...)` line so the query only filters on title and
artist, which is all the search actually needs. I also removed the now-unused `Tag` and
`song_tags` imports. This fixes the root cause instead of hiding it, because the extra rows
are never produced in the first place — it no longer depends on the ORM quietly deduping.
Side-effect check: I confirmed the results still include each song's tags
(`['rap', 'hip-hop', 'boom bap']` for Crown Heights Anthem), because tags are loaded
separately through the `Song.tags` relationship (`lazy="subquery"`) inside `to_dict()`, not
through that join. I reran `pytest tests/test_search.py` — all 5 pass — and the full suite
shows no new failures (still only the separate playlist bug #5 failing). I searched several
terms (Anthem, Block Party, Midnight Drive, Borough) and every song appeared exactly once.

**Commit:** `fix: remove unnecessary song_tags join that duplicated search results`

---

### Bug #4 — Notified when a friend adds my song to a playlist, but not when they rate it

**How I reproduced it**

Aaliya said adding her song to a playlist notifies her, but rating her song notifies
nobody. Before touching code I wrote a check: pick a song, find a rater who is not the
song's sharer, count the sharer's notifications, call `rate_song()`, then count again. The
count stayed the same (1 → 1) even though the rating itself saved fine. So the rating works
but no notification is ever created, which is exactly what aaliya described.

**How I found the root cause**

This one wasn't a typo, so I compared the working path to the broken one side by side, both
in `services/notification_service.py`. The working path is `add_to_playlist()`. After it
saves the playlist change it ends with this block:

```python
if song.shared_by != added_by_user_id:
    create_notification(
        user_id=song.shared_by,
        notification_type="song_added_to_playlist",
        body=f"{adder.username} added your song '{song.title}' ...",
    )
```

Then I read `rate_song()` line by line. It validates the score, loads the song and the
rater, saves the rating, `db.session.commit()`, and `return rating`. That was the moment it
clicked: `rate_song()` has no `create_notification(...)` call at all. The playlist function
has that whole notify block and the rating function is just missing it. It already loads
everything it would need (`song`, `rater`, `score`), so nothing was stopping it — the step
was simply never written.

**The root cause**

The bug is architectural, not a bad character. Every notification in this app is created by
an explicit `create_notification(...)` call inside the service that performs the action.
`add_to_playlist()` has that call; `rate_song()` does not. So rating a song writes a
`Rating` row and commits, and then the function returns without ever telling the song's
sharer. There is no code path in `rate_song()` that could produce a "song_rated"
notification, which is why it never happens for anyone, with no delay — the step doesn't
exist rather than failing intermittently.

**My fix and side-effect check**

I added the missing notification block to `rate_song()`, right after the commit, modeled on
the working `add_to_playlist()` pattern:

```python
if song.shared_by != user_id:
    create_notification(
        user_id=song.shared_by,
        notification_type="song_rated",
        body=f"{rater.username} rated your song '{song.title}' {score} stars.",
    )
```

I placed it after `db.session.commit()` so the rating is safely saved first, and guarded it
with `song.shared_by != user_id` so a user who rates their own song doesn't notify
themselves — the same self-check the playlist path uses. Side-effect check: I confirmed a
friend rating a shared song now bumps the sharer's notifications by one with the right
message, and a user rating their own song creates nothing. The full test suite still passes
(13 passed, 0 failed), so the added notification didn't disturb the rating save, the unique
one-rating-per-user rule, or the update-existing-rating path. One thing I noted: like the
playlist function, this notifies on every rating including when someone changes an existing
rating — that matches the existing behavior of the working path, so I kept it consistent
rather than inventing a new rule.

**Commit:** `fix: create notification when a song is rated, matching playlist-add behavior`

---

### Bug #5 — The last song in a playlist never shows up

**How I reproduced it**

Darius said "Friday Energy" claims 7 songs but only 6 show, and it's always the most
recently added one that's missing. Before changing anything I wrote a quick check that
compares two numbers for each playlist: how many rows exist in the `playlist_entries`
join table (the real count) versus how many songs `get_playlist_songs()` actually returns.
Every playlist came back the same way — 7 rows in the table, but only 6 returned. So the
service was dropping exactly one song, which matched darius's report. The two playlist
tests (`test_playlist_returns_all_songs` and `test_playlist_returns_songs_in_order`) were
also already failing for the same reason, which backed this up.

**How I found the root cause**

Path: `routes/playlists.py` `get_songs()` → `services/playlist_service.py`
`get_playlist_songs()`. The route only forwards the call, so the service is where it
happens. The function queries all the songs correctly, ordered by their `position` in the
playlist, and stores them in a list called `songs`. But the very last line was:

```python
return [song.to_dict() for song in songs[:-1]]
```

The moment I saw `songs[:-1]` I was sure. That slice means "every item except the last
one." So the query fetched all 7 songs in the right order, and then the return line threw
the last one away right before sending it back. The function's own docstring even says
"This function returns all songs in the playlist," so the code was doing the opposite of
what it promised.

**The root cause**

`songs[:-1]` is a Python slice that returns the list without its final element. Because the
songs are ordered by `position` ascending, the final element is always the song with the
highest position — i.e. the most recently added one. So the service always chopped off the
newest song. This also explains darius's "adding another song frees the previous one":
when a new song is added it takes the new highest position, so the *previously* last song
is no longer last and finally shows up, while the brand-new song becomes the one that gets
sliced off. The count says 7 (that comes from the real data) but only 6 are ever returned.

**My fix and side-effect check**

I changed `songs[:-1]` to `songs` so the function returns every song it queried:

```python
return [song.to_dict() for song in songs]
```

That directly fixes the root cause — nothing is dropped anymore, and the ordering by
`position` is untouched, so songs still come back in playlist order. Side-effect check: I
reran my count comparison and all three playlists now return 7 of 7. Both playlist tests
pass, and the full suite is now fully green (13 passed, 0 failed) — the two previously
failing tests were exactly this bug. I also thought about the empty-playlist case: with the
old `[:-1]` an empty list stayed empty by luck, and with plain `songs` an empty list is
still empty, so that path is unchanged and safe.

**Commit:** `fix: return all playlist songs instead of dropping the last one`
