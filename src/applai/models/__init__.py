"""The tables applAI keeps in the candidate's database.

Every row carries the user_id of the candidate it belongs to, ready for multi-user;
there is no users table yet. States are plain text; applai.orchestrator.move() is the
only way to change one, along its transition table: a state assigned on an object, or set
by an UPDATE that move() did not mark with MOVE_OPTION, is refused (models.guards). Times are
UTC, stored without a time zone, which SQLite cannot keep.

One module per group of tables: offers, applications, training, watch and runs, over base.
"""

from applai.models.applications import (
    BLOCKED,
    FILL_AGAIN,
    HANDED_OVER,
    NO_FIELD,
    REVIEW_STOPPED,
    TAKEN_OVER,
    Application,
    ChoiceAnswer,
    CvChange,
    DraftAnswer,
    InterviewRound,
    SendCorrection,
    StreetAnswer,
    Supervision,
    WritingRule,
    forget_fill,
    stop,
)
from applai.models.base import LOCAL_USER_ID, Base
from applai.models.guards import MOVE_OPTION
from applai.models.offers import Label, Offer, OfferOrigin, OfferState, Triage
from applai.models.runs import AgentRun, StateChange
from applai.models.training import TrainingAttempt, TrainingQuestion
from applai.models.watch import (
    AlertStop,
    AtsSearch,
    CompanyRating,
    CompanyReply,
    LinkedInRead,
    LinkedInRequest,
    LinkedInSearch,
    LinkedInStop,
    MailRead,
    Scan,
)

__all__ = [
    "BLOCKED",
    "FILL_AGAIN",
    "HANDED_OVER",
    "LOCAL_USER_ID",
    "MOVE_OPTION",
    "NO_FIELD",
    "REVIEW_STOPPED",
    "TAKEN_OVER",
    "AgentRun",
    "AlertStop",
    "Application",
    "AtsSearch",
    "Base",
    "ChoiceAnswer",
    "CompanyRating",
    "CompanyReply",
    "CvChange",
    "DraftAnswer",
    "InterviewRound",
    "Label",
    "LinkedInRead",
    "LinkedInRequest",
    "LinkedInSearch",
    "LinkedInStop",
    "MailRead",
    "Offer",
    "OfferOrigin",
    "OfferState",
    "Scan",
    "SendCorrection",
    "StateChange",
    "StreetAnswer",
    "Supervision",
    "TrainingAttempt",
    "TrainingQuestion",
    "Triage",
    "WritingRule",
    "forget_fill",
    "stop",
]
