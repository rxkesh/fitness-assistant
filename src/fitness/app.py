import hmac
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from fitness.agent.router import actions_router
from fitness.agent.router import router as agent_router
from fitness.coaching.router import router as coaching_router
from fitness.config import get_settings
from fitness.dashboard.router import router as dashboard_router
from fitness.errors import DomainError
from fitness.goals.router import router as goals_router
from fitness.identity.provider import get_identity_provider
from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.key_keeper import KeyKeeper
from fitness.meal_planning.router import plans_router, recipes_router, shopping_router
from fitness.nutrition.drafts_router import router as meal_drafts_router
from fitness.nutrition.router import router as nutrition_router
from fitness.observations.router import router as observations_router
from fitness.proactive.router import router as proactive_router
from fitness.proactive.scheduler import Scheduler
from fitness.profiles.router import router as profiles_router
from fitness.recovery.router import router as recovery_router
from fitness.scheduling.router import router as scheduling_router
from fitness.training.router import router as training_router


def _route_path(scope) -> str:
    """The path the routes see. Given a root path (FITNESS_ROOT_PATH), uvicorn puts it
    in front of every request's path, and routing takes it off again; a check on the
    path must take it off too, or `/apps/fitness/v1/...` would not look like `/v1`."""
    path, root = scope["path"], scope.get("root_path", "")
    if root and (path == root or path.startswith(root + "/")):
        return path[len(root) :] or "/"
    return path


def create_app() -> FastAPI:
    get_identity_provider()  # fail at startup, not on first request, if auth is misconfigured

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        interval = get_settings().proactive_interval_seconds
        scheduler = Scheduler(interval) if interval > 0 else None
        if scheduler:
            scheduler.start()
        keeper = KeyKeeper()
        keeper.start()
        yield
        keeper.stop()
        if scheduler:
            scheduler.stop()

    settings = get_settings()
    # The root path (FITNESS_ROOT_PATH) is the server's to set, not the app's: `fitness.serve`
    # passes it to uvicorn. FastAPI's own `root_path` argument is deprecated.
    # No redirect from `/v1/goals/` to `/v1/goals`: Starlette's would carry an absolute
    # URL, which R2P drops (it passes a Location only inside /apps/fitness/), leaving
    # a client a redirect to nowhere. A path with a stray slash is simply not found,
    # the same in every mode.
    app = FastAPI(title="Fitness API", version="0.1.0", lifespan=lifespan, redirect_slashes=False)

    if settings.auth_mode == "r2p":
        from fitness import serve

        if problem := serve.socket_problem():
            raise RuntimeError(problem)

        @app.middleware("http")
        async def unix_socket_only(request: Request, call_next):
            # The identity header is trusted because only the R2P edge can open the
            # unix socket. Uvicorn reports no client address for a unix socket; any
            # TCP peer could set the header itself, so it gets nothing.
            if request.scope.get("client") is not None:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "code": "forbidden",
                            "message": "in R2P mode this API answers only on its unix socket",
                        }
                    },
                )
            return await call_next(request)

    # In R2P mode the Gateway signs people in and never forwards Authorization.
    token = settings.api_token if settings.auth_mode == "dev" else None
    if token:
        expected = f"Bearer {token}".encode()

        @app.middleware("http")
        async def require_token(request: Request, call_next):
            # Preflight requests carry no credentials; CORS (added below, so it runs
            # first) answers them for allowed origins.
            if _route_path(request.scope).startswith("/v1") and request.method != "OPTIONS":
                sent = request.headers.get("authorization", "").encode()
                if not hmac.compare_digest(sent, expected):
                    return JSONResponse(
                        status_code=401,
                        content={
                            "error": {
                                "code": "unauthorized",
                                "message": "missing or wrong access token",
                            }
                        },
                        headers={"WWW-Authenticate": "Bearer"},
                    )
            return await call_next(request)

    # R2P mode refuses to start with origins set (`fitness.serve`); this keeps an app
    # built another way from answering cross-origin requests anyway.
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins and settings.auth_mode == "dev":
        # Named origins only, never "*": the API has no sign-in, so the list of pages
        # allowed to call it is the only thing between a random website and the data.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.exception_handler(DomainError)
    def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}}
        )

    @app.get("/healthz", tags=["system"])
    def healthz() -> dict:
        with get_sessionmaker()() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok"}

    for router in (
        dashboard_router,
        profiles_router,
        observations_router,
        goals_router,
        nutrition_router,
        meal_drafts_router,
        recipes_router,
        plans_router,
        shopping_router,
        training_router,
        scheduling_router,
        recovery_router,
        coaching_router,
        proactive_router,
        agent_router,
        actions_router,
    ):
        app.include_router(router)
    return app
