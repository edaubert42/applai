"""A change applAI refuses: its message is what applAI keeps and logs, its code, if it has one,
what the side panel words (message.<code>)."""


class Refusal(Exception):
    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code
