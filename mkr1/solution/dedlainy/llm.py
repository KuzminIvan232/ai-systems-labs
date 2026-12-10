"""Мінімальний клієнт OpenAI-сумісного Chat Completions API (Ollama, LM Studio, llama.cpp, OpenAI...).

Написаний на стандартній бібліотеці, щоб рішення не тягнуло зайвих залежностей.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


class LLMError(RuntimeError):
    """Зрозуміла користувачу помилка звернення до моделі."""


@dataclass
class LLMConfig:
    base_url: str = field(default_factory=lambda: os.environ.get("DEDLAINY_LLM_BASE_URL", "http://localhost:11434/v1"))
    model: str = field(default_factory=lambda: os.environ.get("DEDLAINY_LLM_MODEL", "dedlainy"))
    api_key: str = field(default_factory=lambda: os.environ.get("DEDLAINY_LLM_API_KEY", "ollama"))
    timeout: float = 600.0
    max_tokens: int = 2500
    temperature: float = 0.0  # детермінованість: однакові листи → однаковий результат
    seed: int = 42
    # Ціна за 1 млн токенів у доларах (0 для локальної моделі).
    price_in_per_m: float = float(os.environ.get("DEDLAINY_PRICE_IN", "0"))
    price_out_per_m: float = float(os.environ.get("DEDLAINY_PRICE_OUT", "0"))


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    retries: int = 0

    def add(self, other: "Usage") -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.seconds += other.seconds
        self.retries += other.retries


class LLMClient:
    def __init__(self, config: LLMConfig | None = None):
        self.config = config or LLMConfig()
        self.usage = Usage()

    # ---------- низький рівень ----------
    def _post(self, payload: dict) -> dict:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            if e.code == 404 and "model" in body.lower():
                raise LLMError(
                    f"Модель «{self.config.model}» не знайдена на сервері. "
                    "Для Ollama створіть її: ollama create dedlainy -f Modelfile"
                ) from e
            raise LLMError(f"Сервер моделі повернув HTTP {e.code}: {body}") from e
        except urllib.error.URLError as e:
            raise LLMError(
                f"Не вдалося підключитися до {url} ({e.reason}). "
                "Чи запущено сервер моделі? Для Ollama: ollama serve"
            ) from e
        except TimeoutError as e:
            raise LLMError(f"Модель не відповіла за {self.config.timeout:.0f} с.") from e

    def chat(self, messages: list[dict], schema: dict | None = None, max_tokens: int | None = None) -> str:
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "seed": self.config.seed,
            "max_tokens": max_tokens or self.config.max_tokens,
            "stream": False,
        }
        if schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }
        t0 = time.perf_counter()
        data = self._post(payload)
        dt = time.perf_counter() - t0
        usage = data.get("usage") or {}
        self.usage.add(Usage(
            calls=1,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            seconds=dt,
        ))
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"Некоректна відповідь сервера: {str(data)[:300]}") from e
        if choice.get("finish_reason") == "length":
            # Відповідь обрізана лімітом max_tokens — JSON, швидше за все, неповний.
            content += "\u0000TRUNCATED"
        return content

    # ---------- JSON з повторною спробою ----------
    def chat_json(self, messages: list[dict], schema: dict, retries: int = 1) -> dict:
        last_err: Exception | None = None
        msgs = list(messages)
        for attempt in range(retries + 1):
            raw = self.chat(msgs, schema=schema)
            try:
                return parse_json(raw)
            except ValueError as e:
                last_err = e
                self.usage.retries += 1
                msgs = list(messages) + [
                    {"role": "assistant", "content": raw.replace("\u0000TRUNCATED", "")[:2000]},
                    {"role": "user", "content": "Відповідь не є коректним JSON за схемою або обрізана. "
                                                "Поверни коротший, але повний і валідний JSON без пояснень."},
                ]
        raise LLMError(f"Модель двічі повернула некоректний JSON: {last_err}")

    def cost_usd(self) -> float:
        c = self.config
        return (self.usage.prompt_tokens * c.price_in_per_m + self.usage.completion_tokens * c.price_out_per_m) / 1e6


def parse_json(raw: str) -> dict:
    """Дістає JSON-об'єкт з відповіді моделі (терпимо до ```json ...``` і тексту довкола)."""
    if "\u0000TRUNCATED" in raw:
        raise ValueError("відповідь обрізана лімітом токенів")
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("у відповіді немає JSON-об'єкта")
        try:
            obj = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise ValueError(f"не вдалося розібрати JSON: {e}") from e
    if not isinstance(obj, dict):
        raise ValueError("очікувався JSON-об'єкт")
    return obj
