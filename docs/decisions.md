# Decisions

The starting point was the "personal fitness intelligence platform" proposal. Its core
is adopted as is: modular monolith, API-first, PostgreSQL, the AI is never the source of
truth, integrations behind protocols, user-scoped records, provenance, missing ≠ zero.
This file records the concrete choices made while building, especially the departures.

## Departures from the proposal

**Synchronous SQLAlchemy, not async.** Domain services are plain functions over a
`Session`; FastAPI runs them in its threadpool. For a personal-scale app this removes a
class of async-ORM pitfalls and makes services trivially callable from a worker or an
agent tool. Agent streaming (SSE) and inference calls can be `async` at the edge when
they arrive, without changing the services.

**One `observations` table instead of `goal_measurements` + `health_observations`.**
Body weight, resting heart rate, sleep, steps, etc. are all "a scalar measured at a
time, from some source". Goals point at a metric kind and derive progress from
observations, so a measurement is never stored twice. Wearable ingestion later is just
another `source`, deduplicated on `(user, source, external_id)`. Canonical units live in
`observations/metrics.py`.

**Meals store their `local_date`.** The calendar day is computed from the user's
timezone when the meal is logged and then stored. Daily analytics group on it directly,
and travelling or changing timezone later never moves old meals to another day.

**Explicit day completeness.** "Missing ≠ zero" needs a way to tell an unlogged day
from a fast, and a fully logged day from "only logged breakfast". Days carry an optional
user mark:
- no meals, no mark → *missing*, excluded from averages;
- marked *partial* → excluded;
- marked *complete* with no meals → a real zero;
- meals, no mark → counted.

A nutrient is also left out of a day's average when any item that day has no value for
it, and every summary reports how many days each number rests on.

**Fixed nutrient columns, not a `nutrient_values` EAV table.** kcal, protein, carbs,
fat, fiber are columns on foods (per 100 g), meal items (absolute snapshot) and targets.
NULL means unknown. Micronutrients are deferred; when needed they fit a JSONB column
without disturbing this.

**Foods are per-user catalog rows.** An imported USDA food is copied into the user's
catalog; meal items snapshot the nutrients at log time and keep them even if the food is
later edited or deleted.

**Floats for quantities.** Nutrition data is not accounting data; `double precision`
avoids Decimal friction, and values are rounded to 2 places at write.

**String columns validated in the API layer, no database enums.** Adding a meal type or
goal category is a code change, not a migration.

**Summary windows end yesterday by default.** Today is usually half-logged; including it
would drag every average down.

**Branded foods measured in millilitres are skipped** in the USDA adapter. Their values
are per 100 ml and cannot be converted to per-100-g without a density.

**One `exercise_sets` table with typed measurement columns.** Instead of a per-activity
JSON payload, every performed effort is a row with nullable `reps`, `weight_kg`,
`duration_s`, `distance_m`, `rpe`. A lifting set fills reps and weight; a run is one
"set" with distance and duration. The exercise's modality decides which are required.
This keeps everything queryable with plain SQL; sport-specific extras (power, cadence,
heart rate) can be added as columns when a source for them exists.

**Sessions snapshot their plan.** A session started from a template or program slot
copies the planned exercises and targets into itself. Planned-vs-actual is computed from
that copy, so editing a template later never rewrites how an old workout scored.

**Programs are versioned sequences, advanced by completed work.** A program is an
ordered list of workout and rest slots with no weekdays. Changing the slots creates a
new immutable version. "Next workout" is the slot after the last session logged against
the current version, so a missed day delays the sequence instead of skipping a workout.
Placing workouts on dates is the scheduling milestone's job.

**Exercises with history are archived, not deleted,** so old sessions and progress
charts keep their meaning.

**Only working sets count** towards volume, records and adherence; warm-ups are stored
but ignored. Adherence is capped per exercise per session, so extra sets do not offset
skipped ones. Estimated 1RM uses Epley and ignores sets above 12 reps.

**Built only what a finished milestone needs.** Object storage, assets, background jobs,
domain events and audit logs from the proposal are not here yet; each arrives with the
first feature that uses it (assets with photo ingestion, jobs/events with proactive
coaching, audit with agent actions).

## Agent runtime

**The agent is a client of the domain services.** A tool is an existing service function
plus a pydantic argument model; REST routes and tools call the same code. There is no
agent-only write path and no SQL in tools.

