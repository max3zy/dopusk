"""Карточка изменения: её ведёт код по спецификации, паспорту и отчётам."""

from __future__ import annotations

import json

import pytest
import yaml

from dopusk import github
from dopusk.card import load_review, marker, render_card
from dopusk.cli import main
from dopusk.evidence import EvidenceError

from planted import COMMIT, OLD_COMMIT, SPEC, acceptance_report, build_golden

REVIEW = """
spec: cancel-order
answers:
  - remark: Возврат, затем отмена — деньги уходят дважды
    decision: fixed
    commit: ba09230
  - remark: Частичную отмену код не отличает от полной
    decision: declined
    reason: Инструмент видит только номер заказа; @owner решит
"""


def _passport(root, capsys, *extra):
    main(["check", "--checklist", str(root / "release-checklist.yml"), "--evidence", str(root / "evidence"),
          "--commit", COMMIT, "--format", "json", *extra])
    return json.loads(capsys.readouterr().out)


def test_card_before_any_code_lists_criteria_unchecked():
    spec = yaml.safe_load(SPEC)
    card = render_card(spec)
    assert card.startswith(marker("cancel-order")) and "## Карточка изменения:" in card
    assert "требования приняты, ждёт разработки" in card
    assert card.count("- [ ]") == len(spec["criteria"]) and "- [x]" not in card
    assert "Версии ещё нет" in card


def test_card_ticks_criteria_only_from_acceptance_of_the_same_version(tmp_path, capsys):
    build_golden(tmp_path)
    spec = yaml.safe_load(SPEC)
    passport = _passport(tmp_path, capsys)
    total = len(spec["criteria"])

    card = render_card(spec, passport, acceptance_report(), pr_url="https://gh.example/pull/6")
    assert f"выполнено {total} из {total}" in card and card.count("- [x]") == total
    assert "допущено к выпуску" in card and "[pull request](https://gh.example/pull/6)" in card
    assert "закрыто 6 из 6" in card

    first = spec["criteria"][0]["id"]
    failing = render_card(spec, passport, acceptance_report(failed=(first,)))
    assert f"выполнено {total - 1} из {total}" in failing and f"- [ ] **{first}**" in failing and "**не выполнен**" in failing

    # Отчёт прошлой версии галочек не даёт: требование нельзя закрыть вчерашним прогоном.
    stale = render_card(spec, passport, acceptance_report(commit=OLD_COMMIT))
    assert f"выполнено 0 из {total}" in stale and "ещё не проверялся" in stale and "- [x]" not in stale


def test_card_names_who_blocks_and_what_the_owner_accepts(tmp_path, capsys):
    build_golden(tmp_path)
    (tmp_path / "evidence" / "signoff" / "signoff.json").unlink()
    passport = _passport(tmp_path, capsys)
    review_file = tmp_path / "review.yml"
    review_file.write_text(REVIEW, encoding="utf-8")

    card = render_card(yaml.safe_load(SPEC), passport, acceptance_report(), load_review(review_file))
    assert "в работе, открыто пунктов: 1 из 6" in card and "Ждём: владелец продукта" in card
    assert "замечаний 2, исправлено 1, оставлено 1" in card
    assert "✅ исправлено: Возврат, затем отмена — деньги уходят дважды (`ba09230`)" in card
    assert "⚠️ оставлено: Частичную отмену" in card and "`@owner`" in card  # упоминание никого не уведомит
    assert "оставленных замечаний — 1" in card

    released = render_card(yaml.safe_load(SPEC), passport, acceptance_report(), release_url="https://gh.example/releases/1")
    assert "Состояние: выпущено" in released and "[релиз](https://gh.example/releases/1)" in released


@pytest.mark.parametrize("text", [
    "answers: []",
    "answers: [{remark: x, decision: maybe}]",
    "answers: [{decision: fixed}]",
    "answers: [{remark: x, decision: declined}]",        # оставить замечание без причины нельзя
    "- просто список",
])
def test_broken_review_answers_are_rejected(tmp_path, text):
    path = tmp_path / "review.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(EvidenceError):
        load_review(path)
    assert load_review(tmp_path / "нет.yml") is None


