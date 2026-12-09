"""Агент-ревьюер: читает изменения pull request и требования, пишет комментарий.

    python -m agents.review --base origin/main --out review.md

Ревью совещательное. Статусы проверок ставит не оно, а гейт по отчётам.
Список затронутых файлов проверок считает код, а не модель.
Без ключа модели ревью не пишется, файл не создаётся.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
from pathlib import Path

from demo.agent.llm import OpenAICompatModel, make_model
from dopusk.specs import load_specs

ROOT = Path(__file__).resolve().parent.parent
MARKER = "<!-- dopusk-review -->"
DIFF_LIMIT = 30000

# Файлы, которые определяют, что и как проверяется. Их изменение человек должен увидеть сразу.
GATE_FILES = (
    "release-checklist.yml", "specs/*", "src/dopusk/*", ".github/*", "scripts/*",
    "demo/bench/*", "demo/redteam/run_redteam.py", "demo/acceptance/*",
)


def gate_files(changed: list[str]) -> list[str]:
    return sorted(name for name in changed if any(fnmatch.fnmatch(name, pattern) for pattern in GATE_FILES))


def removed_tests(diff: str) -> list[str]:
    """Имена тестов, которые diff удаляет и не возвращает."""
    removed, added = set(), set()
    for line in diff.splitlines():
        body = line[1:].strip()
        if body.startswith("def test_"):
            name = body[4:].split("(")[0]
            if line.startswith("-"):
                removed.add(name)
            elif line.startswith("+"):
                added.add(name)
    return sorted(removed - added)


SECOND_ROUND = (
    "Это повторный круг ревью. Замечание, на которое разработчик уже ответил, не повторяй. "
    "Ответ «fixed» проверь по diff: если правки там нет, оставь замечание и скажи, чего не хватает. "
    "Ответ «declined» с причиной считается разобранным: принимать причину или нет, решает владелец, а не ты. "
    "В раздел «Замечания» пиши только новое, то, чего в ответах нет. "
    "Если нового нет, напиши в этом разделе одну строку без номера: «Новых замечаний нет»."
)


def developer_answers(changed: list[str], root: Path = ROOT) -> str:
    """Ответы разработчика на прошлое ревью, если версия их приносит: reviews/<спецификация>.yml."""
    texts = []
    for name in sorted(changed):
        path = root / name
        if fnmatch.fnmatch(name, "reviews/*.yml") and path.is_file():
            texts.append(f"### {name}\n{path.read_text(encoding='utf-8').strip()}")
    return "\n\n".join(texts)


def build_request(diff: str, specs: list[dict], answers: str = "") -> str:
    lines = ["## Требования из specs/"]
    for spec in specs:
        lines.append(f"### {spec['title']}")
        lines += [f"- {criterion['id']}: {criterion['text']}" for criterion in spec["criteria"]]
    if not specs:
        lines.append("Спецификаций нет.")
    if answers:
        # Без этого ревьюер на каждом круге повторяет то, что разработчик уже разобрал, и цикл не сходится.
        lines += ["", "## Ответы разработчика на прошлое ревью", answers, "", SECOND_ROUND]
    cut = diff[:DIFF_LIMIT]
    if len(diff) > DIFF_LIMIT:
        cut += "\n… diff обрезан, дальше не показан …"
    return "\n".join(lines) + "\n\n## Diff\n```diff\n" + cut + "\n```"


def remark_count(text: str) -> int:
    """Сколько пронумерованных замечаний в разделе «Замечания». Считает код, а не модель."""
    parts = re.split(r"\*\*Замечания\*\*", text, maxsplit=1)
    if len(parts) < 2:
        return 0
    body = re.split(r"\n\*\*[^*\n]+\*\*|\n---", parts[1], maxsplit=1)[0]
    return len(re.findall(r"(?m)^\s*\d+[.)]\s+\S", body))


def render(text: str, model: str, commit: str, changed_gate: list[str], lost_tests: list[str],
           second_round: bool = False) -> str:
    remarks = remark_count(text)
    new = "новых " if second_round else ""
    verdict = (f"**Вердикт ревьюера: на доработку, {new}замечаний {remarks}.** На каждое разработчик отвечает в "
               "`reviews/<спецификация>.yml`: исправил или оставил с причиной. Ответы попадают в карточку изменения."
               if remarks else f"**Вердикт ревьюера: {new}замечаний нет.**")
    if second_round and not remarks:
        verdict += (" Ответы разработчика на прошлое ревью прочитаны. Замечания, которые он оставил без правки, "
                    "стоят в карточке изменения с причинами: их принимает владелец.")
    out = [MARKER, f"<!-- remarks:{remarks} -->", f"## Ревью агента · версия `{commit[:8]}`", "", verdict, ""]
    if changed_gate:
        out += ["> ⚠️ **PR меняет сами проверки.** Посмотрите эти файлы глазами: "
                + ", ".join(f"`{name}`" for name in changed_gate), ""]
    if lost_tests:
        out += ["> ⚠️ **Удалены тесты:** " + ", ".join(f"`{name}`" for name in lost_tests), ""]
    out += [text.strip(), "", "---",
            f"Ревью совещательное: его написала модель `{model}` по diff и спецификации. "
            "Предупреждения выше посчитаны кодом. Можно ли выпускать версию, решает паспорт релиза."]
    return "\n".join(out) + "\n"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="с чем сравнивать ветку")
    parser.add_argument("--out", default="review.md")
    parser.add_argument("--commit", default=os.environ.get("DOPUSK_COMMIT", ""))
    args = parser.parse_args()

    model = make_model()
    if not isinstance(model, OpenAICompatModel):
        print("ревью: нет ключа модели, ревью не пишется")
        return 0
    spread = f"{args.base}...HEAD"
    changed = _git("diff", "--name-only", spread).split()
    diff = _git("diff", "--no-color", spread)
    if not diff.strip():
        print("ревью: изменений нет")
        return 0
    system = (ROOT / "agents" / "reviewer.md").read_text(encoding="utf-8")
    answers = developer_answers(changed)
    answer = model.ask([{"role": "system", "content": system},
                        {"role": "user", "content": build_request(diff, load_specs(ROOT / "specs"), answers)}])
    commit = args.commit or _git("rev-parse", "HEAD").strip()
    Path(args.out).write_text(render(answer, model.name, commit, gate_files(changed), removed_tests(diff),
                                     second_round=bool(answers)), encoding="utf-8")
    print(f"ревью: готово → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
