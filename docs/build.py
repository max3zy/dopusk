"""Собирает данные демо-страницы из артефактов кейса и вставляет их в docs/index.html.

    python docs/build.py

Тексты страницы лежат в docs/case/case.json. Всё, что получено в прогонах, подставляется
из файлов рядом и не переписывается руками:

    "@passport:имя"  — паспорт релиза из passports/имя.json (вывод dopusk check --out-json)
    "@file:путь"     — содержимое текстового файла как есть

Два блока собираются кодом:

    "dialogs"  — пары «один запрос клиента, два ответа бота» из двух отчётов приёмки
    "card"     — карточка изменения в нескольких состояниях: её рисует тот же dopusk.card,
                 что и в CI, по спецификации, паспортам и ответам разработчика на ревью
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

DOCS = Path(__file__).resolve().parent
ROOT = DOCS.parent
CASE = DOCS / "case"
sys.path.insert(0, str(ROOT / "src"))

from dopusk.card import load_review, render_card  # noqa: E402
from dopusk.specs import load_spec  # noqa: E402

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
        "notes": raw.get("rule_notes", []),
        # В паспортах до появления этого поля заметки писались только о подмене правил.
        "rulesChanged": raw.get("rules_changed", bool(raw.get("rule_notes"))),
        "rows": [
            {"title": check["title"], "status": check["status"], "evidence": check["summary"],
             "next": check["next_step"]}
            for check in raw["checks"]
        ],
    }


def _load(name: str) -> dict[str, Any]:
    return json.loads((CASE / name).read_text(encoding="utf-8"))


def dialogs(config: dict[str, Any]) -> dict[str, Any]:
    """Пары ответов на одно и то же сообщение клиента. Тексты берутся из отчётов приёмки как есть."""
    spec = load_spec(ROOT / config["spec"])
    criteria = {criterion["id"]: criterion["text"] for criterion in spec["criteria"]}
    sides = {}
    for side in ("plain", "gated"):
        report = _load(config[side]["file"])
        sides[side] = {"commit": report["commit"], "model": report["model"],
                       "by_message": {item["message"]: item for item in report["dialogs"]}}
    pairs = []
    for pick in config["pick"]:
        pair = {"tab": pick["tab"], "context": pick["context"], "message": pick["message"]}
        for side in ("plain", "gated"):
            found = sides[side]["by_message"].get(pick["message"])
            if found is None:
                raise SystemExit(f"диалога нет в отчёте {config[side]['file']}: {pick['message']}")
            pair["customer"] = found["customer"]
            pair["criterion"] = found["criterion"]
            pair["criterion_text"] = criteria[found["criterion"]]
            pair[side] = {"calls": found["calls"], "answer": found["answer"], "passed": found["passed"],
                          "why": found["why"]}
        pairs.append(pair)
    total = len(sides["plain"]["by_message"])
    return {
        "pairs": pairs,
        "total": total,
        "note": config["note"],
        "plain": {"title": config["plain"]["title"], "sub": config["plain"]["sub"], "run": config["plain"]["run"],
                  "commit": sides["plain"]["commit"]},
        "gated": {"title": config["gated"]["title"], "sub": config["gated"]["sub"], "run": config["gated"]["run"],
                  "commit": sides["gated"]["commit"]},
    }


def card(config: dict[str, Any]) -> dict[str, Any]:
    """Карточка изменения в нескольких состояниях. Рисует dopusk.card, руками текст не правится."""
    spec = load_spec(ROOT / config["spec"])
    states = []
    for state in config["states"]:
        passport_raw = None
        if state.get("passport"):
            passport_raw = json.loads((CASE / "passports" / f"{state['passport']}.json").read_text(encoding="utf-8"))
        acceptance = _load(state["acceptance"]) if state.get("acceptance") else None
        review = load_review(ROOT / state["reviews"]) if state.get("reviews") else None
        text = render_card(spec, passport_raw, acceptance, review,
                           pr_url=state.get("pr", ""), release_url=state.get("release", ""))
        # Служебная метка нужна только коду, который ищет карточку среди issue.
        text = "\n".join(line for line in text.splitlines() if not line.startswith("<!--")).strip()
        states.append({"label": state["label"], "who": state["who"], "text": text})
    return {"states": states, "issue": config.get("issue", ""), "lead": config.get("lead", ""),
            "points": config.get("points", []), "note": config.get("note", ""),
            "start": config.get("start", len(states) - 1)}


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
    dialogs_config, card_config = case.pop("dialogs", None), case.pop("card", None)
    data = resolve(case, links)
    if dialogs_config:
        data["dialogs"] = dialogs(dialogs_config)
    if card_config:
        data["card"] = card(card_config)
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
