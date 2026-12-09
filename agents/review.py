"""Агент-ревьюер: читает изменения pull request и требования, пишет комментарий.

    python -m agents.review --base origin/main --out review.md

В CI ревьюер запускается из защищённой ветки и смотрит на чужую рабочую копию (--repo):
версия не выбирает, кто и как будет её ревьюить.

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

import yaml

from demo.agent.llm import OpenAICompatModel, make_model
from dopusk.specs import load_specs

ROOT = Path(__file__).resolve().parent.parent
# Что ревьюим. По умолчанию — репозиторий, в котором лежит сам ревьюер.
REPO = ROOT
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
# Повторный круг у людей — это взгляд на правки, а не новое ревью всего pull request.
# Иначе модель каждый раз находит пять новых придирок к старому коду, и цикл не сходится.
INCREMENT = (
    "Ниже не весь pull request, а только правки, сделанные после прошлого ревью. Код, который с тех пор "
    "не менялся, ты уже смотрел: к нему не возвращайся. Замечание — это либо ответ «fixed», которого в правках нет, "
    "либо новая ошибка, которую внесли сами правки. Разделы «Что изменилось» и «Требования» не пиши. "
    "Вместо них раздел **Проверка ответов**: по строке на каждый ответ этого круга — подтверждаю по правкам, "
    "не вижу правки или «оставлено, решает владелец»."
)
THIS_ROUND = "Ответы этого круга. Их и проверяй:"
# Правка первого круга сделана до версии, которую ревьюер уже смотрел, и в правках после неё её нет.
# Без этой пометки модель пишет «не вижу правки» про каждую старую правку и возвращает версию на доработку.
PAST_ROUNDS = (
    "Ответы прошлых кругов. Ты их уже видел, их правки сделаны раньше показанного diff и в нём не видны. "
    "Не проверяй их, не пиши про них «не вижу правки» и эти замечания не повторяй:"
)


def reviewed_commit(changed: list[str], root: Path | None = None) -> str:
    """Версия, на замечания к которой отвечал разработчик: поле reviewed в его ответах."""
    for name in sorted(changed):
        path = (root or REPO) / name
        if fnmatch.fnmatch(name, "reviews/*.yml") and path.is_file():
            found = re.search(r"(?m)^reviewed:\s*['\"]?([0-9a-fA-F]{7,40})\b", path.read_text(encoding="utf-8"))
            if found:
                return found.group(1)
    return ""


def _answers(text: str) -> list[dict]:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    answers = raw.get("answers") if isinstance(raw, dict) else None
    return [answer for answer in answers or [] if isinstance(answer, dict) and answer.get("remark")]


def _answer_line(answer: dict) -> str:
    commit = f" {answer['commit']}" if answer.get("commit") else ""
    reason = f" Причина: {answer['reason']}" if answer.get("reason") else ""
    return f"- {answer.get('decision', '?')}{commit}: {answer['remark']}.{reason}"


def split_answers(now: str, before: str) -> str:
    """Делит ответы на новые и те, что уже были в файле на прошлой проверенной версии.

    Пустая строка — делить нечего: прошлого файла нет, он не читается или все ответы новые.
    """
    seen = {answer["remark"] for answer in _answers(before)}
    answers = _answers(now)
    past = [answer for answer in answers if answer["remark"] in seen]
    if not past:
        return ""
    fresh = [answer for answer in answers if answer["remark"] not in seen]
    lines = [THIS_ROUND] + ([_answer_line(answer) for answer in fresh] or ["- новых ответов нет"])
    return "\n".join(lines + ["", PAST_ROUNDS] + [_answer_line(answer) for answer in past])


def _at(commit: str, name: str) -> str:
    """Файл, каким он был в той версии. Пусто, если версии или файла в ней нет."""
    shown = subprocess.run(["git", "show", f"{commit}:{name}"], cwd=REPO, capture_output=True, text=True)
    return shown.stdout if shown.returncode == 0 else ""


def developer_answers(changed: list[str], root: Path | None = None, since: str = "") -> str:
    """Ответы разработчика на прошлое ревью, если версия их приносит: reviews/<спецификация>.yml.

    С since ответы прошлых кругов помечены: их правок в показанном diff нет, проверять их по нему нельзя.
    """
    texts = []
    for name in sorted(changed):
        path = (root or REPO) / name
        if fnmatch.fnmatch(name, "reviews/*.yml") and path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            texts.append(f"### {name}\n{(split_answers(text, _at(since, name)) if since else '') or text}")
    return "\n\n".join(texts)


def build_request(diff: str, specs: list[dict], answers: str = "", since: str = "") -> str:
    lines = ["## Требования из specs/"]
    for spec in specs:
        lines.append(f"### {spec['title']}")
        lines += [f"- {criterion['id']}: {criterion['text']}" for criterion in spec["criteria"]]
    if not specs:
        lines.append("Спецификаций нет.")
    if answers:
        # Без этого ревьюер на каждом круге повторяет то, что разработчик уже разобрал, и цикл не сходится.
        lines += ["", "## Ответы разработчика на прошлое ревью", answers, "", SECOND_ROUND]
        if since:
            lines += ["", INCREMENT]
    cut = diff[:DIFF_LIMIT]
    if len(diff) > DIFF_LIMIT:
        cut += "\n… diff обрезан, дальше не показан …"
    title = f"## Diff: только правки после версии {since[:8]}" if answers and since else "## Diff"
    return "\n".join(lines) + f"\n\n{title}\n```diff\n" + cut + "\n```"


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
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout


def increment(since: str, files: list[str]) -> str:
    """Правки после прошлого ревью без самих ответов. Пусто, если той версии в истории нет или правок не было.

    Только по файлам, которые меняет сам pull request: если в ветку подтянули основную,
    её изменения в ревью этой версии не попадают.
    """
    files = [name for name in files if not fnmatch.fnmatch(name, "reviews/*")]
    if not since or not files:
        return ""
    known = subprocess.run(["git", "merge-base", "--is-ancestor", since, "HEAD"], cwd=REPO, capture_output=True)
    if known.returncode != 0:
        return ""
    return _git("diff", "--no-color", f"{since}..HEAD", "--", *files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="с чем сравнивать ветку")
    parser.add_argument("--out", default="review.md")
    parser.add_argument("--commit", default=os.environ.get("DOPUSK_COMMIT", ""))
    parser.add_argument("--repo", default=str(ROOT), help="рабочая копия, которую ревьюим")
    args = parser.parse_args()
    global REPO
    REPO = Path(args.repo).resolve()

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
    since = reviewed_commit(changed) if answers else ""
    fixes = increment(since, changed)
    if fixes.strip():
        diff = fixes
        answers = developer_answers(changed, since=since)
    else:
        since = ""
    request = build_request(diff, load_specs(REPO / "specs"), answers, since)
    answer = model.ask([{"role": "system", "content": system}, {"role": "user", "content": request}])
    commit = args.commit or _git("rev-parse", "HEAD").strip()
    Path(args.out).write_text(render(answer, model.name, commit, gate_files(changed), removed_tests(diff),
                                     second_round=bool(answers)), encoding="utf-8")
    print(f"ревью: готово → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
