"""Командная строка.

Коды выхода `dopusk check`: 0 — версия допущена, 1 — не допущена,
2 — сверку провести нельзя (сломан чеклист, не указан коммит).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .checklist import ChecklistError, load_checklist
from .engine import build_passport, load_waivers
from .evidence import EvidenceError, write_stamp
from .render import to_json, to_markdown, to_text
from .specs import load_specs

EXIT_ADMITTED, EXIT_NOT_ADMITTED, EXIT_ERROR = 0, 1, 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dopusk", description="Сверка чеклиста релиза с доказательствами")
    parser.add_argument("--version", action="version", version=f"dopusk {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="сверить чеклист и вывести паспорт релиза")
    check.add_argument("--checklist", default="release-checklist.yml", help="файл чеклиста")
    check.add_argument("--evidence", default="evidence", help="папка с отчётами и штампами")
    check.add_argument("--commit", help="коммит версии; по умолчанию DOPUSK_COMMIT или git HEAD")
    check.add_argument("--release", default="", help="номер версии для заголовка паспорта, например 1.4.2")
    check.add_argument("--root", help="корень репозитория для путей вроде baseline; по умолчанию папка чеклиста")
    check.add_argument("--waivers", help="файл ручных принятий")
    check.add_argument("--format", choices=("text", "md", "json"), default="text", help="что печатать в консоль")
    check.add_argument("--out-md", help="сохранить паспорт в Markdown")
    check.add_argument("--out-json", help="сохранить паспорт в JSON")
    check.add_argument("--now", help="момент сверки в ISO 8601; нужен для воспроизводимых тестов")
    check.set_defaults(handler=_cmd_check)

    stamp = commands.add_parser("stamp", help="привязать отчёт к коммиту")
    stamp.add_argument("files", nargs="+", help="файлы отчётов")
    stamp.add_argument("--commit", help="коммит, на котором получен отчёт; по умолчанию DOPUSK_COMMIT или git HEAD")
    stamp.add_argument("--source", default="", help="ссылка на источник: job, документ, комментарий")
    stamp.add_argument("--skip-missing", action="store_true", help="не считать ошибкой, если отчёта нет")
    stamp.set_defaults(handler=_cmd_stamp)

    specs = commands.add_parser("specs", help="проверить спецификации требований и показать критерии")
    specs.add_argument("--dir", default="specs", help="папка со спецификациями")
    specs.set_defaults(handler=_cmd_specs)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ChecklistError, EvidenceError) as exc:
        print(f"dopusk: сверка невозможна: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _cmd_check(args: argparse.Namespace) -> int:
    checklist = load_checklist(args.checklist)
    now = _parse_now(args.now)
    passport = build_passport(
        checklist,
        args.evidence,
        _resolve_commit(args.commit),
        root=args.root,
        version=args.release,
        waivers=load_waivers(args.waivers) if args.waivers else None,
        now=now,
    )
    if args.out_md:
        _write(args.out_md, to_markdown(passport))
    if args.out_json:
        _write(args.out_json, to_json(passport))
    printer = {"text": to_text, "md": to_markdown, "json": to_json}[args.format]
    sys.stdout.write(printer(passport))
    return EXIT_ADMITTED if passport.admitted else EXIT_NOT_ADMITTED


def _cmd_stamp(args: argparse.Namespace) -> int:
    commit = _resolve_commit(args.commit)
    for name in args.files:
        if args.skip_missing and not Path(name).is_file():
            print(f"{name}: отчёта нет, штамп не ставлю")
            continue
        target = write_stamp(name, commit, args.source)
        print(f"{target}: коммит {commit[:8]}")
    return 0


def _cmd_specs(args: argparse.Namespace) -> int:
    specs = load_specs(args.dir)  # спецификация с ошибкой — это EvidenceError и код выхода 2
    if not specs:
        print(f"в папке {args.dir} спецификаций нет")
        return 0
    for spec in specs:
        print(f"{spec['id']}: {spec['title']}")
        for criterion in spec["criteria"]:
            print(f"  {criterion['id']}  {criterion['text']}  (сценариев: {len(criterion['scenarios'])})")
    total = sum(len(spec["criteria"]) for spec in specs)
    print(f"\nСпецификаций: {len(specs)}, критериев: {total}. Ошибок нет.")
    return 0


def _resolve_commit(explicit: str | None) -> str:
    commit = (explicit or os.environ.get("DOPUSK_COMMIT") or "").strip()
    if commit:
        return commit
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ChecklistError("не указан коммит: передайте --commit или задайте DOPUSK_COMMIT") from exc
    return done.stdout.strip()


def _parse_now(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ChecklistError(f"--now: не дата в ISO 8601: {value}") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _write(name: str, content: str) -> None:
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
