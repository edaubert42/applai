"""The demo's interview round, and the candidate's training on it, replayed from the recordings.

demo/candidate/training.yaml names a sent application of the demo's history, its offer's text, its
round and what the candidate answered. seed_training() writes them with the app's own functions and
runs its agents: the prep sheet, then the feedback of each attempt. A visitor then finds the
suggested answer typed at a question not tried yet: its feedback replays when they send it, as does
each question in the other language. record_visit() records those runs. While the recordings hold no
training, the demo has no round: nothing is shown that no agent wrote.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai import rounds
from applai.agents import AgentRunner
from applai.backends.replay import ReplayBackend
from applai.bench.triage import DEMO_DIR
from applai.models import Application, InterviewRound, Offer, TrainingAttempt, TrainingQuestion
from applai.pipeline import prep_sheet
from applai.trace import utc_now
from applai.training import questions, run
from applai.training.agent import FEEDBACK, TRANSLATION


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _Question(_Frozen):
    text: str
    attempts: list[str] = []
    mark: questions.Mark | None = None
    suggested: str | None = None


class DemoTraining(_Frozen):
    company: str
    description: str
    kind: rounds.Kind
    person: str
    questions: list[_Question]


def load_training() -> DemoTraining:
    path = DEMO_DIR / "training.yaml"
    return DemoTraining.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def seed_training(runner: AgentRunner, database: Engine, data_dir: Path) -> list[str]:
    """The round, its prep sheet and the attempts with their feedback; what failed, as run_demo."""
    replayed = runner.backend.recordings if isinstance(runner.backend, ReplayBackend) else None
    if replayed is not None and not any(key.startswith(f"{FEEDBACK}:") for key in replayed):
        return []
    demo = load_training()
    with Session(database) as session, session.begin():
        sent = select(Application).join(Offer).where(Offer.company == demo.company)
        application = session.scalars(sent).one()
        session.get_one(Offer, application.offer_id).description = demo.description
        application.interview_at = utc_now()
        # No date: the prep sheet's agent reads it, and its recording is found by what it reads.
        written = rounds.Written(
            kind=demo.kind,
            starts_at=None,
            ends_at=None,
            person=demo.person,
            link=None,
            status="planned",
        )
        round_id = rounds.add(session, application, written).id
        application_id = application.id
    held = prep_sheet.lock(runner, application_id, round_id)
    prep_sheet.prepare_in_background(database, data_dir, runner, round_id, held)
    failures: list[str | None] = []
    with Session(database) as session, session.begin():
        round = session.get_one(InterviewRound, round_id)
        failures.append(round.prep_error and f"interview round {round_id}: {round.prep_error}")
        if round.prep_sheet is not None:
            questions.take(session, round)
        for asked in demo.questions:
            questions.add(session, round, questions.Added(text=asked.text, language="fr"))
    for asked in demo.questions:
        failures += [_try(runner, database, data_dir, asked, answer) for answer in asked.attempts]
    return [failure for failure in failures if failure]


def record_visit(runner: AgentRunner, database: Engine, data_dir: Path) -> list[str]:
    """Run what a visitor may ask for: the suggested answer's feedback, and each question in the
    other language. What failed, as seed_training."""
    failures = [
        _try(runner, database, data_dir, asked, asked.suggested)
        for asked in load_training().questions
        if asked.suggested
    ]
    with Session(database) as session:
        application_id = session.scalars(select(InterviewRound)).one().application_id
        ids = session.scalars(select(TrainingQuestion.id).order_by(TrainingQuestion.id)).all()
    for id in ids:
        held = run.lock(runner, TRANSLATION, id, application_id)
        run.write_translation(database, runner, application_id, id, held)
        with Session(database) as session:
            error = session.get_one(TrainingQuestion, id).translation_error
        failures.append(error and f"training question {id}: {error}")
    return [failure for failure in failures if failure]


def _try(
    runner: AgentRunner, database: Engine, data_dir: Path, asked: _Question, answer: str
) -> str | None:
    """Store the answer to a question the candidate added, and write its feedback; why it has
    none, if so."""
    with Session(database) as session, session.begin():
        round = session.scalars(select(InterviewRound)).one()
        added = TrainingQuestion.added & (TrainingQuestion.text == asked.text)
        question = session.scalars(select(TrainingQuestion).where(added)).one()
        id = questions.attempt(session, round, question, questions.Answered(answer=answer))
        if asked.mark:
            questions.mark(round, question, questions.Marked(mark=asked.mark))
        application_id = round.application_id
    held = run.lock(runner, FEEDBACK, id, application_id)
    run.write_feedback(database, data_dir, runner, application_id, id, held)
    with Session(database) as session:
        error = session.get_one(TrainingAttempt, id).error
    return error and f"training attempt {id}: {error}"


def suggest(training: questions.Training) -> questions.Training:
    """training with each suggested answer at its question, until a visitor tried it."""
    suggested = {asked.text: asked.suggested for asked in load_training().questions}
    for question in training.questions:
        if not question.attempts:
            question.suggested = suggested.get(question.text)
    return training
