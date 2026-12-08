"""GitHub: собрать согласования из pull request и опубликовать паспорт комментарием.

    python -m dopusk.github signoff --evidence evidence
    python -m dopusk.github comment passport.md

Окружение: GITHUB_TOKEN, GITHUB_REPOSITORY, DOPUSK_COMMIT (коммит версии).
Номер PR берётся из --pr или из события, которое запустило workflow.

Эта часть только приносит данные и публикует результат. Статусы она не ставит:
собранные согласования сверяет ядро по списку approvers из чеклиста.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .evidence import normalize_commit, write_stamp
from .render import COMMENT_MARKER

SIGNOFF_RE = re.compile(r"^/signoff\s+([0-9a-fA-F]{7,40})\s*$")
_DECISIVE = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")


def approvals_from(reviews: list[dict[str, Any]], comments: list[dict[str, Any]], head_sha: str) -> list[dict[str, str]]:
    """Согласования из ревью и комментариев PR, от старых к новым.

    Ревью: считается последнее решение каждого человека, и только если это approve.
    GitHub сам записывает, какой коммит человек одобрил.
    Комментарий: строка «/signoff <sha>». Отредактированные комментарии не считаются.
    """
    head_sha = normalize_commit(head_sha)
    found: list[dict[str, str]] = []

    latest: dict[str, dict[str, Any]] = {}
    for review in sorted(reviews, key=lambda item: str(item.get("submitted_at") or "")):
        if review.get("state") in _DECISIVE and _is_person(review.get("user")):
            latest[review["user"]["login"]] = review
    for login, review in latest.items():
        if review["state"] == "APPROVED" and review.get("commit_id"):
            found.append({"by": login, "commit": normalize_commit(review["commit_id"]),
                          "at": str(review.get("submitted_at") or ""), "url": str(review.get("html_url") or ""),
                          "via": "review"})

    for comment in comments:
        if not _is_person(comment.get("user")) or comment.get("created_at") != comment.get("updated_at"):
            continue
        lines = [line.strip() for line in str(comment.get("body") or "").splitlines() if line.strip()]
        match = SIGNOFF_RE.match(lines[0]) if lines else None
        if not match:
            continue
        prefix = match.group(1).lower()
        found.append({"by": comment["user"]["login"], "commit": head_sha if head_sha.startswith(prefix) else prefix,
                      "at": str(comment.get("created_at") or ""), "url": str(comment.get("html_url") or ""),
                      "via": "comment"})

    return sorted(found, key=lambda item: item["at"])


def find_passport_comment(comments: list[dict[str, Any]], marker: str = COMMENT_MARKER) -> int | None:
    """Комментарий бота с меткой. Чужой комментарий с той же меткой не подходит: его не перезаписываем."""
    for comment in comments:
        user = comment.get("user") or {}
        if user.get("type") == "Bot" and marker in str(comment.get("body") or ""):
            return int(comment["id"])
    return None


def _is_person(user: Any) -> bool:
    return isinstance(user, dict) and bool(user.get("login")) and user.get("type") != "Bot"


# --- Запросы к API -----------------------------------------------------------


def _request(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        raise SystemExit("dopusk.github: нет GITHUB_TOKEN")
    url = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/") + path
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "dopusk"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"dopusk.github: {method} {path} → HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}")


def _all_pages(path: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        chunk = _request("GET", f"{path}?per_page=100&page={page}")
        items.extend(chunk)
        if len(chunk) < 100:
            return items
        page += 1


def _repo() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        raise SystemExit("dopusk.github: нет GITHUB_REPOSITORY")
    return repo


def _pr_number(explicit: int | None) -> int | None:
    if explicit:
        return explicit
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not event_path or not Path(event_path).is_file():
        return None
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    number = (event.get("pull_request") or {}).get("number") or (event.get("issue") or {}).get("number")
    return int(number) if number else None


# --- Команды -----------------------------------------------------------------


def cmd_signoff(args: argparse.Namespace) -> int:
    number = _pr_number(args.pr)
    if number is None:
        print("согласования: запуск не связан с pull request, собирать нечего")
        return 0
    repo = _repo()
    head = normalize_commit(os.environ.get("DOPUSK_COMMIT")) or normalize_commit(
        _request("GET", f"/repos/{repo}/pulls/{number}")["head"]["sha"]
    )
    approvals = approvals_from(
        _all_pages(f"/repos/{repo}/pulls/{number}/reviews"),
        _all_pages(f"/repos/{repo}/issues/{number}/comments"),
        head,
    )
    if not approvals:
        print("согласования: в PR пока нет ни approve, ни комментария /signoff")
        return 0
    path = Path(args.evidence) / "signoff" / "signoff.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"approvals": approvals}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    write_stamp(path, head, approvals[-1]["url"] or f"{server}/{repo}/pull/{number}")
    print(f"согласования: найдено {len(approvals)} → {path}")
    return 0


def cmd_comment(args: argparse.Namespace) -> int:
    number = _pr_number(args.pr)
    if number is None:
        print("комментарий: запуск не связан с pull request, публиковать некуда")
        return 0
    repo = _repo()
    body = Path(args.file).read_text(encoding="utf-8")
    if args.marker not in body:
        raise SystemExit(f"dopusk.github: в файле {args.file} нет метки {args.marker}")
    existing = find_passport_comment(_all_pages(f"/repos/{repo}/issues/{number}/comments"), args.marker)
    if existing:
        _request("PATCH", f"/repos/{repo}/issues/comments/{existing}", {"body": body})
        print(f"комментарий: обновлён в PR #{number}")
    else:
        _request("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
        print(f"комментарий: опубликован в PR #{number}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dopusk.github", description="Согласования и паспорт в GitHub")
    commands = parser.add_subparsers(dest="command", required=True)

    signoff = commands.add_parser("signoff", help="собрать согласования из PR в папку доказательств")
    signoff.add_argument("--evidence", default="evidence")
    signoff.add_argument("--pr", type=int)
    signoff.set_defaults(handler=cmd_signoff)

    comment = commands.add_parser("comment", help="опубликовать или обновить паспорт в PR")
    comment.add_argument("file")
    comment.add_argument("--pr", type=int)
    comment.add_argument("--marker", default=COMMENT_MARKER,
                         help="метка, по которой комментарий находят и обновляют; должна быть в файле")
    comment.set_defaults(handler=cmd_comment)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
