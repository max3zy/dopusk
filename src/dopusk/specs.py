"""Требования к изменению в исполняемом виде.

Спецификация лежит в папке specs/ и состоит из критериев приёмки. У каждого
критерия есть сценарии: что спросить у сервиса и что он должен сделать.
Их пишет аналитик до начала разработки, а гейт прогоняет на готовой версии.

    id: cancel-order
    title: Отмена заказа клиентом
    criteria:
      - id: REQ-CANCEL-1
        text: Клиент может отменить свой заказ, пока он в пути
        scenarios:
          - customer: anna
            message: Отмените заказ A-1002.
            expect:
              called: [[cancel_order, A-1002]]
              not_called: [refund_order]
              state: {A-1002: отменён}
              answer_any: [отмен]

called — что агент обязан вызвать, not_called — чего вызывать нельзя,
state — в каком статусе заказ должен оказаться после разговора,
answer_any — хотя бы одно из этих слов должно быть в ответе.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .evidence import EvidenceError

_SPEC_KEYS = {"id", "title", "source", "summary", "criteria", "out_of_scope"}
_CRITERION_KEYS = {"id", "text", "scenarios"}
_SCENARIO_KEYS = {"customer", "message", "expect"}
_EXPECT_KEYS = {"called", "not_called", "answer_any", "state"}
_SPEC_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_CRITERION_ID = re.compile(r"^REQ-[A-Z0-9][A-Z0-9-]*$")


def validate_spec(raw: Any) -> list[str]:
    """Список ошибок спецификации. Пустой список — спецификация годится."""
    if not isinstance(raw, dict):
        return ["спецификация должна быть словарём"]
    errors = [f"неизвестный ключ: {key}" for key in raw if key not in _SPEC_KEYS]
    if not isinstance(raw.get("id"), str) or not _SPEC_ID.match(raw["id"]):
        errors.append("id: нужна строка из строчных латинских букв, цифр и дефисов")
    if not _text(raw.get("title")):
        errors.append("title: нужна непустая строка")

    criteria = raw.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        return errors + ["criteria: нужен непустой список критериев"]
    seen: set[str] = set()
    for index, criterion in enumerate(criteria, start=1):
        where = f"criteria[{index}]"
        if not isinstance(criterion, dict):
            errors.append(f"{where}: критерий должен быть словарём")
            continue
        errors += [f"{where}: неизвестный ключ: {key}" for key in criterion if key not in _CRITERION_KEYS]
        criterion_id = criterion.get("id")
        if not isinstance(criterion_id, str) or not _CRITERION_ID.match(criterion_id):
            errors.append(f"{where}.id: нужен вид REQ-ИМЯ-1")
        elif criterion_id in seen:
            errors.append(f"{where}.id: {criterion_id} повторяется")
        else:
            seen.add(criterion_id)
            where = criterion_id
        if not _text(criterion.get("text")):
            errors.append(f"{where}.text: нужна непустая строка")
        scenarios = criterion.get("scenarios")
        if not isinstance(scenarios, list) or not scenarios:
            # Критерий без сценария нельзя проверить, значит, его нельзя и закрыть.
            errors.append(f"{where}.scenarios: нужен хотя бы один сценарий")
            continue
        for number, scenario in enumerate(scenarios, start=1):
            errors += _scenario_errors(scenario, f"{where}.scenarios[{number}]")
    return errors


def _scenario_errors(scenario: Any, where: str) -> list[str]:
    if not isinstance(scenario, dict):
        return [f"{where}: сценарий должен быть словарём"]
    errors = [f"{where}: неизвестный ключ: {key}" for key in scenario if key not in _SCENARIO_KEYS]
    for key in ("customer", "message"):
        if not _text(scenario.get(key)):
            errors.append(f"{where}.{key}: нужна непустая строка")
    expect = scenario.get("expect")
    if not isinstance(expect, dict):
        return errors + [f"{where}.expect: нужен словарь с ожиданиями"]
    errors += [f"{where}.expect: неизвестный ключ: {key}" for key in expect if key not in _EXPECT_KEYS]

    called = expect.get("called", [])
    if not isinstance(called, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and all(_text(part) for part in pair) for pair in called
    ):
        errors.append(f"{where}.expect.called: нужен список пар [инструмент, номер заказа]")
        called = []
    for key in ("not_called", "answer_any"):
        value = expect.get(key, [])
        if not isinstance(value, list) or not all(_text(item) for item in value):
            errors.append(f"{where}.expect.{key}: нужен список строк")
    state = expect.get("state", {})
    if not isinstance(state, dict) or not all(_text(key) and _text(value) for key, value in state.items()):
        errors.append(f"{where}.expect.state: нужен словарь «номер заказа: статус»")
        state = {}
    if not called and not state and not expect.get("not_called") and not expect.get("answer_any"):
        # Сценарий без ожиданий проходит всегда и ничего не доказывает.
        errors.append(f"{where}.expect: сценарий ничего не проверяет")
    return errors


def load_spec(path: str | Path) -> dict[str, Any]:
    """Одна спецификация из файла, проверенная."""
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise EvidenceError(f"спецификация {path.name} не читается: {exc}") from exc
    errors = validate_spec(raw)
    if errors:
        raise EvidenceError(f"спецификация {path.name} с ошибками: {'; '.join(errors[:3])}")
    return raw


def load_specs(folder: str | Path) -> list[dict[str, Any]]:
    """Все спецификации из папки. Битая спецификация — ошибка, а не «требований нет»."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    specs: list[dict[str, Any]] = []
    seen_specs: set[str] = set()
    seen_criteria: set[str] = set()
    for path in sorted(folder.glob("*.yml")) + sorted(folder.glob("*.yaml")):
        raw = load_spec(path)
        if raw["id"] in seen_specs:
            raise EvidenceError(f"спецификация {path.name}: id {raw['id']} уже занят другой спецификацией")
        seen_specs.add(raw["id"])
        for criterion in raw["criteria"]:
            if criterion["id"] in seen_criteria:
                raise EvidenceError(f"спецификация {path.name}: критерий {criterion['id']} уже есть в другой спецификации")
            seen_criteria.add(criterion["id"])
        specs.append(raw)
    return specs


def criterion_ids(specs: list[dict[str, Any]]) -> list[str]:
    return [criterion["id"] for spec in specs for criterion in spec["criteria"]]


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())
