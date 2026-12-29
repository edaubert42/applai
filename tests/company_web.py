"""The web as the company_reader and applAI's own read of its pages see it, faked: names that
resolve, pages that answer, and a backend whose runs on the web are scripted apart."""

import socket
from collections.abc import Callable, Iterable
from threading import Event
from typing import Any

import httpx2
import pytest

from applai.agents import AgentResult, AgentSpec, FakeBackend, Usage

PUBLIC = "93.184.215.14"
SITE = "https://www.pivoine.example.org"
READ = Usage(model="claude-sonnet-5-6", duration_ms=47_000, cost_usd=0.09)

type Answer = httpx2.Response | BaseException | str  # a str: the HTML of a page that answers 200


class Web:
    """What each address answers, where each host leads, and what applAI asked of it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pages: dict[str, Answer] = {}
        self.hosts: dict[str, list[str]] = {"www.pivoine.example.org": [PUBLIC]}
        self.asked: list[str] = []
        self.reached: list[tuple[str, object]] = []  # the address connected to, the TLS name
        web = self

        def answer(_: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
            url = f"{request.url.scheme}://{request.headers['host']}{request.url.path}"
            web.asked.append(url)
            web.reached.append((request.url.host, request.extensions.get("sni_hostname")))
            page = web.pages.get(url, httpx2.Response(404))
            if isinstance(page, BaseException):
                raise page
            return httpx2.Response(200, html=page) if isinstance(page, str) else page

        monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", answer)
        monkeypatch.setattr(socket, "getaddrinfo", self._resolve)

    def _resolve(self, host: str, port: int, **_: object) -> list[Any]:
        if host not in self.hosts:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, 1, 6, "", (address, port)) for address in self.hosts[host]]


class OnTheWeb(FakeBackend):
    """FakeBackend whose runs on the web take their results from found, not from results."""

    def __init__(
        self,
        found: Iterable[AgentResult | Exception],
        results: Iterable[AgentResult | Exception] = (),
        hold: Event | None = None,
        on_web: Callable[[], object] = lambda: None,
    ) -> None:
        super().__init__(results)
        self.reader, self._on_web = FakeBackend(found, hold), on_web

    def run_on_web(self, spec: AgentSpec) -> AgentResult:
        self._on_web()
        return self.reader.run(spec)


def fact(quote: str, url: str = f"{SITE}/clients", text: str = "Un projet client.") -> Any:
    return {"text": text, "quote": quote, "url": url}


def found(*facts: Any) -> AgentResult:
    """A company_reader's run that found these facts."""
    return AgentResult(output={"facts": list(facts)}, usage=READ)
