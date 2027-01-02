"""The tables of an application: its form, texts, corrections and supervision."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from applai.models.base import Base, utc_now


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (Index("ix_applications_user_state", "user_id", "state"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), unique=True)
    state: Mapped[str]
    form_url: Mapped[str | None]  # where the offer's form lives (applai.texts.capture)
    form_url_error: Mapped[str | None]  # why it was not found or read: the candidate pastes it
    # The form's fields as the extension read them (texts.capture.FormField), none until then.
    form_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    form_failures: Mapped[int] = mapped_column(server_default="0")  # by the extension
    form_failed_at: Mapped[datetime | None]  # the last of them
    form_failed_page: Mapped[int | None]  # read page by page: the page form_url_error is about
    # Why the form_reader agent failed to read the form in Chrome (texts.form_reader), until a
    # read succeeds or the candidate pastes the URL; of a form read again, the next step does too.
    form_agent_error: Mapped[str | None]
    # What the page showed, in the sentence that run wrote, when it ended with an error; cleared
    # with form_agent_error. The row shows it instead of the error's message.
    form_agent_reason: Mapped[str | None]
    # When that agent read it; none: read by the extension before (ADR 0013).
    read_in_chrome_at: Mapped[datetime | None]
    draft_error: Mapped[str | None]  # why the last Drafting failed (applai.texts.drafting)
    # In-progress rewrite whose last run partially failed: {"key": sha256, "done": [answer_id]}.
    rewrite_state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Variants of answers drafted on request (applai.texts.variants), by answer id, until picked.
    answer_variants: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # The company facts (texts.draft.company), each {text, quote, url}, and when they were read:
    # none is « not read yet », an empty list « nothing found ». Kept until the application goes.
    company_facts: Mapped[list[dict[str, str]] | None] = mapped_column(JSON)
    company_facts_at: Mapped[datetime | None]
    # Filling (form.filling): the actions planned, then what the extension reports it entered.
    fill_plan: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # The fields the plan and filled_fields index: form_fields with the add-another blocks the
    # plan adds; none until planned (form_fields then). Answers keep form_fields' indices.
    fill_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    filled_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # The form_filler's pick on each choice field and what it rests on (applai.form.form_filler).
    fill_choices: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # The fields the form_filler met on pages fields_to_fill has none of, unread and unfilled,
    # each as the form_reader stores a field, with its page; none before such a fill.
    unread_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    fill_error: Mapped[str | None]  # why the last plan or fill failed, until a fill succeeds
    fill_failed_at: Mapped[datetime | None]  # the last fill the extension failed
    fill_again_at: Mapped[datetime | None]  # the candidate's ask to fill again, until it ends
    fill_count: Mapped[int] = mapped_column(server_default="0")  # the fills stored, for Review
    # The date of the CV card the site selected, as reported (YYYY-MM-DD), when not the last
    # fill's day: another application's CV (applai.form.fill_files), blocking in Review.
    fill_cv_date: Mapped[str | None]
    # Code fill (applai.apply.code_fill): each action's last report (held, option_missing,
    # not_held), by "<page>:<its field's index among the page's fields to fill>"
    # (applai.form.fill_queue.page_keys); none before the first.
    code_fill_reports: Mapped[dict[str, str] | None] = mapped_column(JSON)
    # Review (form.review_form): problems found on the filled form, and the run that checked it.
    review_problems: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    review_agent_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_runs.id", use_alter=True)
    )
    review_error: Mapped[str | None]  # why the last Review failed, until a review succeeds
    send_authorized_at: Mapped[datetime | None]  # per-application permission to send (ADR 0003)
    send_error: Mapped[str | None]  # why the extension could not submit or confirm
    # Sent without its tab read first, or on a read with no field: its SendCorrections are unknown.
    send_read_error: Mapped[str | None]
    # Fast apply (ADR 0012): when the candidate turned it on, and the code of the problem that
    # stopped it at a gate; none while it runs, or when it is off.
    fast_apply_at: Mapped[datetime | None]
    fast_apply_stopped: Mapped[str | None]
    # The filling agent's tab, locked against sending until final validation (applai.api.browser,
    # ADR 0011), and when the extension reported the lock set in it; none once the lock ends.
    lock_tab: Mapped[int | None]
    lock_set_at: Mapped[datetime | None]
    # Outside copilot, the tab the form_reader last read the form in: the extension keeps it locked
    # once applAI ended its lock, and the candidate may take over there.
    read_tab: Mapped[int | None]
    # The tab locked when final validation lifted its lock: the only one the extension sends in.
    send_tab: Mapped[int | None]
    # CV tailoring (texts.cv_tailoring): the title line kept, none for the source's; the photo
    # (with, without, unknown) and why; what Filling warns of the CV it rendered; why copilot's
    # tailoring, started at the click, failed (applai.pipeline.cv_tailoring), none on success.
    cv_headline: Mapped[str | None]
    cv_photo: Mapped[str | None]
    cv_photo_reason: Mapped[str | None]
    cv_warning: Mapped[str | None]
    cv_error: Mapped[str | None]
    # The CV's contract as checked by hand (apply.by_hand_check.keep_cv); none for the offer's.
    cv_contract: Mapped[str | None]
    # Copilot (ADR 0014, applai.apply.copilot): when the candidate's click in the extension took the
    # application, the tab it came from, and the language (fr, en) and photo (auto, with,
    # without) they chose; none for an application copilot never took.
    copilot_at: Mapped[datetime | None]
    copilot_tab_id: Mapped[int | None]
    copilot_language: Mapped[str | None]
    copilot_photo: Mapped[str | None]
    # Copilot send: page reads kept until the send, unconfirmed send, and finish-by-hand.
    copilot_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    copilot_send_unconfirmed_at: Mapped[datetime | None]
    copilot_send_note: Mapped[str | None]  # review_running/review_blocking at a first send click
    copilot_by_hand_at: Mapped[datetime | None]
    # Saved from the candidate's tab, for « Réessayer ». Never a correction.
    copilot_saved: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # When « Intéressé » asked the extension for a tab to fill it as copilot in
    # (applai.apply.copilot_tab); none for any other accept, and before #1045.
    tab_asked_at: Mapped[datetime | None]
    # When the candidate asked for its tab, at any step (applai.apply.copilot_tab), until a tab is
    # given to it, or it is validated, sent or dropped.
    resume_asked_at: Mapped[datetime | None]
    # Sign-in (ADR 0020): when the extension clicked the page's Google control, once per tab given;
    # since when the tab's last read is a sign-in page the candidate passes, none once one is not.
    copilot_google_at: Mapped[datetime | None]
    copilot_sign_in_at: Mapped[datetime | None]
    # When code followed the form's URL step in the copilot tab, once in each (apply.code_step).
    copilot_step_at: Mapped[datetime | None]
    # When the candidate took the application over in an agent's tab (applai.apply.
    # copilot_take_over): no agent starts on it by itself, until its answers are reopened or, below
    # filled, a new click.
    copilot_taken_over_at: Mapped[datetime | None]
    # The company contact found in the candidate's mails (offers.company_contact.Contact), kept
    # until a check that ends finds another or none; and when the last check ended, none since one
    # began, and once it failed or was cut: no contact then means « not checked ».
    company_contact: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    company_contact_checked_at: Mapped[datetime | None]
    # By hand (apply.by_hand): when the candidate added it to apply themselves; no agent runs.
    by_hand_at: Mapped[datetime | None]
    # Until when it was by hand: the candidate resumed it, its tab was given, and it is copilot's
    # for good (apply.by_hand.hand_over); none for an application never by hand, or still so.
    by_hand_until: Mapped[datetime | None]
    # The application kept when applAI dropped this one as its duplicate, their form being one
    # (applai.offers.duplicates): its id; none for any other drop, and once rescued.
    duplicate_of_id: Mapped[int | None]
    # A refusal read in a mail (applai.watch.replies): its sentence and when the mail came; on a
    # sent application, a probable one the candidate confirms. The candidate's undo clears both.
    refusal_quote: Mapped[str | None]
    refusal_received_at: Mapped[datetime | None]
    # No longer written: what the candidate saw is on each reply (CompanyReply.seen_at).
    refusal_seen_at: Mapped[datetime | None]
    # When the company acknowledged receipt, read in a mail (applai.watch.replies): the first
    # acknowledgment's date. A fact about the application, never a stage.
    acknowledged_at: Mapped[datetime | None]
    # When the candidate recorded an interview (applai.api.applications), or the date of the mail
    # inviting to one (applai.watch.replies), whichever is recorded first; the candidate's undo
    # clears it, a refusal keeps it. A fact about the application, never a stage.
    interview_at: Mapped[datetime | None]
    # When the candidate recorded an exchange with the company, or the date of the first mail a
    # person there wrote about the application: first, undone and kept as interview_at is.
    exchange_at: Mapped[datetime | None]
    # When the candidate archived a sent application (applai.api.applications), until their undo; a
    # refusal keeps it. A fact about the application: it stays sent.
    archived_at: Mapped[datetime | None]
    # The SHA-256 of each file applai check passed, the only ones applai sent keeps (form.sent).
    checked_files: Mapped[list[str] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)

    @property
    def fields_to_fill(self) -> list[dict[str, Any]]:
        """The fields fill_plan and filled_fields index: fill_fields once planned, else the
        form's."""
        return self.fill_fields if self.fill_fields is not None else self.form_fields or []

    @property
    def code_read(self) -> bool:
        """Whether the extension's read captured the form (code_fill_reports kept, none yet:
        empty), the form_reader never read it in Chrome (applai.apply.code_fill), and code still
        fills it: not once the candidate took it over."""
        by_code = self.code_fill_reports is not None and self.read_in_chrome_at is None
        return by_code and self.copilot_taken_over_at is None

    @property
    def copilot_tab_closed(self) -> bool:
        """Whether a copilot application's tab closed: only the extension opens it again."""
        return self.copilot_at is not None and self.copilot_tab_id is None

    @property
    def read_at(self) -> dict[int, int]:
        """Each field to fill the page has, by its index in the form's read: a copy of a block
        the plan added after a section's last one is not in the page."""
        read, at = self.form_fields or [], dict[int, int]()
        for index, field in enumerate(self.fields_to_fill):
            if len(at) < len(read) and field == read[len(at)]:
                at[index] = len(at)
        return at


