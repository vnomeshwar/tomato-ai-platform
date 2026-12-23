"""Provider configuration, routing and circuit breaking."""
import os
import time
from dataclasses import dataclass

@dataclass(frozen=True)
class Provider:
    name: str
    url: str
    key: str
    model: str

    def request(self, payload: dict) -> tuple[dict, dict]:
        body = dict(payload)
        body["model"] = self.model
        return {"Authorization": f"Bearer {self.key}"}, body


def configured_providers() -> list[Provider]:
    return [
        p for p in (
            Provider("groq", "https://api.groq.com/openai/v1/chat/completions",
                     os.getenv("GROQ_API_KEY", ""), os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")),
            Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                     os.getenv("GEMINI_API_KEY", ""), os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")),
        ) if p.key
    ]


def route(providers: list[Provider], model: str, policy: str) -> list[Provider]:
    """Exact model/provider preference first; unknown names use team policy.
    Policy ordering is a configurable baseline, not measured performance.
    """
    preferred = "gemini" if policy == "best quality" else "groq"
    return sorted(providers, key=lambda p: (
        p.model != model and p.name != model,
        p.name != preferred,
    ))


@dataclass
class Circuit:
    threshold: int = 3
    cooldown: float = 30.0
    failures: int = 0
    opened_at: float | None = None
    probing: bool = False

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        if time.monotonic() - self.opened_at < self.cooldown or self.probing:
            return False
        self.probing = True
        return True

    def success(self) -> None:
        self.failures, self.opened_at, self.probing = 0, None, False

    def failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold or self.probing:
            self.opened_at = time.monotonic()
        self.probing = False

    def release(self) -> None:
        self.probing = False
