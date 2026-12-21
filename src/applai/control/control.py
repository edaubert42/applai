"""Each level's correction rate over its sliding window, for the Insights tab (ADR 0004).

A level counts its latest labels, at most the window: offer counts the offer labels, answers
the answers and cv labels (the tailored CV is decided on the same screen), form the form
labels of every ATS together. The full application counts one entry per application at
final validation, its latest validated label, a correction when any label of that
application is one. A level has autonomy when it has at least min_labels labels and a rate
of at most max_rate percent. This only counts: no gate opens on its own.
"""

from collections import Counter
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.form.validation import APPLICATION_LEVEL, FORM_LEVEL
from applai.models import Label
from applai.offers.review import OFFER_LEVEL, Decision
from applai.settings import control_max_rate, control_min_labels, control_window
from applai.texts.correct import ANSWERS_LEVEL
from applai.texts.draft.answer import AnswerStatus
from applai.texts.gate.cv import CV_LEVEL

_LABELS = {OFFER_LEVEL: (OFFER_LEVEL,), ANSWERS_LEVEL: (ANSWERS_LEVEL, CV_LEVEL),
           FORM_LEVEL: (FORM_LEVEL,)}  # fmt: skip
VALIDATED = "validated"  # the decision of final validation's label (applai.form.validation)
_TOP = 3  # at most 3 decline reasons and 3 answer changes on the Insights tab


class Status(StrEnum):
    AUTONOMY = "autonomy"
    YOU_CHECK = "you_check"
    NOT_ENOUGH = "not_enough"


class LevelRate(BaseModel):
    level: str
    labels: int
    corrections: int
    rate: float | None  # percent; None with no label
    status: Status


class DeclineReason(BaseModel):
    reason: str
    count: int


class AnswerChange(BaseModel):
    before: str
    after: str | None  # None when deleted without replacement
    count: int


class Control(BaseModel):
    window: int
    min_labels: int
    max_rate: int  # percent
    levels: list[LevelRate]
    decline_reasons: list[DeclineReason]
    answer_changes: list[AnswerChange]


def level_rates(session: Session, user_id: int, data_dir: Path) -> Control:
    """Each level's rate, decline reasons and top answer changes.

    Raises SettingsError when a threshold in settings.yaml is invalid.
    """
    window, min_labels = control_window(data_dir), control_min_labels(data_dir)
    max_rate = control_max_rate(data_dir)
    flags = {level: _corrections(session, user_id, kinds, window)
             for level, kinds in _LABELS.items()}  # fmt: skip
    flags[APPLICATION_LEVEL] = _applications(session, user_id, window)
    levels: list[LevelRate] = []
    for level, corrected in flags.items():
        labels, corrections = len(corrected), sum(corrected)
        if labels < min_labels:
            status = Status.NOT_ENOUGH
        elif corrections * 100 <= max_rate * labels:  # whole numbers: 2 in 20 is 10 %
            status = Status.AUTONOMY
        else:
            status = Status.YOU_CHECK
        rate = corrections * 100 / labels if labels else None
        levels.append(LevelRate(level=level, labels=labels, corrections=corrections, rate=rate,
                                status=status))  # fmt: skip
    return Control(
        window=window,
        min_labels=min_labels,
        max_rate=max_rate,
        levels=levels,
        decline_reasons=_decline_reasons(session, user_id),
        answer_changes=_answer_changes(session, user_id),
    )


def _corrections(session: Session, user_id: int, kinds: tuple[str, ...], window: int) -> list[bool]:
    query = select(Label.correction).where(Label.user_id == user_id, Label.level.in_(kinds))
    return list(session.scalars(query.order_by(Label.id.desc()).limit(window)))


def _applications(session: Session, user_id: int, window: int) -> list[bool]:
    finals = select(func.max(Label.id)).where(Label.user_id == user_id)
    finals = finals.where(Label.level == APPLICATION_LEVEL, Label.decision == VALIDATED)
    latest = finals.group_by(Label.application_id)
    validated = select(Label.application_id).where(Label.id.in_(latest))
    ids = list(session.scalars(validated.order_by(Label.id.desc()).limit(window)))
    corrected = set(
        session.scalars(
            select(Label.application_id).where(
                Label.user_id == user_id, Label.application_id.in_(ids), Label.correction
            )
        )
    )
    return [application_id in corrected for application_id in ids]


def _decline_reasons(session: Session, user_id: int) -> list[DeclineReason]:
    counts: Counter[str] = Counter()
    query = select(Label.reasons).where(
        Label.user_id == user_id,
        Label.level == OFFER_LEVEL,
        Label.decision == Decision.NOT_INTERESTED,
    )
    for reasons in session.scalars(query):
        for reason in reasons or ():
            counts[reason] += 1
    top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:_TOP]
    return [DeclineReason(reason=reason, count=count) for reason, count in top]


def _answer_changes(session: Session, user_id: int) -> list[AnswerChange]:
    counts: Counter[tuple[str, str | None]] = Counter()
    query = select(Label.diff).where(
        Label.user_id == user_id,
        Label.level == ANSWERS_LEVEL,
        Label.decision == AnswerStatus.EDITED,
        Label.diff.is_not(None),
    )
    for diff in session.scalars(query):
        if not diff:
            continue
        for before, after in _diff_changes(diff):
            counts[(before, after)] += 1
    top = sorted(counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1] or ""))[:_TOP]
    return [AnswerChange(before=before, after=after, count=count) for (before, after), count in top]


def _diff_changes(diff: list[dict[str, str]]) -> list[tuple[str, str | None]]:
    """Extract (deleted, inserted | None) changes from an edited answer's word diff."""
    changes: list[tuple[str, str | None]] = []
    index = 0
    while index < len(diff):
        step = diff[index]
        if step.get("op") != "delete":
            index += 1
            continue
        before = (step.get("text") or "").strip()
        nxt = diff[index + 1] if index + 1 < len(diff) else None
        if nxt is not None and nxt.get("op") == "insert":
            after = (nxt.get("text") or "").strip() or None
            index += 2
        else:
            after = None
            index += 1
        if before:
            changes.append((before, after))
    return changes
