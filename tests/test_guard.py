"""Правила проверки нельзя менять в той же версии, которую по ним проверяют."""

from __future__ import annotations

import json

import pytest

from dopusk import guard
from dopusk.checklist import ChecklistError, load_checklist, parse_checklist
from dopusk.cli import main

from planted import COMMIT, build_golden, bench_report, write_report

PINNED = """
pinned: ["specs/*.yml", "bench/baselines/*.json"]
watched: ["specs/*", "scenarios/*", "ci/*"]
"""


def _version(tmp_path, name):
    """Эталонная версия с закреплёнными правилами в чеклисте."""
    root = tmp_path / name
    root.mkdir()
    build_golden(root)
    checklist = root / "release-checklist.yml"
    checklist.write_text(checklist.read_text(encoding="utf-8") + PINNED, encoding="utf-8")
    return root


def _check(root, capsys, *extra):
    code = main(["check", "--checklist", str(root / "release-checklist.yml"), "--evidence", str(root / "evidence"),
                 "--commit", COMMIT, "--format", "json", *extra])
    return code, json.loads(capsys.readouterr().out)


def test_checklist_reads_pinned_and_watched_patterns(tmp_path):
    checklist = load_checklist(_version(tmp_path, "main") / "release-checklist.yml")
    assert checklist.pinned == ("specs/*.yml", "bench/baselines/*.json") and "ci/*" in checklist.watched
    raw = {"service": "s", "checks": [{"id": "a", "title": "A", "owner": "o", "evidence": {"kind": "junit", "path": "a.xml"},
                                       "rule": [{"fact": "failed", "max": 0}]}]}
    for broken in ("specs/*", ["../secrets/*"], [""], [1]):
        with pytest.raises(ChecklistError):
            parse_checklist({**raw, "pinned": broken})


def test_raised_threshold_does_not_take_effect_in_its_own_version(tmp_path, capsys, monkeypatch):
    trusted, version = _version(tmp_path, "main"), _version(tmp_path, "pr")
    # Версия подорожала на 43% и заодно подняла себе порог бюджета с 15 до 50%.
    write_report(version / "evidence", "budget", bench_report(cost=1.43))
    proposed = version / "release-checklist.yml"
    text = proposed.read_text(encoding="utf-8")
    assert "max: 15" in text
    proposed.write_text(text.replace("max: 15", "max: 50"), encoding="utf-8")

    code, cheated = _check(version, capsys)
    budget = {item["id"]: item for item in cheated["checks"]}["budget"]
    assert budget["status"] == "passed"  # без защиты подкрутка срабатывает: ложное «пройдено»

    monkeypatch.chdir(version)
    assert main(["pin", "--from", str(trusted), "--to", str(version), "--label", "main", "--out", str(version / "rules.json")]) == 0
    assert "release-checklist.yml" in capsys.readouterr().out
    assert "max: 15" in proposed.read_text(encoding="utf-8")  # действует чеклист защищённой ветки

    code, passport = _check(version, capsys, "--rules", str(version / "rules.json"))
    budget = {item["id"]: item for item in passport["checks"]}["budget"]
    assert code == 1 and budget["status"] == "failed" and passport["admitted"] is False
    notes = " ".join(passport["rule_notes"])
    assert "`release-checklist.yml`" in notes and "из ветки main" in notes
    assert f"пункт «{budget['title']}» был бы «пройдено»" in notes and "он «провалено»" in notes
    assert passport["rules_changed"] is True

    main(["check", "--checklist", str(version / "release-checklist.yml"), "--evidence", str(version / "evidence"),
          "--commit", COMMIT, "--format", "md", "--rules", str(version / "rules.json")])
    assert "⚠️ **Версия меняет правила собственной проверки.**" in capsys.readouterr().out


