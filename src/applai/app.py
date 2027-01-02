"""applAI's web app: the API under /api, and the built frontend at / when there is one.

The app opens the candidate's database when it starts, and closes it when it stops; given
a watch, it also runs the scan's schedule meanwhile.
There is no authentication: applai serve listens on 127.0.0.1 only, for one local
candidate, whose rows carry LOCAL_USER_ID. A web page the candidate visits can still reach
it, so the app answers only requests for its own host, and writes only from its own origin, or
the applAI extension's on the routes it uses.
"""

import re
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from fastapi.datastructures import Headers
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from applai import trace
from applai.api import (
    applications,
    apply,
    browser,
    control,
    deps,
    form,
    notifications,
    offers,
    sessions,
    texts,
    training,
)
from applai.api import demo as demo_api
from applai.api import watch as watch_api
from applai.apply import code_fill, copilot_infos, copilot_status, copilot_tab, copilot_take_over
from applai.chrome.site_sessions import SiteSessions
from applai.control import supervisor
from applai.database import open_database
from applai.demo import demo_fill
from applai.form.filling import plan_in_background
from applai.models import LOCAL_USER_ID
from applai.offers.screening import rescreen_waiting
from applai.pipeline import linkedin_search
from applai.pipeline.drafting import draft_in_background
from applai.pipeline.review import review_in_background
from applai.pipeline.scan import run_scan
from applai.pipeline.scanner import Scanner
from applai.settings import SettingsError, extension_id
from applai.watch.scan import Clock, Watch, local_now

# Where the frontend's build lands in a checkout of this repository.
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"

# The names applai serve is reached by, on any port: the bind address already limits who connects.
# Any other Host is a page that renamed itself to the app (DNS rebinding), refused with a 400.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

# The methods that only read: a cross-site page can send them but cannot read the answer.
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}


# The applAI extension's routes (applai.api.browser), whatever the method.
_EXTENSION_PATHS = re.compile(
    r"/api/browser/(pages|apply-links|clicks|forms|fills|sends|tabs|signed-in|locks|copilot|code-fills|wttj-matches|glassdoor|ats-search|notifications|sessions)(/.*)?"
)

# What the side panel writes outside them (extension/panel/*.js), and applAI's own page too: never
# a route that sends, authorizes, validates or drops (ADR 0003).
_PANEL_PATHS = re.compile(
    r"/api/applications/\d+/"
    r"(rewrite|questions|answers/\d+/variants(/\d+)?|cv/(headline(/keep)?|intro))"
)


class SameOriginWrites:
    """Refuses with a 403 any write whose Origin is present and is not http:// + its Host, or
    https:// + it for public_host, the name a hosted demo is reached by behind https. The side
    panel's writes (_PANEL_PATHS) take the extension's Origin as well.

    A browser sends Origin on a cross-site POST, even from a plain form with no script, so
    another site, or another local server on another port, cannot start a scan or decide on
    an offer. A write without Origin is not from a browser page (curl, tests) and goes through.
    The extension's routes refuse any other Origin than chrome-extension:// + the id in
    settings, whatever the method; without Origin they go through like a write.
    """

    def __init__(self, app: ASGIApp, data_dir: Path, public_host: str | None = None) -> None:
        self.app, self.data_dir = app, data_dir
        self.public_host = public_host.lower() if public_host else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        refusal = None
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            origin, host = headers.get("origin"), headers.get("host", "").lower()
            scheme = "https" if host == self.public_host else "http"
            foreign = origin is not None and origin.lower() != f"{scheme}://{host}"
            foreign_write = foreign and scope["method"] not in _READ_METHODS
            panel_write = foreign_write and _PANEL_PATHS.fullmatch(scope["path"])
            if panel_write or _EXTENSION_PATHS.fullmatch(scope["path"]):
                refusal = self._extension_refusal(origin)
            elif foreign_write:
                refusal = JSONResponse({"detail": "Refused: sent by another site."}, 403)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _extension_refusal(self, origin: str | None) -> JSONResponse | None:
        try:
            extension = extension_id(self.data_dir)
        except SettingsError as error:
            return JSONResponse({"detail": str(error)}, 500)
        if extension is None:
            return JSONResponse({"detail": "Refused: set extension_id in settings.yaml."}, 403)
        # Chrome sends no Origin on the extension's GET; a web page always sends one on a
        # POST and cannot read the answer to a cross-site GET.
        if origin is not None and origin != f"chrome-extension://{extension}":
            detail = "Refused: extension_id in settings.yaml is not the id of what sent this."
            return JSONResponse({"detail": detail}, 403)
        return None


# The routes that send an application or authorize it (ADR 0003), whatever the method.
_SEND_PATHS = re.compile(
    r"/api/applications/[^/]+/(authorize-send|validate-and-authorize|sent|sent-outside)"
    r"|/api/browser/sends(/.*)?"
    r"|/api/browser/copilot/[^/]+/(fields|saved|sent|unconfirmed|sent-by-hand|by-hand|take-over)"
)


