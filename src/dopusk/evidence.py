"""Штамп доказательства: к какому коммиту относится отчёт и не меняли ли его после.

Штамп лежит рядом с отчётом в файле `<отчёт>.stamp.json`. Его пишет тот,
кто произвёл отчёт (job в CI), командой `dopusk stamp`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

STAMP_SUFFIX = ".stamp.json"


class EvidenceError(ValueError):
    """Доказательство есть, но использовать его нельзя. Пункт остаётся открытым."""


@dataclass(frozen=True)
class Stamp:
    commit: str
    sha256: str
    source: str = ""
    produced_at: str = ""


def normalize_commit(value: object) -> str:
    return str(value or "").strip().lower()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stamp_path(path: Path) -> Path:
    return path.with_name(path.name + STAMP_SUFFIX)


def write_stamp(path: str | Path, commit: str, source: str = "", now: datetime | None = None) -> Path:
    path = Path(path)
    commit = normalize_commit(commit)
    if not commit:
        raise EvidenceError("штамп без коммита не имеет смысла")
    if not path.is_file():
        raise EvidenceError(f"нет файла для штампа: {path}")
    moment = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    stamp = Stamp(commit=commit, sha256=file_sha256(path), source=source.strip(), produced_at=moment)
    target = stamp_path(path)
    target.write_text(json.dumps(asdict(stamp), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def read_stamp(path: Path) -> Stamp | None:
    """Вернёт None, если штампа нет. Битый штамп — ошибка, а не «штампа нет»."""
    target = stamp_path(path)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"штамп не читается: {exc}") from exc
    if not isinstance(raw, dict):
        raise EvidenceError("штамп должен быть JSON-объектом")
    commit = normalize_commit(raw.get("commit"))
    sha256 = str(raw.get("sha256") or "").strip().lower()
    if not commit or not sha256:
        raise EvidenceError("в штампе нет коммита или контрольной суммы")
    return Stamp(
        commit=commit,
        sha256=sha256,
        source=str(raw.get("source") or "").strip(),
        produced_at=str(raw.get("produced_at") or "").strip(),
    )
