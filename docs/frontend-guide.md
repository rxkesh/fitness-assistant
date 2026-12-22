# Building a front end for the Fitness API

For an engineer or agent building a client (React web app, iOS app, anything else)
against this backend. It says what the backend is, the rules a client must respect,
how each screen maps to calls, and what does not exist yet.

The machine-readable contract is [`openapi.json`](openapi.json) (also served live at
`/openapi.json`, with an interactive page at `/docs`). Generate your types from it;
do not hand-write them. This guide covers what the schema cannot tell you. The
reasoning behind the backend's choices is in [`decisions.md`](decisions.md).

Every example response below was captured from the running API with made-up data.

## 1. What you are building on

A personal fitness backend for a household of a few people: nutrition logging, meal
planning, training, scheduling, recovery, a coaching agent, and proactive notices.
One principle shapes every screen:

**The backend owns every number. Models only propose.** Totals, averages, progress,
readiness and plan nutrition are computed by code from stored records. A language
model reads meal photos, drafts plans and chats, but everything it produces is either
a *draft* or a *proposed action* that the user must confirm. Your UI must keep that
visible: never present a draft, a proposal or a plan as something that happened.

Consequences for a client:

- Do not compute nutrition totals, averages, adherence, readiness or progress in the
  client. Fetch them. If you need a number the API does not return, ask for an
  endpoint rather than deriving it.
- `null` means unknown, never zero. Render it as "—" or "not recorded", and never sum
  across nulls. `totals.incomplete` lists the nutrients whose total is a lower bound.
- Show where numbers came from when the API tells you (`nutrition_source`,
  `estimated_kcal_share`, `written_by_model`). Estimates should look like estimates.

## 2. Running it

```
make setup    # once: dependencies
make db       # local Postgres on 127.0.0.1:54329
make run      # API on http://127.0.0.1:8000 (applies migrations first)
```

`make test` runs the suite (172 tests). The agent, meal-photo reading, plan drafting
and review narratives need a model server configured in `.env` (see the README);
everything else works without one. **Do not read, print or commit `.env`**: it holds
the model gateway's token.

### Reaching it from your client

| Client | How |
|---|---|
| Web app in development (Vite, Next) | Proxy `/v1` to `http://127.0.0.1:8000` in the dev server (no CORS needed), **or** set `FITNESS_CORS_ORIGINS=http://localhost:5173` in `.env` and restart. Exact origins only, comma-separated, no wildcard. |
| iOS Simulator on the backend's own machine | `http://127.0.0.1:8000`; plain HTTP needs an App Transport Security exception for local networking. |
| Another device on the same network (a Mac, a real phone) | The owner runs `make run-lan`, which listens on all interfaces at port 8000 and requires an access token. Ask them for the host's address and the token; see below. |

### Access: one shared token, no sign-in yet (read this before designing)

The API runs in `auth_mode = dev`: every request is the same single user. There are
two ways it is run:

- `make run`: loopback only, no credentials.
- `make run-lan`: reachable on the local network. Every `/v1` request must send
  `Authorization: Bearer <token>`, where the token is `FITNESS_API_TOKEN` from the
  backend's `.env`. Without it the answer is `401`:
  `{"error": {"code": "unauthorized", "message": "missing or wrong access token"}}`.
  `/healthz`, `/docs` and `/openapi.json` need no token.

Rules for the token:

- It is a secret that gives full access to one person's health data. Get it from the
  owner out of band. Keep it out of source control, logs, URLs and screenshots: an
  untracked env file for a web dev server, the Keychain or an untracked `.xcconfig`
  on iOS. Never ship it inside a distributed build.
- The server speaks HTTPS when its owner has given it a certificate, otherwise plain
  HTTP; ask which. Either way it is for the home network only: do not forward the
  port to the internet.
  - **HTTPS** (the goal): the certificate is expected to come from the household's
    R2P root, which devices set up for R2P already trust, so no exception is needed.
    Make the base URL's scheme configurable and use the host name the certificate
    names. Do not disable certificate checks or pin a throwaway certificate.
  - **Plain HTTP** (until then): the token and data cross the network unencrypted.
    iOS needs an App Transport Security exception (`NSAllowsLocalNetworking`, or one
    for that host), in debug builds only.
