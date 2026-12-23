"""Development team store. Keys are hashed; persistence comes in phase 4."""
import hashlib
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from uuid import uuid4

from pydantic import BaseModel, Field
from typing import Literal


class TeamOptions(BaseModel):
    rpm: int = Field(default=60, ge=1, le=100000)
    budget_inr: float = Field(default=100.0, ge=0)
    blocked_topics: list[str] = Field(default_factory=list)
    policy: Literal["cheapest", "fastest", "best quality"] = "fastest"


@dataclass
class Team:
    id: str
    options: TeamOptions
    requests: deque[float] = field(default_factory=deque)

    def take_request(self) -> bool:
        now = time.monotonic()
        while self.requests and self.requests[0] <= now - 60:
            self.requests.popleft()
        if len(self.requests) >= self.options.rpm:
            return False
        self.requests.append(now)
        return True


class Teams:
    def __init__(self) -> None:
        self.by_hash: dict[str, Team] = {}

    @staticmethod
    def digest(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def create(self, options: TeamOptions) -> str:
        key = "tomato_" + secrets.token_urlsafe(32)
        self.by_hash[self.digest(key)] = Team(str(uuid4()), options)
        return key

    def find(self, key: str) -> Team | None:
        return self.by_hash.get(self.digest(key))
