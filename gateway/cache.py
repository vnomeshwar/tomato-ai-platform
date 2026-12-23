"""Team-isolated TTL semantic cache with conservative intent gating."""
import hashlib
import json
import math
import os
import re
import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import uuid4
import httpx

from .guardrails import redact

Embed = Callable[[str], Awaitable[list[float] | None]]


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# Strip common grammatical filler, not entities, numbers, or polarity.
FILLER = {"what", "is", "the", "a", "an", "tell", "me", "please", "can", "you", "of", "about", "give"}
DYNAMIC = {"today", "tomorrow", "yesterday", "current", "latest", "now", "recent", "my", "mine",
           "order", "refund", "account", "password", "balance", "price", "weather", "stock", "live"}


@dataclass(frozen=True)
class Query:
    team: str
    context: str
    text_hash: str
    anchors: tuple[str, ...]
    text: str


def make_query(team: str, policy: str, payload: dict, model_context: list[tuple[str, str]]) -> Query | None:
    # Never reuse tool/stream/schema/multiturn or distinctly stochastic responses.
    if payload.get("stream") or payload.get("tools") or payload.get("tool_choice") or payload.get("response_format"):
        return None
    if not isinstance(payload.get("temperature", 0), (float, int)) or payload.get("temperature", 0) > 0.2:
        return None
    # Unknown extensions may change semantics, capabilities, or access.
    if set(payload) - {"model","messages","stream","temperature","top_p","max_tokens","max_completion_tokens",
                       "n","seed","frequency_penalty","presence_penalty","stop","user"}:
        return None
    messages = payload.get("messages", [])
    if len(messages) not in (1, 2) or messages[-1].get("role") != "user":
        return None
    if len(messages) == 2 and messages[0].get("role") != "system":
        return None
    text = messages[-1].get("content")
    if not isinstance(text, str) or not 5 <= len(text) <= 2048:
        return None
    words = re.findall(r"\w+", text.casefold())
    if DYNAMIC.intersection(words) or redact(payload)[1]:
        return None
    # Keep the sequence of substantive words (protects negation and changed entities).
    anchors = tuple(w for w in words if w not in FILLER)
    if len(anchors) < 2:
        return None
    config = {k: v for k, v in payload.items() if k != "messages"}
    context = digest([policy, model_context, config, messages[:-1]])
    return Query(team, context, digest(text), anchors, text)


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    denominator = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
    return sum(x*y for x, y in zip(a,b)) / denominator if denominator else 0.0


async def gemini_embedding(client: httpx.AsyncClient, key: str, text: str) -> list[float] | None:
    model = os.getenv("TOMATO_EMBEDDING_MODEL", "gemini-embedding-2")
    try:
        response = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent",
            headers={"x-goog-api-key": key},
            json={"content":{"parts":[{"text":text}]},"outputDimensionality":256},
            timeout=3,
        )
        response.raise_for_status()
        vector = response.json()["embedding"]["values"]
        if isinstance(vector, list) and vector and all(isinstance(x, (float,int)) and math.isfinite(x) for x in vector):
            return vector
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    return None


@dataclass
class Entry:
    query: Query
    vector: list[float] | None
    response: dict
    provider: str
    expires: float


class SemanticCache:
    def __init__(self, max_entries: int = 512):
        self.entries = OrderedDict()
        self.stats = defaultdict(lambda: {"hits":0, "misses":0, "semantic_hits":0, "embedding_calls":0})
        self.max_entries = max_entries

    def _prune(self):
        now = time.monotonic()
        for key in [k for k,e in self.entries.items() if e.expires <= now]:
            self.entries.pop(key, None)

    async def lookup(self, query: Query, threshold: float, embed: Embed | None):
        self._prune()
        stats = self.stats[query.team]
        key = (query.team, query.context, query.text_hash)
        exact = self.entries.get(key)
        if exact:
            stats["hits"] += 1
            self.entries.move_to_end(key)
            return exact, None, "exact"
        vector = None
        if embed:
            stats["embedding_calls"] += 1
            vector = await embed(query.text)
        self._prune()
        best, similarity = None, threshold
        if vector:
            for entry in self.entries.values():
                q = entry.query
                if (q.team == query.team and q.context == query.context and q.anchors == query.anchors and entry.vector):
                    score = cosine(vector, entry.vector)
                    if score >= similarity:
                        best, similarity = entry, score
        if best:
            stats["hits"] += 1
            stats["semantic_hits"] += 1
            return best, vector, "semantic"
        stats["misses"] += 1
        return None, vector, "miss"

    def put(self, query: Query, vector: list[float] | None, response: dict, provider: str, ttl: int):
        # Never cache a tool invocation, incomplete response or output containing PII.
        try:
            choice = response["choices"][0]
            if choice.get("finish_reason") not in (None, "stop") or choice["message"].get("tool_calls"):
                return
            if not isinstance(choice["message"].get("content"), str) or redact(response)[1]:
                return
        except (KeyError, TypeError, IndexError):
            return
        self._prune()
        key = (query.team, query.context, query.text_hash)
        self.entries[key] = Entry(query, vector, json.loads(json.dumps(response)), provider, time.monotonic() + ttl)
        self.entries.move_to_end(key)
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)

    def metrics(self, team: str) -> dict:
        stats = dict(self.stats[team])
        total = stats["hits"] + stats["misses"]
        return {**stats, "hit_rate": stats["hits"]/total if total else 0.0}


def replay(entry: Entry) -> dict:
    result = json.loads(json.dumps(entry.response))
    result["id"] = "chatcmpl-cache-" + uuid4().hex
    result["created"] = int(time.time())
    result.pop("x_groq", None)
    result["usage"] = {"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}
    return result