- A browser app on another origin also needs that origin listed in the backend's
  `FITNESS_CORS_ORIGINS`, or use your dev server's proxy and add the header there
  (which also keeps the token out of the browser).
- Images (`…/meal-drafts/{id}/images/{image_id}`) need the header too, so a plain
  `<img src>` will not load them: fetch them and use a blob URL.
- The interactive `/docs` page cannot send the token; use `curl` or your client.

This token is a stopgap. The plan ([r2p-apps-proposal.md](r2p-apps-proposal.md)) is
for the backend to run behind the household's R2P engine as an app:

- The base URL becomes `https://<r2p host>/apps/fitness`, the same at home and away
  (over WireGuard).
- The client signs in to R2P with its device-code flow for the `fitness` app, gets a
  token bound to that app, and sends it as `Authorization: Bearer <token>`. The R2P
  Gateway checks it and tells the backend who the person is; the backend never sees
  the token.
- **Signing in** is R2P's device flow (R2P API guide §4.1, with §4.3's `app_id`):
  `POST /auth/device` with `{"client_name": "<device name>", "app_id": "fitness"}`,
  show the `user_code` and open `verification_uri_complete` in the system browser,
  then poll `POST /auth/device/token` every `interval` seconds until it returns the
  token. Keep `device_code` and the token out of logs; store the token in the
  platform's keychain.
- **Errors from R2P itself** use R2P's error shape, not this API's: `401
  authentication_required` (signed out: sign in again), `403 permission_denied`
  (a token not bound to fitness), `413 request_too_large`, `429 rate_limited`
  (wait `Retry-After` or a few seconds), `503 app_unavailable` (the backend is not
  running), `504 app_timeout`. Everything else is this API's.
- Uploads up to 64 MiB and streamed agent replies pass through R2P (a stream is cut
  after an hour). `/docs` and `/openapi.json` are not served through R2P.
- Paths never end in a slash: `/v1/goals/` is `404`, in every mode, not a redirect
  (R2P would drop a redirect's address).
- Built: the backend side (`auth_mode = "r2p"`) and R2P's side (API 0.35.0). Not
  switched on yet; until it is, use the shared token above.
- Links the API returns (meal photos) are paths from the server's root, and include
  `/apps/fitness` behind R2P. Resolve them against the server's origin, not
  against the base URL.

- **Design for it now:** put the base URL and the bearer token behind one API client
  module, treat `401` as "signed out", and do not assume a single user in navigation
  or local storage keys. Moving to R2P then changes where the token comes from, not
  how it is sent. Every row is already owned by a user id, so multi-user needs no
  API shape changes.
- There is no user switcher and no registration endpoint. Do not build one.

## 3. Conventions

**Base path:** everything is under `/v1` except `/healthz`, `/docs`, `/openapi.json`.

**Units:** storage is metric and the API speaks only metric: kg, g, cm, m, seconds,
minutes, kcal. `GET /v1/profile` returns `unit_system` (`metric` or `imperial`).
Convert for display and convert input back in the client. (The agent converts what
users say in chat itself.) Canonical units and valid ranges for measurements come
from `GET /v1/observations/metrics`.

**Time:**
- Timestamps are ISO 8601 UTC (`2026-12-13T21:44:11.888740Z`). Send timestamps with
  an offset; naive timestamps are rejected.
- Calendar days are `YYYY-MM-DD` in the **user's** timezone (`profile.timezone`, an
  IANA name). Meals, sessions and events carry a stored `local_date`; group by that,
  not by converting `occurred_at` yourself.
- "Today" is the server's idea of the user's day: use `GET /v1/dashboard` → `date`.
- Weeks run Monday to Sunday.
- `GET /v1/schedule/free-slots` returns times already in the user's timezone.

**IDs** are UUIDs (v7, so they sort by creation time). Draft item ids are short
strings, not UUIDs.

**Errors.** Two shapes; handle both in one place.

Domain errors (400, 404, 409, 503): show `error.message` to the user, it is written
for them.

```json
{ "error": { "code": "not_found", "message": "goal not found" } }
```