**Three tool policies.** `read` tools run immediately. `approval` tools (log a meal or
workout, record a measurement, set targets, create or change goals, templates and
programs) only create a `proposed_actions` row. `auto` tools are low-stakes writes that
run immediately but still leave an action row: importing a food, adding an exercise,
remembering a preference. The user can switch `log_meal`, `log_workout` and
`record_observation` to `auto`; nothing else is switchable.

**Proposals are dry-run when made.** The handler runs inside a savepoint that is always
rolled back. That validates the action against real data, so the model learns
immediately that an id is wrong, and gives the user a preview of the result. On approval
the stored arguments are re-validated and executed with an idempotency key derived from
the action id, under a row lock, so an action can never apply twice.

**No `tool_invocations` table.** Tool calls and their results are stored as transcript
messages tied to a run, which already is the invocation log. `proposed_actions` is the
audit trail for writes and survives deletion of its session.

**Runs are synchronous, with an SSE variant.** `POST .../runs` returns when the agent is
done; `.../runs/stream` emits step-level events (not tokens) as they happen. The
proposal's background runs with a separate events endpoint wait for the job worker,
which nothing needs yet.

**Context is assembled, not accumulated.** Every run starts from a fresh, deterministic
snapshot (profile, active preferences, goals, today's and last week's nutrition and
training, next workout), visible at `GET /v1/agent/context`. History and detail are
fetched through tools. Conversation history is the last 60 messages of the session;
failed runs are stored but left out of it.

**What the agent remembers is unconfirmed.** `remember_preference` always stores
`source: inferred`. Only the user, through the profile API, can confirm one.

**Workflows, not agents.** `coach`, `nutrition` and `training` are instruction text plus
a tool subset over the one runtime. A tool outside the subset does not exist for that
workflow.

**Failure handling.** Bad tool calls (unknown tool, invalid arguments, domain errors)
go back to the model as data. A model outage fails the run and nothing else. A run
stops after 8 model steps.

**Guardrails live in the backend, not the prompt.** Running real models showed which
rules a prompt cannot be trusted to hold, so these are enforced in code:
- A meal item the agent supplies numbers for is recorded as `ai_estimated` unless the
  model says the user gave them. `user_confirmed` is not a field the model can set: it
  is true only when the user approved that exact action.
- The agent cannot propose a calorie target below 1200 kcal a day or a body-weight goal
  faster than 1 kg a week; the tool refuses and tells the model to explain. A dated
  body-weight goal with no weight on record is refused too, since the rate cannot be
  checked and the target would be a guess. A person can
  still set any target themselves through the API.

**R2P is consumed as a client app.** The backend uses the Gateway's OpenAI-compatible
`/v1/chat/completions` with a bearer token and the household root certificate, and
runs tools itself (R2P forwards client tools; it does not execute them). It sends
`X-R2P-Context: fitness-<session id>` so R2P can keep each conversation's context warm.
It never loads or unloads models and never calls the Control Plane. R2P's own stored
chats, server-side tools and web calls are not used: conversation state, tools and
approvals belong to this application.

**Not built yet:** web search and page-fetch tools (R2P offers `/v1/web/search` and
`/v1/web/read`, which return content marked untrusted; wiring them in is a natural next
step), delete tools, and token streaming.

## AI meal ingestion

**A draft is a separate thing from a meal.** `POST /v1/nutrition/meal-drafts` stores the
description and photos, asks a model for a structured reading, and returns a
`meal_draft`. It counts toward nothing. `confirm` builds an ordinary `MealIn` from it
and calls the same `log_meal` as every other path (idempotent on the draft id).
Drafts are not proposed actions: an action is approve-or-reject, while a draft is
meant to be edited item by item first.

**The model only extracts.** One call, one tool (`report_meal`), no tools with effects.
Its output is validated, sent back once if invalid, and otherwise the draft is marked
`failed` with its inputs kept, so it can be extracted again or filled in by hand.
The description and any text in photos are passed as data inside the user message.

**Provenance survives review.** Each item keeps the model's original `estimate`. When
logged: unchanged numbers are `ai_estimated` (or `nutrition_label` when the model
read them off a label in a photo), numbers the user changed are
`user_entered`, an item swapped for a catalog food is computed from that food.
`user_confirmed` is true because confirming is the user's act.

**Catalog matching is conservative.** If exactly one catalog food matches the item's
search term it is used (measured numbers beat estimates) and shown; with several
candidates none is picked and all are offered as `matches`.

