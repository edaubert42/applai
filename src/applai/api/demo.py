"""The demo's form: the page an application's fill is recorded on (applai.demo.demo_fill)."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from applai.demo.demo_fill import form_html
from applai.models import LOCAL_USER_ID, Application, Offer

router = APIRouter()


@router.get("/demo/forms/{application_id}", response_class=HTMLResponse)
def form(application_id: int, request: Request) -> str:
    """The demo application's form, to fill by hand: nothing is sent from it."""
    with Session(request.app.state.engine) as session:
        application = session.get(Application, application_id)
        if application is None or application.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such application")
        return form_html(
            application.form_fields or [], session.get_one(Offer, application.offer_id)
        )
