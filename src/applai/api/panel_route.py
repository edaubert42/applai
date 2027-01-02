"""The side panel's changes of a text refuse with a code it words, never with a sentence."""

import logging
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute

from applai.agents import AlreadyRunning
from applai.refusal import Refusal

log = logging.getLogger(__name__)


class PanelRoute(APIRoute):
    """Every refusal's detail is a code: that of the error it was raised from (`from error`), else
    « refused_retry », its technical sentence logged. Status and conditions are the route's."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def coded(request: Request) -> Response:
            try:
                return await handle(request)
            except HTTPException as refused:
                code = _code(refused, request.url.path)
                raise HTTPException(refused.status_code, code) from None

        return coded


def _code(refused: HTTPException, path: str) -> str:
    cause = refused.__cause__
    if isinstance(cause, Refusal) and cause.code:
        return cause.code
    if isinstance(cause, AlreadyRunning):
        return "refused_drafting"
    if refused.status_code == 503:  # these routes' only 503
        return "refused_watch_off"
    log.warning("%s refused (%s): %s", path, refused.status_code, refused.detail)
    return "refused_retry"
