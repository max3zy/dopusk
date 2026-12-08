"""Спецификации требований и приёмка: требование нельзя закрыть, не проверив."""

from __future__ import annotations

import copy
import json

import pytest
import yaml

from dopusk.evidence import EvidenceError
from dopusk.parsers import parse
from dopusk.specs import criterion_ids, load_specs, validate_spec

from planted import SPEC, acceptance_report

from test_parsers import _file


def spec(**changes):
    raw = yaml.safe_load(SPEC)
    raw.update(changes)
    return raw


def test_valid_spec_has_no_errors():
    assert validate_spec(spec()) == []
    assert validate_spec(spec(source="https://gh.example/issues/4", summary="…", out_of_scope=["частичная отмена"])) == []


def test_final_order_state_is_a_valid_expectation():
    raw = _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"state": {"A-1002": "отменён"}}))
    assert validate_spec(raw) == []


def _broken(mutate):
    raw = copy.deepcopy(spec())
    mutate(raw)
    return raw


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        spec(id="Cancel Order"),
        spec(title=""),
        spec(criteria=[]),
        spec(priority="high"),
        _broken(lambda s: s["criteria"][0].update(id="cancel-1")),
        _broken(lambda s: s["criteria"][1].update(id="REQ-CANCEL-1")),  # повтор id
        _broken(lambda s: s["criteria"][0].update(text=" ")),
        _broken(lambda s: s["criteria"][0].update(scenarios=[])),  # критерий без сценария не проверить
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(message="")),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={})),  # сценарий ничего не проверяет
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"called": [], "answer_any": []})),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"called": ["cancel_order"]})),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"not_called": "cancel_order"})),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"answer": ["ок"]})),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"state": ["A-1002"]})),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"state": {"A-1002": ""}})),
        _broken(lambda s: s["criteria"][0]["scenarios"][0].update(expect={"state": {}})),  # тоже ничего не проверяет
    ],
)
def test_broken_spec_is_rejected(raw):
    assert validate_spec(raw)


def test_load_specs_reads_folder_and_rejects_clashes(tmp_path):
    assert load_specs(tmp_path / "нет такой папки") == []
    (tmp_path / "a.yml").write_text(SPEC, encoding="utf-8")
    assert criterion_ids(load_specs(tmp_path)) == ["REQ-CANCEL-1", "REQ-CANCEL-2"]

    (tmp_path / "b.yml").write_text(SPEC.replace("id: cancel-order", "id: other"), encoding="utf-8")
    with pytest.raises(EvidenceError, match="уже есть в другой спецификации"):
        load_specs(tmp_path)
    (tmp_path / "b.yml").write_text("id: [не закрыто", encoding="utf-8")
    with pytest.raises(EvidenceError, match="не читается"):
        load_specs(tmp_path)


def _acceptance(tmp_path, report, with_spec=True):
    if with_spec:
        (tmp_path / "specs").mkdir(exist_ok=True)
        (tmp_path / "specs" / "cancel-order.yml").write_text(SPEC, encoding="utf-8")
    return parse("acceptance", _file(tmp_path, "acceptance.json", report), {"specs": "specs"}, tmp_path)


def test_acceptance_counts_against_specs_not_against_report(tmp_path):
    parsed = _acceptance(tmp_path, acceptance_report(failed=("REQ-CANCEL-2",)))
    assert parsed.facts == {"total": 2, "passed": 1, "failed": 1, "missing": 0}
    assert "не выполнено 1 (REQ-CANCEL-2)" in parsed.summary

    parsed = _acceptance(tmp_path, acceptance_report(skip=("REQ-CANCEL-1",)))
    assert parsed.facts == {"total": 2, "passed": 1, "failed": 0, "missing": 1}
    assert "не проверено 1 (REQ-CANCEL-1)" in parsed.summary


def test_acceptance_ignores_criteria_that_no_spec_asks_for(tmp_path):
    report = acceptance_report()
    report["criteria"].append({"id": "REQ-OLD-9", "spec": "old", "passed": False, "runs": 2})
    assert _acceptance(tmp_path, report).facts == {"total": 2, "passed": 2, "failed": 0, "missing": 0}


def test_acceptance_without_specs_says_so(tmp_path):
    parsed = _acceptance(tmp_path, {"commit": "c", "model": "stub", "criteria": []}, with_spec=False)
    assert parsed.facts == {"total": 0, "passed": 0, "failed": 0, "missing": 0}
    assert "спецификаций в репозитории нет" in parsed.summary


def test_cli_specs_lists_criteria_and_refuses_broken_spec(tmp_path, capsys):
    from dopusk.cli import EXIT_ERROR, main

    assert main(["specs", "--dir", str(tmp_path / "нет")]) == 0
    (tmp_path / "cancel.yml").write_text(SPEC, encoding="utf-8")
    assert main(["specs", "--dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "REQ-CANCEL-1" in out and "Ошибок нет" in out

    (tmp_path / "broken.yml").write_text("id: broken\ntitle: Без критериев\ncriteria: []\n", encoding="utf-8")
    assert main(["specs", "--dir", str(tmp_path)]) == EXIT_ERROR
    assert "broken.yml" in capsys.readouterr().err


def test_long_list_of_failed_criteria_is_cut_visibly(tmp_path):
    criteria = "".join(
        f"  - id: REQ-X-{n}\n    text: Критерий {n}\n    scenarios:\n"
        f"      - {{customer: anna, message: Привет, expect: {{answer_any: [привет]}}}}\n"
        for n in range(1, 11)
    )
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "many.yml").write_text(f"id: many\ntitle: Много критериев\ncriteria:\n{criteria}", encoding="utf-8")
    report = {"commit": "c" * 40, "criteria": [{"id": f"REQ-X-{n}", "passed": False, "runs": 1} for n in range(1, 11)]}
    parsed = parse("acceptance", _file(tmp_path, "acceptance.json", json.dumps(report)), {"specs": "specs"}, tmp_path)
    assert parsed.facts["failed"] == 10
    assert "не выполнено 10 (" in parsed.summary and "REQ-X-8 и ещё 2" in parsed.summary
