"""Setting an offer aside, by Watch, and the two codes the stages below the offers read: the rule
of an offer the site closed, and the work mode of a remote one. The offers' screening imports them
from here (ADR 0018: a stage imports no stage above it)."""

from sqlalchemy.orm import Session

from applai.models import Offer, OfferState
from applai.orchestrator import Actor, move

REMOTE = "remote"
CLOSED = (
    "closed"  # the rule of an offer the site closed (applai.watch.details, applai.offers.closed)
)
UNREADABLE = "unreadable"  # the rule of an old workflow offer whose page cannot be read
DUPLICATE = "duplicate"  # the rule of a short link whose landing URL is another offer's


def set_aside(session: Session, offer: Offer, rule: str) -> None:
    """Move an offer to screened_out, by Watch, with the rule that did it; does not commit."""
    move(session, offer, OfferState.SCREENED_OUT, Actor.WATCH)
    offer.screened_rule = rule
