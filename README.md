# Fitness backend

API-first backend for a personal fitness assistant. The database stores facts, domain
services enforce invariants, analytics are deterministic, and the (future) agent is a
consumer of the same services the REST API uses. Nothing here needs an inference
provider to work.

## Status

| Milestone | State |
|---|---|
| M1 Backend foundation (API, PostgreSQL, migrations, identity, tests) | done |
| M2 Profile, preferences, observations, goals | done |
| M3 Deterministic nutrition (catalog, USDA lookup, meals, targets, analytics) | done |
| M5 Training (exercises, templates, versioned programs, sessions, analytics) | done |
| M6 Agent runtime (tools, context, sessions, action approvals) | done, evaluated against R2P models |
| M4 AI meal ingestion (description or photos → reviewable draft) | done; tried on real models (photos only with synthetic images) |
| M7 Scheduling (events, conflicts, free slots, external calendar, agent tools) | done |
| M8 Meal planning (recipes, plans checked against targets and allergies, AI drafts, shopping lists) | done; drafting tried on a real model |
| M9 Recovery and coaching (check-ins, readiness, training load, weekly review) | done; tried on a real model |
| M10 Proactive workflows (scheduled checks that leave notices in an inbox) | done; delivery is the inbox only |

## Run it

Requires `uv` and, for the local database, `mamba`/`conda` (no Docker or root needed).

```bash
make setup     # install Python deps + a project-local PostgreSQL into .dev/
make run       # start Postgres, migrate, serve on http://127.0.0.1:8000  (docs at /docs)
make test      # runs against a real Postgres database, schema built by the migrations
make lint
make openapi   # regenerate docs/openapi.json, the frontend contract
make eval      # agent scenarios against the real model in .env (slow, model-dependent)
```

Configuration is by environment variable or `.env`; see [.env.example](.env.example).
USDA food search needs a free API key in `FITNESS_USDA_API_KEY`; everything else works
without it.

The agent needs an OpenAI-compatible chat endpoint with tool calling. Without one the
agent endpoints return 503 and the rest of the API is unaffected.

### Using R2P Engine

The backend is an ordinary client app of the R2P Gateway
([client guide](../r2p-engine/docs/api/README.md)); it never talks to the Control Plane.

```bash
FITNESS_INFERENCE_BASE_URL=https://r2p-shamu.local/v1
FITNESS_INFERENCE_CA_FILE=.dev/r2p-browser-root.pem  # the root that signs the Gateway
FITNESS_INFERENCE_MODEL=Inkling-2-Mini-UD-Q8_K_XL     # R2P's default, always loaded
FITNESS_INFERENCE_SERVICE_TOKEN_FILE=/home/you/.config/r2p/apps/fitness.token  # fitness's own service token
```

- **Token:** behind R2P (R2P mode), fitness's own service token, in a file R2P's
  `scripts.site app-key fitness` writes and fitness renews itself; each model call goes
  as the person it is for, once they started Fitness on R2P's Apps page
  ([operations](docs/operations.md)). Without one (or outside R2P mode),
  `FITNESS_INFERENCE_API_KEY` instead: an R2P API token from its page or from app
  sign-in by code. Either lives only in `.env`, which is git-ignored. The server's
  first log line says which it uses.
- **Models:** by default a request whose model is not loaded fails with a message saying
  so; load it on the R2P Models & GPU page. With `FITNESS_INFERENCE_LOAD_ON_DEMAND=true`
  (R2P API 0.24.0+; with the service token, fitness's `load` grant and a person allowed
  to load models, otherwise an R2P account allowed to), a request a person made asks R2P
  to load the stopped model and waits for it. R2P never unloads another model
  to make room, so with the GPU full it still fails, with a message saying why. The
  background checks never load a model.
- **Model choice matters:** see [the evaluation results](docs/evaluation/README.md).

## Talking to the agent

```
POST /v1/agent/sessions                      {"workflow": "coach"}
POST /v1/agent/sessions/{id}/runs            {"message": "I had oats for breakfast"}
POST /v1/agent/sessions/{id}/runs/stream     same, as Server-Sent Events
GET  /v1/actions?status=proposed             what the agent wants to change
POST /v1/actions/{id}/approve | /reject
GET  /v1/agent/tools                         every tool and its approval policy
GET  /v1/agent/context                       exactly what the agent is told about you
```

