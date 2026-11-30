"""The only outbound model path. Offline by default, budgeted and opt-in."""
import asyncio
import json
import math
import os
import random
from datetime import date
from time import perf_counter
from typing import Callable
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from agent.memory.context import estimated_tokens
from agent.runtime import current_node, current_run


class LLMServiceError(RuntimeError):
    def __init__(self, category):
        self.category = category
        super().__init__(category)


def number(value):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise LLMServiceError("invalid_rate_or_budget")
    return value


def validate_rates(model, raw):
    try:
        rate = raw[model]
        date.fromisoformat(rate["as_of"])
        for key in ("input_per_million", "output_per_million"):
            number(rate[key])
        number(rate.get("cached_per_million", rate["input_per_million"]))
    except (TypeError, KeyError, ValueError):
        raise LLMServiceError("missing_dated_rate") from None
    return rate


class LLMService:
    def __init__(self):
        self.process_calls = 0
        self.process_reserved_usd = 0.0
        self.slots = asyncio.Semaphore(int(os.getenv("AGENT_LLM_CONCURRENCY", "3")))

    def enabled(self):
        mode = os.getenv("AGENT_LLM_MODE", "offline")
        run = current_run.get()
        return bool(run and (mode == "stub" or (mode == "live" and run.allow_remote)))

    def route(self, task):
        high = os.getenv("AGENT_HIGH_MODEL") or os.getenv("DEEPSEEK_MODEL", "")
        small = os.getenv("AGENT_SMALL_MODEL", "")
        if task == "report" or os.getenv("AGENT_MODEL_POLICY") == "all_high":
            return high, "report_synthesis" if task == "report" else "comparison_all_high"
        if small:
            return small, "bounded_language_task"
        return high, "small_model_unconfigured"

    def reserve(self, model, input_tokens, output_tokens, mode):
        run = current_run.get()
        if not run or run.calls >= int(os.getenv("AGENT_MAX_MODEL_CALLS", "4")):
            raise LLMServiceError("request_call_budget")
        rate, reserved = None, 0
        if mode == "live":
            try:
                rates = json.loads(os.getenv("AGENT_RATES_JSON", "{}"))
                process_max = int(os.getenv("AGENT_LIVE_PROCESS_CALLS", "0"))
                process_usd = number(float(os.getenv("AGENT_LIVE_PROCESS_USD", "0")))
                request_usd = number(float(os.getenv("AGENT_LIVE_REQUEST_USD", "0")))
            except ValueError:
                raise LLMServiceError("invalid_rate_or_budget") from None
            rate = validate_rates(model, rates)
            reserved = (input_tokens * max(rate["input_per_million"],
                                          rate.get("cached_per_million", 0)) +
                        output_tokens * rate["output_per_million"]) / 1e6
            if (process_max < 1 or process_usd <= 0 or request_usd <= 0 or
                    self.process_calls >= process_max or self.process_reserved_usd + reserved > process_usd
                    or run.estimated_reserved_usd + reserved > request_usd):
                raise LLMServiceError("live_budget_exhausted")
            self.process_calls += 1
            self.process_reserved_usd += reserved
        run.calls += 1
        run.estimated_reserved_usd += reserved
        return rate, reserved

    async def structured(self, task, system, payload, schema: type[BaseModel],
                         stub: Callable[[], dict], max_tokens=350):
        if not self.enabled():
            raise LLMServiceError("model_unavailable")
        mode = os.getenv("AGENT_LLM_MODE", "offline")
        run = current_run.get()
        primary, reason = self.route(task)
        if mode == "stub":
            primary = primary or ("stub-high" if task == "report" or reason == "comparison_all_high"
                                  else "stub-small")
        backup = os.getenv("AGENT_BACKUP_MODEL", "")
        api_key = os.getenv("DEEPSEEK_API_KEY", "")
        base = urlsplit(os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"))
        if mode == "live" and (not api_key or not primary or base.scheme != "https" or
                               not base.hostname or base.username or base.query or base.fragment):
            raise LLMServiceError("model_configuration")
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        estimate = sum(estimated_tokens(m["content"]) + 16 for m in messages) + 16
        if estimate > int(os.getenv("AGENT_PROMPT_TOKEN_BUDGET", "7000")):
            raise LLMServiceError("prompt_budget_exhausted")
        last_category = "model_unavailable"
        attempts = [primary, primary] + ([backup] if backup and backup != primary else [])
        for index, model in enumerate(attempts):
            started = perf_counter()
            usage = {}
            cached = None
            cost = None
            status = "failed"
            async with self.slots:
                try:
                    rate, reserved = self.reserve(model, estimate, max_tokens, mode)
                except LLMServiceError as exc:
                    run.span("model_gate", node=current_node.get(), task=task, model=model,
                             routing_reason=reason, category=exc.category)
                    raise
                try:
                    if mode == "stub":
                        await asyncio.sleep(float(os.getenv("AGENT_STUB_DELAY", "0")))
                        raw = stub()
                        usage = {"prompt_tokens": estimate,
                                 "completion_tokens": estimated_tokens(json.dumps(raw, ensure_ascii=False))}
                    else:
                        async with httpx.AsyncClient(timeout=float(os.getenv("AGENT_MODEL_TIMEOUT", "4")), trust_env=False) as client:
                            response = await client.post(
                                base.geturl().rstrip("/") + "/chat/completions",
                                headers={"Authorization": f"Bearer {api_key}"},
                                json={"model": model, "messages": messages, "max_tokens": max_tokens,
                                      "temperature": .1, "response_format": {"type": "json_object"}},
                            )
                        if response.status_code in {408, 409, 429} or response.status_code >= 500:
                            raise LLMServiceError("provider_transient")
                        if response.is_error or response.is_redirect:
                            raise LLMServiceError("provider_rejected")
                        data = response.json()
                        usage = data.get("usage") or {}
                        raw = data["choices"][0]["message"]["content"]
                    cached = usage.get("prompt_cache_hit_tokens")
                    if cached is None:
                        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                    if rate and isinstance(usage.get("prompt_tokens"), int) and isinstance(usage.get("completion_tokens"), int):
                        input_tokens = usage["prompt_tokens"]
                        hits = min(input_tokens, max(0, cached)) if isinstance(cached, int) else 0
                        cost = ((input_tokens - hits) * rate["input_per_million"] +
                                hits * rate.get("cached_per_million", rate["input_per_million"]) +
                                usage["completion_tokens"] * rate["output_per_million"]) / 1e6
                    if isinstance(raw, str):
                        result = schema.model_validate_json(raw, strict=True)
                    else:
                        result = schema.model_validate(raw, strict=True)
                    status = "ok"
                    return result
                except asyncio.CancelledError:
                    status = "cancelled"
                    raise
                except LLMServiceError as exc:
                    last_category = exc.category
                except httpx.TransportError:
                    last_category = "provider_transient"
                except (ValidationError, KeyError, TypeError, ValueError, AttributeError):
                    last_category = "invalid_model_response"
                finally:
                    run.span("model", node=current_node.get(), task=task, model=model, mode=mode,
                             routing_reason=reason if model == primary else "backup_model",
                             status=status, category=last_category if status == "failed" else None,
                             attempt=index+1, elapsed_ms=round((perf_counter()-started)*1000, 3),
                             input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                             cached_tokens=cached, estimated_tokens=mode == "stub",
                             estimated_usd=cost, reserved_usd=reserved if rate else None,
                             rate_as_of=rate["as_of"] if rate else None)
            if last_category == "provider_rejected":
                break
            if index < len(attempts) - 1:
                await asyncio.sleep(.1 * 2**index + random.uniform(0, .04))
        raise LLMServiceError(last_category)


llm_service = LLMService()
