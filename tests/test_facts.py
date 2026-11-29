"""Tests for teledram.facts."""

from __future__ import annotations

import pytest

from teledram.facts import get_yearly_fact_order, load_facts, select_fact


def test_bundled_facts_dataset_has_100_unique_facts() -> None:
    facts = load_facts()
    assert len(facts) == 100
    assert len(set(facts)) == 100
    assert all(len(fact) >= 20 for fact in facts)


def test_select_fact_is_deterministic() -> None:
    first = select_fact(year=2026, day=12)
    second = select_fact(year=2026, day=12)
    assert first == second


def test_no_repeats_within_any_december() -> None:
    for year in (2026, 2027, 2028, 2029, 2030):
        chosen = [select_fact(year=year, day=day) for day in range(1, 25)]
        indices = [item.index for item in chosen]
        texts = [item.text for item in chosen]
        assert len(set(indices)) == 24
        assert len(set(texts)) == 24


def test_fresh_shuffle_each_december() -> None:
    order_2026 = get_yearly_fact_order(2026, 100)[:24]
    order_2027 = get_yearly_fact_order(2027, 100)[:24]
    order_2028 = get_yearly_fact_order(2028, 100)[:24]
    assert order_2026 != order_2027
    assert order_2027 != order_2028
    assert order_2026 != order_2028


@pytest.mark.parametrize("bad_day", [0, -1, 25, 31])
def test_select_fact_rejects_invalid_day(bad_day: int) -> None:
    with pytest.raises(ValueError, match="between 1 and 24"):
        select_fact(year=2026, day=bad_day)
