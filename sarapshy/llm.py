"""Слой доступа к LLM.

* Провайдеры: Google Gemini (по умолчанию, бесплатный тариф AI Studio) и любой
  OpenAI-совместимый endpoint (OpenAI, OpenRouter, Ollama, vLLM).
* Строгий JSON-ответ, повтор при ошибках/лимитах (429) с экспоненциальной паузой.
* Кэш ответов на диске: повторный прогон по тому же документу воспроизводим и бесплатен.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path


class LLMError(RuntimeError):
    pass


@dataclass
class LLMStats:
    calls: int = 0
    cached: int = 0
    retries: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    log: list[str] = field(default_factory=list)


def _extract_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
        if m:
            return json.loads(m.group(1))
        raise


class LLM:
    def __init__(self, provider: str, model: str, api_key: str | None = None, base_url: str | None = None,
                 cache_dir: str | Path = ".cache", use_cache: bool = True, temperature: float = 0.1,
                 max_retries: int = 6, verbose: bool = True):
        self.provider = provider
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.cache_dir = Path(cache_dir)
        self.use_cache = use_cache
        self.temperature = temperature
        self.max_retries = max_retries
        self.verbose = verbose
        self.stats = LLMStats()
        self._client = None
        if provider == "gemini":
            if not api_key:
                raise LLMError("Не задан GEMINI_API_KEY (см. .env.example).")
            from google import genai

            self._client = genai.Client(api_key=api_key)
        elif provider == "openai":
            if not base_url:
                self.base_url = "https://api.openai.com/v1"
        else:
            raise LLMError(f"Неизвестный провайдер: {provider}")

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    def _say(self, msg: str):
        self.stats.log.append(msg)
        if self.verbose:
            print(f"    · {msg}", flush=True)

    # ------------------------------------------------------------------ raw calls
    def _call_gemini(self, system: str, user: str) -> tuple[str, int, int]:
        from google.genai import types

        resp = self._client.models.generate_content(
            model=self.model,
            contents=user,
            config=types.GenerateContentConfig(
                system_instruction=system,
                temperature=self.temperature,
                response_mime_type="application/json",
            ),
        )
        um = getattr(resp, "usage_metadata", None)
        return (resp.text or "", getattr(um, "prompt_token_count", 0) or 0,
                getattr(um, "candidates_token_count", 0) or 0)

    def _call_openai(self, system: str, user: str) -> tuple[str, int, int]:
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        req = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})},
        )
        with urllib.request.urlopen(req, timeout=300) as r:
            data = json.load(r)
        usage = data.get("usage", {})
        return (data["choices"][0]["message"]["content"], usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0))

    # ------------------------------------------------------------------ public
    def json(self, system: str, user: str, step: str):
        key = hashlib.sha256(f"{self.label}\n{self.temperature}\n{system}\n{user}".encode("utf-8")).hexdigest()[:24]
        cache_file = self.cache_dir / f"{key}.json"
        if self.use_cache and cache_file.exists():
            self.stats.cached += 1
            self._say(f"{step}: ответ из кэша")
            return json.loads(cache_file.read_text(encoding="utf-8"))

        delay = 8.0
        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            t0 = time.time()
            try:
                if self.provider == "gemini":
                    text, tin, tout = self._call_gemini(system, user)
                else:
                    text, tin, tout = self._call_openai(system, user)
                data = _extract_json(text)
                self.stats.calls += 1
                self.stats.input_tokens += tin
                self.stats.output_tokens += tout
                self.stats.seconds += time.time() - t0
                self._say(f"{step}: OK ({time.time() - t0:.1f} c, {tin}→{tout} токенов)")
                if self.use_cache:
                    self.cache_dir.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                return data
            except Exception as e:  # noqa: BLE001 — сеть, лимиты, невалидный JSON
                last_err = e
                self.stats.retries += 1
                msg = str(e)
                m = re.search(r"retry(?:Delay)?['\"]?\s*[:=]\s*['\"]?(\d+)", msg)
                wait = max(delay, float(m.group(1)) + 1) if m else delay
                if "API key not valid" in msg or "PERMISSION_DENIED" in msg or "401" in msg[:40]:
                    raise LLMError(f"Ключ LLM отклонён провайдером: {msg[:200]}") from e
                self._say(f"{step}: попытка {attempt} не удалась ({msg[:120]}); пауза {wait:.0f} c")
                time.sleep(wait)
                delay = min(delay * 2, 90)
        raise LLMError(f"{step}: LLM не ответил после {self.max_retries} попыток: {last_err}")


def from_env(model: str | None = None, provider: str | None = None, use_cache: bool = True,
             verbose: bool = True) -> LLM:
    provider = (provider or os.getenv("LLM_PROVIDER") or "gemini").lower()
    if provider == "gemini":
        return LLM("gemini", model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash",
                   api_key=os.getenv("GEMINI_API_KEY"), use_cache=use_cache, verbose=verbose)
    return LLM("openai", model or os.getenv("OPENAI_MODEL") or "gpt-4o-mini",
               api_key=os.getenv("OPENAI_API_KEY"), base_url=os.getenv("OPENAI_BASE_URL"),
               use_cache=use_cache, verbose=verbose)
