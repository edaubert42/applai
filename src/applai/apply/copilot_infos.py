"""Copilot's infos (#1232): what the candidate may copy into a field code could not fill, as rows
{group, key, value} read from the profile at each call, never stored.

identity: the profile's name, e-mail, phone and address, those it sets. base_answers: each base
answer in the application's language (copilot's, else the offer's), under its key in the profile.
application: salary, the yearly figure code enters for the offer (applai.form.code_fields), and
cv_title_line, as copilot's status gives it. Facts, experiences and the CV's text are not served.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

from applai.apply.copilot import Refused, cv_languages
from applai.form.code_fields import salary_figure
from applai.form.cv_headline import title_line
from applai.models import Application, Offer
from applai.profile import load_profile
from applai.texts.cv import offer_language

IDENTITY_KEYS = (
    "first_name",
    "last_name",
    "email",
    "phone",
    "city",
    "street",
    "postal_code",
    "country",
)


class Info(BaseModel):
    group: Literal["identity", "base_answers", "application"]
    key: str
    value: str


def infos(session: Session, user_id: int, application_id: int, data_dir: Path) -> list[Info]:
    """The rows of the application's infos. Raises Refused (404) for an application that is
    unknown or another user's, and ProfileError."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != user_id:
        raise Refused(404, "no such application")
    offer = session.get_one(Offer, application.offer_id)
    profile = load_profile(data_dir)
    language = offer_language(
        offer.title, offer.description, cv_languages(data_dir), application.copilot_language
    )
    rows = [
        Info(group="identity", key=key, value=value)
        for key in IDENTITY_KEYS
        if (value := getattr(profile.identity, key)) is not None
    ]
    rows += [
        Info(group="base_answers", key=key, value=getattr(answer, language))
        for key, answer in profile.base_answers.items()
    ]
    figure = salary_figure(profile.targets.salary, offer)
    line = title_line(data_dir, application, offer)
    if figure is not None:
        rows.append(Info(group="application", key="salary", value=str(figure)))
    if line is not None:
        rows.append(Info(group="application", key="cv_title_line", value=line))
    return rows
