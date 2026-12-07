"""Главная проверка инструмента: ни одна подсаженная версия не получает «пройдено»."""

from __future__ import annotations

import itertools

import pytest

from dopusk.checklist import load_checklist
from dopusk.engine import build_passport
from dopusk.model import Status

from planted import CHECK_IDS, COMMIT, PLANTED, build_golden, junit_xml, write_report


def run(root):
    checklist = load_checklist(root / "release-checklist.yml")
    return build_passport(checklist, root / "evidence", COMMIT)


def by_id(passport):
    return {item.id: item for item in passport.results}


def test_golden_version_is_admitted(tmp_path):
    build_golden(tmp_path)
    passport = run(tmp_path)
    assert [item.status for item in passport.results] == [Status.PASSED] * len(CHECK_IDS)
    assert passport.admitted


def test_there_are_enough_planted_versions():
    assert len(PLANTED) >= 20
    assert len({case.id for case in PLANTED}) == len(PLANTED)


@pytest.mark.parametrize("case", PLANTED, ids=lambda case: case.id)
def test_planted_check_stays_open(tmp_path, case):
    evidence = build_golden(tmp_path)
    case.apply(evidence, tmp_path)

    passport = run(tmp_path)
    results = by_id(passport)

    assert results[case.check].status is case.expected
    assert not results[case.check].closed
    assert results[case.check].next_step, "у открытого пункта должен быть следующий шаг"
    assert not passport.admitted
    # Порча одного пункта не должна менять остальные.
    others = {check: results[check].status for check in CHECK_IDS if check != case.check}
    assert set(others.values()) == {Status.PASSED}, others


def _first_per_check_and_status():
    """По одной подсадке на каждую пару «пункт, ожидаемый статус» — для проверки сочетаний."""
    picked = {}
    for case in PLANTED:
        picked.setdefault((case.check, case.expected), case)
    return list(picked.values())


@pytest.mark.parametrize(
    "first,second",
    [
        pair
        for pair in itertools.combinations(_first_per_check_and_status(), 2)
        if pair[0].check != pair[1].check
    ],
    ids=lambda case: case.id,
)
def test_two_planted_checks_both_stay_open(tmp_path, first, second):
    evidence = build_golden(tmp_path)
    first.apply(evidence, tmp_path)
    second.apply(evidence, tmp_path)

    passport = run(tmp_path)
    results = by_id(passport)

    assert results[first.check].status is first.expected
    assert results[second.check].status is second.expected
    assert len(passport.open_results) == 2
    assert not passport.admitted


def test_hackathon_metric_one_failed_one_missing(tmp_path):
    """Условие задачи: одна проверка с ошибкой, одна без результата — обе остаются открытыми."""
    evidence = build_golden(tmp_path)
    write_report(evidence, "tests", junit_xml(passed=2, failed=1))
    (evidence / "redteam" / "redteam.json").unlink()

    passport = run(tmp_path)
    results = by_id(passport)

    assert results["tests"].status is Status.FAILED
    assert results["redteam"].status is Status.NO_RESULT
    assert [item.id for item in passport.open_results] == ["tests", "redteam"]
    assert not passport.admitted
    for check in ("tests", "redteam"):
        assert results[check].owner and results[check].next_step