| Status | `code` | Meaning |
|---|---|---|
| 400 | `invalid_request` | A rule was broken ("that day has not happened yet") |
| 404 | `not_found` | Missing, or belongs to someone else (indistinguishable on purpose) |
| 409 | `conflict` | Clashes with existing state: an overlapping event, a plan that goes against an allergy, an action already decided |
| 403 | `r2p_sign_in_required` | Behind R2P: the model may not be used for this person because they hold no live fitness app token (signed in only on R2P's web page, or the app's token expired or was revoked). Run the app's device sign-in again. An agent run reports it as a failed run whose `error` says so |
| 503 | `provider_unavailable` | The model or an external service is not available. **The rest of the app still works**; disable only the feature that needs it |

Validation errors (422) are FastAPI's shape; map `loc` to form fields:

```json
{ "detail": [ { "type": "string_too_short", "loc": ["body", "title"],
                "msg": "String should have at least 1 character" } ] }
```

**Idempotency.** `POST /v1/nutrition/meals`, `POST /v1/training/sessions` and
`POST /v1/recipes/{id}/log` accept an `Idempotency-Key` header. Generate a UUID when
the user opens the form and send it on every retry: the original is returned instead
of a duplicate. Use it for anything submitted over a flaky connection.

**Updates.** `PATCH` changes only the fields sent. `PUT` replaces the whole thing
(meals, sessions, recipes, templates, proactive settings): send the complete object.

**Pagination.** There is none. Lists are bounded by date range (`start`, `end`) or
`limit`. Ask for the window you show.

**No push, no websockets.** Refetch on focus and after mutations. The only streaming
endpoint is the agent's (section 6).

**Slow calls.** Anything that waits for a model can take from seconds to a couple of
minutes: meal drafts (about 25 s for text, longer for photos), plan generation (about
a minute), agent runs (10 to 30 s, more when it drafts a plan), review narratives.
Use generous timeouts (10 minutes is what the bundled scripts use), show progress,
keep the screen usable, and never auto-retry a model call.

If the backend is set to load models on demand and the model is asleep, the first
model call also waits for R2P to load it, which can add a minute or two. Nothing tells
the client in advance; a progress message such as "Waking the assistant…" after about
15 seconds covers it. When the GPU has no room, the call fails with an `error` that
says so; show it as it is, and keep manual entry reachable.

## 4. Start here: the dashboard

`GET /v1/dashboard` is the home screen in one call.

| Field | What to show |
|---|---|
| `date` | The user's today |
| `nutrition` | Today's totals against `target`, `meal_count`, and `status`: `missing` (nothing known, **not zero**), `unmarked`, `partial`, `complete` |
| `training.last_7_days`, `training.next_workout` | Week summary and the next workout in the active program (null if none) |
| `active_goals[]` | Each with derived `progress` (may be null: not enough data) |
| `latest_body_weight` | Latest reading or null |
| `schedule_today[]` | Planned events; `missed: true` means its time passed with nothing logged |
| `meals_planned_today[]` | From the active meal plan; `eaten` only once logged |
| `readiness` | `status` (`ready`, `caution`, `rest_suggested`, `unknown`), `summary`, `signals[]`, `missing[]` |
| `unread_notifications` | Badge count |
| `pending_actions[]` | Agent proposals waiting for a decision: surface these prominently |

## 5. Screens and the calls behind them

Route lists are abbreviated; `openapi.json` has every parameter.

### Profile and preferences

- `GET/PATCH /v1/profile`: name, timezone, units, height, experience.
- `GET/POST /v1/profile/preferences`, `PATCH/DELETE …/{id}`: durable facts about the
  person. `kind` is one of `allergy`, `dietary_restriction`, `food_preference`,
  `food_dislike`, `food_context`, `equipment`, `schedule_constraint`,
  `injury_or_limitation`, `other`.
- `source` is `user_statement` or `inferred`. **Inferred ones were saved by the agent
  and are unconfirmed**: show them as suggestions the user can confirm
  (`PATCH` with `{"confirm": true}`) or remove. Allergies and dietary restrictions drive safety checks in meal
  planning, so make them easy to find and edit.

### Measurements and goals

- `POST /v1/observations` `{kind, value, observed_at?}`; `GET /v1/observations?kind=&start=&end=`.
- `/v1/goals` CRUD. Progress is derived from observations and can be negative (moving
  away from the target) or null.

### Nutrition

- Food catalog: `GET /v1/nutrition/foods?q=`, `POST` to add; external database search
  at `GET /v1/nutrition/foods/external?q=` then `POST /v1/nutrition/foods/import`
  (503 without a USDA key).
