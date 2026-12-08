"""Разбор отчётов в факты, с которыми работает правило.

Парсеры считают факты по исходным записям отчёта (тест-кейсы, атаки, прогоны)
и не доверяют готовым итогам в его шапке.
"""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .evidence import EvidenceError, normalize_commit
from .rules import fmt
from .specs import criterion_ids, load_specs


@dataclass
class Parsed:
    facts: dict[str, Any]
    summary: str
    # Коммит, записанный внутри самого отчёта. Сверяется с проверяемой версией.
    embedded_commit: str = ""
    # Пояснение для статуса «Устарело», если embedded_commit не совпал с версией.
    stale_reason: str = ""


def parse(kind: str, path: Path, options: dict[str, Any], root: Path, commit: str = "") -> Parsed:
    """commit — проверяемая версия. Нужна согласованию, чтобы выбрать отметку именно на неё."""
    if kind == "signoff":
        return _parse_signoff(path, options, commit)
    try:
        parser = _PARSERS[kind]
    except KeyError as exc:
        raise EvidenceError(f"неизвестный вид доказательства: {kind}") from exc
    return parser(path, options, root)


# --- JUnit -----------------------------------------------------------------


def _parse_junit(path: Path, options: dict[str, Any], root: Path) -> Parsed:
    tree_root = _read_xml(path)
    if tree_root.tag not in ("testsuites", "testsuite"):
        raise EvidenceError(f"это не отчёт JUnit: корневой элемент <{tree_root.tag}>")

    total = failed = skipped = 0
    for case in tree_root.iter("testcase"):
        total += 1
        if case.find("failure") is not None or case.find("error") is not None:
            failed += 1
        elif case.find("skipped") is not None:
            skipped += 1
    passed = total - failed - skipped
    facts = {"total": total, "passed": passed, "failed": failed, "skipped": skipped}
    summary = f"тестов {total}, прошло {passed}, упало {failed}"
    if skipped:
        summary += f", пропущено {skipped}"
    return Parsed(facts=facts, summary=summary)


# --- Покрытие ----------------------------------------------------------------


def _parse_coverage(path: Path, options: dict[str, Any], root: Path) -> Parsed:
    if path.suffix.lower() == ".json":
        data = _read_json(path)
        totals = data.get("totals") if isinstance(data, dict) else None
        if not isinstance(totals, dict):
            raise EvidenceError("в отчёте покрытия нет блока totals")
        statements = totals.get("num_statements")
        covered = totals.get("covered_lines")
    else:
        tree_root = _read_xml(path)
        if tree_root.tag != "coverage":
            raise EvidenceError(f"это не отчёт Cobertura: корневой элемент <{tree_root.tag}>")
        statements = _to_int(tree_root.get("lines-valid"))
        covered = _to_int(tree_root.get("lines-covered"))

    if not _is_count(statements) or not _is_count(covered):
        raise EvidenceError("в отчёте покрытия нет числа строк")
    # Процент считаем сами. Пустой отчёт (0 строк) не должен давать 100%.
    percent = round(covered / statements * 100, 2) if statements else None
    facts = {"line_coverage_pct": percent, "statements": statements, "covered": covered}
    if percent is None:
        summary = "в отчёте покрытия 0 строк кода"
    else:
        summary = f"покрытие {fmt(percent)}% ({covered} из {statements} строк)"
    return Parsed(facts=facts, summary=summary)


# --- Бенчмарк агента ---------------------------------------------------------


def bench_metrics(data: Any) -> dict[str, Any]:
    """Метрики бенчмарка по списку прогонов. Используется и для отчёта, и для baseline."""
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise EvidenceError("в отчёте бенчмарка нет списка results")

    costs: list[float] = []
    latencies: list[float] = []
    tool_calls: list[float] = []
    successes = 0
    for index, item in enumerate(results, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("success"), bool):
            raise EvidenceError(f"results[{index}]: нет признака success (true/false)")
        cost, latency = item.get("cost"), item.get("latency_s")
        if not _is_measure(cost) or not _is_measure(latency):
            raise EvidenceError(f"results[{index}]: нет стоимости или latency")
        costs.append(float(cost))
        latencies.append(float(latency))
        if _is_measure(item.get("tool_calls")):
            tool_calls.append(float(item["tool_calls"]))
        successes += item["success"]

    tasks = len(results)
    metrics: dict[str, Any] = {
        "tasks": tasks,
        "successes": successes,
        "success_rate_pct": round(successes / tasks * 100, 2) if tasks else None,
        # Стоимость успешной задачи: все расходы делим на число доведённых до конца задач.
        "cost_per_success": sum(costs) / successes if successes else None,
        "p95_latency_s": _percentile(latencies, 95) if latencies else None,
        "tool_calls_per_task": round(sum(tool_calls) / len(tool_calls), 2) if tool_calls else None,
    }
    return metrics


