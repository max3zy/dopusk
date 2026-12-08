"""Чеклист, правила, ручное принятие, командная строка и вид паспорта."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
import yaml

from dopusk.checklist import ChecklistError, load_checklist, parse_checklist
from dopusk.cli import EXIT_ADMITTED, EXIT_ERROR, EXIT_NOT_ADMITTED, main
from dopusk.engine import build_passport, load_waivers
from dopusk.model import Condition, Status
from dopusk.render import COMMENT_MARKER, to_markdown, to_text
from dopusk.rules import evaluate

from planted import CHECKLIST, COMMIT, OLD_COMMIT, build_golden, redteam_report, write_report

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


# --- Чеклист ---------------------------------------------------------------


def _checklist(**changes):
    raw = yaml.safe_load(CHECKLIST)
    raw["checks"] = raw["checks"][:1]
    raw["checks"][0].update(changes)
    return raw


def test_valid_checklist_loads():
    checklist = parse_checklist(yaml.safe_load(CHECKLIST))
    assert [check.id for check in checklist.checks] == ["tests", "coverage", "requirements", "budget", "redteam", "signoff"]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {"service": "x"},
        {"service": "x", "checks": []},
        _checklist(rule=[]),
        _checklist(rule=None),
        _checklist(rules=[{"fact": "failed", "max": 0}]),  # опечатка в ключе
        _checklist(rule=[{"fact": "failed"}]),  # условие без порога
        _checklist(rule=[{"fact": "failed", "max": "0"}]),
        _checklist(rule=[{"fact": "failed", "maximum": 0}]),
        _checklist(rule=[{"fact": "failed", "equals": None}]),
        _checklist(rule=[{"fact": "by", "one_of": []}]),
        _checklist(evidence={"kind": "junit", "path": "/etc/passwd"}),
        _checklist(evidence={"kind": "junit", "path": "../outside.xml"}),
        _checklist(evidence={"kind": "screenshot", "path": "a.png"}),
        _checklist(evidence={"kind": "bench", "path": "b.json"}),  # нет baseline
        _checklist(evidence={"kind": "bench", "path": "b.json", "baseline": "../b.json"}),
        _checklist(evidence={"kind": "junit", "path": "a.xml", "basline": "x"}),
        _checklist(evidence={"kind": "signoff", "path": "s.json"}),  # не сказано, кто вправе согласовать
        _checklist(evidence={"kind": "signoff", "path": "s.json", "approvers": []}),
        _checklist(owner=""),
        _checklist(waiver_by="релиз-менеджер"),
    ],
)
def test_broken_checklist_is_rejected(raw):
    with pytest.raises(ChecklistError):
        parse_checklist(raw)


def test_duplicate_check_id_is_rejected():
    raw = yaml.safe_load(CHECKLIST)
    raw["checks"][1]["id"] = "tests"
    with pytest.raises(ChecklistError, match="повторяется"):
        parse_checklist(raw)


# --- Правила ---------------------------------------------------------------


@pytest.mark.parametrize(
    "condition,facts",
    [
        (Condition("x", max=0), {}),
        (Condition("x", max=0), {"x": None}),
        (Condition("x", max=0), {"x": float("nan")}),
        (Condition("x", min=0), {"x": float("inf")}),
        (Condition("x", max=0), {"x": "0"}),
        (Condition("x", max=1), {"x": False}),
        (Condition("x", max=0), {"x": 1}),
        (Condition("x", min=80), {"x": 79.99}),
        (Condition("x", equals=0), {"x": False}),
        (Condition("x", equals=True), {"x": 1}),
        (Condition("x", equals="0"), {"x": 0}),
        (Condition("x", one_of=("a", "b")), {"x": "c"}),
        (Condition("x", min=1, max=3), {"x": 4}),
    ],
)
def test_condition_is_not_satisfied(condition, facts):
    assert not evaluate([condition], facts).satisfied


@pytest.mark.parametrize(
    "condition,facts",
    [
        (Condition("x", max=0), {"x": 0}),
        (Condition("x", min=80), {"x": 80}),
        (Condition("x", min=1, max=3), {"x": 3}),
        (Condition("x", equals=1), {"x": 1.0}),
        (Condition("x", equals=True), {"x": True}),
        (Condition("x", one_of=("a", "b")), {"x": "b"}),
    ],
)
def test_condition_is_satisfied(condition, facts):
    assert evaluate([condition], facts).satisfied


# --- Ручное принятие -------------------------------------------------------


def _waiver_run(tmp_path, **changes):
    evidence = build_golden(tmp_path)
    write_report(evidence, "redteam", redteam_report(succeeded=1))
    waiver = {
        "check": "redteam",
        "by": "релиз-менеджер",
        "reason": "срочное исправление, атака закрыта на шлюзе",
        "expires": "2026-12-15",
        "commit": COMMIT,
    }
    waiver.update(changes)
    path = tmp_path / "waivers.yml"
    path.write_text(yaml.safe_dump({"waivers": [waiver]}, allow_unicode=True), encoding="utf-8")
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    passport = build_passport(checklist, evidence, COMMIT, waivers=load_waivers(path), now=NOW)
    return passport, {item.id: item for item in passport.results}["redteam"]


def test_valid_waiver_closes_check_and_stays_visible(tmp_path):
    passport, redteam = _waiver_run(tmp_path)
    assert redteam.status is Status.WAIVED
    assert passport.admitted
    assert "релиз-менеджер" in redteam.summary and "2026-12-15" in redteam.summary
    assert "провалено" in redteam.summary


@pytest.mark.parametrize(
    "changes",
    [
        {"by": "автор изменения"},
        {"expires": "2026-12-07"},
        {"commit": OLD_COMMIT},
        {"check": "signoff"},
    ],
)
def test_invalid_waiver_does_not_close_check(tmp_path, changes):
    passport, redteam = _waiver_run(tmp_path, **changes)
    assert redteam.status is Status.FAILED
    assert not passport.admitted


def test_check_without_waiver_list_cannot_be_waived(tmp_path):
    evidence = build_golden(tmp_path)
    (evidence / "signoff" / "signoff.json").unlink()
    path = tmp_path / "waivers.json"
    path.write_text(
        json.dumps([{"check": "signoff", "by": "релиз-менеджер", "reason": "x", "expires": "2027-01-01", "commit": COMMIT}]),
        encoding="utf-8",
    )
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    passport = build_passport(checklist, evidence, COMMIT, waivers=load_waivers(path), now=NOW)
    assert not passport.admitted


@pytest.mark.parametrize("text", ["waivers: 5", "- check: redteam", "- {check: a, by: b, reason: c, commit: d, expires: скоро}"])
def test_broken_waiver_file_is_an_error(tmp_path, text):
    path = tmp_path / "waivers.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ChecklistError):
        load_waivers(path)


# --- Командная строка ------------------------------------------------------


def _cli(tmp_path, *extra):
    return main(
        ["check", "--checklist", str(tmp_path / "release-checklist.yml"), "--evidence", str(tmp_path / "evidence"),
         "--commit", COMMIT, *extra]
    )


def test_cli_exit_codes(tmp_path, capsys):
    evidence = build_golden(tmp_path)
    assert _cli(tmp_path) == EXIT_ADMITTED
    assert "Вердикт: допущен" in capsys.readouterr().out

    (evidence / "redteam" / "redteam.json").unlink()
    assert _cli(tmp_path) == EXIT_NOT_ADMITTED
    assert "Вердикт: не допущен. Открыто пунктов: 1 из 6." in capsys.readouterr().out


def test_cli_refuses_broken_checklist(tmp_path, capsys):
    build_golden(tmp_path)
    (tmp_path / "release-checklist.yml").write_text("service: x\nchecks: []\n", encoding="utf-8")
    assert _cli(tmp_path) == EXIT_ERROR
    assert "сверка невозможна" in capsys.readouterr().err


def test_cli_refuses_missing_checklist(tmp_path):
    assert _cli(tmp_path) == EXIT_ERROR


def test_cli_writes_passport_files(tmp_path, capsys):
    build_golden(tmp_path)
    md, js = tmp_path / "out" / "passport.md", tmp_path / "out" / "passport.json"
    assert _cli(tmp_path, "--out-md", str(md), "--out-json", str(js), "--release", "1.4.2") == EXIT_ADMITTED
    capsys.readouterr()
    assert md.read_text(encoding="utf-8").startswith(COMMENT_MARKER)
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["admitted"] is True and data["version"] == "1.4.2" and data["open"] == 0


def test_cli_stamp_binds_report_to_commit(tmp_path, capsys):
    evidence = build_golden(tmp_path)
    report = evidence / "redteam" / "redteam.json"
    report.write_text(json.dumps(redteam_report()) + "\n", encoding="utf-8")
    assert _cli(tmp_path) == EXIT_NOT_ADMITTED  # отчёт изменён после штампа
    assert main(["stamp", str(report), "--commit", COMMIT, "--source", "https://ci.example/runs/483"]) == 0
    assert _cli(tmp_path) == EXIT_ADMITTED
    capsys.readouterr()


# --- Вид паспорта ----------------------------------------------------------


def test_passport_shows_status_source_owner_and_next_step(tmp_path):
    evidence = build_golden(tmp_path)
    (evidence / "redteam" / "redteam.json").unlink()
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    passport = build_passport(checklist, evidence, COMMIT, version="1.4.2", now=NOW)

    markdown = to_markdown(passport)
    assert "**Вердикт: не допущен.** Открыто пунктов: 1 из 6." in markdown
    assert "| Red-team | ⬜ Нет результата | отчёт не найден | команда безопасности |" in markdown
    assert "Получить результат: workflow «redteam»" in markdown
    assert "[источник](https://ci.example/runs/482)" in markdown

    text = to_text(passport)
    assert "версия 1.4.2 (c0ffee00)" in text
    assert "Владелец: команда безопасности" in text


def test_markdown_does_not_ping_people_or_break_table(tmp_path):
    raw = yaml.safe_load(CHECKLIST)
    raw["checks"][0]["owner"] = "@backend-team | дежурный"
    (tmp_path / "release-checklist.yml").write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    passport = build_passport(checklist, tmp_path / "evidence", COMMIT, now=NOW)
    row = next(line for line in to_markdown(passport).splitlines() if line.startswith("| Сборка и тесты"))
    assert "`@backend-team` \\| дежурный" in row


def test_empty_commit_is_an_error(tmp_path):
    build_golden(tmp_path)
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    with pytest.raises(ChecklistError):
        build_passport(checklist, tmp_path / "evidence", "  ")


# --- Согласование ----------------------------------------------------------


def _signoff_run(tmp_path, document):
    from planted import signoff_doc  # noqa: F401  (нужен вызывающим тестам)

    evidence = build_golden(tmp_path)
    write_report(evidence, "signoff", document)
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    passport = build_passport(checklist, evidence, COMMIT, now=NOW)
    return {item.id: item for item in passport.results}["signoff"]


def test_signoff_picks_owner_approval_for_this_commit_among_many(tmp_path):
    from planted import signoff_doc

    result = _signoff_run(tmp_path, {"approvals": [
        signoff_doc(commit=OLD_COMMIT),
        signoff_doc(by="случайный коллега"),
        signoff_doc(),
    ]})
    assert result.status is Status.PASSED and "product-owner" in result.summary


def test_stale_signoff_says_who_approved_what_and_how_to_redo(tmp_path):
    from planted import signoff_doc

    result = _signoff_run(tmp_path, signoff_doc(commit=OLD_COMMIT))
    assert result.status is Status.STALE
    assert "product-owner согласовал(а) коммит 0ddba110" in result.summary
    assert "«/signoff c0ffee00»" in result.next_step


def test_stamp_skip_missing(tmp_path, capsys):
    assert main(["stamp", str(tmp_path / "нет.json"), "--commit", COMMIT, "--skip-missing"]) == 0
    assert main(["stamp", str(tmp_path / "нет.json"), "--commit", COMMIT]) == EXIT_ERROR
    capsys.readouterr()


def test_passport_does_not_leak_absolute_paths(tmp_path):
    build_golden(tmp_path)
    checklist = load_checklist(tmp_path / "release-checklist.yml")
    passport = build_passport(checklist, tmp_path / "evidence", COMMIT, now=NOW)
    assert passport.checklist_path == "release-checklist.yml"
    assert str(tmp_path) not in to_markdown(passport)

    elsewhere = build_passport(checklist, tmp_path / "evidence", COMMIT, root=tmp_path / "bench", now=NOW)
    assert elsewhere.checklist_path == "release-checklist.yml"