The agent reads freely but never writes directly: each write is a proposed action that
runs only when approved, or immediately for the few tools you switch to `auto` with
`PUT /v1/agent/tools/{name}/policy`.

## Logging a meal from a description or a photo

```
POST  /v1/nutrition/meal-drafts               multipart: text and/or up to 4 images
GET   /v1/nutrition/meal-drafts/{id}          items, totals, flags, catalog matches
PATCH /v1/nutrition/meal-drafts/{id}          correct amounts, swap in a catalog food, add items
POST  /v1/nutrition/meal-drafts/{id}/confirm  only this creates a meal
POST  /v1/nutrition/meal-drafts/{id}/extract  run the model again
DELETE /v1/nutrition/meal-drafts/{id}         discard, and delete its photos
```

A model reads the meal into a draft with estimated weights and nutrients; you review
it and confirm. Estimates stay labelled `ai_estimated` in the logged meal unless you
change the numbers. Photos need `FITNESS_INFERENCE_VISION_MODEL` (in R2P, a loaded
model with `supports_vision`). From a terminal: `uv run python scripts/meal.py "two
eggs and toast"` or `--photo lunch.jpg`.

Looking back: `GET /v1/nutrition/days/{date}` returns everything recorded for a day
(each meal, its items, where each number came from, its photos, totals against the
target). Things you tell it about what you usually buy (`food_context` preferences,
via the API or just by telling the agent) are given to the model when it estimates.

## Scheduling

```
GET   /v1/calendar?start=&end=             plans, logged workouts and your other calendar
GET   /v1/calendar.ics                     the schedule as a feed to subscribe to
GET   /v1/schedule/free-slots?start=&end=&duration_min=&earliest=&latest=
POST  /v1/schedule/events                  plan a workout, meal prep, weigh-in (409 if it overlaps)
PATCH /v1/schedule/events/{id}             move it, or mark it skipped or cancelled
```

A scheduled workout is a plan. Logging the workout marks its plan completed; a plan
whose time passed with nothing logged is reported as missed. Set
`FITNESS_CALENDAR_ICS_URL` to your calendar's private .ics feed and nothing is
scheduled over an existing commitment. The agent schedules through the same rules and
cannot double-book you.

## Meal planning

```
POST  /v1/recipes                          ingredients by weight; nutrition is computed, never stored
POST  /v1/recipes/{id}/log                 you ate some servings: records a meal
POST  /v1/meal-plans                       a plan from your own recipes
POST  /v1/meal-plans/generate              ask the model for a draft (a minute or two)
GET   /v1/meal-plans/{id}                  days, computed totals against targets, issues
PATCH /v1/meal-plans/{id}                  activate (409 if it goes against an allergy or diet)
POST  /v1/meal-plans/{id}/fit              scale portions to each day's calorie target
POST  /v1/meal-plans/{id}/entries/{id}/log you ate the planned meal: records it once
POST  /v1/meal-plans/{id}/shopping-list    every remaining ingredient, added up
```

A meal plan is an intention: nothing counts as eaten until an entry is logged. The
model only proposes recipes and which day they go on. Code computes every total, sends
ingredients that match an allergy or dietary restriction back to be replaced, scales
portions to the calorie target, and saves the result as a draft for you to activate.
The allergy check is a word list: it catches common names (peanut, shrimp, milk) and
cannot know about hidden ingredients, so read the recipes if an allergy is serious.

`uv run python scripts/plan.py --days 3 "quick dinners"` drafts a plan, shows it, and
offers to activate it and print a shopping list. Or ask the agent to plan your meals.

## Recovery and coaching

```
PUT  /v1/recovery/checkins/{date}    how you feel (1-5 ratings, a note), sleep, resting HR, HRV
GET  /v1/recovery/readiness          today against your own recent normal, with the reasons
GET  /v1/recovery/load?weeks=        training week by week; last 7 days against the 4 before
GET  /v1/coaching/week?week_of=      a week's facts and findings, computed live (no model)
POST /v1/coaching/reviews            store a week's review, with a short narrative if a model is up
```

