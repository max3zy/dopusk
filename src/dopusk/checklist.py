"""Чтение и строгая проверка файла чеклиста.

Строгость здесь намеренная: опечатка в ключе не должна превращаться
в проверку без правила, которая проходит сама собой.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from .model import Checklist, CheckSpec, Condition

KINDS = ("junit", "coverage", "bench", "redteam", "signoff", "acceptance", "json")

_TOP_KEYS = {"service", "checks", "pinned", "watched"}
_CHECK_KEYS = {"id", "title", "owner", "evidence", "rule", "how", "fix", "waiver_by"}
_CONDITION_KEYS = {"fact", "min", "max", "equals", "one_of", "label"}
_COMPARATORS = ("min", "max", "equals", "one_of")
# Дополнительные ключи блока evidence, обязательные для своего вида доказательства.
_KIND_OPTIONS = {"bench": {"baseline"}, "json": {"facts"}, "signoff": {"approvers"}, "acceptance": {"specs"}}


class ChecklistError(ValueError):
    """Чеклист нельзя использовать. Вердикт по такому чеклисту не выносится."""


def load_checklist(path: str | Path) -> Checklist:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ChecklistError(f"файл чеклиста не найден: {path}") from exc
    except yaml.YAMLError as exc:
        raise ChecklistError(f"чеклист не читается как YAML: {exc}") from exc
    return parse_checklist(raw, source_path=str(path))


def parse_checklist(raw: Any, source_path: str = "") -> Checklist:
    if not isinstance(raw, dict):
        raise ChecklistError("чеклист должен быть словарём с ключами service и checks")
    _no_unknown_keys(raw, _TOP_KEYS, "чеклист")

    service = _text(raw.get("service"), "service")
    checks_raw = raw.get("checks")
    if not isinstance(checks_raw, list) or not checks_raw:
        raise ChecklistError("checks: нужен непустой список проверок")

    checks: list[CheckSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(checks_raw, start=1):
        spec = _parse_check(item, f"checks[{index}]")
        if spec.id in seen:
            raise ChecklistError(f"id проверки повторяется: {spec.id}")
        seen.add(spec.id)
        checks.append(spec)
    return Checklist(service=service, checks=tuple(checks), source_path=source_path,
                     pinned=_patterns(raw.get("pinned"), "pinned"), watched=_patterns(raw.get("watched"), "watched"))


def _patterns(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ChecklistError(f"{where}: нужен список шаблонов путей")
    for item in value:
        _check_relative(item, where)
    return tuple(item.strip() for item in value)


def _parse_check(item: Any, where: str) -> CheckSpec:
    if not isinstance(item, dict):
        raise ChecklistError(f"{where}: проверка должна быть словарём")
    _no_unknown_keys(item, _CHECK_KEYS, where)

    check_id = _text(item.get("id"), f"{where}.id")
    where = f"проверка «{check_id}»"

    evidence = item.get("evidence")
    if not isinstance(evidence, dict):
        raise ChecklistError(f"{where}: нужен блок evidence с ключами kind и path")
    kind = _text(evidence.get("kind"), f"{where}: evidence.kind")
    if kind not in KINDS:
        raise ChecklistError(f"{where}: неизвестный evidence.kind «{kind}», допустимы: {', '.join(KINDS)}")
    path = _text(evidence.get("path"), f"{where}: evidence.path")
    _check_relative(path, f"{where}: evidence.path")
    options = {k: v for k, v in evidence.items() if k not in ("kind", "path")}
    _no_unknown_keys(options, _KIND_OPTIONS.get(kind, set()), f"{where}: evidence")
    for key in _KIND_OPTIONS.get(kind, set()):
        if key not in options:
            raise ChecklistError(f"{where}: для evidence.kind «{kind}» нужен ключ {key}")
    if "baseline" in options:
        _check_relative(_text(options["baseline"], f"{where}: evidence.baseline"), f"{where}: evidence.baseline")
    if "specs" in options:
        _check_relative(_text(options["specs"], f"{where}: evidence.specs"), f"{where}: evidence.specs")
    if "approvers" in options:
        approvers = options["approvers"]
        if not isinstance(approvers, list) or not approvers or not all(isinstance(x, str) and x.strip() for x in approvers):
            raise ChecklistError(f"{where}: evidence.approvers должен быть непустым списком имён")
    if "facts" in options:
        facts = options["facts"]
        if not isinstance(facts, dict) or not facts or not all(isinstance(v, str) and v for v in facts.values()):
            raise ChecklistError(f"{where}: evidence.facts должен быть словарём «имя факта: путь в JSON»")

    rule_raw = item.get("rule")
    if not isinstance(rule_raw, list) or not rule_raw:
        raise ChecklistError(f"{where}: rule должен быть непустым списком условий")
    rule = tuple(_parse_condition(c, f"{where}: rule[{i}]") for i, c in enumerate(rule_raw, start=1))

    waiver_by = item.get("waiver_by", [])
    if not isinstance(waiver_by, list) or not all(isinstance(x, str) and x.strip() for x in waiver_by):
        raise ChecklistError(f"{where}: waiver_by должен быть списком имён")

    return CheckSpec(
        id=check_id,
        title=_text(item.get("title"), f"{where}: title"),
        owner=_text(item.get("owner"), f"{where}: owner"),
        kind=kind,
        path=path,
        rule=rule,
        options=options,
        how=str(item.get("how", "") or "").strip(),
        fix=str(item.get("fix", "") or "").strip(),
        waiver_by=tuple(x.strip() for x in waiver_by),
    )


def _parse_condition(item: Any, where: str) -> Condition:
    if not isinstance(item, dict):
        raise ChecklistError(f"{where}: условие должно быть словарём")
    _no_unknown_keys(item, _CONDITION_KEYS, where)
    fact = _text(item.get("fact"), f"{where}.fact")

    present = [key for key in _COMPARATORS if key in item]
    if not present:
        raise ChecklistError(f"{where}: нужно хотя бы одно из {', '.join(_COMPARATORS)}")
    for key in ("min", "max"):
        if key in item and not _is_number(item[key]):
            raise ChecklistError(f"{where}.{key}: нужно число")
    if "equals" in item and item["equals"] is None:
        raise ChecklistError(f"{where}.equals: пустое значение не допускается")
    one_of = None
    if "one_of" in item:
        if not isinstance(item["one_of"], list) or not item["one_of"]:
            raise ChecklistError(f"{where}.one_of: нужен непустой список")
        one_of = tuple(item["one_of"])

    label = item.get("label")
    return Condition(
        fact=fact,
        min=item.get("min"),
        max=item.get("max"),
        equals=item.get("equals"),
        one_of=one_of,
        label=str(label).strip() if label else None,
    )


def _no_unknown_keys(item: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(str(k) for k in item if k not in allowed)
    if unknown:
        raise ChecklistError(f"{where}: неизвестные ключи: {', '.join(unknown)}")


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ChecklistError(f"{where}: нужна непустая строка")
    return value.strip()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_relative(path: str, where: str) -> None:
    pure = PurePosixPath(path.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        raise ChecklistError(f"{where}: путь должен быть относительным и не выходить из папки доказательств")