**Arithmetic checks, not trust.** Items are flagged when the numbers cannot be right:
more calories than pure fat, macros adding up to more than the calories or more than
the weight. Too-few-macros is not flagged, because alcohol has calories of its own.
These catch impossible numbers, not merely wrong ones (a real run estimated half a
large pizza at 550 kcal, which no arithmetic can catch).

**Photos** are decoded, rotated, stripped of metadata (EXIF can carry a location),
downscaled to 1280 px and stored as JPEG in Postgres (`meal_draft_images`), so one
backup covers everything; discarding a draft deletes them. A copy of at most 1024 px
is sent to the model, sized to fit R2P's 2 MiB request limit.

**Two models.** Text goes to the default model; photos go to
`FITNESS_INFERENCE_VISION_MODEL` (tried with Inkling-2-Mini on R2P: a nutrition label
is read in about 10 s).

**Stuck replies are cut off, long ones get room.** The vision model sometimes repeats
one sentence until the token ceiling, and a ten-item meal legitimately needs
thousands of tokens. So the first attempt is capped at 2,500 tokens and a cut-off
reply is asked again with 8,000. Turning the model's reasoning off
(`enable_thinking: false`, which R2P passes through) halves the time but converted
"a cup of rice" less accurately in a trial, so reasoning stays on.

**Synchronous.** The create call waits for the model (about 25 s for a five-item
description on qwen3.8-27b, over two minutes for a ten-item one). A job queue is not worth it for one user; the draft row already
separates "saved" from "read", so moving extraction to a worker later changes no API.

**Personal food notes.** A `food_context` preference kind holds what the person
usually buys and where they shop. Active `food_context`, `food_preference` and
`dietary_restriction` notes are passed to the extraction model as data, with the rule
that notes refine foods that are in the meal and never add foods. (Tried: with notes,
"two fried eggs and a glass of milk" became jumbo eggs, Kerrygold butter, whole milk.)
The more exact route is still the catalog: a food saved there replaces the estimate.

**Looking back.** History was already kept per meal and per day; `GET
/v1/nutrition/days/{date}` returns one day whole, including the photos each meal was
read from. HEIC photos (what iPhones save) are accepted and stored as JPEG.

## Scheduling

**Plans are not records.** `scheduled_events` holds what the user intends to do and
when. Status `completed` comes from a logged workout (linked automatically) or from
the user; the agent may only move, skip or cancel. `missed` is derived (planned and
its time has passed), never stored: nothing is written about a workout that did not
happen.

**Linking is automatic only when unambiguous.** Logging a session completes the
workout planned for that calendar day: the one for the same program slot, else the
same template, else the only one. Two equally good candidates: nothing is linked.
Deleting the session reopens its plan.

**Conflicts are interval arithmetic.** A plan may not overlap another planned event
or a blocking event on the external calendar (409). The user can override with
`allow_conflicts=true`; the agent's tool has no such option. All-day and "free"
external events are shown but do not block. Free slots are the gaps between busy
intervals inside a daily window, in the user's timezone, never in the past.

**External calendar = an .ics feed, read-only.** `CalendarProvider` is one method
(`events(start, end, tz)`); the adapter reads an iCalendar URL or file with recurrence
expanded, cached five minutes. That covers Google, iCloud and Outlook without OAuth,
and R2P's calendar can be another adapter later. The feed URL is a credential: errors
never include it. If the feed cannot be read, scheduling still works and every
response says the external calendar was not checked.

**The other direction is a feed too.** `GET /v1/calendar.ics` publishes the schedule
for a phone calendar to subscribe to, rather than pushing events into someone's
calendar with write access. In dev mode it is unauthenticated like everything else;
it needs a per-feed token before this is exposed beyond localhost.

**No recurrence of our own.** A program is already a repeating sequence; events are
individual occurrences, created one at a time (by the user or proposed by the agent).

**The agent gives local times.** Models reliably produce wall-clock times and
unreliably produce UTC offsets, so the agent's tools take a naive local time and the
backend applies the user's timezone.

## Meal planning

**A plan is an intention.** `meal_plan_entries` never count as eaten. Logging an entry
creates an ordinary meal (one item per ingredient, same provenance rules as any meal)
and links it; logging twice returns the same meal; a logged entry can no longer be
rewritten, because the meal is now the record.

**Nothing nutritional is stored on a recipe or a plan.** A recipe's totals are computed
from its ingredients on every read, and a plan's days from its recipes, so editing a
catalog food or a recipe is reflected everywhere at once. Unknown stays unknown: totals
list which nutrients are incomplete.

