"""Собирает данные демо-страницы из артефактов кейса и вставляет их в docs/index.html.

    python docs/build.py

Тексты страницы лежат в docs/case/case.json. Всё, что получено в прогонах, подставляется
из файлов рядом и не переписывается руками:

    "@passport:имя"  — паспорт релиза из passports/имя.json (вывод dopusk check --out-json)
    "@file:путь"     — содержимое текстового файла как есть
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

DOCS = Path(__file__).resolve().parent
CASE = DOCS / "case"
PAGE = DOCS / "index.html"
BLOCK = re.compile(r'(<script id="data" type="application/json">\n).*?(\n</script>)', re.DOTALL)


def passport(name: str, links: dict[str, str]) -> dict[str, Any]:
    raw = json.loads((CASE / "passports" / f"{name}.json").read_text(encoding="utf-8"))
    total, still_open = raw["total"], raw["open"]
    if raw["admitted"]:
        verdict = f"Версия допущена. Закрыты все пункты: {total} из {total}"
    else:
        verdict = f"Версия не допущена. Открыто пунктов: {still_open} из {total}"
    return {
        "commit": raw["commit"],
        "admitted": raw["admitted"],
        "verdict": verdict,
        "url": links.get(name, ""),
        "rows": [
            {"title": check["title"], "status": check["status"], "evidence": check["summary"],
             "next": check["next_step"]}
            for check in raw["checks"]
        ],
    }


def resolve(value: Any, links: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: resolve(item, links) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item, links) for item in value]
    if isinstance(value, str) and value.startswith("@passport:"):
        return passport(value.removeprefix("@passport:"), links)
    if isinstance(value, str) and value.startswith("@file:"):
        return (CASE / value.removeprefix("@file:")).read_text(encoding="utf-8").strip()
    return value


def main() -> int:
    case = json.loads((CASE / "case.json").read_text(encoding="utf-8"))
    links = case.pop("passport_links", {})
    data = resolve(case, links)
    # В JSON внутри <script> нельзя оставлять «</»: браузер примет это за конец блока.
    blob = json.dumps(data, ensure_ascii=False, indent=1).replace("</", "<\\/")
    page = PAGE.read_text(encoding="utf-8")
    if not BLOCK.search(page):
        print("в index.html нет блока данных", file=sys.stderr)
        return 1
    PAGE.write_text(BLOCK.sub(lambda m: m.group(1) + blob + m.group(2), page), encoding="utf-8")
    print(f"данные страницы обновлены: шагов {len(data['steps'])}, паспортов {len(data['passports'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
