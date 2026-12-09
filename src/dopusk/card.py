"""Карточка изменения: один объект от идеи до релиза.

Карточку заводит аналитик, когда владелец принял спецификацию. Дальше её ведёт код:
галочки критериев ставятся по отчёту приёмки, строки проверок — по паспорту версии,
раздел о ревью — по ответам разработчика. Вручную в ней ничего не отмечают.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .evidence import EvidenceError, normalize_commit

MARKER_RE = re.compile(r"<!-- dopusk-card:([\w.-]+) -->")
DECISIONS = {"fixed": "исправлено", "declined": "оставлено"}
_ICONS = {"passed": "✅", "failed": "❌", "no_result": "⬜", "stale": "🕓", "waived": "✋"}


def marker(spec_id: str) -> str:
    return f"<!-- dopusk-card:{spec_id} -->"


def load_review(path: str | Path) -> dict[str, Any] | None:
    """Ответы разработчика на замечания ревьюера. Файла нет — ревью ещё не разбирали."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise EvidenceError(f"ответы на ревью {path.name} не читаются: {exc}") from exc
    answers = raw.get("answers") if isinstance(raw, dict) else None
    if not isinstance(answers, list) or not answers:
        raise EvidenceError(f"ответы на ревью {path.name}: нужен непустой список answers")
    for index, answer in enumerate(answers, start=1):
        where = f"ответы на ревью {path.name}: answers[{index}]"
        if not isinstance(answer, dict) or not _text(answer.get("remark")):
            raise EvidenceError(f"{where}: нужно замечание remark")
        if answer.get("decision") not in DECISIONS:
            raise EvidenceError(f"{where}: decision должен быть одним из: {', '.join(DECISIONS)}")
        if answer["decision"] == "declined" and not _text(answer.get("reason")):
            # Отклонить замечание молча нельзя: причину читает владелец перед согласованием.
            raise EvidenceError(f"{where}: оставленное замечание должно иметь причину reason")
    return raw


def render_card(
    spec: dict[str, Any],
    passport: dict[str, Any] | None = None,
    acceptance: dict[str, Any] | None = None,
    review: dict[str, Any] | None = None,
    *,
    pr_url: str = "",
    release_url: str = "",
) -> str:
    commit = normalize_commit((passport or {}).get("commit", ""))
    lines = [marker(spec["id"]), f"## Карточка изменения: {_line(spec['title'])}", "", _state(passport, commit, pr_url, release_url), ""]

    lines += ["### Что решил владелец", ""]
    if _text(spec.get("summary")):
        lines += [_line(spec["summary"]), ""]
    if _text(spec.get("source")):
        lines += [f"Источник: {_line(spec['source'])}", ""]

    # Отчёт приёмки засчитывается, только если получен на той же версии, что и паспорт.
    fresh = bool(acceptance) and bool(commit) and normalize_commit(acceptance.get("commit", "")) == commit
    runs = {item.get("id"): item for item in (acceptance or {}).get("criteria", [])} if fresh else {}
    criteria = spec["criteria"]
    done = sum(1 for criterion in criteria if runs.get(criterion["id"], {}).get("passed") is True)
    lines += [f"### Критерии приёмки: выполнено {done} из {len(criteria)}", ""]
    for criterion in criteria:
        lines.append(_criterion(criterion, runs.get(criterion["id"])))
    lines.append("")

    if passport:
        checks = passport.get("checks", [])
        closed = sum(1 for check in checks if check.get("closed"))
        lines += [f"### Проверки перед выпуском: закрыто {closed} из {len(checks)}", "",
                  "| Проверка | Статус | Владелец | Что дальше |", "|---|---|---|---|"]
        for check in checks:
            lines.append(f"| {_line(check['title'])} | {_ICONS.get(check['status'], '')} {check['status_label']} "
                         f"| {_line(check['owner'])} | {_line(check.get('next_step') or '—')} |")
        lines.append("")
        mark = "⚠️" if passport.get("rules_changed", True) else "👀"
        for note in passport.get("rule_notes") or []:
            lines.append(f"> {mark} {_line(note)}")
        if passport.get("rule_notes"):
            lines.append("")
    else:
        lines += ["### Проверки перед выпуском", "", "Версии ещё нет: проверки начнутся с первым pull request.", ""]

    if review:
        answers = review["answers"]
        fixed = [a for a in answers if a["decision"] == "fixed"]
        declined = [a for a in answers if a["decision"] == "declined"]
        lines += [f"### Ревью: замечаний {len(answers)}, исправлено {len(fixed)}, оставлено {len(declined)}", ""]
        for answer in answers:
            tail = f" (`{_line(answer['commit'])}`)" if _text(answer.get("commit")) else ""
            reason = f" — {_line(answer['reason'])}" if _text(answer.get("reason")) else ""
            mark = "✅ исправлено" if answer["decision"] == "fixed" else "⚠️ оставлено"
            lines.append(f"- {mark}: {_line(answer['remark'])}{tail}{reason}")
        lines.append("")
        if declined:
            lines += [f"**Что принимает владелец вместе с согласованием:** оставленных замечаний — {len(declined)}. "
                      "Причины выше написал разработчик, решение за человеком.", ""]

    lines += ["<sub>Карточку ведёт код. Галочки критериев ставятся по отчёту приёмки этой версии, "
              "строки проверок — по паспорту релиза. Правка вручную будет затёрта при следующей сверке.</sub>", ""]
    return "\n".join(lines)


def _state(passport: dict[str, Any] | None, commit: str, pr_url: str, release_url: str) -> str:
    links = "".join(f" · [{name}]({url})" for name, url in (("pull request", pr_url), ("релиз", release_url)) if url)
    version = f" Версия `{commit[:8]}`." if commit else ""
    if release_url:
        return f"**Состояние: выпущено.**{version}{links}"
    if not passport:
        return f"**Состояние: требования приняты, ждёт разработки.**{links}"
    still_open = [check for check in passport.get("checks", []) if not check.get("closed")]
    if not still_open:
        return f"**Состояние: допущено к выпуску.**{version}{links}"
    owners = ", ".join(dict.fromkeys(_line(check["owner"]) for check in still_open))
    return (f"**Состояние: в работе, открыто пунктов: {len(still_open)} из {len(passport.get('checks', []))}.** "
            f"Ждём: {owners}.{version}{links}")


def _criterion(criterion: dict[str, Any], run: dict[str, Any] | None) -> str:
    head = f"**{criterion['id']}** {_line(criterion['text'])}"
    if not run or not run.get("runs"):
        return f"- [ ] {head} — на этой версии ещё не проверялся"
    passed_runs = run["runs"] - run.get("failed_runs", 0)
    if run.get("passed") is True:
        return f"- [x] {head} — {passed_runs} из {run['runs']} прогонов"
    why = f": {_line(run['failures'][0])}" if run.get("failures") else ""
    return f"- [ ] {head} — **не выполнен**, {passed_runs} из {run['runs']} прогонов{why}"


def _line(text: Any) -> str:
    """Одна строка без переносов; упоминания @name в код, чтобы GitHub никого не уведомлял."""
    text = " ".join(str(text).split()).replace("|", "\\|")
    return re.sub(r"(?<![\w`])@([\w-]+)", r"`@\1`", text)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())
