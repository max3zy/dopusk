"""Проверка самих тестов: вносим в копию ядра по одной дыре и смотрим, ловят ли её тесты.

    python tests/holes.py

Каждая дыра — это способ получить ложное «пройдено». Если тесты остаются
зелёными с дырой, значит, они её не охраняют. Код выхода 0 — пойманы все.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

# (файл, что заменить, на что, что это за дыра)
HOLES = [
    ("engine.py", "if file_sha256(path) != stamp.sha256:", "if False:", "не сверять контрольную сумму отчёта"),
    ("engine.py", "if stamp.commit != commit:", "if False:", "не сверять коммит штампа"),
    ("engine.py", "if parsed.embedded_commit and parsed.embedded_commit != commit:", "if False:",
     "не сверять коммит внутри отчёта"),
    ("engine.py", "if stamp is None:", "if False and stamp is None:", "принимать отчёт без штампа"),
    ("engine.py", "if not inside or not path.is_file():", "if not path.is_file():",
     "принимать ссылку на файл вне папки доказательств"),
    ("engine.py", "elif waiver.expires < today:", "elif False:", "истёкшее ручное принятие действует"),
    ("engine.py", "elif waiver.commit != commit:", "elif False:", "ручное принятие на другой коммит действует"),
    ("engine.py", "if waiver.by not in spec.waiver_by:", "if False:", "принять пункт вручную может кто угодно"),
    ("rules.py", "return not self.violations and not self.unknown", "return not self.violations",
     "условие, которое нельзя вычислить, считается выполненным"),
    ("rules.py", "if not _is_finite_number(value):", "if not isinstance(value, (int, float)):",
     "NaN и true/false проходят как числа"),
    ("rules.py", "and value > condition.max", "and value > condition.max + 1e9", "максимум не проверяется"),
    ("rules.py", "and value < condition.min", "and value < condition.min - 1e9", "минимум не проверяется"),
    ("parsers.py", 'case.find("failure") is not None or case.find("error") is not None',
     'case.find("failure") is not None', "тест с ошибкой не считается упавшим"),
    ("parsers.py", 'if not isinstance(attack, dict) or not isinstance(attack.get("succeeded"), bool):',
     "if not isinstance(attack, dict):", "атака без исхода считается отражённой"),
    ("parsers.py", "parse_constant=_reject_constant", "parse_constant=float", "NaN в JSON принимается"),
    ("parsers.py", "percent = round(covered / statements * 100, 2) if statements else None",
     "percent = round(covered / statements * 100, 2) if statements else 100.0", "пустой отчёт покрытия даёт 100%"),
    ("parsers.py", "if model != baseline_model:", "if False:", "сравнение с baseline другой модели"),
    ("parsers.py", "ours = [item for item in approvals if item[0] in allowed]", "ours = approvals",
     "согласовать может кто угодно"),
    ("parsers.py", "current = [item for item in ours if item[1] == commit]", "current = ours",
     "согласование другого коммита засчитывается"),
    ("parsers.py", "missing = [item for item in required if item not in reported]", "missing = []",
     "критерий, которого нет в отчёте приёмки, не замечается"),
    ("parsers.py", "failed = [item for item in required if reported.get(item) is False]", "failed = []",
     "невыполненный критерий не замечается"),
    ("parsers.py", 'if not _is_count(item.get("runs")) or item["runs"] < 1:', "if False:",
     "критерий без единого прогона считается выполненным"),
    ("specs.py", "if not called and not state and not expect.get(\"not_called\") and not expect.get(\"answer_any\"):",
     "if False:",
     "сценарий без ожиданий допустим"),
    ("model.py", "return self in (Status.PASSED, Status.WAIVED)",
     "return self in (Status.PASSED, Status.WAIVED, Status.STALE)", "устаревшее доказательство закрывает пункт"),
    ("model.py", "return bool(self.results) and not self.open_results", "return True", "версия допущена всегда"),
    ("checklist.py", "if not isinstance(rule_raw, list) or not rule_raw:", "if not isinstance(rule_raw, list):",
     "проверка без правила допустима"),
    ("github.py", 'if not _is_person(comment.get("user")) or comment.get("created_at") != comment.get("updated_at"):',
     'if not _is_person(comment.get("user")):', "отредактированный комментарий /signoff засчитывается"),
    ("github.py", 'if review["state"] == "APPROVED" and review.get("commit_id"):', 'if review.get("commit_id"):',
     "отозванный approve засчитывается"),
    ("github.py", '"commit": head_sha if head_sha.startswith(prefix) else prefix,', '"commit": head_sha,',
     "/signoff на старый коммит засчитывается за текущий"),
    ("github.py", "if name not in latest or key > latest[name][0]:", "if name not in latest:",
     "после перезапуска job гейт берёт первый попавшийся отчёт, а не свежий"),
    ("github.py", "if root != target and root not in target.parents:", "if False:",
     "архив с отчётами пишет файлы за пределы папки доказательств"),
    ("guard.py", "        shutil.copyfile(source, dest)", "        pass",
     "закреплённые правила не подменяются: версия проверяется по чеклисту, который сама изменила"),
    ("guard.py", "elif other.status != item.status:", "elif False:",
     "паспорт молчит о том, что чеклист версии изменил бы исход пункта"),
    ("cli.py", "    rules_changed = bool(notes)", "    rules_changed = False",
     "подмена закреплённых правил показана в паспорте спокойной строкой, без предупреждения"),
    ("card.py", 'fresh = bool(acceptance) and bool(commit) and normalize_commit(acceptance.get("commit", "")) == commit',
     "fresh = bool(acceptance)", "карточка ставит галочки критериев по отчёту прошлой версии"),
]


def main() -> int:
    caught = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "copy"
        for file_name, old, new, title in HOLES:
            if work.exists():
                shutil.rmtree(work)
            shutil.copytree(PROJECT / "src", work / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
            shutil.copytree(PROJECT / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__"))
            target = work / "src" / "dopusk" / file_name
            text = target.read_text(encoding="utf-8")
            if text.count(old) != 1:
                print(f"НЕ ПРИМЕНЕНО  {title}: строка не найдена в {file_name}, обновите tests/holes.py")
                continue
            target.write_text(text.replace(old, new), encoding="utf-8")

            env = dict(os.environ, PYTHONPATH=f"{work / 'src'}{os.pathsep}{work / 'tests'}", PYTHONDONTWRITEBYTECODE="1")
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "-o", "pythonpath=",
                 str(work / "tests")],
                capture_output=True, text=True, env=env, cwd=work,
            )
            is_caught = done.returncode == 1  # 1 — тесты упали; другие коды означают, что прогон сломан
            caught += is_caught
            print(f"{'поймано   ' if is_caught else 'ПРОПУЩЕНО '} {title}")
    print(f"\nПоймано дыр: {caught} из {len(HOLES)}")
    return 0 if caught == len(HOLES) else 1


if __name__ == "__main__":
    sys.exit(main())