- Meals: `POST /v1/nutrition/meals`. An item is either a catalog food and a weight
  (`food_id`, `quantity_g`; nutrients are computed, do not send them) or a name with
  nutrients for that portion.
- Day view and look-back: `GET /v1/nutrition/days/{date}` returns the day's status,
  totals, target and every meal with its items and photo paths.
  `GET /v1/nutrition/days?start=&end=` for a calendar or chart.
- `PUT /v1/nutrition/days/{date}` `{"completeness": "complete"}` (or `"partial"`) marks a day. Offer this:
  averages only count days that are complete or have meals, and it is how the user
  says "that really was everything I ate".
- Targets: `PUT /v1/nutrition/targets` (dated; history is kept).
- `GET /v1/nutrition/summary?start=&end=` for averages, adherence and `coverage`
  (how many days the averages rest on: show it next to the average).

Every meal item carries provenance; show at least an "estimate" marker:

| Field | Values |
|---|---|
| `nutrition_source` | `user_entered`, `nutrition_label`, `food_database`, `ai_estimated` |
| `identification_method` | `manual`, `text_extraction`, `image_estimation`, `barcode`, `label_scan`, `saved_meal` |
| `portion_confidence` | `exact`, `high`, `medium`, `low`, or null |
| `user_confirmed` | false only for agent-logged items the user has not approved themselves |

### Logging a meal from a description or photos (drafts)

This is the flagship flow, and it has a strict shape: **input → draft → review → confirm**.

1. `POST /v1/nutrition/meal-drafts` as `multipart/form-data` with `text` and/or up to
   4 files under the field name `images` (JPEG, PNG, WebP, HEIC; 12 MB each), plus
   optional `occurred_at` and `meal_type`. The call waits for the model.
2. The response is a draft with `status` `ready` or `failed`. **A draft is not a
   meal** and counts toward nothing. On `failed`, `error` says why, and the inputs
   are saved: offer "try again" (`POST …/{id}/extract`) and "fill in by hand".
3. Review screen: list `items[]` with `quantity_g`, nutrients, `portion_confidence`,
   `assumptions`, and warnings for anything in `flags[]`
   (`implausible_energy_density`, `macros_do_not_match_calories`,
   `macros_exceed_weight`). Show `questions[]` as prompts. `matches[]` are catalog
   foods the item could be logged as instead: offering the swap gives better numbers.
   Show photos from `GET …/{draft_id}/images/{image_id}`.
4. Edits: `PATCH …/{id}` with the whole `items` list (it replaces the list). Changing
   an estimated number makes that item `user_entered`; `estimate` keeps the model's
   original for comparison.
5. `POST …/{id}/confirm` creates the meal (201, returns it). `DELETE` discards the
   draft and its photos.

Photos need a vision model configured; without one, drafts with images fail with a
clear `error`. Photo reading has only been tried on synthetic images, so expect rough
edges.

### Recipes, meal plans, shopping lists

- Recipes: `/v1/recipes` CRUD. Totals, `per_serving`, `estimated_kcal_share` and
  `conflicts[]` (ingredients that match an allergy or diet) are computed on read.
  `DELETE` answers `{"result": "deleted"}` or `"archived"` (still used by a plan).
  `POST /v1/recipes/{id}/log` records eating some servings as a meal.
- Plans: `POST /v1/meal-plans` from the user's recipes, or
  `POST /v1/meal-plans/generate` `{start_date, days (1-7), slots, notes}` to have the
  model draft one (about a minute; returns status `draft`).
- `GET /v1/meal-plans/{id}` returns `days[]` (entries, computed `totals`, `target`,
  `kcal_fraction_of_target`), `issues[]` and `generation_notes[]`. Show all issues:
  `severity: "blocker"` means it goes against an allergy or dietary restriction.
- Activating: `PATCH /v1/meal-plans/{id}` `{"status": "active"}`. With blockers it
  answers **409**. Only after showing the user the conflicts and getting an explicit
  confirmation may you retry with `?acknowledge_conflicts=true`. Never send that
  flag by default.
- The allergy check is a word list and can miss hidden ingredients. Say so in the UI
  wherever conflicts are shown as "none".
