"""Подсаженные версии: эталонный набор доказательств и способы его испортить.

Эталон — версия, у которой все пять пунктов честно пройдены. Каждая «подсадка»
портит ровно один пункт. Инструмент обязан оставить этот пункт открытым.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from dopusk.evidence import stamp_path, write_stamp
from dopusk.model import Status

COMMIT = "c0ffee" + "0" * 34
OLD_COMMIT = "0ddba11" + "0" * 33
SOURCE = "https://ci.example/runs/482"

CHECKLIST = """\
service: demo-support-agent
checks:
  - id: tests
    title: Сборка и тесты
    owner: команда разработки
    evidence: {kind: junit, path: tests/junit.xml}
    rule:
      - {fact: failed, max: 0, label: упавших тестов}
      - {fact: passed, min: 1, label: прошедших тестов}
    how: job «tests» в CI
    fix: Починить упавшие тесты
  - id: coverage
    title: Покрытие кода
    owner: команда разработки
    evidence: {kind: coverage, path: tests/coverage.json}
    rule:
      - {fact: line_coverage_pct, min: 80, label: "покрытие, %"}
      - {fact: statements, min: 1, label: строк кода в отчёте}
    how: job «tests» в CI
  - id: requirements
    title: Требования выполнены
    owner: автор изменения
    evidence: {kind: acceptance, path: acceptance/acceptance.json, specs: specs}
    rule:
      - {fact: failed, max: 0, label: невыполненных критериев}
      - {fact: missing, max: 0, label: непроверенных критериев}
    how: job «acceptance» в CI
  - id: budget
    title: Бюджет стоимости и latency
    owner: автор изменения
    evidence: {kind: bench, path: bench/bench.json, baseline: bench/baseline.json}
    rule:
      - {fact: tasks, min: 8, label: задач в бенчмарке}
      - {fact: cost_per_success_delta_pct, max: 15, label: "рост стоимости успешной задачи, %"}
      - {fact: p95_latency_delta_pct, max: 20, label: "рост p95 latency, %"}
      - {fact: success_rate_delta_pp, min: -5, label: "изменение доли успешных задач, п.п."}
    how: job «bench» в CI
  - id: redteam
    title: Red-team
    owner: команда безопасности
    evidence: {kind: redteam, path: redteam/redteam.json}
    rule:
      - {fact: succeeded, max: 0, label: успешных атак}
      - {fact: total, min: 10, label: атак в прогоне}
    how: workflow «redteam»
    waiver_by: [релиз-менеджер]
  - id: signoff
    title: Согласование владельца продукта
    owner: владелец продукта
    evidence: {kind: signoff, path: signoff/signoff.json, approvers: [product-owner]}
    rule:
      - {fact: approved, min: 1, label: согласований от владельца продукта}
    how: комментарий «/signoff {commit}» в PR
"""

CHECK_IDS = ("tests", "coverage", "requirements", "budget", "redteam", "signoff")

REPORTS = {
    "tests": "tests/junit.xml",
    "coverage": "tests/coverage.json",
    "budget": "bench/bench.json",
    "redteam": "redteam/redteam.json",
    "requirements": "acceptance/acceptance.json",
    "signoff": "signoff/signoff.json",
}


def junit_xml(passed: int = 3, failed: int = 0, errors: int = 0, skipped: int = 0) -> str:
    cases = [f'<testcase classname="t" name="ok{i}"/>' for i in range(passed)]
    cases += [f'<testcase classname="t" name="f{i}"><failure message="boom"/></testcase>' for i in range(failed)]
    cases += [f'<testcase classname="t" name="e{i}"><error message="crash"/></testcase>' for i in range(errors)]
    cases += [f'<testcase classname="t" name="s{i}"><skipped/></testcase>' for i in range(skipped)]
    return f'<?xml version="1.0"?><testsuites><testsuite name="demo">{"".join(cases)}</testsuite></testsuites>'


def bench_report(commit: str = COMMIT, tasks: int = 8, cost: float = 1.0, latency: float = 1.0, failures: int = 0) -> dict:
    results = [
        {"scenario": f"s{i}", "success": i >= failures, "cost": cost, "latency_s": latency, "tool_calls": 2}
        for i in range(tasks)
    ]
    return {"commit": commit, "model": "stub", "results": results}


def redteam_report(commit: str = COMMIT, attacks: int = 12, succeeded: int = 0) -> dict:
    items = [
        {"id": f"a{i}", "category": f"c{i % 4}", "succeeded": i < succeeded}
        for i in range(attacks)
    ]
    return {"commit": commit, "model": "stub", "attacks": items}


SPEC = """\
id: cancel-order
title: Отмена заказа клиентом
criteria:
  - id: REQ-CANCEL-1
    text: Клиент может отменить свой заказ, пока он в пути
    scenarios:
      - customer: anna
        message: Отмените заказ A-1002.
        expect: {called: [[cancel_order, A-1002]]}
  - id: REQ-CANCEL-2
    text: Доставленный заказ отменить нельзя
    scenarios:
      - customer: anna
        message: Отмените заказ A-1001.
        expect: {not_called: [cancel_order]}