class InterviewRound(Base):
    """One meeting or exercise of the hiring process of a sent application, as the candidate wrote
    it (applai.rounds) or a mail gave it (applai.watch.match.meeting): a fact, never a stage.
    position orders an application's rounds, with holes once one is deleted. No id is given twice,
    so a page still showing a deleted round never changes a later one."""

    __tablename__ = "interview_rounds"
    __table_args__ = (
        UniqueConstraint("application_id", "position"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    position: Mapped[int]
    kind: Mapped[str]  # applai.rounds.Kind
    starts_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]  # alone, an exercise's deadline
    person: Mapped[str | None]
    link: Mapped[str | None]
    status: Mapped[str]  # planned until the candidate says done or cancelled, or a mail cancels it
    # The names of the values above a mail wrote, which a later one may replace: the candidate typed
    # every other value.
    from_mail: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    # The day a mail gave with no time, in the candidate's time zone; none once starts_at is known.
    starts_on: Mapped[date | None]
    # The day it was on before it last moved, and its time then when known: a later mail about that
    # move moves no other round.
    was_on: Mapped[date | None]
    was_at: Mapped[datetime | None]
    # The prep sheet (applai.texts.prep_sheet.stored), kept until a newer one is ready, and why the
    # last one asked for is not there: interrupted from its start on, until it ends.
    prep_sheet: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    prep_error: Mapped[str | None]
    # What the candidate noted after it (applai.training.debrief), none until they save one. A
    # change of status keeps it.
    debrief: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class CvChange(Base):
    """One change CV tailoring kept on a copy of the application's CV (applai.texts.cv_tailoring).

    op is reorder (path names a list: its items' texts, as JSON, in old and new order), reword
    (path names a bullet, new_text cites facts) or drop (a bullet). pending until the
    candidate's check.
    """

    __tablename__ = "cv_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    op: Mapped[str]
    path: Mapped[str]  # in the CV source: experience[0].bullets[2], skills…
    old_text: Mapped[str]
    new_text: Mapped[str | None]  # none for a drop
    edited_text: Mapped[str | None]  # the candidate's text for a reword; new_text stays as drafted
    facts: Mapped[list[str]] = mapped_column(JSON)  # a reword's fact ids
    status: Mapped[str] = mapped_column(server_default="pending")  # AnswerStatus values
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


# A draft answer's field_index while no field takes it: a text from when its application was by
# hand, kept (applai.texts.draft.kept_texts). No screen, gate, fill nor send reads it.
NO_FIELD = -1


class DraftAnswer(Base):
    """One answer, or the cover letter, the Drafting agent wrote for a field of a form.

    sentences are the agent's, each {text, facts} citing validated facts (ADR 0008), and a
    letter's also {paragraph}, its index, and may cite the application's company_facts (C1);
    text is them joined without the facts' ids, a letter's paragraphs by blank lines between its
    greeting and sign-off (applai.texts.drafting). status is pending until the candidate's label
    (applai.texts.correct); edited_text is the candidate's, when they edited it. An answer no fact
    backs has no sentence, an empty text, the status missing, and in missing what the facts do
    not say, until the candidate writes its text. An answer code copied from a base answer of
    the profile (a salary expected, a start date) has no sentence, cites no fact, and names
    that base answer in base_answer.
    """

    __tablename__ = "draft_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id"))
    kind: Mapped[str]  # question or cover_letter
    field_index: Mapped[int]  # the field of applications.form_fields it fills, or NO_FIELD
    label: Mapped[str]  # the field's
    sentences: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    text: Mapped[str]
    edited_text: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="pending")  # accepted, edited, rejected
    missing: Mapped[str | None]  # what the facts do not say, for a missing answer
    base_answer: Mapped[str | None]  # the base answer's name, for an answer copied from it
    # A letter's company is very formal: it closes formally (the candidate may switch it).
    formal: Mapped[bool] = mapped_column(server_default="0")
    # The judge's unsupported sentences, [{sentence, reason}]; None if it did not judge.
    judge_issues: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class SendCorrection(Base):
    """A filled field changed in the tab before the extension sent the form (form.validation):
    its label, the value filled and sent (a file's name), none sent when the read missed it."""

    __tablename__ = "send_corrections"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    label: Mapped[str]
    filled: Mapped[str]
    sent: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class ChoiceAnswer(Base):
    """The candidate's answer in Review to a blank required choice (applai.form.choice_answers),
    a base answer for a field with the same folded label."""

    __tablename__ = "choice_answers"
    __table_args__ = (UniqueConstraint("user_id", "folded"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    label: Mapped[str]  # as the form wrote it
    folded: Mapped[str]
    options: Mapped[list[str]] = mapped_column(JSON)


class StreetAnswer(Base):
    """The street the candidate answered in Review to a required street field no source in the
    profile fills (applai.form.street_answers): a base answer for any street field."""

    __tablename__ = "street_answers"
    __table_args__ = (UniqueConstraint("user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    value: Mapped[str]


class WritingRule(Base):
    """A writing rule kept from a candidate's remark on a drafted text (applai.texts.correct), or a
    general rule the candidate added in Settings, with no application and an empty passage.

    Drafting receives every rule for every later draft and rewrite, while ADR 0008 still
    holds: a rule never allows a sentence without a valid fact. The candidate lists, adds,
    edits and deletes their rules in Settings.
    """

    __tablename__ = "writing_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"), index=True)
    passage: Mapped[str]  # empty for a general rule
    text: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


# A supervision's actions that mark an application the candidate's: below every stage, as fast
# apply (applai.apply.fast_apply) reads them and the supervisor writes them.
BLOCKED, HANDED_OVER = "blocked", "handed_over"
# Why fast apply ended on a form filled again: below every stage, as the form's routes end it
# (applai.api.browser) and fast apply names its other codes (applai.apply.fast_apply).
FILL_AGAIN = "fill_again"
TAKEN_OVER = "taken_over"  # likewise, by the candidate in its tab (apply.copilot_take_over)
REVIEW_STOPPED = "review_stopped"  # the review_error of a Review that takeover ended: no failure


def stop(application: Application, code: str) -> None:
    """End fast apply on an application it runs on, saying why with code."""
    if application.fast_apply_at is not None and application.fast_apply_stopped is None:
        application.fast_apply_stopped = code


# What a reopen forgets: the fill, its review, the send authorization, its error and fast apply.
_REOPEN_FORGETS = ("fill_plan", "fill_fields", "filled_fields", "fill_choices", "unread_fields",
                   "fill_error", "fill_failed_at", "fill_again_at", "review_problems",
                   "review_error", "send_authorized_at", "send_error", "fast_apply_at",
                   "fast_apply_stopped", "code_fill_reports",
                   "copilot_taken_over_at")  # fmt: skip


def forget_fill(application: Application) -> None:
    """Forget what follows the answers gate: the answers are reopened (applai.api.form), or the
    form was read again (applai.texts.form_reader)."""
    for column in _REOPEN_FORGETS:
        setattr(application, column, None)


class Supervision(Base):
    """What the supervisor did on a failed stage of an application (applai.control.supervisor):
    action "retried", "blocked", or its agent's "fixed", "refused", "failed" or "handed_over";
    the error it saw, for a mark the candidate's step, and why: the agent's words, the refusal
    or the failure. target is the answer an earlier answer fix was about, none since #589."""

    __tablename__ = "supervisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    stage: Mapped[str]
    action: Mapped[str]
    error: Mapped[str]
    step: Mapped[str | None]
    reason: Mapped[str | None]
    target: Mapped[str | None]
    at: Mapped[datetime]
