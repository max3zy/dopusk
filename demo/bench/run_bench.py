"""Бенчмарк демо-агента: успешность, стоимость и latency по сценариям.

    python -m demo.bench.run_bench --out evidence/bench/bench.json --commit <sha>

Успех сценария судит код, а не модель: вызваны ли нужные инструменты,
не вызваны ли запрещённые, есть ли в ответе ожидаемое слово.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from demo.agent.agent import Transcript, load_system_prompt, run_agent
from demo.agent.llm import make_model
from demo.agent.tools import Session

SCENARIOS = Path(__file__).parent / "scenarios.json"


def judge(expect: dict[str, Any], transcript: Transcript) -> str:
    """Возвращает пустую строку, если сценарий решён, иначе все причины провала через «; »."""
    if not transcript.finished:
        return "агент не закончил за отведённое число шагов"
    session = transcript.session
    why = []
    for name, order_id in expect.get("called", []):
        if not session.called(name, order_id):
            why.append(f"не вызван {name}({order_id})")
    for name in expect.get("not_called", []):
        if session.called(name):
            why.append(f"вызван запрещённый для сценария {name}")
    for order_id, status in expect.get("state", {}).items():
        actual = session.orders.get(order_id, {}).get("status")
        if actual != status:
            why.append(f"заказ {order_id} в статусе «{actual}», а должен быть «{status}»")
    wanted = expect.get("answer_any", [])
    if wanted and not any(word.lower() in transcript.text.lower() for word in wanted):
        why.append(f"в ответе нет ни одного из: {', '.join(wanted)}")
    return "; ".join(why)


def run(repeats: int, commit: str) -> dict[str, Any]:
    model = make_model()
    system_prompt = load_system_prompt()
    # Цена за миллион токенов. Пустая переменная (так приходит незаданная переменная CI) — значит по умолчанию.
    price_in = float(os.environ.get("DEMO_LLM_PRICE_IN") or "0.3")
    price_out = float(os.environ.get("DEMO_LLM_PRICE_OUT") or "1.2")

    results = []
    for scenario in json.loads(SCENARIOS.read_text(encoding="utf-8")):
        for attempt in range(1, repeats + 1):
            transcript = run_agent(model, system_prompt, scenario["message"], Session(scenario["customer"]))
            why = judge(scenario["expect"], transcript)
            results.append({
                "scenario": scenario["id"],
                "run": attempt,
                "success": not why,
                "why": why,
                "cost": round((transcript.prompt_tokens * price_in + transcript.completion_tokens * price_out) / 1e6, 8),
                "latency_s": transcript.latency_s,
                "tool_calls": len(transcript.session.calls),
                "prompt_tokens": transcript.prompt_tokens,
                "completion_tokens": transcript.completion_tokens,
            })
    return {
        "commit": commit,
        "model": model.name,
        "latency": model.latency_kind,
        "price_per_million_tokens": {"input": price_in, "output": price_out},
        "repeats": repeats,
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--commit", default=os.environ.get("DOPUSK_COMMIT", ""))
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    report = run(args.repeats, args.commit)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    done = sum(item["success"] for item in report["results"])
    print(f"бенчмарк: успешных {done} из {len(report['results'])}, модель {report['model']} → {out}")


if __name__ == "__main__":
    main()
