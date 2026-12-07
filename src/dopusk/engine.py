"""Движок вердикта: по каждому пункту чеклиста находит доказательство и ставит статус.

Здесь нет вызовов модели. Статус получается только из файлов и правил.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .checklist import ChecklistError
from .evidence import EvidenceError, Stamp, file_sha256, normalize_commit, read_stamp
from .model import Checklist, CheckResult, CheckSpec, Passport, Status
from .parsers import parse
from .rules import evaluate as evaluate_rule


@dataclass(frozen=True)
class Waiver:
    check: str
    by: str
    reason: str
    expires: date
    commit: str


def build_passport(
    checklist: Checklist,
    evidence_dir: str | Path,
    commit: str,
    *,
    root: str | Path | None = None,
    version: str = "",
    waivers: list[Waiver] | None = None,
    now: datetime | None = None,
) -> Passport:
    commit = normalize_commit(commit)
    if not commit:
        raise ChecklistError("не указан коммит проверяемой версии")
    now = now or datetime.now(timezone.utc)
    evidence_dir = Path(evidence_dir)
    if root is not None:
        root = Path(root)
    else:
        root = Path(checklist.source_path).resolve().parent if checklist.source_path else Path.cwd()

    results = []
    for spec in checklist.checks:
        result = _check(spec, evidence_dir, commit, root)
        if not result.closed:
            result = _apply_waiver(result, spec, waivers or [], commit, now.date())
        results.append(result)

    return Passport(
        service=checklist.service,
        commit=commit,
        version=version,
        generated_at=now.isoformat(timespec="seconds"),
        checklist_path=_display_path(checklist.source_path, root),
        results=results,
    )


def _check(spec: CheckSpec, evidence_dir: Path, commit: str, root: Path) -> CheckResult:
    def result(status: Status, summary: str, stamp: Stamp | None = None, **extra: Any) -> CheckResult:
        return CheckResult(
            id=spec.id,
            title=spec.title,
            owner=spec.owner,
            status=status,
            summary=summary,
            source=stamp.source if stamp else "",
            evidence_commit=stamp.commit if stamp else "",
            next_step=_next_step(status, spec).replace("{commit}", _short(commit)),
            **extra,
        )

    path = evidence_dir / spec.path
    try:
        inside = path.resolve().is_relative_to(evidence_dir.resolve())
    except OSError:
        inside = False
    if not inside or not path.is_file():
        return result(Status.NO_RESULT, "отчёт не найден")

    try:
        stamp = read_stamp(path)
    except EvidenceError as exc:
        return result(Status.NO_RESULT, f"отчёт есть, но {exc}")
    if stamp is None:
        return result(Status.NO_RESULT, "отчёт есть, но не привязан к версии: рядом нет штампа")
    if file_sha256(path) != stamp.sha256:
        return result(Status.NO_RESULT, "отчёт изменён после привязки к версии", stamp)
    if stamp.commit != commit:
        return result(Status.STALE, f"отчёт от коммита {_short(stamp.commit)}, а версия — {_short(commit)}", stamp)

    try:
        parsed = parse(spec.kind, path, spec.options, root, commit)
    except EvidenceError as exc:
        return result(Status.NO_RESULT, str(exc), stamp)
    if parsed.embedded_commit and parsed.embedded_commit != commit:
        reason = parsed.stale_reason or (
            f"в отчёте указан коммит {_short(parsed.embedded_commit)}, а версия — {_short(commit)}"
        )
        return result(Status.STALE, reason, stamp)

    outcome = evaluate_rule(spec.rule, parsed.facts)
    if outcome.satisfied:
        return result(Status.PASSED, parsed.summary, stamp, facts=parsed.facts)
    if outcome.violations:
        problems = outcome.violations + outcome.unknown
        summary = f"{parsed.summary}. Нарушено: {'; '.join(problems)}"
        return result(Status.FAILED, summary, stamp, facts=parsed.facts, violations=problems)
    summary = f"{parsed.summary}. Правило не проверить: {'; '.join(outcome.unknown)}"
    return result(Status.NO_RESULT, summary, stamp, facts=parsed.facts, violations=outcome.unknown)


def _next_step(status: Status, spec: CheckSpec) -> str:
    if status is Status.NO_RESULT:
        return f"Получить результат: {spec.how}" if spec.how else "Получить результат проверки и приложить отчёт"
    if status is Status.STALE:
        return f"Повторить на текущем коммите: {spec.how}" if spec.how else "Повторить проверку на текущем коммите"
    if status is Status.FAILED:
        return spec.fix or "Устранить нарушение и повторить проверку"
    return ""


def _apply_waiver(result: CheckResult, spec: CheckSpec, waivers: list[Waiver], commit: str, today: date) -> CheckResult:
    """Ручное принятие закрывает пункт, только если его выдал названный человек на эту версию и срок не вышел."""
    rejected: list[str] = []
    for waiver in waivers:
        if waiver.check != spec.id:
            continue
        if waiver.by not in spec.waiver_by:
            rejected.append(f"{waiver.by} не может принимать этот пункт")
        elif waiver.commit != commit:
            rejected.append(f"принятие от {waiver.by} выдано на другой коммит")
        elif waiver.expires < today:
            rejected.append(f"принятие от {waiver.by} истекло {waiver.expires.isoformat()}")
        else:
            return CheckResult(
                id=result.id,
                title=result.title,
                owner=result.owner,
                status=Status.WAIVED,
                summary=(
                    f"Принял(а) {waiver.by} до {waiver.expires.isoformat()}: {waiver.reason}. "
                    f"Без принятия: {result.status.label.lower()} — {result.summary}"
                ),
                source=result.source,
                evidence_commit=result.evidence_commit,
                facts=result.facts,
                violations=result.violations,
            )
    if rejected:
        result.summary += f". Ручное принятие не засчитано: {'; '.join(rejected)}"
    return result


def load_waivers(path: str | Path) -> list[Waiver]:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
        raw = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except FileNotFoundError as exc:
        raise ChecklistError(f"файл ручных принятий не найден: {path}") from exc
    except (ValueError, yaml.YAMLError) as exc:
        raise ChecklistError(f"файл ручных принятий не читается: {exc}") from exc

    if raw is None:
        return []
    items = raw.get("waivers") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ChecklistError("файл ручных принятий должен содержать список waivers")

    waivers = []
    for index, item in enumerate(items, start=1):
        where = f"waivers[{index}]"
        if not isinstance(item, dict):
            raise ChecklistError(f"{where}: нужна запись с ключами check, by, reason, expires, commit")
        fields = {}
        for key in ("check", "by", "reason", "commit"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ChecklistError(f"{where}.{key}: нужна непустая строка")
            fields[key] = value.strip()
        expires = item.get("expires")
        if isinstance(expires, datetime):
            expires = expires.date()
        if not isinstance(expires, date):
            try:
                expires = date.fromisoformat(str(expires))
            except ValueError as exc:
                raise ChecklistError(f"{where}.expires: нужна дата в виде ГГГГ-ММ-ДД") from exc
        waivers.append(
            Waiver(
                check=fields["check"],
                by=fields["by"],
                reason=fields["reason"],
                expires=expires,
                commit=normalize_commit(fields["commit"]),
            )
        )
    return waivers


def _display_path(source: str, root: Path) -> str:
    """Путь чеклиста для паспорта: относительно корня, без домашних папок и имён пользователей."""
    if not source:
        return ""
    try:
        return Path(source).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(source).name


def _short(commit: str) -> str:
    return commit[:8]
