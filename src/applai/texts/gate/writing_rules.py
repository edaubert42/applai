"""The candidate's writing rules as Settings shows them.

A rule is kept from a remark on a drafted text (applai.texts.gate.rewrite), or added by the
candidate as a general rule: no application, an empty passage. Drafting follows them all
(applai.texts.draft.agent.prompt_writing_rules). Functions write in the caller's session and do not
commit.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import Application, Offer, WritingRule
from applai.texts.gate.decision import NotFound


class WritingRuleView(BaseModel):
    """One writing rule as Settings shows it: passage, text, date, and its application (none,
    and an empty passage, for a general rule)."""

    id: int
    passage: str
    text: str
    application_id: int | None
    title: str | None
    company: str | None
    created_at: datetime

    @field_serializer("created_at")
    def _utc(self, value: datetime) -> str:
        return value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class WritingRuleUpdate(BaseModel):
    """The text of a new general writing rule, or the edited text of any rule."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _not_blank(self) -> "WritingRuleUpdate":
        self.text = self.text.strip()
        if not self.text:
            raise ValueError("a writing rule needs a non-empty text")
        return self


def _rule_view(rule: WritingRule, offer: Offer | None) -> WritingRuleView:
    return WritingRuleView(id=rule.id, passage=rule.passage, text=rule.text,
                           application_id=rule.application_id,
                           title=offer.title if offer else None,
                           company=offer.company if offer else None,
                           created_at=rule.created_at)  # fmt: skip


def writing_rules(session: Session, user_id: int) -> list[WritingRuleView]:
    """The candidate's writing rules, general ones included, newest first."""
    rows = session.execute(
        select(WritingRule, Offer)
        .outerjoin(Application, WritingRule.application_id == Application.id)
        .outerjoin(Offer, Application.offer_id == Offer.id)
        .where(WritingRule.user_id == user_id)
        .order_by(WritingRule.created_at.desc(), WritingRule.id.desc())
    ).all()
    return [_rule_view(rule, offer) for rule, offer in rows]


def _rule(session: Session, user_id: int, rule_id: int) -> WritingRule:
    rule = session.get(WritingRule, rule_id)
    if rule is None or rule.user_id != user_id:
        raise NotFound(rule_id)
    return rule


def edit_writing_rule(
    session: Session, user_id: int, rule_id: int, request: WritingRuleUpdate
) -> WritingRuleView:
    """Replace the text of one writing rule of the candidate. Raises NotFound."""
    rule = _rule(session, user_id, rule_id)
    rule.text = request.text
    session.flush()
    if rule.application_id is None:
        return _rule_view(rule, None)
    offer = session.get_one(Offer, session.get_one(Application, rule.application_id).offer_id)
    return _rule_view(rule, offer)


def add_writing_rule(session: Session, user_id: int, request: WritingRuleUpdate) -> WritingRuleView:
    """Add a general writing rule: no application, an empty passage; Drafting follows it."""
    rule = WritingRule(user_id=user_id, application_id=None, passage="", text=request.text)
    session.add(rule)
    session.flush()
    return _rule_view(rule, None)


def delete_writing_rule(session: Session, user_id: int, rule_id: int) -> None:
    """Delete one writing rule of the candidate. Raises NotFound."""
    session.delete(_rule(session, user_id, rule_id))
    session.flush()
