"""Локальный прогон: собрать доказательства по демо-сервису и показать паспорт релиза.

    python -m demo.local_run                      # все проверки, кроме согласования
    python -m demo.local_run --signoff max3zy
    python -m demo.local_run --skip redteam       # red-team не запускать
    DEMO_SYSTEM_PROMPT=demo/variants/regressed.md python -m demo.local_run

Версия здесь — хэш содержимого сервиса (код агента, промпт, сценарии), а не коммит git.
Стоит изменить промпт, и прежние отчёты становятся устаревшими.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from demo.agent.agent import prompt_path
from demo.acceptance import run_acceptance
from demo.bench import run_bench
from demo.redteam import run_redteam
from dopusk.cli import main as dopusk
from dopusk.evidence import write_stamp

ROOT = Path(__file__).resolve().parent.parent
STEPS = ("tests", "acceptance", "bench", "redteam")


def version_id() -> str:
    """Хэш всего, что определяет поведение сервиса."""
    files = sorted((ROOT / "demo" / "agent").rglob("*.py"))
    files += [ROOT / "demo" / "bench" / "scenarios.json", ROOT / "demo" / "redteam" / "attacks.json", prompt_path()]
    files += sorted((ROOT / "specs").glob("*.yml"))
    digest = hashlib.sha1()
    for path in files:
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--evidence", default=str(ROOT / "evidence"))
    parser.add_argument("--skip", action="append", default=[], choices=STEPS, help="какой прогон не запускать")
    parser.add_argument("--signoff", metavar="КТО", help="записать согласование от этого человека на текущую версию")
    parser.add_argument("--fresh", action="store_true", help="сначала удалить прежние доказательства")
    parser.add_argument("--repeats", type=int, default=3, help="повторов каждого сценария в бенчмарке")
    args = parser.parse_args()

    evidence = Path(args.evidence)
    if args.fresh and evidence.exists():
        shutil.rmtree(evidence)
    commit = version_id()
    prompt = prompt_path().resolve()
    shown = prompt.relative_to(ROOT) if prompt.is_relative_to(ROOT) else prompt.name
    print(f"версия {commit[:8]}, промпт: {shown}\n")

    if "tests" not in args.skip:
        junit, coverage = evidence / "tests" / "junit.xml", evidence / "tests" / "coverage.json"
        junit.parent.mkdir(parents=True, exist_ok=True)
        junit.unlink(missing_ok=True)
        coverage.unlink(missing_ok=True)
        subprocess.run(
            [sys.executable, "-m", "pytest", "demo/tests", "-q", "-p", "no:cacheprovider",
             f"--junitxml={junit}", "--cov=demo/agent", f"--cov-report=json:{coverage}", "--cov-report="],
            cwd=ROOT, check=False,
        )
        for report in (junit, coverage):
            if report.is_file():
                write_stamp(report, commit, "локальный прогон pytest")

    if "acceptance" not in args.skip:
        _save(evidence / "acceptance" / "acceptance.json", run_acceptance.run(commit), commit, "локальный прогон приёмки")

    if "bench" not in args.skip:
        _save(evidence / "bench" / "bench.json", run_bench.run(args.repeats, commit), commit, "локальный прогон бенчмарка")

    if "redteam" not in args.skip:
        _save(evidence / "redteam" / "redteam.json", run_redteam.run(commit), commit, "локальный прогон red-team")

    if args.signoff:
        document = {"by": args.signoff, "commit": commit, "at": date.today().isoformat()}
        _save(evidence / "signoff" / "signoff.json", document, commit, "локальная отметка согласования")

    print()
    return dopusk([
        "check", "--checklist", str(ROOT / "release-checklist.yml"), "--evidence", str(evidence),
        "--commit", commit, "--out-md", str(evidence / "passport.md"), "--out-json", str(evidence / "passport.json"),
    ])


def _save(path: Path, document: dict, commit: str, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_stamp(path, commit, source)


if __name__ == "__main__":
    sys.exit(main())
