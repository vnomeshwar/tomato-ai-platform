"""Configurable list-price accounting in integer micro-rupees."""
import json
import os
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING


MICRO = 1_000_000


@dataclass(frozen=True)
class Price:
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    usd_inr: Decimal

    def cost(self, prompt: int, completion: int) -> int:
        # USD per million tokens * tokens * INR/USD = micro-INR.
        value = (self.input_usd_per_million * prompt +
                 self.output_usd_per_million * completion) * self.usd_inr
        return int(value.to_integral_value(rounding=ROUND_CEILING))


def price_for(name: str) -> Price:
    defaults = {"groq": ("0.17", "0.36"), "gemini": ("0.30", "2.50")}
    input_rate, output_rate = defaults[name]
    return Price(
        Decimal(os.getenv(f"TOMATO_{name.upper()}_INPUT_USD_PER_MILLION", input_rate)),
        Decimal(os.getenv(f"TOMATO_{name.upper()}_OUTPUT_USD_PER_MILLION", output_rate)),
        Decimal(os.getenv("TOMATO_USD_INR", "90")),
    )


def estimate(payload: dict) -> tuple[int, int]:
    # Conservative text budget proxy; not an exact provider tokenizer.
    input_bound = len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 64
    output_bound = int(payload.get("max_completion_tokens") or payload.get("max_tokens") or 512)
    return input_bound, output_bound


def get_usage(result: dict) -> tuple[int, int] | None:
    """Read provider token counts; never fabricate a count if missing."""
    usage = result.get("usage") or (result.get("x_groq") or {}).get("usage")
    if not isinstance(usage, dict):
        return None
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if type(prompt) is not int or type(completion) is not int or min(prompt, completion) < 0:
        return None
    return prompt, completion
