"""Сбор согласований из PR и публикация паспорта. Сеть подменена."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from dopusk import github
from dopusk.checklist import load_checklist
from dopusk.engine import build_passport
from dopusk.model import Status
from dopusk.render import COMMENT_MARKER

from planted import COMMIT, OLD_COMMIT, build_golden

PERSON = {"login": "product-owner", "type": "User"}
STRANGER = {"login": "passerby", "type": "User"}
BOT = {"login": "github-actions[bot]", "type": "Bot"}


def review(state, commit=COMMIT, user=PERSON, at="2026-12-08T10:00:00Z"):
    return {"state": state, "commit_id": commit, "user": user, "submitted_at": at, "html_url": "https://gh.example/r"}


def comment(body, user=PERSON, at="2026-12-08T11:00:00Z", edited=False, comment_id=1):
    return {"id": comment_id, "body": body, "user": user, "created_at": at,
            "updated_at": "2026-12-09T00:00:00Z" if edited else at, "html_url": "https://gh.example/c"}


def test_approve_review_is_bound_to_commit_github_recorded():
    found = github.approvals_from([review("APPROVED", OLD_COMMIT)], [], COMMIT)
    assert found == [{"by": "product-owner", "commit": OLD_COMMIT, "at": "2026-12-08T10:00:00Z",
                      "url": "https://gh.example/r", "via": "review"}]


def test_later_change_request_or_dismissal_cancels_approval():
    for state in ("CHANGES_REQUESTED", "DISMISSED"):
        reviews = [review("APPROVED", at="2026-12-08T10:00:00Z"), review(state, at="2026-12-08T12:00:00Z")]
        assert github.approvals_from(reviews, [], COMMIT) == []
    # Обычный комментарий-ревью approve не отменяет.
    reviews = [review("APPROVED", at="2026-12-08T10:00:00Z"), review("COMMENTED", at="2026-12-08T12:00:00Z")]
    assert len(github.approvals_from(reviews, [], COMMIT)) == 1


def test_signoff_comment_resolves_short_sha_only_for_head():
    found = github.approvals_from([], [comment(f"/signoff {COMMIT[:8]}\nвсё посмотрел")], COMMIT)
    assert found[0]["commit"] == COMMIT and found[0]["via"] == "comment"
    stale = github.approvals_from([], [comment(f"/signoff {OLD_COMMIT[:8]}")], COMMIT)
    assert stale[0]["commit"] == OLD_COMMIT[:8]


@pytest.mark.parametrize(
    "item",
    [
        comment("/signoff"),  # без коммита непонятно, что именно согласовано
        comment("/signoff abc"),  # слишком короткий sha
        comment(f"согласен\n/signoff {COMMIT[:8]}"),  # команда должна быть первой строкой
        comment(f"> /signoff {COMMIT[:8]}"),  # цитата чужой команды
        comment(f"/signoff {COMMIT[:8]}", edited=True),
        comment(f"/signoff {COMMIT[:8]}", user=BOT),
    ],
)
def test_comments_that_are_not_a_signoff(item):
    assert github.approvals_from([], [item], COMMIT) == []


def test_bot_reviews_are_ignored():
    assert github.approvals_from([review("APPROVED", user=BOT)], [], COMMIT) == []


def test_only_bot_comment_with_marker_is_reused():
    comments = [comment(COMMENT_MARKER + " подделка", user=STRANGER, comment_id=5),
                comment("обычный текст", user=BOT, comment_id=6),
                comment(COMMENT_MARKER + "\n## Паспорт", user=BOT, comment_id=7)]
    assert github.find_passport_comment(comments) == 7
    assert github.find_passport_comment(comments[:2]) is None


# --- Команды целиком, с подменённым API --------------------------------------


@pytest.fixture
def api(monkeypatch, tmp_path):
    calls = []
    state = {"reviews": [], "comments": []}

    def fake_request(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET" and "/reviews" in path:
            return state["reviews"]
        if method == "GET" and "/comments" in path:
            return state["comments"]
        return {}

    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 7}}), encoding="utf-8")
    monkeypatch.setattr(github, "_request", fake_request)
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/shop-agent")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("DOPUSK_COMMIT", COMMIT)
    state["calls"] = calls
    return state


def _signoff_status(root):
    checklist = load_checklist(root / "release-checklist.yml")
    passport = build_passport(checklist, root / "evidence", COMMIT)
    return {item.id: item for item in passport.results}["signoff"]


def test_collected_signoff_is_judged_by_core(api, tmp_path, capsys):
    evidence = build_golden(tmp_path)
    for name in ("signoff.json", "signoff.json.stamp.json"):
        (evidence / "signoff" / name).unlink()

    # 1. В PR ничего нет: файл не создаётся, пункт без результата.
    assert github.main(["signoff", "--evidence", str(evidence)]) == 0
    assert _signoff_status(tmp_path).status is Status.NO_RESULT

    # 2. Посторонний написал /signoff: отметка есть, но она не от владельца.
    api["comments"] = [comment(f"/signoff {COMMIT[:8]}", user=STRANGER)]
    github.main(["signoff", "--evidence", str(evidence)])
    assert _signoff_status(tmp_path).status is Status.FAILED

    # 3. Владелец одобрил прошлый коммит: устарело.
    api["reviews"] = [review("APPROVED", OLD_COMMIT)]
    github.main(["signoff", "--evidence", str(evidence)])
    result = _signoff_status(tmp_path)
    assert result.status is Status.STALE and "product-owner" in result.summary

    # 4. Владелец согласовал текущий коммит: пройдено, источник — его комментарий.
    api["comments"].append(comment(f"/signoff {COMMIT[:8]}", at="2026-12-08T15:00:00Z"))
    github.main(["signoff", "--evidence", str(evidence)])
    result = _signoff_status(tmp_path)
    assert result.status is Status.PASSED and result.source == "https://gh.example/c"
    capsys.readouterr()


def test_comment_is_created_then_updated(api, tmp_path, capsys):
    passport = tmp_path / "passport.md"
    passport.write_text(COMMENT_MARKER + "\n## Паспорт релиза", encoding="utf-8")

    github.main(["comment", str(passport)])
    assert api["calls"][-1][:2] == ("POST", "/repos/acme/shop-agent/issues/7/comments")

    api["comments"] = [comment(COMMENT_MARKER + " старый паспорт", user=BOT, comment_id=42)]
    github.main(["comment", str(passport)])
    method, path, body = api["calls"][-1]
    assert (method, path) == ("PATCH", "/repos/acme/shop-agent/issues/comments/42")
    assert body["body"].startswith(COMMENT_MARKER)
    capsys.readouterr()


def test_review_comment_lives_apart_from_passport(api, tmp_path, capsys):
    marker = "<!-- dopusk-review -->"
    review_file = tmp_path / "review.md"
    review_file.write_text(marker + "\n## Ревью агента", encoding="utf-8")
    api["comments"] = [comment(COMMENT_MARKER + " паспорт", user=BOT, comment_id=42)]

    github.main(["comment", str(review_file), "--marker", marker])
    assert api["calls"][-1][0] == "POST"  # паспорт не перезаписан

    api["comments"].append(comment(marker + " старое ревью", user=BOT, comment_id=43))
    github.main(["comment", str(review_file), "--marker", marker])
    assert api["calls"][-1][:2] == ("PATCH", "/repos/acme/shop-agent/issues/comments/43")

    # Файл без метки публиковать нельзя: следующий запуск не нашёл бы свой комментарий.
    with pytest.raises(SystemExit):
        github.main(["comment", str(review_file)])
    capsys.readouterr()


def test_without_pull_request_nothing_is_collected_or_posted(api, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_EVENT_PATH")
    assert github.main(["signoff", "--evidence", str(tmp_path / "evidence")]) == 0
    assert github.main(["comment", str(tmp_path / "нет.md")]) == 0
    assert api["calls"] == [] and not (tmp_path / "evidence").exists()
    capsys.readouterr()


# --- Отчёты запуска: после перезапуска job берётся свежий --------------------


def _zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, text in files.items():
            bundle.writestr(name, text)
    return buffer.getvalue()


def test_rerun_report_replaces_the_old_one_even_with_a_smaller_id():
    # Так и было в запуске кейса: у перемеренного бенчмарка номер артефакта меньше, чем у старого.
    artifacts = [
        {"id": 16214429461, "name": "evidence-bench", "created_at": "2026-12-08T20:58:09Z", "expired": False},
        {"id": 16214018455, "name": "evidence-bench", "created_at": "2026-12-08T21:03:58Z", "expired": False},
        {"id": 16214948135, "name": "evidence-tests", "created_at": "2026-12-08T20:57:31Z", "expired": False},
        {"id": 16219999999, "name": "evidence-tests", "created_at": "2026-12-08T21:09:00Z", "expired": True},
        {"id": 16213504074, "name": "release-passport", "created_at": "2026-12-08T21:06:03Z", "expired": False},
    ]
    chosen = {item["name"]: item["id"] for item in github.latest_artifacts(artifacts)}
    assert chosen == {"evidence-bench": 16214018455, "evidence-tests": 16214948135}
    assert github.latest_artifacts(list(reversed(artifacts))) == github.latest_artifacts(artifacts)


def test_evidence_command_downloads_only_the_latest_report(api, tmp_path, monkeypatch, capsys):
    listing = {"artifacts": [
        {"id": 2, "name": "evidence-bench", "created_at": "2026-12-08T20:58:09Z"},
        {"id": 1, "name": "evidence-bench", "created_at": "2026-12-08T21:03:58Z"},
        {"id": 3, "name": "evidence-redteam", "created_at": "2026-12-08T21:00:00Z"},
    ]}
    archives = {1: _zip({"bench/bench.json": "свежий"}), 2: _zip({"bench/bench.json": "старый"}),
                3: _zip({"redteam/redteam.json": "атаки"})}
    asked = []

    def fake_download(path):
        asked.append(path)
        return archives[int(path.split("/")[-2])]

    monkeypatch.setattr(github, "_request", lambda method, path, body=None: listing)
    monkeypatch.setattr(github, "_download", fake_download)
    out = tmp_path / "evidence"

    assert github.main(["evidence", "--run", "77", "--out", str(out)]) == 0
    assert (out / "bench" / "bench.json").read_text(encoding="utf-8") == "свежий"
    assert (out / "redteam" / "redteam.json").is_file()
    assert asked == ["/repos/acme/shop-agent/actions/artifacts/1/zip", "/repos/acme/shop-agent/actions/artifacts/3/zip"]

    asked.clear()
    only = tmp_path / "only"
    assert github.main(["evidence", "--run", "77", "--name", "evidence-redteam", "--out", str(only)]) == 0
    assert asked == ["/repos/acme/shop-agent/actions/artifacts/3/zip"] and not (only / "bench").exists()

    monkeypatch.setattr(github, "_request", lambda method, path, body=None: {"artifacts": []})
    assert github.main(["evidence", "--run", "78", "--out", str(tmp_path / "none")]) == 0
    assert "отчётов нет" in capsys.readouterr().out


def test_archive_cannot_write_outside_the_evidence_folder(tmp_path):
    out = tmp_path / "evidence"
    out.mkdir()
    with pytest.raises(SystemExit, match="за пределы"):
        github.unpack(_zip({"../release-checklist.yml": "checks: []"}), out)
    assert not (tmp_path / "release-checklist.yml").exists()