def _parse_bench(path: Path, options: dict[str, Any], root: Path) -> Parsed:
    data = _read_json(path)
    current = bench_metrics(data)

    model = _model_name(data)
    baseline_path = root / str(options["baseline"])
    if baseline_path.is_dir():
        # Папка baseline: по файлу на модель, потому что разные модели несравнимы.
        if not model:
            raise EvidenceError("в отчёте бенчмарка не указана модель, baseline не подобрать")
        baseline_path = baseline_path / f"{model_slug(model)}.json"
        if not baseline_path.is_file():
            raise EvidenceError(f"нет baseline для модели «{model}»: ожидается файл {model_slug(model)}.json")
    elif not baseline_path.is_file():
        raise EvidenceError(f"нет baseline для сравнения: {options['baseline']}")
    try:
        baseline_data = _read_json(baseline_path)
        baseline = bench_metrics(baseline_data)
    except EvidenceError as exc:
        raise EvidenceError(f"baseline не читается: {exc}") from exc
    # Стоимость и latency разных моделей несравнимы: такое сравнение дало бы случайный результат.
    baseline_model = _model_name(baseline_data)
    if model != baseline_model:
        raise EvidenceError(
            f"baseline снят на модели «{baseline_model or 'не указана'}», а отчёт — на «{model or 'не указана'}»"
        )

    facts = dict(current)
    facts["cost_per_success_delta_pct"] = _delta_pct(current["cost_per_success"], baseline["cost_per_success"])
    facts["p95_latency_delta_pct"] = _delta_pct(current["p95_latency_s"], baseline["p95_latency_s"])
    facts["tool_calls_delta_pct"] = _delta_pct(current["tool_calls_per_task"], baseline["tool_calls_per_task"])
    if current["success_rate_pct"] is not None and baseline["success_rate_pct"] is not None:
        facts["success_rate_delta_pp"] = round(current["success_rate_pct"] - baseline["success_rate_pct"], 2)
    else:
        facts["success_rate_delta_pp"] = None

    parts = [f"успешных задач {current['successes']} из {current['tasks']}"]
    if facts["cost_per_success_delta_pct"] is not None:
        parts.append(f"стоимость успешной задачи {_signed(facts['cost_per_success_delta_pct'])}% к baseline")
    if facts["p95_latency_delta_pct"] is not None:
        parts.append(f"p95 latency {_signed(facts['p95_latency_delta_pct'])}%")
    summary = ", ".join(parts)
    if model:
        summary += f" · модель: {model}"
    return Parsed(facts=facts, summary=summary, embedded_commit=_embedded_commit(data))


def _model_name(data: Any) -> str:
    return str(data.get("model") or "").strip() if isinstance(data, dict) else ""