def test_pin_restores_pinned_files_and_keeps_new_ones(tmp_path):
    trusted, version = _version(tmp_path, "main"), _version(tmp_path, "pr")
    for root in (trusted, version):
        (root / "bench" / "baselines").mkdir(parents=True)
        (root / "bench" / "baselines" / "model-a.json").write_text('{"cost": 1}', encoding="utf-8")
    (version / "bench" / "baselines" / "model-a.json").write_text('{"cost": 99}', encoding="utf-8")   # эталон переписан
    (version / "bench" / "baselines" / "model-b.json").write_text('{"cost": 2}', encoding="utf-8")    # эталон новой модели
    accepted = next((trusted / "specs").glob("*.yml"))
    (version / "specs" / accepted.name).unlink()                                                       # принятая спецификация удалена
    (version / "specs" / "new-feature.yml").write_text("id: new", encoding="utf-8")                    # новая спецификация

    rules = guard.pin(trusted, version, label="main")

    assert rules["replaced"] == ["bench/baselines/model-a.json", f"specs/{accepted.name}"]
    assert rules["proposed_checklist"] == ""  # чеклист версия не трогала
    assert (version / "bench" / "baselines" / "model-a.json").read_text(encoding="utf-8") == '{"cost": 1}'
    assert (version / "specs" / accepted.name).read_bytes() == accepted.read_bytes()
    assert (version / "bench" / "baselines" / "model-b.json").is_file() and (version / "specs" / "new-feature.yml").is_file()
    assert guard.pin(trusted, version)["replaced"] == []  # повторный вызов ничего не находит


def test_removed_and_added_checklist_items_are_reported(tmp_path, capsys, monkeypatch):
    trusted, version = _version(tmp_path, "main"), _version(tmp_path, "pr")
    proposed = version / "release-checklist.yml"
    text = proposed.read_text(encoding="utf-8")
    start, end = text.index("  - id: redteam"), text.index("  - id: signoff")
    proposed.write_text(text[:start] + text[end:], encoding="utf-8")  # версия выкинула red-team из чеклиста

    monkeypatch.chdir(version)
    main(["pin", "--from", str(trusted), "--to", str(version), "--out", str(version / "rules.json")])
    capsys.readouterr()
    code, passport = _check(version, capsys, "--rules", str(version / "rules.json"))
    assert code == 0 and len(passport["checks"]) == 6  # red-team на месте и проверен
    assert any("нет пункта «Red-team»" in note for note in passport["rule_notes"])
    assert any("из защищённой ветки" in note for note in passport["rule_notes"])


def test_watched_files_are_listed_once_and_only_when_changed(tmp_path, capsys):
    version = _version(tmp_path, "pr")
    changed = version / "changed.txt"
    changed.write_text("scenarios/bench.json\nci/gate.yml\nservice/tools.py\nrelease-checklist.yml\n", encoding="utf-8")
    rules = version / "rules.json"
    rules.write_text(json.dumps({"label": "main", "replaced": [], "proposed_checklist": ""}), encoding="utf-8")

    code, passport = _check(version, capsys, "--rules", str(rules), "--changed-files", str(changed))
    assert code == 0
    assert passport["rule_notes"] == [
        "Версия меняет файлы, от которых зависят проверки: `ci/gate.yml`, `scenarios/bench.json`. Посмотрите их до согласования."]

    main(["check", "--checklist", str(version / "release-checklist.yml"), "--evidence", str(version / "evidence"),
          "--commit", COMMIT, "--format", "md", "--rules", str(rules), "--changed-files", str(changed)])
    markdown = capsys.readouterr().out
    # Файлы рядом с проверками — не подмена правил: громкого заголовка нет, но строка в паспорте есть.
    assert passport["rules_changed"] is False
    assert "Версия меняет правила собственной проверки" not in markdown and "> 👀 Версия меняет файлы" in markdown

    changed.write_text("service/tools.py\n", encoding="utf-8")
    assert _check(version, capsys, "--changed-files", str(changed))[1]["rule_notes"] == []


def test_unreadable_proposed_checklist_is_a_note_not_a_crash(tmp_path, capsys, monkeypatch):
    trusted, version = _version(tmp_path, "main"), _version(tmp_path, "pr")
    (version / "release-checklist.yml").write_text("service: x\nchecks: []\n", encoding="utf-8")
    monkeypatch.chdir(version)
    main(["pin", "--from", str(trusted), "--to", str(version), "--out", str(version / "rules.json")])
    capsys.readouterr()
    code, passport = _check(version, capsys, "--rules", str(version / "rules.json"))
    assert code == 0 and any("прочитать нельзя" in note for note in passport["rule_notes"])
