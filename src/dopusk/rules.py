"""Проверка правила: каждое условие сравнивает факт из доказательства с порогом.

Условие, которое нельзя вычислить (факта нет, не число, NaN), считается
невыполненным. Иначе отчёт без нужной цифры проходил бы молча.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

from .model import Condition


@dataclass
class RuleOutcome:
    violations: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @property
    def satisfied(self) -> bool:
        return not self.violations and not self.unknown


def evaluate(rule: Iterable[Condition], facts: dict[str, Any]) -> RuleOutcome:
    outcome = RuleOutcome()
    for condition in rule:
        value = facts.get(condition.fact)
        if value is None:
            outcome.unknown.append(f"{condition.name}: в отчёте нет этого значения")
            continue

        if condition.min is not None or condition.max is not None:
            if not _is_finite_number(value):
                outcome.unknown.append(f"{condition.name}: значение «{value}» не число")
                continue
            if condition.min is not None and value < condition.min:
                outcome.violations.append(
                    f"{condition.name}: {fmt(value)} при минимуме {fmt(condition.min)}"
                )
            if condition.max is not None and value > condition.max:
                outcome.violations.append(
                    f"{condition.name}: {fmt(value)} при максимуме {fmt(condition.max)}"
                )

        if condition.equals is not None and not _same(value, condition.equals):
            outcome.violations.append(
                f"{condition.name}: {fmt(value)}, а нужно {fmt(condition.equals)}"
            )

        if condition.one_of is not None and not any(_same(value, option) for option in condition.one_of):
            allowed = ", ".join(fmt(option) for option in condition.one_of)
            outcome.violations.append(f"{condition.name}: {fmt(value)} нет в списке ({allowed})")
    return outcome


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _same(value: Any, expected: Any) -> bool:
    # True не должно совпадать с 1, а строка "0" — с числом 0.
    if isinstance(value, bool) or isinstance(expected, bool):
        return isinstance(value, bool) and isinstance(expected, bool) and value == expected
    if _is_finite_number(value) and _is_finite_number(expected):
        return value == expected
    return type(value) is type(expected) and value == expected


def fmt(value: Any) -> str:
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        text = f"{value:.2f}".rstrip("0").rstrip(".")
        return text if text not in ("-0", "") else "0"
    return str(value)
