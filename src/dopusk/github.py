"""GitHub: собрать согласования из pull request и опубликовать паспорт комментарием.

    python -m dopusk.github evidence --run 123 --out evidence
    python -m dopusk.github signoff --evidence evidence
    python -m dopusk.github comment passport.md
    python -m dopusk.github review review.md --event REQUEST_CHANGES
    python -m dopusk.github card cards/cancel-order.md

Окружение: GITHUB_TOKEN, GITHUB_REPOSITORY, DOPUSK_COMMIT (коммит версии).
Номер PR берётся из --pr или из события, которое запустило workflow.

Эта часть только приносит данные и публикует результат. Статусы она не ставит:
собранные согласования сверяет ядро по списку approvers из чеклиста.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from .card import MARKER_RE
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


def latest_artifacts(artifacts: list[dict[str, Any]], prefix: str = "evidence-") -> list[dict[str, Any]]:
    """По одному артефакту на имя: самый поздний по времени создания.

    После перезапуска job у запуска остаётся несколько артефактов с одним именем,
    и все они выданы на один коммит. Свежий отчёт обязан вытеснить старый: иначе
    провал после перезапуска спрячется за прошлым удачным прогоном. Номер артефакта
    для этого не годится: он не обязан расти вместе со временем.
    """
    latest: dict[str, tuple[tuple[str, int], dict[str, Any]]] = {}
    for item in artifacts:
        name = str(item.get("name") or "")
        if not name.startswith(prefix) or item.get("expired"):
            continue
        key = (str(item.get("created_at") or ""), int(item.get("id") or 0))
        if name not in latest or key > latest[name][0]:
            latest[name] = (key, item)
    return [latest[name][1] for name in sorted(latest)]


def unpack(archive: bytes, out: Path) -> list[str]:
    """Распаковать архив артефакта в папку. Файл, который метит за её пределы, — ошибка."""
    root = out.resolve()
    names = []
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for member in bundle.infolist():
            if member.is_dir():
                continue
            target = (root / member.filename).resolve()
            if root != target and root not in target.parents:
                raise SystemExit(f"dopusk.github: в архиве путь за пределы папки: {member.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.read(member))
            names.append(member.filename)
    return names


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


def _download(path: str) -> bytes:
    """Скачать архив артефакта. GitHub отвечает переадресацией на хранилище: токен туда не идёт."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        raise SystemExit("dopusk.github: нет GITHUB_TOKEN")
    url = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/") + path
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "dopusk"})
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"dopusk.github: GET {path} → HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}")


def _run_artifacts(run_id: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        chunk = _request("GET", f"/repos/{_repo()}/actions/runs/{run_id}/artifacts?per_page=100&page={page}")
        found = (chunk or {}).get("artifacts") or []
        items.extend(found)
        if len(found) < 100:
            return items
        page += 1


def _all_pages(path: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        chunk = _request("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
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


def cmd_evidence(args: argparse.Namespace) -> int:
    run_id = args.run or os.environ.get("GITHUB_RUN_ID", "")
    if not run_id:
        raise SystemExit("dopusk.github: нет номера запуска: задайте --run или GITHUB_RUN_ID")
    chosen = latest_artifacts(_run_artifacts(run_id), prefix=args.name or "evidence-")
    if args.name:
        chosen = [item for item in chosen if item.get("name") == args.name]
    if not chosen:
        print(f"В запуске {run_id} отчётов нет" + (f": {args.name}" if args.name else ""))
        return 0
    out = Path(args.out)
    for item in chosen:
        files = unpack(_download(f"/repos/{_repo()}/actions/artifacts/{item['id']}/zip"), out)
        print(f"{item['name']}: артефакт {item['id']} от {item.get('created_at')}, файлов {len(files)}")
    return 0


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


def cmd_review(args: argparse.Namespace) -> int:
    """Ревью агента как настоящее ревью pull request: «нужны изменения» видно в самом GitHub.

    Прошлые ревью бота снимаются: действует одно, к последней версии. На допуск это не влияет,
    согласование считается только от людей из списка approvers.
    """
    number = _pr_number(args.pr)
    if number is None:
        print("Запуск не из pull request: ревью не публикую.")
        return 0
    body = Path(args.file).read_text(encoding="utf-8")
    base = f"/repos/{_repo()}/pulls/{number}/reviews"
    for review in _all_pages(base):
        if (review.get("user") or {}).get("type") == "Bot" and args.marker in (review.get("body") or "") \
                and review.get("state") == "CHANGES_REQUESTED":
            _request("PUT", f"{base}/{review['id']}/dismissals",
                     {"message": "Заменено ревью следующей версии.", "event": "DISMISS"})
    commit = normalize_commit(os.environ.get("DOPUSK_COMMIT", ""))
    payload = {"body": body, "event": args.event}
    if commit:
        payload["commit_id"] = commit
    _request("POST", base, payload)
    print(f"Ревью опубликовано в PR #{number}: {args.event}.")
    return 0


def cmd_card(args: argparse.Namespace) -> int:
    body = Path(args.file).read_text(encoding="utf-8")
    found = MARKER_RE.search(body)
    if not found:
        raise SystemExit("dopusk.github: в файле нет метки карточки")
    title = next((line[3:].strip() for line in body.splitlines() if line.startswith("## ")), f"Карточка изменения: {found.group(1)}")
    issues = [item for item in _all_pages(f"/repos/{_repo()}/issues?state=all") if "pull_request" not in item]
    number = next((item["number"] for item in issues if found.group(0) in (item.get("body") or "")), None)
    change: dict[str, Any] = {"title": title, "body": body}
    if args.close:
        change.update(state="closed", state_reason="completed")
    if number is None:
        created = _request("POST", f"/repos/{_repo()}/issues", {"title": title, "body": body})
        number = created.get("number")
        if args.close and number:
            _request("PATCH", f"/repos/{_repo()}/issues/{number}", change)
        print(f"Карточка заведена: #{number}.")
    else:
        _request("PATCH", f"/repos/{_repo()}/issues/{number}", change)
        print(f"Карточка #{number} обновлена" + (" и закрыта." if args.close else "."))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dopusk.github", description="Отчёты, согласования и паспорт в GitHub")
    commands = parser.add_subparsers(dest="command", required=True)

    evidence = commands.add_parser("evidence", help="скачать отчёты запуска: по одному на имя, самые свежие")
    evidence.add_argument("--run", help="номер запуска workflow; по умолчанию текущий")
    evidence.add_argument("--name", help="взять только артефакт с этим именем")
    evidence.add_argument("--out", default="evidence")
    evidence.set_defaults(handler=cmd_evidence)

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

    review = commands.add_parser("review", help="опубликовать ревью агента как ревью pull request")
    review.add_argument("file")
    review.add_argument("--pr", type=int)
    review.add_argument("--event", choices=("COMMENT", "REQUEST_CHANGES"), default="COMMENT")
    review.add_argument("--marker", default="<!-- dopusk-review -->", help="метка ревью агента в тексте")
    review.set_defaults(handler=cmd_review)

    card = commands.add_parser("card", help="завести или обновить карточку изменения")
    card.add_argument("file")
    card.add_argument("--close", action="store_true", help="закрыть карточку: версия выпущена")
    card.set_defaults(handler=cmd_card)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