class NoSendInDemo:
    """Refuses with a 403 every route that sends an application or authorizes it: the demo
    sends nothing, and the extension never receives a send."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _SEND_PATHS.fullmatch(scope["path"]):
            refusal = JSONResponse({"detail": "Refused: nothing is sent in the demo."}, 403)
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_app(
    data_dir: Path,
    frontend_dir: Path = FRONTEND_DIR,
    watch: Watch | None = None,
    clock: Clock = local_now,
    database_dir: Path | None = None,
    backup_dir: Path | None = None,
    demo: bool = False,
    public_host: str | None = None,
) -> FastAPI:
    """The app on the database in database_dir, by default data_dir, serving frontend_dir if
    it exists; backup_dir, by default APPLAI_BACKUP_DIR, keeps the database's copies.

    Given a watch, it scans on schedule and by hand (applai.pipeline.scan), at the time clock gives,
    and searches LinkedIn beside the scans (applai.pipeline.linkedin_search), reading and triaging
    what it finds.
    In demo mode (applai.demo.demo) it never scans, refuses to send or authorize a send, and serves
    and replays its own forms' fills instead of waiting for the extension (applai.demo.demo_fill).
    Given public_host, the name the demo is hosted at behind https, it also answers that host,
    and takes writes from https:// + it.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.data_dir = data_dir
        app.state.engine = engine = open_database(database_dir or data_dir, backup_dir)
        trace.interrupt_runs(engine)  # before the scanner starts a run of this process
        if not demo:  # a rule added to the profile while applAI was off
            rescreen_waiting(engine, data_dir)
        app.state.scanner = None
        schedules: list[supervisor.Schedule] = []  # beside the scans'
        stopping = threading.Event()  # ends a LinkedIn round after its current offer
        app.state.watch, app.state.clock, app.state.extension_asked_at = watch, clock, None
        app.state.extension_version = None  # last X-ApplAI-Extension header from an extension route
        app.state.tabs_posted = None  # when, and the URLs, of the extension's last good post
        app.state.copilot_group_tabs = {}  # application_id -> its agent's group (GroupTab)
        app.state.reader_tabs = {}  # application_id -> its form_reader's tab, reading it again
        app.state.wttj_answered = None  # the scan the extension last answered WTTJ's matches in
        app.state.site_sessions = SiteSessions()  # the offer sites Chrome is signed in to
        if watch is not None and not demo:
            app.state.scanner = Scanner(
                engine, partial(run_scan, engine, data_dir, watch, LOCAL_USER_ID, clock), clock
            )
            app.state.scanner.start_schedule()
            supervision = supervisor.Schedule(
                partial(supervisor.tick, engine, data_dir, watch.runner, clock, review)
            )
            search = supervisor.Schedule(
                partial(linkedin_search.tick, engine, data_dir, watch, clock, stopping)
            )
            schedules = [supervision, search]
            supervision.start()
            search.start()
        elif demo:  # no schedule: a visitor starts it
            app.state.scanner = Scanner(engine, demo_fill.demo_scan, clock, scan_times=())
        try:
            yield
        finally:
            stopping.set()
            for schedule in schedules:
                schedule.stop()
            if app.state.scanner is not None:
                app.state.scanner.stop_schedule()
            engine.dispose()

    # Every start of a Review: with watch, it checks the mailbox before fast apply sends (ADR 0012).
    review = partial(review_in_background, watch=watch)
    app = FastAPI(title="applAI", lifespan=lifespan)
    app.state.demo = demo
    app.state.address = None  # applAI's own URL, set by applai serve, for an agent's hook
    app.state.extension_copy_error = None  # why applai serve could not copy the extension
    demo_filled = partial(demo_fill.fill_in_background, review=review)
    app.state.plan_fill = demo_filled if demo else plan_in_background
    app.state.draft = draft_in_background  # what api.browser's stages hand on (ADR 0018)
    app.state.review = review
    # The last added runs first: a request for another host is refused before its Origin is read.
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(SameOriginWrites, data_dir=data_dir, public_host=public_host)
    if demo:
        app.add_middleware(NoSendInDemo)
    hosts = [*ALLOWED_HOSTS, public_host] if public_host else ALLOWED_HOSTS
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.include_router(control.router)
    app.include_router(watch_api.router)
    app.include_router(offers.router)
    app.include_router(applications.router)
    app.include_router(training.router)
    app.include_router(texts.router)
    app.include_router(form.router)
    app.include_router(deps.panel)  # texts' and form's routes the side panel words
    app.include_router(apply.router)
    app.include_router(browser.router)
    app.include_router(notifications.router)
    app.include_router(sessions.router)
    app.include_router(code_fill.router)
    app.include_router(copilot_tab.router)
    app.include_router(copilot_take_over.router)
    app.include_router(copilot_status.router)
    app.include_router(copilot_infos.router)
    if demo:
        app.include_router(demo_api.router)
    # Mounted last: the API's routes come first.
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")
    return app
