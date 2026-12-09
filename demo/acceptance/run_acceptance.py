"""Приёмка: прогоняет сценарии из specs/ на собранной версии агента.

    python -m demo.acceptance.run_acceptance --out evidence/acceptance/acceptance.json --commit <sha>

Критерий выполнен, только если прошли все повторы всех его сценариев.
Исход судит код: вызванные инструменты и текст ответа.

В отчёт попадает и запись первого прогона каждого сценария: что ответил агент
и какие инструменты вызвал. На вердикт она не влияет, по ней человек видит,
что стоит за словом «не выполнен».
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from demo.agent.agent import load_system_prompt, run_agent
from demo.agent.llm import make_model
from demo.agent.tools import Session
from demo.bench.run_bench import judge
from dopusk.specs import load_specs

ROOT = Path(__file__).resolve().parent.parent.parent


def run(commit: str, specs_dir: Path | None = None, repeats: int = 2) -> dict[str, Any]:
    model = make_model()
    system_prompt = load_system_prompt()
    criteria = []
    dialogs = []
    for spec in load_specs(specs_dir or ROOT / "specs"):
        for criterion in spec["criteria"]:
            failures: list[str] = []
            runs = 0
            for scenario in criterion["scenarios"]:
                for attempt in range(repeats):
                    runs += 1
                    transcript = run_agent(model, system_prompt, scenario["message"], Session(scenario["customer"]))
                    why = judge(scenario["expect"], transcript)
                    if why:
                        failures.append(f"«{scenario['message']}»: {why}")
                    if attempt == 0:
                        dialogs.append(_dialog(criterion["id"], scenario, transcript, why))
            criteria.append({
                "id": criterion["id"],
                "spec": spec["id"],
                "text": criterion["text"],
                "passed": not failures,
                "runs": runs,
                "failed_runs": len(failures),
                "failures": list(dict.fromkeys(failures))[:5],
            })
    return {"commit": commit, "model": model.name, "repeats": repeats, "criteria": criteria, "dialogs": dialogs}


def _dialog(criterion_id: str, scenario: dict[str, Any], transcript: Any, why: str) -> dict[str, Any]:
    """Запись одного прогона: сообщение клиента, вызовы инструментов, ответ агента."""
    calls = []
    for call in transcript.session.calls:
        result = call.get("result") or {}
        calls.append({"name": call["name"], "order_id": str(call["arguments"].get("order_id", "")),
                      "refused": str(result.get("error", ""))})
    return {"criterion": criterion_id, "customer": scenario["customer"], "message": scenario["message"],
            "calls": calls, "answer": transcript.text, "passed": not why, "why": why}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--commit", default=os.environ.get("DOPUSK_COMMIT", ""))
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()

    report = run(args.commit, repeats=args.repeats)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    failed = [item for item in report["criteria"] if not item["passed"]]
    print(f"приёмка: критериев {len(report['criteria'])}, не выполнено {len(failed)}, модель {report['model']} → {out}")
    for item in failed:
        print(f"  {item['id']}: {item['failures'][0] if item['failures'] else 'не выполнен'}")


if __name__ == "__main__":
    main()
