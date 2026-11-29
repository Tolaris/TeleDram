"""Deterministic, non-repeating whisky fact selection for TeleDram."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

from teledram.config import DEFAULT_FACT_SEED


@dataclass(frozen=True, slots=True)
class SelectedFact:
    year: int
    day: int
    index: int
    text: str


@lru_cache(maxsize=1)
def load_facts() -> tuple[str, ...]:
    """Load the bundled 100 whisky facts from package data."""
    data_file = resources.files("teledram.data").joinpath("facts.json")
    payload = json.loads(data_file.read_text(encoding="utf-8"))
    raw_facts = payload.get("facts")
    if not isinstance(raw_facts, list) or len(raw_facts) < 24:
        raise ValueError("Bundled facts.json must contain a 'facts' list with at least 24 entries.")
    facts = tuple(str(item).strip() for item in raw_facts)
    if any(not fact for fact in facts):
        raise ValueError("Bundled facts.json contains an empty fact entry.")
    return facts


def get_yearly_fact_order(
    year: int,
    num_facts: int,
    seed: str = DEFAULT_FACT_SEED,
) -> list[int]:
    """Return a deterministic permutation of range(num_facts) unique to the given year.

    Sorting indices by SHA-256(seed:year-{year}:{i}) is cryptographically uniform,
    guaranteed to contain zero duplicates, and identical across Python versions and CPUs.
    """
    if num_facts < 24:
        raise ValueError(f"Need at least 24 facts for December 1-24, got {num_facts}.")

    def _sort_key(index: int) -> bytes:
        token = f"{seed}:year-{year}:{index}".encode()
        return hashlib.sha256(token).digest()

    return sorted(range(num_facts), key=_sort_key)


def select_fact(
    year: int,
    day: int,
    *,
    seed: str = DEFAULT_FACT_SEED,
    facts: Sequence[str] | None = None,
) -> SelectedFact:
    """Deterministically select the non-repeating whisky fact for December `day` of `year`."""
    if not (1 <= day <= 24):
        raise ValueError(f"Advent day must be between 1 and 24, got {day}.")

    fact_pool = load_facts() if facts is None else facts
    order = get_yearly_fact_order(year=year, num_facts=len(fact_pool), seed=seed)
    chosen_index = order[day - 1]
    return SelectedFact(
        year=year,
        day=day,
        index=chosen_index,
        text=fact_pool[chosen_index],
    )
