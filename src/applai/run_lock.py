"""The mark of an agent running on an offer or an application: AgentRunner.lock() gives it
(applai.agents)."""

import threading


class RunLock:
    """One agent marked running on one offer or application, until release().

    As a context manager it is released on leaving the block, whatever ends it. Releasing it
    again does nothing: it never frees a later lock of the same agent on the same subject.
    """

    def __init__(
        self, agent: str, on: str, locked: set[tuple[str, str]], guard: threading.Lock
    ) -> None:
        self.agent, self.on = agent, on
        self._locked, self._guard = locked, guard
        self._released = False

    def release(self) -> None:
        with self._guard:
            if not self._released:
                self._released = True
                self._locked.discard((self.agent, self.on))

    def __enter__(self) -> "RunLock":
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


def locked_subject(*, offer_id: int | None = None, application_id: int | None = None) -> str:
    """What a lock is on: one offer or one application."""
    if (offer_id is None) == (application_id is None):
        raise ValueError("a lock is on an offer_id or an application_id, one of them")
    return f"offer {offer_id}" if application_id is None else f"application {application_id}"
