"""The routes of control: health, each level's correction rate, costs, services, the bench."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from typing import Literal

from alembic.runtime.migration import MigrationContext
from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel

from applai.api.deps import _Session
from applai.bench.triage import BenchError, BenchResults, bench_results
from applai.control.control import Control, level_rates
from applai.control.services import ServicesStatus, services_status
from applai.control.silence import keep_alert_stop
from applai.costs import Costs, costs
from applai.models import LOCAL_USER_ID
from applai.settings import SettingsError
from applai.watch.alerts import SOURCES
from applai.watch.scan import utc

router = APIRouter(prefix="/api")


class Health(BaseModel):
    status: Literal["ok"]
    database_revision: str | None
    demo: bool  # the public demo (applai.demo.demo): nothing is sent


@router.get("/health")
def health(session: _Session, request: Request) -> Health:
    revision = MigrationContext.configure(session.connection()).get_current_revision()
    return Health(status="ok", database_revision=revision, demo=request.app.state.demo)


@router.get("/control")
def control(session: _Session, request: Request) -> Control:
    """Each level's correction rate over its window, and whether it has autonomy (ADR 0004)."""
    try:
        return level_rates(session, LOCAL_USER_ID, request.app.state.data_dir)
    except SettingsError as error:
        raise HTTPException(500, str(error)) from None


@router.get("/costs")
def agent_costs(session: _Session) -> Costs:
    """What the agents cost since the start, from the trace: volumes, averages, per agent."""
    return costs(session, LOCAL_USER_ID)


@router.get("/bench")
def bench() -> BenchResults:
    """Measured public bench entries from bench/results/triage.json, or empty when none yet."""
    try:
        return bench_results()
    except BenchError as error:
        raise HTTPException(500, str(error)) from None


class StoppedAlert(BaseModel):
    last_alert_at: AwareDatetime  # the source's row's, as the page showed it


@router.post("/alerts/{source}/stop", status_code=204)
def stop_alert(source: str, body: StoppedAlert, session: _Session) -> None:
    """`I stopped this alert`: the source's silence seen is no longer shown."""
    if source not in SOURCES.values():
        raise HTTPException(404, "Unknown source.")
    keep_alert_stop(session, LOCAL_USER_ID, source, utc(body.last_alert_at))


@router.get("/services")
def services(request: Request, session: _Session) -> ServicesStatus:
    """The state of every service applAI depends on, by category."""
    s = request.app.state
    return services_status(
        session,
        LOCAL_USER_ID,
        s.data_dir,
        s.clock,
        s.extension_asked_at,
        s.scanner,
        s.watch,
        s.site_sessions.known(),
        s.extension_version,
        s.extension_copy_error,
    )