**The model proposes; code decides.** Generation is one structured call
(`report_meal_plan`): new recipes with per-ingredient weights and nutrients, and which
recipe goes in which slot. Code then:
- rejects ingredients that match an allergy or dietary restriction and sends them back
  to be replaced (up to three attempts); if the model never fixes them the draft is kept
  but carries blocker issues and cannot be activated without `acknowledge_conflicts`;
- uses catalog numbers when an ingredient is named exactly like one catalog food;
- flags implausible ingredient estimates with the same arithmetic checks as meal drafts;
- scales portions (quarter servings) so each day lands on the calorie target;
- saves the result as a `draft`. The agent can draft but only the user can activate,
  and the agent cannot acknowledge an allergy conflict at all.

Model-estimated ingredient numbers are marked `estimated`, shown as
`estimated_kcal_share` on the recipe, and become `ai_estimated` meal items when eaten.
Editing a recipe makes its numbers the user's.

**The allergy check is a word list** (`meal_planning/constraints.py`), not a model:
predictable, runs on every read of every recipe and plan, and does not depend on a
model noticing. It knows the major allergen groups, a few diets (vegetarian, vegan,
pescatarian, gluten-free) and always also matches the user's own words. It cannot see
hidden ingredients or brand formulations, and "halal"/"kosher" are not checked. It is
a backstop that the docs and the agent's rules describe as such.

**Thinking is switched off for plan drafting.** With reasoning on, qwen3.8-27b spent
its whole reply budget (three attempts, 8.5 minutes) deliberating and never wrote the
plan. `complete(..., think=False)` sends `chat_template_kwargs.enable_thinking=false`;
a 7-day plan then takes about a minute. Inkling ignores that name, so
`reasoning_effort: "none"` goes with it; it still thinks a little, within the limit. Other calls keep the model's default.

**Plans are capped at 14 days, generation at 7,** and a plan repeats at most 8 new
recipes: realistic for cooking, and it keeps the reply short enough to be reliable.

**Discarding a generated draft removes the recipes generated for it** unless the user
edited them or another plan uses them. A recipe used by any plan is archived rather
than deleted.

**Shopping lists are in grams, by ingredient name.** No unit conversion, pantry
tracking or aisle grouping yet; ingredients that differ in name ("diced tomato",
"diced tomatoes") stay separate lines.

## Recovery and coaching

**Readiness is a status with reasons, not a score.** A 0-100 number would look precise
and mean nothing. `ready | caution | rest_suggested | unknown` comes from counted
signals (two strong, or one strong and two notable, suggest rest; one strong or two
notable mean caution), each signal carries the numbers behind it, and `missing` lists
the inputs that are not on record. With fewer than two kinds of input the answer is
`unknown`.

**Compared with the user's own normal.** Resting heart rate and HRV mean little in
absolute terms, so they are compared with the mean of the user's previous 28 days, and
only once there are 5 earlier readings. Sleep also has an absolute floor (under 6 h).
The thresholds (+5/+8 bpm, HRV -15%/-25%, load ratio 1.3/1.5, 4/6 days in a row) are
conventional rules of thumb I chose, not validated cut-offs; they are written out in
`readiness()` in `recovery/service.py` and are easy to change.

**Load is counted in working sets.** Every logged session has them; session RPE and
duration are optional, so a load built on them would be unknown most of the time. The
ratio (last 7 days over the weekly average of the 4 weeks before) is null until there
are 4 weeks of history, and a spike is only flagged at 20 or more sets in the week.
Today's own session is not counted in today's readiness.

**Subjective ratings get a table; measurements stay observations.** A check-in's
energy, soreness, stress, sleep quality and note are one row per day. Sleep duration,
resting heart rate and HRV entered with it are stored as ordinary observations (so a
wearable import later feeds the same readiness), keyed so that amending the check-in
replaces them.

**Low intake is flagged only for a fully logged day** (marked complete, or three or
more meals). One logged meal is not evidence of under-eating.

**A weekly review is facts, then rules, then optionally words.** `GET /coaching/week`
computes facts with the same services as the rest of the API and derives findings by
rule. `POST /coaching/reviews` stores that snapshot; if a model is available it writes
a short narrative from the facts alone (no tools, thinking off, 4,000 tokens: with 900, Inkling
spent them all thinking and wrote nothing). Numbers in
the narrative that appear nowhere in the facts are listed in `unverified_numbers`
(counts up to 7 are let through). Without a model the review is stored with the facts
and `narrative: null`. Weeks run Monday to Sunday in the user's timezone.