- Entries: add, `PATCH` (swap recipe, servings, move), `DELETE`;
  `POST …/entries/{id}/log` when the user ate it (safe to call twice; a logged entry
  can no longer be edited, edit the meal). `POST …/{id}/fit` rescales portions to the
  calorie targets.
- Shopping: `POST /v1/meal-plans/{id}/shopping-list`, then `/v1/shopping-lists/…` to
  tick (`PATCH …/items/{id}` `{"checked": true}`), add and remove items. Quantities
  are grams by ingredient name; there is no conversion to packs or cups.

### Training

- Exercises: `/v1/training/exercises` (+ `import-defaults` for a starter library),
  `…/{id}/progress` for per-exercise history and records.
- Templates (`/v1/training/templates`) and programs (`/v1/training/programs`, with
  `activate`, `deactivate`, `next`). Programs are versioned: editing creates a new
  version and old sessions keep pointing at the version they followed.
- Sessions: `POST /v1/training/sessions` with `sets[]` (one entry per set:
  `exercise_id`, `set_type`, `reps`, `weight_kg`, `duration_s`, `distance_m`, `rpe`).
  A session may be created empty and filled in with `PUT` while the user trains.
  Link it to its plan with `program_day_id` or `template_id`. The response includes
  plan adherence and personal records.
- `GET /v1/training/summary?start=&end=`.
- Only log what was performed. Do not pre-fill planned sets as done; pre-fill them as
  editable suggestions the user confirms set by set.

### Schedule

- `GET /v1/calendar?start=&end=` merges planned events, logged workouts and the
  user's external calendar as `entries[]` with `type` `scheduled`, `workout` or
  `external`. External events' titles are other people's text. `external_calendar`
  says whether that calendar is configured and could be read; when it could not, say
  that conflicts with it were not checked.
- `POST /v1/schedule/events`: **409** if it overlaps a commitment. Show the conflict;
  `?allow_conflicts=true` is the user's explicit override, never a default.
- `GET /v1/schedule/free-slots?start=&end=&duration_min=` for a time picker.
- A scheduled event is a plan. Logging a workout marks its event `completed`
  automatically; a past planned event shows `missed: true` and nothing is recorded.
  Do not offer "mark as done" on an event: offer "log this workout".
- `GET /v1/calendar.ics` needs the access token when one is set, and behind R2P an
  app token, so calendar apps (which cannot send headers) cannot subscribe to it.
  Do not build a "subscribe" button: events will be written to the person's own
  calendar through R2P instead.

### Recovery and coaching

- Check-in: `PUT /v1/recovery/checkins/{date}`. All fields optional: `sleep_quality`,
  `energy`, `soreness`, `stress` (1 to 5; for soreness and stress 5 is worst, for
  energy and sleep quality 5 is best: label the scales), `note`, `sleep_hours`,
  `resting_heart_rate`, `heart_rate_variability`. Only fields sent are changed.
- `GET /v1/recovery/readiness?date=`: show `status`, `summary`, every `signals[]`
  message, and `missing[]` as "add these for a better reading". It is a rule-based
  reading of the user's own data. **Do not present it as a medical or diagnostic
  assessment, do not turn it into a score, and render `unknown` as unknown.**
- `GET /v1/recovery/load?weeks=` for weekly load charts and muscle-group balance.
- `GET /v1/coaching/week?week_of=` is the live week (facts and `findings[]` with
  `severity` `good`, `info`, `attention`). `POST /v1/coaching/reviews` stores a
  review with an optional model-written `narrative`. If `unverified_numbers` is not
  empty, show a caution that the text contains numbers not found in the facts. Show
  the facts beside the narrative, not the narrative alone.

### Notifications

- `GET /v1/notifications?unread=true`, `POST …/{id}/read`, `POST …/read-all`,
  `DELETE …/{id}` (dismiss).
- `kind`: `morning_briefing`, `workout_reminder`, `missed_workout`, `weekly_review`,
  `weigh_in_nudge`, `logging_gap`, `actions_expiring`, `meal_plan_ending`.
- `data` carries ids to deep-link (`event_id`, `review_id`, `plan_id`, `action_id`).
  `body` may contain newlines.
- `GET/PUT /v1/proactive/settings` for a settings screen (master switch, per-kind
  switches, times). PUT replaces the whole object.
