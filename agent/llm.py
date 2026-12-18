"""Gemini wrapper: function-calling only, call counting, retries, and a model fallback chain.

Free tier = about 20 requests per day PER MODEL. When one model's daily quota is used up we
switch to the next model in GEMINI_MODELS and remember that for the rest of the day
(data/quota.json), so later tasks do not waste a call on an exhausted model.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

from google import genai
from google.genai import errors, types

from .tools.registry import Tool


class BudgetExceeded(Exception):
    pass


class AllModelsExhausted(Exception):
    pass


class LLM:
    def __init__(self, api_key: str, models: list[str], max_calls: int, quota_file: Path):
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=90_000))
        self.models = list(models)
        self.max_calls = max_calls
        self.calls = 0
        self.quota_file = quota_file
        self.used_models: list[str] = []  # for the log / report

    # ── daily-exhausted bookkeeping ──
    def _exhausted(self) -> set[str]:
        try:
            data = json.loads(self.quota_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        return set(data.get(dt.date.today().isoformat(), []))

    def _mark_exhausted(self, model: str) -> None:
        today = dt.date.today().isoformat()
        ex = self._exhausted() | {model}
        self.quota_file.parent.mkdir(parents=True, exist_ok=True)
        self.quota_file.write_text(json.dumps({today: sorted(ex)}), encoding="utf-8")

    def current_model(self) -> str:
        ex = self._exhausted()
        for m in self.models:
            if m not in ex:
                return m
        raise AllModelsExhausted("all Gemini models used up today's free quota: " + ", ".join(self.models))

    @staticmethod
    def declarations(tools: list[Tool]) -> list[types.Tool]:
        return [types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
            for t in tools
        ])]

    def generate(self, system: str, contents: list[types.Content], tools: list[Tool]) -> types.GenerateContentResponse:
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=self.declarations(tools) if tools else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.2,
        )
        transient_retry_done = False
        while True:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"LLM call budget ({self.max_calls}) used up")
            model = self.current_model()
            self.calls += 1
            try:
                resp = self.client.models.generate_content(model=model, contents=contents, config=config)
                if not self.used_models or self.used_models[-1] != model:
                    self.used_models.append(model)
                return resp
            except errors.APIError as e:
                text = str(e)
                if e.code == 429 and "PerDay" in text:
                    self._mark_exhausted(model)      # try the next model right away
                    continue
                if e.code in (429, 500, 503, 504) and not transient_retry_done:
                    transient_retry_done = True
                    m = re.search(r"retry in ([\d.]+)s", text)
                    time.sleep(min(float(m.group(1)) if m else 8.0, 40.0))
                    continue
                if e.code in (500, 503, 504):        # this model keeps failing: move it to the back once
                    idx = self.models.index(model)
                    if idx + 1 < len(self.models):
                        self.models = self.models[idx + 1:] + self.models[: idx + 1]
                        transient_retry_done = False
                        continue
                raise