**The agent** reads readiness, load and the week through tools, has today's readiness
status in its context, and must quote signals rather than judge. Recording a check-in
needs approval, like other measurements, and it may only fill what the user said.

**The agent can withdraw its own proposal.** On the real model the agent sometimes
proposed a workout with an effort rating the user never gave, noticed, proposed a
corrected one, and asked the user to reject the first. `withdraw_proposal` lets it
take back a pending proposal made in the same conversation (status `withdrawn`), so
the user is left with one thing to approve. It cannot touch proposals from other
conversations or anything already decided. `get_week_review` takes `this_week` or
`last_week` rather than a date, because the model picked the wrong week on a Sunday.

**Not built:** wearable imports, injury tracking beyond the existing
`injury_or_limitation` preference, automatic deload or program changes, and scheduled
reviews (that is the proactive-workflows milestone).

## Proactive workflows

**Proactive means notices, never actions.** The checks only read, and write rows to
`notifications`. They do not log, schedule, move, re-plan, approve or propose anything,
and they do not start agent runs. The one other thing a run stores is the weekly
coaching review, which is a snapshot of computed facts. An unattended process that
could change the record would undo the rule that the user approves every write.

**Checks are code, not a model.** Each of the eight checks is a function of the user's
records and the current time. The only model call is the optional narrative of the
weekly review (made once per week, never retried by later runs), and the notice falls
back to the rule-based findings when no model is available.

**One notice per occasion.** Every notice has a `dedupe_key` (for example
`morning:2026-12-14`, `reminder:<event>:<start time>`), unique per user and inserted
with `ON CONFLICT DO NOTHING`, so the checks can run at any frequency, in several
processes, or by hand, without repeating themselves. Dismissing a notice is a soft
delete for the same reason: the key stays, so it is not announced again. A reminder's
key includes the start time, so a moved workout is reminded about again.

**Restraint is built into each check.** No briefing when nothing is on record, and
none after late morning. Weigh-in nudges only for people who have ever weighed in, at
most weekly. Logging nudges only with a calorie target, at most weekly, and they stop
after two weeks of silence. A missed workout is noticed two hours after it ended. No
weekly review for a week with no data, or after Wednesday. Everything can be switched
off, wholly or by kind (`PUT /v1/proactive/settings`).

