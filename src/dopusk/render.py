"""Паспорт релиза в виде Markdown (для комментария в PR), текста и JSON."""

from __future__ import annotations

import json
import re

from . import __version__
from .model import Passport, Status

# Метка, по которой комментарий с паспортом находят и обновляют, а не плодят новые.
COMMENT_MARKER = "<!-- dopusk-passport -->"

_ICONS = {
    Status.PASSED: "✅",
    Status.FAILED: "❌",
    Status.NO_RESULT: "⬜",
    Status.STALE: "🕓",
    Status.WAIVED: "✋",
}


def verdict_line(passport: Passport) -> str:
    total, open_count = len(passport.results), len(passport.open_results)
    if passport.admitted:
        return f"Вердикт: допущен. Закрыты все пункты: {total} из {total}."
    return f"Вердикт: не допущен. Открыто пунктов: {open_count} из {total}."


def to_json(passport: Passport) -> str:
    return json.dumps(passport.to_dict(), ensure_ascii=False, indent=2) + "\n"


def to_markdown(passport: Passport) -> str:
    verdict, _, rest = verdict_line(passport).partition(". ")
    lines = [
        COMMENT_MARKER,
        f"## Паспорт релиза: {_cell(passport.service)}, {_version(passport)}",
        "",
        f"**{verdict}.** {rest}",
        "",
        *_notes_block(passport),
        "| Проверка | Статус | Доказательство | Владелец | Что дальше |",
        "|---|---|---|---|---|",
    ]
    for item in passport.results:
        evidence = _cell(item.summary)
        if item.source.startswith(("http://", "https://")):
            evidence += f" · [источник]({item.source})"
        elif item.source:
            evidence += f" · {_cell(item.source)}"
        lines.append(
            f"| {_cell(item.title)} | {_ICONS[item.status]} {item.status.label} | {evidence} "
            f"| {_cell(item.owner)} | {_cell(item.next_step) or '—'} |"
        )
    lines += [
        "",
        f"<sub>Коммит `{passport.commit}` · чеклист `{passport.checklist_path or '—'}` · "
        f"сформировано {passport.generated_at} · dopusk {__version__}. "
        "Статусы поставлены по правилам чеклиста, без участия модели.</sub>",
        "",
    ]
    return "\n".join(lines)


def _notes_block(passport: Passport) -> list[str]:
    if not passport.notes:
        return []
    if passport.rules_changed:
        return ["> ⚠️ **Версия меняет правила собственной проверки.**", *(f"> - {_cell(note)}" for note in passport.notes), ""]
    # Новая спецификация, новые атаки, правка workflow — это не подмена правил, но владельцу стоит на них посмотреть.
    return [*(f"> 👀 {_cell(note)}" for note in passport.notes), ""]


def to_text(passport: Passport) -> str:
    lines = [f"Паспорт релиза: {passport.service}, {_version(passport)}", verdict_line(passport), ""]
    if passport.notes:
        head = ["Версия меняет правила собственной проверки:"] if passport.rules_changed else []
        lines += [*head, *(f"  ! {note}" for note in passport.notes), ""]
    for item in passport.results:
        lines.append(f"{_ICONS[item.status]} {item.title} — {item.status.label}")
        lines.append(f"    Доказательство: {item.summary}")
        if item.source:
            lines.append(f"    Источник: {item.source}")
        if not item.closed:
            lines.append(f"    Владелец: {item.owner}")
            lines.append(f"    Что дальше: {item.next_step}")
    lines.append("")
    return "\n".join(lines)


def _version(passport: Passport) -> str:
    short = passport.commit[:8]
    return f"версия {passport.version} ({short})" if passport.version else f"коммит {short}"


def _cell(text: str) -> str:
    """Текст для ячейки таблицы: без переносов и вертикальных черт.

    Упоминания вида @name оборачиваются в код, чтобы GitHub никого не уведомлял.
    """
    text = " ".join(str(text).split()).replace("|", "\\|")
    return re.sub(r"(?<![\w`])@([\w-]+)", r"`@\1`", text)
