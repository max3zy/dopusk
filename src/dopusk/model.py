"""Типы данных: статусы, описание проверки, результат, паспорт релиза."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Status(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    NO_RESULT = "no_result"
    STALE = "stale"
    WAIVED = "waived"

    @property
    def label(self) -> str:
        return _LABELS[self]

    @property
    def closes(self) -> bool:
        """Закрывают пункт только два статуса. Всё остальное оставляет его открытым."""
        return self in (Status.PASSED, Status.WAIVED)


_LABELS = {
    Status.PASSED: "Пройдено",
    Status.FAILED: "Провалено",
    Status.NO_RESULT: "Нет результата",
    Status.STALE: "Устарело",
    Status.WAIVED: "Принято вручную",
}


@dataclass(frozen=True)
class Condition:
    """Одно условие правила: факт из доказательства сравнивается с порогом."""

    fact: str
    min: float | None = None
    max: float | None = None
    equals: Any = None
    one_of: tuple[Any, ...] | None = None
    label: str | None = None

    @property
    def name(self) -> str:
        return self.label or self.fact


@dataclass(frozen=True)
class CheckSpec:
    """Пункт чеклиста: что проверяем, где доказательство, по какому правилу."""

    id: str
    title: str
    owner: str
    kind: str
    path: str
    rule: tuple[Condition, ...]
    options: dict[str, Any] = field(default_factory=dict)
    how: str = ""
    fix: str = ""
    waiver_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class Checklist:
    service: str
    checks: tuple[CheckSpec, ...]
    source_path: str = ""
    # Правила, которые версия не может менять под себя: в CI они берутся из защищённой ветки.
    pinned: tuple[str, ...] = ()
    # Файлы, от которых зависят проверки: их изменение паспорт показывает владельцу.
    watched: tuple[str, ...] = ()


@dataclass
class CheckResult:
    id: str
    title: str
    owner: str
    status: Status
    summary: str
    source: str = ""
    next_step: str = ""
    evidence_commit: str = ""
    facts: dict[str, Any] = field(default_factory=dict)
    violations: list[str] = field(default_factory=list)

    @property
    def closed(self) -> bool:
        return self.status.closes

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "owner": self.owner,
            "status": self.status.value,
            "status_label": self.status.label,
            "closed": self.closed,
            "summary": self.summary,
            "source": self.source,
            "next_step": self.next_step,
            "evidence_commit": self.evidence_commit,
            "facts": self.facts,
            "violations": self.violations,
        }


@dataclass
class Passport:
    service: str
    commit: str
    version: str
    generated_at: str
    checklist_path: str
    results: list[CheckResult]
    # Что версия меняет в правилах собственной проверки. На вердикт не влияет: его дают действующие правила.
    notes: list[str] = field(default_factory=list)
    # Версия меняла сами правила (чеклист, эталон, принятую спецификацию), а не только файлы рядом с ними.
    rules_changed: bool = False

    @property
    def open_results(self) -> list[CheckResult]:
        return [r for r in self.results if not r.closed]

    @property
    def admitted(self) -> bool:
        # Пустой чеклист не даёт допуска: «ничего не проверяли» не равно «всё проверено».
        return bool(self.results) and not self.open_results

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": self.service,
            "commit": self.commit,
            "version": self.version,
            "generated_at": self.generated_at,
            "checklist": self.checklist_path,
            "admitted": self.admitted,
            "total": len(self.results),
            "open": len(self.open_results),
            "rule_notes": list(self.notes),
            "rules_changed": self.rules_changed,
            "checks": [r.to_dict() for r in self.results],
        }