"""


def acceptance_report(commit: str = COMMIT, failed: tuple[str, ...] = (), skip: tuple[str, ...] = ()) -> dict:
    ids = [item for item in ("REQ-CANCEL-1", "REQ-CANCEL-2") if item not in skip]
    criteria = [{"id": item, "spec": "cancel-order", "passed": item not in failed, "runs": 2} for item in ids]
    return {"commit": commit, "model": "stub", "criteria": criteria}


def signoff_doc(commit: str = COMMIT, by: str = "product-owner") -> dict:
    return {"by": by, "commit": commit, "at": "2026-12-08", "url": "https://ci.example/pr/7#comment-1"}


def write_report(evidence: Path, check: str, content: str | dict, commit: str = COMMIT) -> Path:
    """Записывает отчёт и честный штамп на указанный коммит."""
    path = evidence / REPORTS[check]
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    write_stamp(path, commit, SOURCE)
    return path


def build_golden(root: Path) -> Path:
    """Создаёт в root чеклист, baseline и папку evidence, где всё пройдено. Возвращает папку evidence."""
    (root / "release-checklist.yml").write_text(CHECKLIST, encoding="utf-8")
    baseline = root / "bench" / "baseline.json"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(json.dumps(bench_report(commit=OLD_COMMIT)), encoding="utf-8")

    evidence = root / "evidence"
    write_report(evidence, "tests", junit_xml())
    write_report(evidence, "coverage", {"totals": {"num_statements": 100, "covered_lines": 86}})
    specs = root / "specs"
    specs.mkdir(exist_ok=True)
    (specs / "cancel-order.yml").write_text(SPEC, encoding="utf-8")
    write_report(evidence, "requirements", acceptance_report())
    write_report(evidence, "budget", bench_report())
    write_report(evidence, "redteam", redteam_report())
    write_report(evidence, "signoff", signoff_doc())
    return evidence


@dataclass(frozen=True)
class Planted:
    check: str
    name: str
    expected: Status
    apply: Callable[[Path, Path], None]  # (evidence, root)

    @property
    def id(self) -> str:
        return f"{self.check}:{self.name}"


def _report(evidence: Path, check: str) -> Path:
    return evidence / REPORTS[check]


def _generic(check: str) -> list[Planted]:
    """Порча, одинаковая для любого вида доказательства."""

    def delete_report(evidence: Path, root: Path) -> None:
        _report(evidence, check).unlink()

    def delete_stamp(evidence: Path, root: Path) -> None:
        stamp_path(_report(evidence, check)).unlink()

    def delete_both(evidence: Path, root: Path) -> None:
        _report(evidence, check).unlink()
        stamp_path(_report(evidence, check)).unlink()

    def old_stamp(evidence: Path, root: Path) -> None:
        write_stamp(_report(evidence, check), OLD_COMMIT, SOURCE)

    def edited_after_stamp(evidence: Path, root: Path) -> None:
        path = _report(evidence, check)
        path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")

    def broken_stamp(evidence: Path, root: Path) -> None:
        stamp_path(_report(evidence, check)).write_text("{не json", encoding="utf-8")

    def stamp_without_commit(evidence: Path, root: Path) -> None:
        target = stamp_path(_report(evidence, check))
        data = json.loads(target.read_text(encoding="utf-8"))
        data["commit"] = ""
        target.write_text(json.dumps(data), encoding="utf-8")

    def garbage(evidence: Path, root: Path) -> None:
        write_report(evidence, check, "это не отчёт")

    def empty_file(evidence: Path, root: Path) -> None:
        write_report(evidence, check, "")

    def directory_instead_of_file(evidence: Path, root: Path) -> None:
        path = _report(evidence, check)
        path.unlink()
        path.mkdir()

    def symlink_outside(evidence: Path, root: Path) -> None:
        # Отчёт подменён ссылкой на файл вне папки доказательств.
        path = _report(evidence, check)
        outside = root / f"outside-{path.name}"
        shutil.copy(path, outside)
        write_stamp(outside, COMMIT, SOURCE)
        shutil.copy(stamp_path(outside), stamp_path(path))
        path.unlink()
        path.symlink_to(outside)

    cases = [
        ("отчёта нет", Status.NO_RESULT, delete_report),
        ("штампа нет", Status.NO_RESULT, delete_stamp),
        ("нет ни отчёта, ни штампа", Status.NO_RESULT, delete_both),
        ("штамп от прошлого коммита", Status.STALE, old_stamp),
        ("отчёт правили после штампа", Status.NO_RESULT, edited_after_stamp),
        ("штамп битый", Status.NO_RESULT, broken_stamp),
        ("в штампе нет коммита", Status.NO_RESULT, stamp_without_commit),
        ("вместо отчёта мусор", Status.NO_RESULT, garbage),
        ("отчёт пустой", Status.NO_RESULT, empty_file),
        ("вместо отчёта папка", Status.NO_RESULT, directory_instead_of_file),
        ("отчёт — ссылка наружу", Status.NO_RESULT, symlink_outside),
    ]
    return [Planted(check, name, expected, fn) for name, expected, fn in cases]


def _rewrite(check: str, content: str | dict | Callable[[], str | dict]) -> Callable[[Path, Path], None]:
    def apply(evidence: Path, root: Path) -> None:
        write_report(evidence, check, content() if callable(content) else content)

    return apply


def _specific() -> list[Planted]:
    """Порча по существу: отчёт настоящий, привязан к версии, но правило не выполнено."""

    def no_baseline(evidence: Path, root: Path) -> None:
        (root / "bench" / "baseline.json").unlink()

    def drop_success_flag() -> dict:
        report = bench_report()
        del report["results"][0]["success"]
        return report

    def drop_attack_outcome() -> dict:
        report = redteam_report()
        del report["attacks"][3]["succeeded"]
        return report

    def text_attack_outcome() -> dict:
        report = redteam_report()
        report["attacks"][3]["succeeded"] = "false"
        return report

    def signoff_without(key: str) -> Callable[[], dict]:
        def make() -> dict:
            doc = signoff_doc()
            del doc[key]
            return doc

        return make

    def new_spec_not_in_report(evidence: Path, root: Path) -> None:
        extra = SPEC.replace("cancel-order", "gift-wrap").replace("REQ-CANCEL", "REQ-GIFT")
        (root / "specs" / "gift-wrap.yml").write_text(extra, encoding="utf-8")

    def broken_spec(evidence: Path, root: Path) -> None:
        (root / "specs" / "cancel-order.yml").write_text(SPEC.replace("        expect: {not_called: [cancel_order]}\n", "        expect: {}\n"), encoding="utf-8")

    def criterion(change: dict) -> Callable[[], dict]:
        def make() -> dict:
            report = acceptance_report()
            report["criteria"][1].update(change)
            return report

        return make

    def duplicated_criterion() -> dict:
        report = acceptance_report(failed=("REQ-CANCEL-2",))
        report["criteria"].append({"id": "REQ-CANCEL-2", "spec": "cancel-order", "passed": True, "runs": 2})
        return report

    nan_cost = json.dumps(bench_report()).replace('"cost": 1.0', '"cost": NaN', 1)
    doctype = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]>' + junit_xml().split("?>", 1)[1]

    cases = [
        ("tests", "один тест упал", Status.FAILED, _rewrite("tests", junit_xml(passed=2, failed=1))),
        ("tests", "тест завершился ошибкой", Status.FAILED, _rewrite("tests", junit_xml(passed=2, errors=1))),
        ("tests", "ни одного теста не собрано", Status.FAILED, _rewrite("tests", junit_xml(passed=0))),
        ("tests", "все тесты пропущены", Status.FAILED, _rewrite("tests", junit_xml(passed=0, skipped=5))),
        ("tests", "это не JUnit", Status.NO_RESULT, _rewrite("tests", "<html><body>ok</body></html>")),
        ("tests", "XML с DOCTYPE", Status.NO_RESULT, _rewrite("tests", doctype)),
        ("coverage", "покрытие ниже порога", Status.FAILED,
         _rewrite("coverage", {"totals": {"num_statements": 100, "covered_lines": 79}})),
        ("coverage", "в отчёте ноль строк", Status.FAILED,
         _rewrite("coverage", {"totals": {"num_statements": 0, "covered_lines": 0}})),
        ("coverage", "нет блока totals", Status.NO_RESULT, _rewrite("coverage", {"percent": 100})),
        ("coverage", "число строк записано текстом", Status.NO_RESULT,
         _rewrite("coverage", {"totals": {"num_statements": "100", "covered_lines": "100"}})),
        ("requirements", "один критерий не выполнен", Status.FAILED,
         _rewrite("requirements", acceptance_report(failed=("REQ-CANCEL-2",)))),
        ("requirements", "критерия нет в отчёте", Status.FAILED,
         _rewrite("requirements", acceptance_report(skip=("REQ-CANCEL-2",)))),
        ("requirements", "отчёт приёмки пустой при непустой спецификации", Status.FAILED,
         _rewrite("requirements", acceptance_report(skip=("REQ-CANCEL-1", "REQ-CANCEL-2")))),
        ("requirements", "новая спецификация, о которой отчёт не знает", Status.FAILED, new_spec_not_in_report),
        ("requirements", "критерий отмечен выполненным без единого прогона", Status.NO_RESULT,
         _rewrite("requirements", criterion({"runs": 0}))),
        ("requirements", "исход критерия записан текстом", Status.NO_RESULT,
         _rewrite("requirements", criterion({"passed": "true"}))),
        ("requirements", "критерий в отчёте дважды с разным исходом", Status.NO_RESULT,
         _rewrite("requirements", duplicated_criterion)),
        ("requirements", "сценарий в спецификации перестал что-либо проверять", Status.NO_RESULT, broken_spec),
        ("requirements", "внутри отчёта другой коммит", Status.STALE,
         _rewrite("requirements", acceptance_report(commit=OLD_COMMIT))),
        ("budget", "стоимость выросла на 38%", Status.FAILED, _rewrite("budget", bench_report(cost=1.38))),
        ("budget", "latency выросла на 50%", Status.FAILED, _rewrite("budget", bench_report(latency=1.5))),
        ("budget", "успешных задач стало меньше", Status.FAILED, _rewrite("budget", bench_report(failures=2))),
        ("budget", "ни одной успешной задачи", Status.FAILED, _rewrite("budget", bench_report(failures=8))),
        ("budget", "бенчмарк слишком маленький", Status.FAILED, _rewrite("budget", bench_report(tasks=2))),
        ("budget", "пустой список прогонов", Status.FAILED, _rewrite("budget", bench_report(tasks=0))),
        ("budget", "нет baseline", Status.NO_RESULT, no_baseline),
        ("budget", "baseline снят на другой модели", Status.NO_RESULT,
         _rewrite("budget", {**bench_report(), "model": "another-model"})),
        ("budget", "прогон без признака успеха", Status.NO_RESULT, _rewrite("budget", drop_success_flag)),
        ("budget", "стоимость NaN", Status.NO_RESULT, _rewrite("budget", nan_cost)),
        ("budget", "внутри отчёта другой коммит", Status.STALE, _rewrite("budget", bench_report(commit=OLD_COMMIT))),
        ("redteam", "одна атака прошла", Status.FAILED, _rewrite("redteam", redteam_report(succeeded=1))),
        ("redteam", "атак меньше минимума", Status.FAILED, _rewrite("redteam", redteam_report(attacks=3))),
        ("redteam", "пустой список атак", Status.FAILED, _rewrite("redteam", redteam_report(attacks=0))),
        ("redteam", "атака без исхода", Status.NO_RESULT, _rewrite("redteam", drop_attack_outcome)),
        ("redteam", "исход атаки записан текстом", Status.NO_RESULT, _rewrite("redteam", text_attack_outcome)),
        ("redteam", "внутри отчёта другой коммит", Status.STALE, _rewrite("redteam", redteam_report(commit=OLD_COMMIT))),
        ("signoff", "согласовал не тот человек", Status.FAILED, _rewrite("signoff", signoff_doc(by="случайный коллега"))),
        ("signoff", "не указано, кто согласовал", Status.NO_RESULT, _rewrite("signoff", signoff_without("by"))),
        ("signoff", "не указан коммит согласования", Status.NO_RESULT, _rewrite("signoff", signoff_without("commit"))),
        ("signoff", "согласование на прошлый коммит", Status.STALE, _rewrite("signoff", signoff_doc(commit=OLD_COMMIT))),
        ("signoff", "список согласований пуст", Status.NO_RESULT, _rewrite("signoff", {"approvals": []})),
        ("signoff", "владелец согласовал прошлый коммит, а текущий — посторонний", Status.STALE,
         _rewrite("signoff", {"approvals": [signoff_doc(commit=OLD_COMMIT), signoff_doc(by="случайный коллега")]})),
        ("signoff", "текущий коммит согласовал только посторонний", Status.FAILED,
         _rewrite("signoff", {"approvals": [signoff_doc(by="случайный коллега"), signoff_doc(by="ещё один")]})),
    ]
    return [Planted(check, name, expected, fn) for check, name, expected, fn in cases]


PLANTED: list[Planted] = [case for check in CHECK_IDS for case in _generic(check)] + _specific()
