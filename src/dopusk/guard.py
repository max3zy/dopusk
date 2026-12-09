"""Правила проверки нельзя менять в той же версии, которую по ним проверяют.

Агент, которому нужно пройти гейт, может поднять порог в чеклисте, переписать эталон
или удалить неудобный критерий. Поэтому в CI закреплённые файлы берутся из защищённой
ветки, а паспорт показывает, что версия пыталась в них изменить.
"""

from __future__ import annotations

import shutil
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Iterable

from .checklist import load_checklist
from .model import Passport

CHECKLIST_NAME = "release-checklist.yml"
PROPOSED = ".dopusk/proposed-checklist.yml"


def matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch(path, pattern) for pattern in patterns)


def pin(trusted: str | Path, target: str | Path, label: str = "", checklist_name: str = CHECKLIST_NAME) -> dict[str, Any]:
    """Положить закреплённые файлы из защищённой ветки поверх проверяемой версии.

    Что закреплено, решает чеклист защищённой ветки, а не версии. Новые файлы версии
    остаются: новая спецификация или эталон для новой модели — не подмена правил.
    Чеклист версии сохраняется рядом: по нему ничего не решается, но видно, что он изменил бы.
    """
    trusted, target = Path(trusted).resolve(), Path(target).resolve()
    patterns = (checklist_name, *load_checklist(trusted / checklist_name).pinned)
    replaced: list[str] = []
    proposed = ""
    for source in sorted(trusted.rglob("*")):
        relative = source.relative_to(trusted).as_posix()
        if not source.is_file() or relative.startswith(".git/") or not matches(relative, patterns):
            continue
        dest = target / relative
        if dest.is_file() and dest.read_bytes() == source.read_bytes():
            continue
        replaced.append(relative)
        if relative == checklist_name and dest.is_file():
            keep = target / PROPOSED
            keep.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dest, keep)
            proposed = PROPOSED
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    return {"label": label, "replaced": replaced, "proposed_checklist": proposed}


def checklist_shift(actual: Passport, proposed: Passport) -> list[str]:
    """Чем исход по чеклисту версии отличался бы от исхода по действующему."""
    notes = []
    would = {item.id: item for item in proposed.results}
    for item in actual.results:
        other = would.get(item.id)
        if other is None:
            notes.append(f"В чеклисте этой версии нет пункта «{item.title}». По действующему чеклисту он "
                         f"«{item.status.label.lower()}».")
        elif other.status != item.status:
            notes.append(f"С чеклистом из этой версии пункт «{item.title}» был бы «{other.status.label.lower()}». "
                         f"По действующему чеклисту он «{item.status.label.lower()}».")
    known = {item.id for item in actual.results}
    for item in proposed.results:
        if item.id not in known:
            notes.append(f"Чеклист этой версии добавляет пункт «{item.title}». Он начнёт действовать после вливания.")
    return notes


def replaced_note(rules: dict[str, Any]) -> str:
    replaced = [str(name) for name in rules.get("replaced") or []]
    if not replaced:
        return ""
    where = f"из ветки {rules['label']}" if rules.get("label") else "из защищённой ветки"
    return (f"Версия меняет закреплённые правила: {_names(replaced)}. Сверка идёт по файлам {where}; "
            "изменение начнёт действовать только после вливания.")


def watched_note(changed: Iterable[str], watched: Iterable[str], skip: Iterable[str] = ()) -> str:
    skip = set(skip)
    hits = sorted({name for name in changed if name not in skip and matches(name, watched)})
    if not hits:
        return ""
    return f"Версия меняет файлы, от которых зависят проверки: {_names(hits)}. Посмотрите их до согласования."


def _names(names: list[str], limit: int = 8) -> str:
    shown = ", ".join(f"`{name.replace('`', '')}`" for name in names[:limit])
    return shown if len(names) <= limit else f"{shown} и ещё {len(names) - limit}"