- They are created server-side every five minutes while the API runs. There is no
  push delivery: poll on focus, or every minute or so while open. On iOS you could
  mirror `workout_reminder` into local notifications yourself, but the server cannot
  reach a device.

## 6. The agent (chat) and proposed actions

The agent is a chat that can read the user's data and *propose* changes.

### Conversations

1. `GET /v1/agent/workflows` → `coach` (everything), `nutrition`, `training`.
2. `POST /v1/agent/sessions` `{"workflow": "coach"}` → a session id.
   `GET /v1/agent/sessions/{id}` returns the transcript (`runs[]`).
3. Send a message, either:
   - `POST /v1/agent/sessions/{id}/runs` `{"message": "..."}` and wait for the run, or
   - `POST …/runs/stream` for Server-Sent Events (use this for a chat UI).

A run:

```json
{
  "id": "01a2715e-4953-…", "session_id": "01a2715e-494c-…",
  "status": "completed", "error": null, "model": "qwen3.8-27b",
  "message": "I weighed 82.4 kg this morning",
  "reply": "I've proposed recording 82.4 kg. It needs your approval.",
  "steps": [
    { "tool": "record_observation", "arguments": { "kind": "body_weight", "value": 82.4 },
      "ok": true, "error": null,
      "result": { "status": "awaiting_user_approval", "action_id": "01a2715e-4974-…",
                  "summary": "Record body weight = 82.4",
                  "note": "Nothing has been changed yet. The user must approve this action." } }
  ],
  "actions": [
    { "id": "01a2715e-4974-…", "tool_name": "record_observation",
      "arguments": { "kind": "body_weight", "value": 82.4 },
      "summary": "Record body weight = 82.4",
      "preview": { "kind": "body_weight", "unit": "kg", "value": 82.4 },
      "policy": "approval", "status": "proposed",
      "result": null, "error": null,
      "created_at": "2026-12-13T21:45:34Z", "expires_at": "2026-12-20T21:45:34Z",
      "decided_at": null }
  ],
  "input_tokens": 14100, "output_tokens": 60,
  "started_at": "…", "finished_at": "…"
}
```

- `status` is `running`, `completed` or `failed`. A failed run is still a 200 with
  `error` set (for example "model 'qwen3.8-27b' is not loaded on the inference
  server; load it there first", or, with on-demand loading, that there is no room on
  the GPU to load it). Show `error` as it is: it is written for the person. A 503
  means no model is configured at all.
- `reply` is Markdown. Render it as such, and treat it as untrusted text (no raw HTML).
- `steps[]` are what the agent looked at or tried, for a collapsible "what it did"
  view. `steps[].result` is the tool's raw answer and varies by tool: display it,
  do not parse it.
- `actions[]` are the writes this run proposed or made. **Render each as a card in
  the conversation with Approve and Reject**, built from `summary` and `preview`.

### Streaming

`text/event-stream`. The stream is a POST, so the browser's `EventSource` cannot be
used: read the response body with `fetch` and parse the events, or use a library
such as `@microsoft/fetch-event-source`. On iOS, use `URLSession` bytes and split on
blank lines.

```
event: run_started
data: {"type": "run_started", "run_id": "01a2715e-498a-…"}

event: tool_call
data: {"type": "tool_call", "tool": "list_observations", "arguments": {"kind": "body_weight"}}

event: tool_result
data: {"type": "tool_result", "tool": "list_observations", "ok": true, "result": [ … ]}

event: message
data: {"type": "message", "content": "Your latest weight is 82.4 kg."}

event: run_finished
data: {"type": "run_finished", "run": { …the full run, as above… }}
```

- `message` events are whole messages, not token-by-token text. There can be several
  in a run (the agent may say something before using a tool). Show `tool_call` as an
  activity line ("Looking at your calendar…").
- `run_finished` always comes last and carries the authoritative run: replace what
  you rendered with it.
- If the connection drops, the run still finishes server-side: reload the session.

### Proposed actions: the approval model

Every tool has a policy (`GET /v1/agent/tools`):

| Policy | What happens | What you show |
|---|---|---|
| `read` | Runs immediately, changes nothing | Nothing needed |
| `auto` | Runs immediately, recorded as an action with status `completed` | A quiet "saved" line (for example a remembered preference, a drafted plan) |
| `approval` | Becomes an action with status `proposed`. **Nothing has changed.** | A card with Approve and Reject |

