"""Deterministic privacy and policy checks, plus bounded JSON-schema validation."""
import json
import re
import unicodedata
from typing import Any
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

PATTERNS = [
    ("EMAIL", re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")),
    ("AADHAAR", re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    ("PAN", re.compile(r"(?i)\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?91[ -]?)?[6-9]\d{4}[ -]?\d{5}(?!\d)")),
]


def redact_text(text: str) -> tuple[str, int]:
    count = 0
    for name, pattern in PATTERNS:
        text, matches = pattern.subn(f"[REDACTED_{name}]", text)
        count += matches
    return text, count


def redact(value: Any) -> tuple[Any, int]:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        pairs = [redact(item) for item in value]
        return [item for item, _ in pairs], sum(n for _, n in pairs)
    if isinstance(value, dict):
        result, count = {}, 0
        for key, item in value.items():
            # Dictionary keys can carry user-controlled PII too.
            safe_key, key_count = redact_text(str(key))
            safe, n = redact(item)
            result[safe_key] = safe
            count += key_count + n
        return result, count
    return value, 0


def blocked(messages: list[dict], topics: list[str]) -> bool:
    text = unicodedata.normalize("NFKC", json.dumps(
        [m.get("content") for m in messages if m.get("role") == "user"],
        ensure_ascii=False)).casefold()
    for topic in topics:
        term = unicodedata.normalize("NFKC", topic.strip()).casefold()
        if term and re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text):
            return True
    return False


def schema_validator(payload: dict) -> Draft202012Validator | None:
    fmt = payload.get("response_format")
    if not isinstance(fmt, dict) or fmt.get("type") != "json_schema":
        return None
    definition = fmt.get("json_schema")
    schema = definition.get("schema") if isinstance(definition, dict) else None
    if not isinstance(schema, dict) or len(json.dumps(schema)) > 32768:
        raise ValueError("Unsupported JSON schema")

    def inspect(value):
        if isinstance(value, dict):
            if any(k in value for k in ("$ref", "$dynamicRef", "$recursiveRef")):
                raise ValueError("Schema references are not supported")
            for item in value.values():
                inspect(item)
        elif isinstance(value, list):
            for item in value:
                inspect(item)

    inspect(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ValueError("Invalid JSON schema") from None
    return Draft202012Validator(schema)


def valid_result(result: dict, validator: Draft202012Validator) -> bool:
    try:
        text = result["choices"][0]["message"]["content"]
        data = json.loads(text, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        return validator.is_valid(data)
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        return False


def schema_instruction(validator: Draft202012Validator) -> dict:
    return {"role": "system", "content": "Return only valid JSON, no Markdown. It must match this schema: "
            + json.dumps(validator.schema, ensure_ascii=False)}
