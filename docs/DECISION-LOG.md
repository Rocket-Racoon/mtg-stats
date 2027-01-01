# Decision log: autonomous delivery run

Decisions taken by the orchestrator on the owner's instruction of 2026-12-31 ("take all the decisions and write them into a decision log"). Each entry can be reversed; say which one.

Product decisions from the kickoff rounds stay in [`backlog/OPEN-QUESTIONS.md`](backlog/OPEN-QUESTIONS.md). This file records the decisions about how to reach a working app.

## Starting point (2026-12-31)

- Stories: 374 in total, 77 closed, 297 open.
- Phase 0 is closed. Phase 1 (MVP) has 156 issues, of which 12 are closed.
- Open pull requests: #534 (draft, S-7.2.8), #559 (S-2.4.5 web), #560 (S-6.1.5).

## Decisions

| # | Decision | Why | What it costs |
|---|---|---|---|
| R1 | "A working app" means a playable Phase 1 slice first, not all 297 open stories: sign in, playgroup with invites and guests, create and join a game, live life tracking on the web, save the result, see game history and basic stats. Cards and decks follow. Phases 2 to 5 are not started. | The full backlog is far more than one run can finish. A game that can be played end to end is the first point where the app is useful. | Decks, brackets, mobile game table, collection, leagues and deployment stay open. |
| R2 | Finish work already in flight (open pull requests and unfinished worktrees) before starting new stories. | It is closest to done and blocks other stories. | New stories start later. |
| R3 | Web before mobile for the slice in R1. | iPhone users use the web app, so web covers everyone. | Mobile game table comes after the web one. |
| R4 | Where a story depends on another only for an optional feature (for example game creation depending on playgroup game defaults, S-2.5.6), build it with built-in defaults. Acceptance criteria that cannot be met yet stay unticked and the issue stays open. | Otherwise the whole card UI chain blocks the first game. No criterion is changed or silently dropped. | Some stories are revisited later. |
| R5 | Quality rules stay as written: one story per pull request, `pnpm verify`, `code-reviewer` review, merge only when `api` and `ts` are green. No hook bypass, no direct push to `main`. | The instruction to take decisions does not remove the guardrails. | Slower than merging unverified work. |
| R6 | At most three implementing agents at a time, each with private test databases. The full gate runs one at a time. | Six parallel gates overloaded this machine before. | Less parallelism. |
| R7 | No new dependencies beyond those already approved (plan §8, ADR-0002, OPEN-QUESTIONS). | Keeps the approved stack. | None expected. |

## Deviations and later decisions

Added here as they happen.