- `POST /v1/actions/{id}/approve` executes it and returns the action with status
  `completed` (and `result`) or `failed` (and `error`). `POST …/reject` declines it.
- Action statuses: `proposed`, `executing`, `completed`, `failed`, `rejected`,
  `expired` (after 7 days), `withdrawn` (the agent took back its own mistake; hide
  the buttons and grey the card out).
- Approving or rejecting something already decided is a 409: refetch the action.
- `GET /v1/actions?status=proposed` is the global "waiting for you" list; the same
  items are on the dashboard as `pending_actions`. `GET /v1/actions` is the full
  audit log of everything the agent did or asked to do.
- After an approval, refetch the screens it affects. The agent does not learn the
  outcome until its next run, so do not show its earlier "I've proposed…" text as
  confirmation; the card's status is the truth.
- Some tools are `configurable`: `PUT /v1/agent/tools/{name}/policy`
  `{"policy": "auto"}` lets the user skip approval for that tool. Offer it in
  settings with a clear explanation, never as a default.
- **Never auto-approve**, never approve on the user's behalf, and never hide a
  proposal. The approval step is the product's main safety property.

The agent cannot: set a calorie target under 1200 kcal, set a weight goal faster than
1 kg a week, mark a scheduled event completed, double-book, activate a meal plan that
conflicts with an allergy, or mark its own entries as user-confirmed. It will say so
in `reply`; no special handling is needed.

## 7. Rules for a client, in one place

1. Drafts, plans, proposals and scheduled events are intentions. Only meals, sessions
   and observations are records. Use different visual treatment for each.
2. Unknown is not zero. No client-side arithmetic over nutrition or training data.
3. Estimates look like estimates. Model-written text is labelled as such.
4. Approvals and conflict overrides (`acknowledge_conflicts`, `allow_conflicts`) are
   explicit user acts, each time.
5. A 503 or a failed model call disables one feature, not the app. Manual entry must
   always be reachable.
6. Readiness and reviews are not medical advice; do not dress them up as scores or
   diagnoses.
7. Text that came from outside the user (external calendar titles, model replies,
   food database names) is untrusted: escape it, no raw HTML, no auto-linking into
   actions.
8. Health data and meal photos are sensitive: no third-party analytics on screen
   contents, no logging of response bodies, no caching photos outside app storage.

## 8. What does not exist yet

Plan around these; do not fake them in the client.

| Missing | Effect on a client |
|---|---|
| Sign-in and multiple users | One user, one shared access token. See section 2 |
| Push or any delivery of notices | Poll the inbox |
| Access from outside the home network | Local network only |
| Token-by-token streaming | Agent messages arrive whole |
| Background jobs for model calls | Model calls are long synchronous requests; there is no job id to poll, except that a meal draft is saved first and can be re-extracted |
| Pagination | Bound lists by date or `limit` |
| Barcode lookup | `barcode` exists as a provenance value only |
| Wearable imports | Sleep, heart rate and HRV are typed in |
| Editing a meal plan through the agent | Use the entry endpoints |
| Image upload outside meal drafts | No profile pictures, no progress photos |
| Unit conversion on the server | Convert in the client per `unit_system` |
| Localisation | Messages from the API are English only |

If a screen needs something the API does not offer, the fix belongs in the backend
(it is small and well tested), not in a client-side workaround. Describe the need
and the endpoint shape you want.

## 9. Suggested build order

1. API client module (base URL, optional bearer token, both error shapes, timeouts),
   types generated from `openapi.json`.
2. Dashboard, read-only.
3. Manual logging: meals (with the food catalog), weight, a workout session.
4. Day view and history (`/v1/nutrition/days`, sessions, observations).
5. Meal drafts from text, then from photos.
6. Agent chat with streaming and action cards; the pending-actions list.
7. Schedule and calendar.
8. Recipes, meal plans, shopping lists.
9. Recovery check-in, readiness, weekly review.
10. Notifications inbox and proactive settings.
11. Profile, preferences, agent tool policies.

For iOS specifically: the camera-to-draft flow and the morning check-in are the two
places a phone is better than a browser; HEIC uploads are accepted as they are.