**Scheduler in the API process.** A daemon thread runs the checks every
`FITNESS_PROACTIVE_INTERVAL_SECONDS` (default 300), guarded by a Postgres advisory
lock so several workers do not run at once. A separate worker service would be the
proposal's shape, but there is one process and one host today; `python -m
fitness.proactive` is the cron entry if the thread is switched off. Reminders are only
as punctual as the interval, and nothing runs while the API is stopped (the weekly
review allows for that with a three-day window).

**Delivery is the inbox only.** There is no push, email or message channel: the app
has no sign-in and R2P offers no notification route yet (asked for in the M25
requirements as a later need). Notices appear in `GET /v1/notifications` and as
`unread_notifications` on the dashboard. A delivery channel would be an adapter fed
from the same table.

**The agent does not see notices** in its context yet; adding them would change the
prompt the evaluation was run against, and I left that for when there is a client to
show them in.


## On-demand model loading

**R2P loads a stopped model when a person's request needs it.** R2P API 0.24.0 added
`X-R2P-Load: on-demand`; with `FITNESS_INFERENCE_LOAD_ON_DEMAND=true` the model client
sends it, so a meal photo or a chat message no longer fails just because the model is
asleep.

- Off by default: it needs R2P 0.24.0+ and an account allowed to load models, and a
  load takes GPU memory other people may want. Turning it on is a choice per install.
- Only work a person is waiting on may load. The proactive checks use a client that
  never sends the header: a scheduled job should not take GPU memory at 3 a.m. on
  its own. They use the model if it is loaded and otherwise do without (the weekly
  review is stored without its narrative).
- R2P never unloads another model for an on-demand load. With no room the request
  fails with `model_capacity_unavailable`; the backend waits for `Retry-After` only
  when it is 15 s or less, otherwise the person is told straight away.
- The backend does not call R2P's load route itself, and does not use `"model": "*"`
  (any loaded model): answers are evaluated per model, so it stays on the configured
  one.
- Each error R2P can give for a load is turned into a sentence the person can act on.

## Model calls as each person (R2P ADR 0016)

With `FITNESS_INFERENCE_SERVICE_TOKEN` set, in R2P mode, each model call carries
`X-R2P-On-Behalf-Of` with the person's R2P id (`R2PClient.acting_for`), so the usage,
the limits and the right to load a model are theirs, not the operator's.

- **Loads only for a person's own request.** A request to fitness carries R2P's mark
  (`X-R2P-Request-Mark`); fitness passes it back with `X-R2P-Load`. The proactive
  checks have no mark and never ask to load. Without a mark (an older Gateway)
  fitness asks for no load at all rather than be refused.
- **A load only until it works.** R2P's mark lasts five minutes and is checked on
  every call that asks for a load, so a long agent run asks only until a call to that
  model succeeds; a refused load is tried once more without one, which works whenever
  the model is already loaded.
- **One provider per person in the background.** `run_all` asks for each person's own
  provider. Someone who did not sign in through R2P gets none: no model, as when the
  model is not loaded.
- **Retried only when nothing ran.** A model call is not retried by r2p-app
  (`retry=False`): a second answer would cost the person twice. A `429` or `503` with
  a short `Retry-After` (15 s at most) is tried once more, as before.
- **The token stays secret.** `SecretStr` in the settings, sent only over https.
- **Switched on 2026-12-22, on Inkling-2-Mini.** Service token only; the shared key
  is revoked. The model moved from qwen3.8-27b to `Inkling-2-Mini-UD-Q8_K_XL`
  (approved by the user): R2P's site default, always loaded. With qwen3.8-27b every
  load on someone's behalf was refused, since a load never unloads another person's
  model and Inkling fills the GPU. The evaluation suite has not been run on Inkling
  yet ([evaluation](evaluation/README.md)).
- **The start says which.** `serve` prints one line of how model calls go (service
  token or shared key, host, model, loads), never the token, so the journal shows it.
- **Built switched off.** With no service token, every call uses
  `FITNESS_INFERENCE_API_KEY` as before, so R2P's side can be switched on first.
- **Whoever started Fitness, however they signed in** (2026-12-28, R2P's ADR 0024 and
  0026; replaces "browser sessions ask for the app's sign-in"). R2P offers Fitness to
  every account; what counts is the person's Start on its Apps page, or allowing the
  app's sign-in, which starts it too. fitness keeps no list of its own: R2P refuses a
  call for anyone else, and the person is told where to start it.
- **The token is kept in a file and renewed by fitness** (`ServiceKey` of r2p-app). A
  small thread looks every 15 minutes, whatever the proactive checks are set to; the
  next token is on disk before it is used, since using it ends the present one.
- **No texts.** fitness does not send texts (`notify`): its notices stay in its own
  inbox. The `notify` grant is not asked for.

## Network access before R2P identity

**A shared access token for use on the local network.** The front end is being built
on a second device before the backend becomes an R2P app, so the API has to be
reachable beyond loopback while `auth_mode` is still `dev` (whoever reaches it is the
user). `FITNESS_API_TOKEN`, when set, makes every `/v1` request require
`Authorization: Bearer <token>`; `make run-lan` binds to all interfaces and refuses
to start without one. `make run` is unchanged (loopback, no token).

- Chosen over opening it with no credentials because any device on the network could
  otherwise read and change health data, and over an SSH tunnel because the machine
  runs no SSH server.
- Clients already send a bearer token, which is the shape R2P identity will use, so
  the later switch changes where the token comes from, not the client's plumbing.
- HTTPS is built in (`FITNESS_TLS_CERT_FILE`, `FITNESS_TLS_KEY_FILE`); `make run-lan`
  checks the pair before starting and warns on plain HTTP. The certificate should
  come from the household's R2P root, which phones and laptops set up for R2P
  already trust, rather than a separate root every device would have to install.
  Issuing it is an operator step on the R2P side. The backend serves TLS itself
  instead of sitting behind a proxy: one process to run, and it needs no proxy
  until it moves behind R2P.
- Limits, accepted for now: one token for everyone, plain HTTP until a certificate
  is configured (the token and data are then readable by anything that can observe
  the network), no rotation other than
  editing `.env` and restarting. `/docs` and `/openapi.json` stay open; the spec is
  public in the repository.
- The `.ics` feed is covered by the token, so calendar apps cannot subscribe to it
  in this mode.
- To be removed when R2P identity lands. (R2P mode exists now, below; this stays
  until the service actually runs behind R2P.)

## R2P mode (phase 0 of the R2P apps proposal)

**People are signed in by the R2P Gateway, and the API trusts it because of who can
open its socket.** `docs/r2p-apps-proposal.md` puts the fitness service behind the
Gateway as an app. `auth_mode = "r2p"` reads the person from `X-R2P-User-Id` (their
R2P `principal.id`, which never changes) as subject `r2p:<id>`; nothing else in the
request identifies anyone.

- The header can only be trusted if nothing but the R2P edge can send it. So in this
  mode `python -m fitness.serve` listens only on a unix socket (`--uds`), created
  0660, and the app answers any request that arrives over TCP with 403. Uvicorn
  makes a socket it creates itself 0666; the server binds its own and hands uvicorn
  the descriptor, so there is no moment when others could connect.
- The app refuses to start in R2P mode unless `fitness.serve` has bound its socket
  and the socket is closed to other users. Without that, `uvicorn --uds` would start
  it on a 0666 socket that any process on the host could use to name any person,
  and the TCP check would not notice (a unix socket has no peer address either way).
- On SIGTERM (how systemd stops a service) the server exits 0 and removes its
  socket. Uvicorn raises the signal again after shutting down, which would
  otherwise end the process before the cleanup.
- Chosen over the backend checking R2P tokens itself (calling `GET /auth/me`): R2P's
  rule is that apps never see a person's credentials, and this keeps a compromise
  of this service from yielding R2P tokens. The cost is that the trust sits in the
  deployment (socket permissions), which the proposal makes R2P's job to set up.
- The shared access token, TLS and CORS are for the other modes: R2P mode refuses
  to start with any of them set, so nobody believes they protect anything. CORS
  would also be wrong there: every page reaches the API through R2P's own name.
- `FITNESS_ROOT_PATH` (`/apps/fitness`) prefixes the photo links the API returns.
  The Gateway strips the prefix before forwarding, so routes are unchanged.
- Existing data moves with `python -m fitness.identity move dev:local-user r2p:<id>`.
  It re-points the account rather than copying rows, so it is one update and can be
  undone. It refuses a target that has recorded anything; an account that only has
  the default profile and notification settings made on first opening gives way.
  Both accounts are locked (`SELECT ... FOR UPDATE`) for the whole move: saving
  anything first takes a share lock on the account's row, so nothing can be saved
  between the check that the target is empty and the delete of its account, which
  would otherwise delete that record too.
- `tests/test_isolation.py` sweeps every route in the OpenAPI document with two
  people, and a third with no data, so multi-user no longer rests on each area's
  own privacy tests alone. It was checked against two planted leaks (a lookup
  ignoring the owner, a list counting everyone's meals); both failed it.
- A second sweep covers references inside request bodies: a meal of someone
  else's food, a plan of their recipe, a session of their template or program day.
  It reads every `*_id` field from the request schemas, so a new one fails the
  test until it is listed, and each must be refused (404 or 422) while the same
  body naming one's own record is accepted. Checked against a planted leak (a
  meal's food looked up without its owner).
- A third sweep does the same for the assistant: every tool whose arguments carry
  a `*_id` is called directly, as one person, with another's id (16 tools, 22
  references), and must refuse, while the same call with one's own id works. The
  handler is called rather than a chat run, because it is what runs for both a
  proposal's dry run and its execution. Checked against a planted leak (an
  exercise looked up without its owner).
- The root path is set on the server (`uvicorn.run(root_path=...)` in
  `fitness.serve`), not on FastAPI, whose `root_path` argument is deprecated.
  uvicorn then puts the root path in front of every request's path, so the access
  token check looks at the path with it taken off; the token test runs with and
  without a root path. Started another way (`make dev`, the Dockerfile, which run
  uvicorn directly), `FITNESS_ROOT_PATH` only prefixes the photo links.
- `python -m fitness.identity move` lists the target's settings it replaces
  (a default profile, notification settings), in a dry run as well.
- **Ready for R2P's phase 1 lite** (r2p-engine AF.3b, merged 2026-12-19, ADR 0019
  still to be accepted):
  - Identity is read with R2P's own `r2p_app.identity` (the `r2p-app` package,
    0.35.0), not by hand, so fitness and R2P agree on the header set: all of
    `X-R2P-User-Id`, `X-R2P-User` and `X-R2P-Via` must be there and well formed,
    and a header sent twice is refused, since one copy would not be the Gateway's.
    Records stay keyed by the id alone.
  - The package is a git dependency pinned to the AF.3b merge commit (6c2d261),
    because it is published nowhere else. Installing fitness therefore needs read
    access to the private r2p-engine repository (the `gh` credentials on this
    host); a Docker build would too. Moving the pin is a deliberate change, made
    when R2P's API version moves.
  - The socket path can come from `FITNESS_SOCKET_PATH`, so the boot service
    switches modes by `.env` alone; `--uds` still overrides it. Switching over is
    in `docs/operations.md`.
  - No trailing-slash redirects (`redirect_slashes=False`): Starlette's carries an
    absolute URL, and R2P passes a `Location` only inside `/apps/fitness/`, so a
    client would get a redirect with no address. A stray slash is a 404 instead.
  - The rest of fitness's serve helper (start-up checks, the schema check, exit
    status 3) stays its own rather than `r2p_app.serve`: it was the source of that
    helper and does more.

## Running at boot

**Two systemd user services, not system services.** `fitness-db` runs the
project-local PostgreSQL in the foreground. `fitness-api` runs `python -m fitness.serve`.
Templates are in `deploy/systemd/`, installed by `scripts/service.sh`; see
`docs/operations.md`.

- User services need no root, and lingering was already on for the account, so they
  start at boot. A system service would need `sudo` to install and change, and would
  run as another user that cannot read this checkout.
- **No migrations at start**, as the shared R2P app approach requires (migrate by an
  explicit command, with the service stopped and a backup taken). The server checks
  the schema against the latest migration and refuses to start when they differ.
- **A refusal exits with status 3**, and the unit has `RestartPreventExitStatus=3`.
  Bad settings or an unmigrated schema stop the service once, with the reason in the
  log, instead of restarting every five seconds forever. A crash is still restarted.
- `uv run --no-sync`, so a boot never installs or upgrades packages.
- Kept as they were, for now: trust authentication on the loopback database, and
  secrets in `.env`. Both change with the move behind R2P (shared PostgreSQL with
  peer authentication, systemd credentials).

## The bundled scripts behind R2P

Once fitness serves only on R2P's socket, `scripts/chat.py`, `meal.py` and `plan.py`
reach it the way any client does: through the Gateway, with a token bound to the
fitness app from R2P's device sign-in (`scripts/signin.py`).

- **Not the socket directly.** The scripts run as the service's own user, who can open
  the socket, but the socket trusts whatever `X-R2P-*` headers it is sent. A script
  naming a person there would skip R2P's sign-in; going through the Gateway keeps the
  one way in, and its token can be revoked on R2P's page.
- **The token in a file** (`.dev/client-token`, mode 600, untracked), not the system
  keyring: the scripts are a developer's tools on the service's own host, where `.env`
  already holds the inference token the same way. It is bound to fitness, so it opens
  nothing else.
- **No new default address.** `FITNESS_CLIENT_URL` is unset by default; in R2P mode
  without it the scripts stop and say what to set, instead of guessing a host name.

## Conventions

- **Transactions:** services flush, callers commit. A REST route commits once at the
  end; an approved agent action will do the same.
- **Authorization:** `get_current_user_id` resolves the caller; every query filters on
  `user_id`. Another user's record is a 404, not a 403.
- **Identity:** `FITNESS_AUTH_MODE=dev` maps every request to one local user and must
  only ever be served on loopback. R2P identity will be another `IdentityProvider`.
- **Time:** all timestamps are timezone-aware and returned in UTC; naive input is rejected. `occurred_at` /
  `observed_at` is when it happened, `created_at` is when it was logged.
- **Idempotency:** `POST /v1/nutrition/meals` and `POST /v1/training/sessions` honour
  `Idempotency-Key`; provider
  imports and wearable-style observations dedupe on external ids.
- **Errors:** `{"error": {"code", "message"}}`; an unavailable integration is a 503
  `provider_unavailable` and never affects core features.
- **IDs:** UUIDv7 (hence Python ≥ 3.14).
- **Tests:** run against real PostgreSQL with the schema built by Alembic, and
  `alembic check` fails the suite if models and migrations drift. No SQLite stand-in.

## Local database

There is no Docker on the development machine, so `scripts/dev-db.sh` installs
PostgreSQL 17 from conda-forge into `.dev/pg` and runs it on `127.0.0.1:54329` with
trust auth. It is disposable and git-ignored.