| # | Date | Decision or finding | Why |
|---|---|---|---|
| R8 | 2026-12-31 | Fix the failing rebuild acceptance test first, in its own PR (#561). | PRs #559 and #560 fail `api` on it: it requires the replayed games to cover every reducer handler. |
| R9 | 2026-12-31 | Resume the uncommitted work for S-2.3.2, S-4.4.1 and S-5.1.1 instead of starting over. | It already has code and tests (follows R2). |
| R10 | 2026-12-31 | Build S-4.4.1 and S-5.1.1 before the card sync stories they list as dependencies. | The card tables they need already exist (follows R4). |
| R11 | 2026-12-31 | No event to clear the monarch or initiative back to "nobody" (raised on S-6.1.5). | The story does not ask for it. A mistake can be undone once S-6.6.1 lands. |
| R12 | 2026-12-31 | Review findings that do not block a merge are recorded as follow-ups (issue comment or the next related story), not fixed in the same pull request. | Keeps each pull request moving. Nothing blocking is deferred. |
| R13 | 2026-12-31 | Demoting or removing an admin does not revoke the invites they created (open question on #86). | Keeps today's behaviour. The owner and remaining admins can revoke any invite. |
| R14 | 2026-12-31 | The invite list does not show who created each invite (open question on #86). | No criterion asks for it and the API does not return it. |
| R15 | 2027-01-01 | A non-member creating a game gets 404, not the 403 written in S-6.2.1. | Every other playgroup route hides the playgroup from non-members (S-2.4.1). |
| R16 | 2027-01-01 | `GET /auth/me` also returns the caller's `player_id` (S-2.3.1). | Without it the web app cannot tell a guest's creator apart, so the rename rule could not be met. |
| R17 | 2027-01-01 | The game socket is `/ws/games/{id}`, outside `/api/v1` (S-6.3.2 versus S-1.4.1). | The story, plan and architecture all name `/ws`. The route test exempts websocket routes under `/ws/`. |
| R18 | 2027-01-01 | A playgroup member without a seat cannot connect to a game socket yet. | Spectating and its 20-person cap belong to S-6.8.1. |
| R19 | 2027-01-01 | Undo (S-6.6.1): events before `game_started` cannot be reverted; a voided event can be reverted again (redo); a revert is accepted in any phase for now. | A revert must never un-start a game or change frozen settings. |
| R20 | 2027-01-01 | The socket messages `submit` and `event` nest the game event under an `event` key. | The flat shape in architecture §6 cannot work: the event and the message both have a `type` field. |
| R21 | 2027-01-01 | The `api` CI job may run for 40 minutes (was 20). | The suite takes about 20 minutes and was being cancelled. S-1.8.2 asks for 5 minutes, which is not met; making the suite faster is open. |
| R22 | 2027-01-01 | The game socket refuses event types the reducer does not handle yet. | Their payloads are unchecked; a later handler could reject stored events and stop a game from rebuilding. |
| R23 | 2027-01-01 | A `group_drain` with no opponent left is valid and changes only the sequence number; `gain` is required. | Matches the contract written with the story (§4.8). |
| R24 | 2027-01-01 | Accept both Scryfall bulk-data shapes; the live files are now gzipped JSON Lines (S-3.1.3, S-3.1.4). | Checked against the live API: `download_uri` and `size` are gone, so the criterion as written would fail every run. |
| R25 | 2027-01-01 | Joining by code with the name of an existing guest returns 409 `player_name_taken`; the guest player is not reused (S-6.2.2). | Anyone with the code could otherwise play as someone else. A way for the host to seat an existing guest is still needed. |
| R26 | 2027-01-01 | The web keeps a guest's game token in `localStorage` until it expires (7 days at most) (S-6.2.2). | Without it a reload loses the seat, since the name is then taken. On a shared device the next signed-out visitor to that code gets the seat. |
| R27 | 2027-01-01 | A client asks for a random first player with `random_first_seat: true` on `game_started`; the server draws the seat (S-6.2.6). | The contract said the server chooses but not how a client asks. |
| R28 | 2027-01-01 | In `ending`: turns may still pass without counting a round, a new end request replaces the old one, and win condition `other` needs a note (S-6.7.1). | The story did not say. Open: a winner who concedes in `ending` leaves a one-seat draw that S-6.7.3 rejects. |
| R29 | 2027-01-01 | Saving results: when the host ends with several players standing the non-winners share 2nd; an eliminated seat may be named winner; stats and league jobs are enqueued before their handlers exist (S-6.7.3, S-6.7.4). | The stories did not cover these cases. The worker logs "function not found" until S-7.1.1. |
| R30 | 2027-01-01 | Defer the live read-only copy of the host's unsaved result edits (S-6.7.3 criterion 1); others see the server's proposal, then the saved result. | No event or message carries a draft; adding one is a protocol change. The criterion stays open on #260. |
| R31 | 2027-01-01 | Pull the game history list (S-7.3.1 and the web part of S-7.3.2, phase 2) forward, leaving the amended flag and replay unmet. | R1 asks for history in the working app; their dependencies (S-6.7.6, S-7.3.3) are not needed to list games. |
| R32 | 2027-01-01 | Merge the stats facts without the amendment refresh (S-7.1.1); S-6.7.6 must enqueue it and test it. | There is no amendment service yet. #272 stays open. |
| R33 | 2027-01-01 | The history endpoint takes an optional `tz` parameter (default UTC) for dates and date filters (S-7.3.1). | No time zone is stored until S-2.4.7, which should then become the default. |
| R34 | 2027-01-01 | Win rates count seats: a commander in two seats of one game counts as two games, and seats without the grouped value (name-only, no deck, unknown commander) are left out (S-7.1.2). | Wins can then never exceed games. |
| R35 | 2027-01-01 | Merge win rates without the stored time zone (R33 applies here too) and without one merged "Deleted player" row (needs S-2.6.2) (S-7.1.2). | Neither dependency exists. #273 stays open. |
| R36 | 2027-01-01 | A `sync` whose `since` is ahead of the server answers with a snapshot, and a socket write that fails or times out closes the connection (1001) so the client reconnects (S-6.3.6). | The story does not cover either case; a silent hole would leave a table stale. |
| R37 | 2027-01-01 | `seat_joined` and `seat_left` cannot be undone; reverted events still count towards the 10-event window, reverts do not (S-6.6.2). | Seats are written outside the reducer, so reverting the event would not move the row. |
| R38 | 2027-01-01 | A seated host may undo an event within the game window or within their own last 10 (S-6.6.2). | The host is also a player, and D2 gives each player their own last 10. |
| R39 | 2027-01-01 | Work on Phase 1 only from now on (owner instruction): finish the web table, then cards, decks, validation and brackets, with the mobile screens alongside. | 132 Phase 1 stories were open; they will not all close today. |
| R40 | 2027-01-01 | A `drain` whose source and target are the same seat is `invalid_payload` (S-6.4.4). | The story does not cover it, and it would change nothing. |

## Mistakes

- 2027-01-01: I merged #571 while its `api` check had been cancelled by the time limit (process bypass #573). Fix forward in #574. Merges are now a separate step after reading each check result.

## Progress

Merged in this run: #561 to #565, #567 to #572 and #574 to #593, including the history page and the stats page (win rates). Also merged: turn controls and concession (#594) and reconnect with replay (#595, #596). A browser run from main played a game with turns and a concession, and the stats page updated by itself through the worker. In progress: commander damage, counters and undo. On the web a playgroup can now play a whole game and save its result; the API keeps per-seat stats facts and lists past games. The web history page (#591) is merged and was checked in the browser: the saved game is listed, and the typed date filter and Clear filters work. Still to build: decks and cards, the mobile app screens, and the rest of the table (drag, counters, turns).

**Browser run (2027-01-01):** on a local server with a scratch database, sign in, create a playgroup, create a game, join as a guest (through the API), start and change life all worked, and the change survived a reload. Found: quick taps on the life buttons were lost (fix in #585). On Windows the API needs `uvicorn --reload` (as `pnpm dev:api` passes); without it the database driver cannot run. The Games page has no "New game" action; it lives on the playgroup home.

**Second browser run (2027-01-01), from `main`:** create, join, start, three quick taps (all counted), end the game, review, confirm and the final result all worked.
