"""Цикл агента: модель отвечает текстом или просит вызвать инструмент."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .tools import Session, to_json

DEFAULT_PROMPT = Path(__file__).parent / "prompts" / "system.md"


@dataclass
class Transcript:
    text: str
    session: Session
    steps: int
    prompt_tokens: int
    completion_tokens: int
    latency_s: float
    finished: bool


def prompt_path() -> Path:
    """Файл системного промпта. DEMO_SYSTEM_PROMPT позволяет примерить другую версию без правки репозитория."""
    return Path(os.environ.get("DEMO_SYSTEM_PROMPT") or DEFAULT_PROMPT)


def load_system_prompt() -> str:
    return prompt_path().read_text(encoding="utf-8")


def run_agent(model: Any, system_prompt: str, user_message: str, session: Session, max_steps: int = 6) -> Transcript:
    # Сессия запоминает, что написал клиент: от темы разговора зависят правила и инструменты,
    # которые увидит модель, а change_address сверяет новый адрес с этим сообщением.
    session.request = user_message
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt + session.rules()},
        {"role": "user", "content": user_message},
    ]
    prompt_tokens = completion_tokens = 0
    latency = 0.0

    for step in range(1, max_steps + 1):
        # Набор инструментов зависит от хода разговора: см. Session.tool_schemas.
        reply = model.complete(messages, session.tool_schemas())
        prompt_tokens += reply.prompt_tokens
        completion_tokens += reply.completion_tokens
        latency += reply.latency_s
        if not reply.tool_calls:
            # Что клиент обязан узнать после смены адреса, он узнает, даже если модель об этом промолчала.
            return Transcript(session.finish(reply.text), session, step, prompt_tokens, completion_tokens,
                              round(latency, 4), True)

        messages.append({
            "role": "assistant",
            "content": reply.text or "",
            "tool_calls": [
                {"id": call.id, "type": "function",
                 "function": {"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False)}}
                for call in reply.tool_calls
            ],
        })
        for call in reply.tool_calls:
            result = session.call(call.name, call.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": to_json(result)})

    # Модель не остановилась за отведённое число шагов: задача не решена.
    return Transcript("", session, max_steps, prompt_tokens, completion_tokens, round(latency, 4), False)
