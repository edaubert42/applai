"""What the routes of every stage depend on: the database session, the profile, the scanner."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportUnusedFunction=false

from collections.abc import Iterator, Sequence
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from applai.applications import Row
from applai.apply import by_hand, copilot
from applai.models import LOCAL_USER_ID, Application
from applai.offers.review import Card
from applai.pipeline.scanner import Scanner
from applai.profile import Profile, ProfileError, load_profile
from applai.settings import SettingsError, review_min_score
from applai.text import slugify
from applai.watch.kept_replies import Kept, Unseen
from applai.watch.page.logos import LOGOS_DIR, kept_logos
from applai.watch.scan import Watch


def _session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


_Session = Annotated[Session, Depends(_session)]


def _min_score(request: Request) -> int:
    try:
        return review_min_score(request.app.state.data_dir)
    except SettingsError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None


_MinScore = Annotated[int, Depends(_min_score)]


def _company_logos(request: Request, items: Sequence[Card | Row | Unseen | Kept]) -> None:
    """An offer with no logo of its own shows the one kept for its company, as Notion does."""
    logos = kept_logos(request.app.state.data_dir / LOGOS_DIR)
    for item in items:
        item.logo = item.logo or logos.get(slugify(item.company))


def _for_agents(session: Session, application_id: int) -> Application:
    """The candidate's application an agent is to run on: 404, and 409 when it is by hand, or was
    taken over before its form was filled (applai.apply.copilot_take_over)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if application.by_hand_at is not None:
        raise HTTPException(409, by_hand.BY_HAND)
    if application.copilot_taken_over_at is not None and application.state in copilot.UNFILLED:
        raise HTTPException(409, copilot.TAKEN)
    return application


def _profile(request: Request) -> Profile:
    try:
        return load_profile(request.app.state.data_dir)
    except ProfileError as error:  # its message holds no value of the profile
        raise HTTPException(500, str(error)) from None


_Profile = Annotated[Profile, Depends(_profile)]


def _watch(request: Request) -> Watch:
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    return watch


def _scanner(request: Request) -> Scanner:
    scanner: Scanner | None = request.app.state.scanner
    if scanner is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    return scanner


_Scanner = Annotated[Scanner, Depends(_scanner)]