Readiness is rules over your own records: last night's sleep, resting heart rate and
HRV against your previous 28 days, how you say you feel, how hard the last week was,
and whether you ate. It answers `ready`, `caution`, `rest_suggested` or `unknown`, lists
the numbers behind every signal and what is missing, and is not a medical assessment.
A weekly review is computed facts plus rule-based findings; a model may put them into
words, and any number it writes that is not in the facts is listed on the review.

## Proactive notices

```
GET  /v1/notifications?unread=true    what the app noticed on its own
POST /v1/notifications/{id}/read      (also /read-all; DELETE dismisses one)
GET  /v1/proactive/settings           PUT to switch everything or single kinds off, change times
POST /v1/proactive/run                run your checks now
```

While the API runs, it checks every five minutes (`FITNESS_PROACTIVE_INTERVAL_SECONDS`,
0 to switch off; `python -m fitness.proactive` runs once, for cron) and leaves notices:
a morning briefing, a reminder before a scheduled workout, a note when a scheduled
workout passes with nothing logged, last week's review on Monday, and nudges when you
stop weighing in or logging, a proposal is about to expire, or a meal plan is ending.
A notice is only a notice: the checks never log, schedule, re-plan or approve anything.
They reach you through the inbox and the dashboard's unread count; there is no push,
email or message delivery yet.

To try it from a terminal: `make run`, then `uv run python scripts/chat.py`. Behind
R2P, set `FITNESS_CLIENT_URL` and sign the scripts in once with
`uv run python scripts/signin.py` ([operations](docs/operations.md#switching-to-r2p)). See
[docs/testing.md](docs/testing.md) for what to test by hand.

Building a client (web, iOS)? Start with [docs/frontend-guide.md](docs/frontend-guide.md).

`make run` listens on this machine only. `make run-lan` makes the API reachable from
other devices on the local network; it requires `FITNESS_API_TOKEN` in `.env`, which
every `/v1` request must then send as `Authorization: Bearer <token>`. It serves HTTPS
when `FITNESS_TLS_CERT_FILE` and `FITNESS_TLS_KEY_FILE` are set (see `.env.example`),
and warns when it falls back to plain HTTP.

To keep it running across reboots, install it as systemd user services:
`scripts/service.sh install` ([docs/operations.md](docs/operations.md)). The server
never migrates on its own; it refuses to start until `make migrate` has been run.

`make run-r2p` runs it as it runs behind R2P (see
[docs/r2p-apps-proposal.md](docs/r2p-apps-proposal.md)): people are signed in by the
R2P Gateway, which names them in its `X-R2P-*` headers, and the API listens only on
the unix socket `.dev/fitness.sock` (mode 0660) for the R2P edge to forward to. Try
it with `curl --unix-socket .dev/fitness.sock -H "X-R2P-User-Id: <uuid>"
-H "X-R2P-User: me" -H "X-R2P-Via: app-token" http://x/v1/profile`. Switching the
boot service over: [docs/operations.md](docs/operations.md#switching-to-r2p).
To keep what you recorded in dev mode, move it to your R2P id (from R2P's
`GET /auth/me`) before or after you first sign in:
`uv run python -m fitness.identity move dev:local-user r2p:<your id> --dry-run`, then
again without `--dry-run`.

`compose.yaml` and `Dockerfile` describe the single-host deployment (API + Postgres).

## Layout

```
src/fitness/
  app.py, config.py, errors.py
  identity/        who is calling (IdentityProvider) -> resolved user id
  profiles/        profile + reviewable preferences (allergies, dislikes, equipment, ...)
  observations/    measured scalar facts over time (weight, RHR, sleep, steps, ...)
  goals/           goals; progress is derived from observations
  nutrition/       food catalog, meals with provenance, versioned targets, analytics
  training/        exercises, templates, programs, logged sessions, progress analytics
  scheduling/      planned events, conflict detection, free slots, calendar view and feed
  agent/           run loop, context builder, workflows, typed tools, proposed actions
  dashboard/       today's consolidated state
  integrations/    adapters behind protocols (food_data/usda, inference/openai_compatible)
  infrastructure/  database base classes and session
migrations/        Alembic
tests/             API-level tests against Postgres (never touch real services)
evals/             agent scenarios run against a real model
```

Each domain has `models.py`, `schemas.py`, `service.py`, `router.py`. Services take a
session and a resolved `user_id`, never commit, and are what agent tools will call.

Design decisions and where they depart from the original proposal:
[docs/decisions.md](docs/decisions.md).