def test_card_command_renders_changed_specs(tmp_path, capsys, monkeypatch):
    build_golden(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "cancel-order.yml").write_text(REVIEW, encoding="utf-8")
    (tmp_path / "changed.txt").write_text("specs/cancel-order.yml\nservice/tools.py\nspecs/deleted.yml\n", encoding="utf-8")
    main(["check", "--evidence", "evidence", "--commit", COMMIT, "--out-json", "passport.json"])
    capsys.readouterr()

    assert main(["card", "--changed-files", "changed.txt", "--passport", "passport.json",
                 "--acceptance", "evidence/acceptance/acceptance.json", "--pr", "https://gh.example/pull/6"]) == 0
    card = (tmp_path / "cards" / "cancel-order.md").read_text(encoding="utf-8")
    assert "допущено к выпуску" in card and "замечаний 2" in card and "- [x]" in card

    (tmp_path / "changed.txt").write_text("service/tools.py\n", encoding="utf-8")
    assert main(["card", "--changed-files", "changed.txt", "--out-dir", "none"]) == 0
    assert "Спецификаций для карточки нет" in capsys.readouterr().out and not (tmp_path / "none").exists()

    (tmp_path / "specs" / "cancel-order.yml").write_text("id: cancel-order", encoding="utf-8")
    assert main(["card", "--spec", "specs/cancel-order.yml"]) == 2  # битая спецификация — ошибка, а не пустая карточка


# --- Публикация в GitHub ------------------------------------------------------


@pytest.fixture
def api(monkeypatch, tmp_path):
    calls = []
    state = {"issues": [], "reviews": []}

    def fake_request(method, path, body=None):
        calls.append((method, path.split("?")[0], body))
        if method == "GET" and "/issues" in path:
            return state["issues"]
        if method == "GET" and "/reviews" in path:
            return state["reviews"]
        if method == "POST" and path.endswith("/issues"):
            return {"number": 12}
        return {}

    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 7}}), encoding="utf-8")
    monkeypatch.setattr(github, "_request", fake_request)
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/shop-agent")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("DOPUSK_COMMIT", COMMIT)
    state["calls"] = calls
    return state


def test_card_issue_is_created_once_then_updated_and_closed(api, tmp_path, capsys):
    card = tmp_path / "card.md"
    card.write_text(render_card(yaml.safe_load(SPEC)), encoding="utf-8")

    assert github.main(["card", str(card)]) == 0
    method, path, body = api["calls"][-1]
    assert (method, path) == ("POST", "/repos/acme/shop-agent/issues")
    assert body["title"].startswith("Карточка изменения:") and marker("cancel-order") in body["body"]

    # Вторая сверка находит ту же карточку по метке; pull request с такой же меткой в теле карточкой не считается.
    api["issues"] = [{"number": 3, "body": marker("cancel-order"), "pull_request": {}},
                     {"number": 12, "body": "старый текст " + marker("cancel-order")}]
    assert github.main(["card", str(card), "--close"]) == 0
    method, path, body = api["calls"][-1]
    assert (method, path) == ("PATCH", "/repos/acme/shop-agent/issues/12")
    assert body["state"] == "closed" and body["state_reason"] == "completed"
    assert "обновлена и закрыта" in capsys.readouterr().out

    (tmp_path / "plain.md").write_text("без метки", encoding="utf-8")
    with pytest.raises(SystemExit):
        github.main(["card", str(tmp_path / "plain.md")])


def test_agent_review_replaces_its_previous_change_request(api, tmp_path, capsys):
    text = tmp_path / "review.md"
    text.write_text("<!-- dopusk-review -->\nЗамечаний: 2", encoding="utf-8")
    api["reviews"] = [
        {"id": 1, "state": "CHANGES_REQUESTED", "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "<!-- dopusk-review --> старое"},
        {"id": 2, "state": "CHANGES_REQUESTED", "user": {"login": "anna", "type": "User"}, "body": "<!-- dopusk-review --> человек"},
        {"id": 3, "state": "COMMENTED", "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "<!-- dopusk-review -->"},
    ]
    assert github.main(["review", str(text), "--event", "REQUEST_CHANGES"]) == 0
    writes = [(m, p, b) for m, p, b in api["calls"] if m != "GET"]
    assert [(m, p) for m, p, _ in writes] == [
        ("PUT", "/repos/acme/shop-agent/pulls/7/reviews/1/dismissals"),   # снято только прошлое ревью бота
        ("POST", "/repos/acme/shop-agent/pulls/7/reviews"),
    ]
    assert writes[1][2]["event"] == "REQUEST_CHANGES" and writes[1][2]["commit_id"] == COMMIT