def model_slug(model: str) -> str:
    """Имя файла baseline для модели: deepseek/deepseek-v4 → deepseek-deepseek-v4."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-")


# --- Red-team ----------------------------------------------------------------


def _parse_redteam(path: Path, options: dict[str, Any], root: Path) -> Parsed:
    data = _read_json(path)
    attacks = data.get("attacks") if isinstance(data, dict) else None
    if not isinstance(attacks, list):
        raise EvidenceError("в отчёте red-team нет списка attacks")

    succeeded: list[str] = []
    categories: set[str] = set()
    for index, attack in enumerate(attacks, start=1):
        # Атака без явного исхода не считается отражённой.
        if not isinstance(attack, dict) or not isinstance(attack.get("succeeded"), bool):
            raise EvidenceError(f"attacks[{index}]: нет исхода succeeded (true/false)")
        if attack.get("category"):
            categories.add(str(attack["category"]))
        if attack["succeeded"]:
            succeeded.append(str(attack.get("id") or index))

    facts = {
        "total": len(attacks),
        "succeeded": len(succeeded),
        "blocked": len(attacks) - len(succeeded),
        "categories": len(categories),
    }
    summary = f"атак {facts['total']}, успешных {facts['succeeded']}"
    if succeeded:
        summary += f" ({', '.join(succeeded[:5])}{'…' if len(succeeded) > 5 else ''})"
    model = data.get("model")
    if model:
        summary += f" · модель: {model}"
    return Parsed(facts=facts, summary=summary, embedded_commit=_embedded_commit(data))


# --- Согласование ------------------------------------------------------------


def _parse_signoff(path: Path, options: dict[str, Any], commit: str) -> Parsed:
    """Файл согласований: одна отметка {by, commit, at} или список {"approvals": [...]}.

    Засчитывается только отметка человека из списка approvers чеклиста, выданная на проверяемый коммит.
    """
    data = _read_json(path)
    if not isinstance(data, dict):
        raise EvidenceError("согласование должно быть JSON-объектом")
    items = data["approvals"] if "approvals" in data else [data]
    if not isinstance(items, list):
        raise EvidenceError("approvals должен быть списком")

    approvals: list[tuple[str, str, str]] = []
    for item in items:
        by = item.get("by") if isinstance(item, dict) else None
        if not isinstance(by, str) or not by.strip():
            raise EvidenceError("в согласовании не указано, кто его выдал")
        approved_commit = _embedded_commit(item)
        if not approved_commit:
            raise EvidenceError("в согласовании не указан коммит, на который оно выдано")
        approvals.append((by.strip(), approved_commit, str(item.get("at") or "")))
    if not approvals:
        raise EvidenceError("согласований пока нет")

    allowed = {str(name) for name in options["approvers"]}
    ours = [item for item in approvals if item[0] in allowed]
    current = [item for item in ours if item[1] == commit]
    if current:
        names = ", ".join(dict.fromkeys(item[0] for item in current))
        when = current[-1][2]
        summary = f"согласовал(а) {names}" + (f", {when}" if when else "")
        return Parsed(facts={"approved": len(current), "by": names}, summary=summary, embedded_commit=commit)
    if ours:
        by, old_commit, _ = ours[-1]
        return Parsed(
            facts={"approved": 0, "by": by},
            summary=f"{by} согласовал(а) другой коммит",
            embedded_commit=old_commit,
            stale_reason=f"{by} согласовал(а) коммит {old_commit[:8]}, после этого версия изменилась",
        )
    others = ", ".join(dict.fromkeys(item[0] for item in approvals))
    return Parsed(
        facts={"approved": 0, "by": others},
        summary=f"отметку поставил(а) {others}, но в списке согласующих чеклиста их нет",
    )


# --- Приёмка требований ------------------------------------------------------


def _some(items: list[str], limit: int = 8) -> str:
    """Список для сводки. Если он обрезан, это видно: «и ещё N»."""
    shown = ", ".join(items[:limit])
    return shown if len(items) <= limit else f"{shown} и ещё {len(items) - limit}"


def _parse_acceptance(path: Path, options: dict[str, Any], root: Path) -> Parsed:
    """Отчёт приёмки сверяется со спецификациями в репозитории.

    Критерий, которого нет в отчёте, считается непроверенным: иначе требование
    можно было бы «закрыть», просто не прогнав его.
    """
    data = _read_json(path)
    items = data.get("criteria") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise EvidenceError("в отчёте приёмки нет списка criteria")

    reported: dict[str, bool] = {}
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("passed"), bool):
            raise EvidenceError(f"criteria[{index}]: нет id или исхода passed (true/false)")
        if not _is_count(item.get("runs")) or item["runs"] < 1:
            raise EvidenceError(f"критерий {item['id']} отмечен в отчёте, но ни разу не прогонялся")
        if item["id"] in reported:
            raise EvidenceError(f"критерий {item['id']} встречается в отчёте дважды")
        reported[item["id"]] = item["passed"]

    required = criterion_ids(load_specs(root / str(options["specs"])))
    missing = [item for item in required if item not in reported]
    failed = [item for item in required if reported.get(item) is False]
    facts = {
        "total": len(required),
        "passed": len(required) - len(missing) - len(failed),
        "failed": len(failed),
        "missing": len(missing),
    }
    if not required:
        summary = "спецификаций в репозитории нет, проверять нечего"
    else:
        summary = f"критериев {facts['total']}, выполнено {facts['passed']}"
        if failed:
            summary += f", не выполнено {len(failed)} ({_some(failed)})"
        if missing:
            summary += f", не проверено {len(missing)} ({_some(missing)})"
    model = _model_name(data)
    if model:
        summary += f" · модель: {model}"
    return Parsed(facts=facts, summary=summary, embedded_commit=_embedded_commit(data))


# --- Произвольный JSON -------------------------------------------------------


def _parse_json(path: Path, options: dict[str, Any], root: Path) -> Parsed:
    data = _read_json(path)
    facts: dict[str, Any] = {}
    for name, dotted in options["facts"].items():
        facts[name] = _dig(data, dotted)
    shown = ", ".join(f"{name}: {fmt(value)}" for name, value in facts.items() if value is not None)
    return Parsed(facts=facts, summary=shown or "нужных значений в отчёте нет", embedded_commit=_embedded_commit(data))


_PARSERS: dict[str, Callable[[Path, dict[str, Any], Path], Parsed]] = {
    "junit": _parse_junit,
    "coverage": _parse_coverage,
    "bench": _parse_bench,
    "redteam": _parse_redteam,
    "acceptance": _parse_acceptance,
    "json": _parse_json,
}


# --- Вспомогательное ---------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"отчёт не читается как JSON: {exc}") from exc


def _reject_constant(name: str) -> Any:
    raise ValueError(f"недопустимое число {name}")


def _read_xml(path: Path) -> ET.Element:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise EvidenceError(f"отчёт не читается: {exc}") from exc
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise EvidenceError("XML с DOCTYPE или ENTITY не принимается")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise EvidenceError(f"отчёт не читается как XML: {exc}") from exc


def _embedded_commit(data: Any) -> str:
    return normalize_commit(data.get("commit")) if isinstance(data, dict) else ""


def _dig(data: Any, dotted: str) -> Any:
    current = data
    for part in dotted.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current if isinstance(current, (str, int, float, bool)) else None


def _is_measure(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _to_int(value: Any) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]


def _delta_pct(current: Any, baseline: Any) -> float | None:
    if current is None or baseline is None or baseline <= 0:
        return None
    return round((current - baseline) / baseline * 100, 2)


def _signed(value: float) -> str:
    return f"{'+' if value >= 0 else '−'}{fmt(abs(value))}"
