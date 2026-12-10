"""What ApplAI costs, from the trace of every agent run, for the Insights tab.

Every run of the candidate since the start counts by its estimated cost at API list price: a
failed or interrupted run has none and a running one is left out, so neither counts. An offer
is read when Triage scored it (a run that ended ok); an application is prepared when it has a
drafting run that ended ok. Its rewrites are its drafting runs after the first one: an answer
rejected and drafted again, a letter drafted again with remarks, a draft code refused.
Averages divide by what was prepared or read, and are 0 when nothing was.
"""

from collections import defaultdict

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.models import AgentRun, Application
from applai.offers.triage import AGENT as TRIAGE
from applai.orchestrator import ApplicationState
from applai.texts.drafting import AGENT as DRAFTING
from applai.trace import OK, RUNNING


class AgentCost(BaseModel):
    agent: str
    model: str
    runs: int
    cost_usd: float


class Costs(BaseModel):
    offers_read: int
    applications_prepared: int
    applications_sent: int
    total_cost_usd: float
    cost_per_application_prepared: float  # every run counts: Triage's, rewrites included
    triage_cost_per_offer_read: float
    rewrites: int
    rewrites_per_application_prepared: float
    rewrite_cost_usd: float
    rewrite_cost_per_application_prepared: float
    agents: list[AgentCost]  # most expensive first


def costs(session: Session, user_id: int) -> Costs:
    """The numbers of every counted run of the candidate."""
    runs = session.scalars(
        select(AgentRun)
        .where(AgentRun.user_id == user_id, AgentRun.cost_usd.is_not(None),
               AgentRun.outcome != RUNNING)
        .order_by(AgentRun.id)
    ).all()  # fmt: skip
    by_agent: dict[tuple[str, str], list[float]] = defaultdict(list)
    triaged: set[int] = set()
    triage_cost = 0.0
    drafts: dict[int, list[AgentRun]] = defaultdict(list)  # by application
    for run in runs:
        cost = run.cost_usd or 0.0
        by_agent[run.agent, run.model].append(cost)
        if run.agent == TRIAGE:
            triage_cost += cost
            if run.outcome == OK:
                triaged.add(run.offer_id)
        elif run.agent == DRAFTING and run.application_id is not None:
            drafts[run.application_id].append(run)
    prepared = [later for later in drafts.values() if any(run.outcome == OK for run in later)]
    rewrite_runs = [run for later in prepared for run in later[1:]]
    sent = session.scalar(
        select(func.count()).select_from(Application)
        .where(Application.user_id == user_id, Application.state == ApplicationState.SENT)
    )  # fmt: skip
    total = sum(sum(spent) for spent in by_agent.values())
    rewrite_cost = sum(run.cost_usd or 0.0 for run in rewrite_runs)
    return Costs(
        offers_read=len(triaged),
        applications_prepared=len(prepared),
        applications_sent=sent or 0,
        total_cost_usd=_money(total),
        cost_per_application_prepared=_each(total, len(prepared)),
        triage_cost_per_offer_read=_each(triage_cost, len(triaged)),
        rewrites=len(rewrite_runs),
        rewrites_per_application_prepared=_each(len(rewrite_runs), len(prepared)),
        rewrite_cost_usd=_money(rewrite_cost),
        rewrite_cost_per_application_prepared=_each(rewrite_cost, len(prepared)),
        agents=sorted(
            (AgentCost(agent=agent, model=model, runs=len(spent), cost_usd=_money(sum(spent)))
             for (agent, model), spent in by_agent.items()),
            key=lambda row: (-row.cost_usd, row.agent, row.model),
        ),
    )  # fmt: skip


def _money(value: float) -> float:
    """6 decimals: a sum of floats has noise, and a longer figure could read as a phone number."""
    return round(value, 6)


def _each(total: float, count: int) -> float:
    return _money(total / count) if count else 0.0
