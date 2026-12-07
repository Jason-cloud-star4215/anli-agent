"""大模型客户端：OpenAI 兼容的 chat/completions 接口。

密钥来源优先级：环境变量 > 项目根目录 .env 文件。
只用标准库实现，避免引入额外依赖。
"""

from __future__ import annotations

import inspect
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from .paths import user_root

VALID_TIERS = ("default", "fast", "strong")

ENV_FILE = user_root() / ".env"


def candidate_env_files() -> list[Path]:
    """按优先级列出 .env 的查找位置。

    打包成 exe 后工作目录可能是任意位置，因此依次查：
    exe 同级目录 → 当前工作目录 → 源码目录。
    """

    paths = [ENV_FILE, Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"]
    unique: list[Path] = []
    for path in paths:
        if path not in unique:
            unique.append(path)
    return unique

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class LLMError(RuntimeError):
    """大模型调用失败。"""


def load_env_file(path: Path | None = None) -> dict[str, str]:
    candidates = [path] if path is not None else candidate_env_files()
    values: dict[str, str] = {}
    for candidate in candidates:
        if not candidate.exists():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values.setdefault(key.strip(), value.strip())
    return values


def get_config() -> dict[str, str]:
    file_values = load_env_file()
    model = os.environ.get("ANLI_LLM_MODEL") or file_values.get("ANLI_LLM_MODEL", DEFAULT_MODEL)
    return {
        "base_url": os.environ.get("ANLI_LLM_BASE_URL")
        or file_values.get("ANLI_LLM_BASE_URL", DEFAULT_BASE_URL),
        "model": model,
        "fast_model": os.environ.get("ANLI_LLM_FAST_MODEL")
        or file_values.get("ANLI_LLM_FAST_MODEL", ""),
        "strong_model": os.environ.get("ANLI_LLM_STRONG_MODEL")
        or file_values.get("ANLI_LLM_STRONG_MODEL", ""),
        "fallback_model": os.environ.get("ANLI_LLM_FALLBACK_MODEL")
        or file_values.get("ANLI_LLM_FALLBACK_MODEL", ""),
        "api_key": os.environ.get("ANLI_LLM_API_KEY")
        or file_values.get("ANLI_LLM_API_KEY", ""),
    }


def _accepts_kwarg(fn: object, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def call_chat_json(
    llm: object,
    system: str,
    user: str,
    *,
    tier: str = "default",
    **kwargs,
) -> dict:
    """安全调用 llm.chat_json：支持 tier 路由的客户端透传 tier，老测试替身自动兼容。"""

    fn = getattr(llm, "chat_json")
    if _accepts_kwarg(fn, "tier"):
        kwargs["tier"] = tier
    return fn(system, user, **kwargs)


class LLMClient:
    """最小可用的大模型客户端（支持按任务难度分级路由与失败自动降级）。"""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: int = 90,
        fast_model: str | None = None,
        strong_model: str | None = None,
        fallback_model: str | None = None,
    ) -> None:
        config = get_config()
        self.base_url = (base_url or config["base_url"]).rstrip("/")
        # 显式传空串表示「就是没有密钥」，只有传 None 才回落到配置文件
        self.api_key = config["api_key"] if api_key is None else api_key
        self.model = model or config["model"]
        # 分级路由：未单独配置 fast/strong 时全部平滑回落到主模型，保持向后兼容
        self.fast_model = (config["fast_model"] if fast_model is None else fast_model).strip()
        self.strong_model = (config["strong_model"] if strong_model is None else strong_model).strip()
        self.fallback_model = (
            config["fallback_model"] if fallback_model is None else fallback_model
        ).strip()
        self.timeout = timeout
        self.calls = 0
        self.failures = 0
        # 带刹车重试 + 熔断：
        # - 429/5xx/连接类失败自动重试一次（超时类用缩水超时重试）；
        # - 配置了 fallback_model 时，在重试仍失败后自动切换兜底模型再试一次；
        # - 同一任务内连续 2 次最终失败即熔断，后续调用秒退规则版，不再逐个等超时；
        # - last_failure 留痕失败原因，供诊断与横幅展示。
        self.retries = 0
        self.fallbacks = 0
        self.consecutive_failures = 0
        self.last_failure = ""
        self.retry_backoff = 1.5
        self.breaker_threshold = 2
        # 成本与耗时统计：calls 只数成功，attempts 数实际发出的请求，
        # seconds 与 usage 用于报告末尾的成本行（见 anli/cost.py）
        self.attempts = 0
        self.seconds = 0.0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        # 按路由档位分账，支撑 Cost-Aware Routing 对比与可观测统计
        self.tier_usage: dict[str, dict[str, int | float | str]] = {}
        # 逐次调用明细（环节 / 耗时 / token / 路由档位 / 模型）：报告留痕与「模型调用环节表」的数据来源。
        # 每一次成功返回的调用记一条；失败与重试计入 attempts/failures，不在这里重复记。
        self.call_log: list[dict] = []

    def resolve_model(self, tier: str = "default") -> tuple[str, str]:
        """按任务档位解析实际调用的模型名。未配置专用档位模型时回落主模型。"""

        normalized = (tier or "default").strip().lower()
        if normalized not in VALID_TIERS:
            normalized = "default"
        if normalized == "fast" and self.fast_model:
            return "fast", self.fast_model
        if normalized == "strong" and self.strong_model:
            return "strong", self.strong_model
        return normalized, self.model

    @property
    def circuit_open(self) -> bool:
        return self.consecutive_failures >= self.breaker_threshold

    @property
    def available(self) -> bool:
        return bool(self.api_key) and not self.circuit_open

    # ------------------------------------------------------------------ 基础调用
    def _build_request(
        self,
        model_name: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
    ) -> urllib.request.Request:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        return urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json;charset=utf-8",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

    def chat(
        self,
        system: str,
        user: str,
        temperature: float = 0.2,
        max_tokens: int = 1500,
        purpose: str = "",
        attempt: int = 1,
        tier: str = "default",
    ) -> str:
        """调用一次模型。purpose 是这次调用在流程里的环节名（留痕用，可为空）。

        attempt 是同一环节内的第几次尝试（JSON 校验失败后的重试会递增），
        用于在「模型调用明细」里如实区分"环节"与"尝试"。
        tier 支持 fast / strong / default 分级路由。
        """
        if not self.available:
            raise LLMError("未配置 API Key，无法调用大模型")

        resolved_tier, primary_model = self.resolve_model(tier)
        candidates: list[tuple[str, str]] = [(primary_model, "")]
        if self.fallback_model and self.fallback_model != primary_model:
            candidates.append((self.fallback_model, primary_model))

        last_reason = ""
        for cand_idx, (model_name, fallback_from) in enumerate(candidates):
            request = self._build_request(model_name, system, user, temperature, max_tokens)
            timeout = self.timeout if cand_idx == 0 else min(self.timeout, 30)
            retryable_failure = False
            # 注意：循环变量不能叫 attempt——那会把上面的 attempt 参数（同一环节的第几次尝试）覆盖掉
            max_tries = (0, 1) if cand_idx == 0 else (0,)
            for http_try in max_tries:  # 主选模型：首次 + 最多一次自动重试；降级模型：单次兜底
                response_body = None
                # 每一次真实发出的请求都计入 attempts 与耗时：失败与重试同样有成本
                self.attempts += 1
                started = time.monotonic()
                try:
                    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                        response_body = json.loads(response.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    self.seconds += time.monotonic() - started
                    detail = exc.read().decode("utf-8", errors="ignore")[:300]
                    last_reason = f"HTTP {exc.code}：{detail[:120]}"
                    # 429 限流与 5xx 服务端错误可重试/可降级；401/402/400 这类配置性问题不重试也不降级
                    if exc.code == 429 or exc.code >= 500:
                        retryable_failure = True
                        if http_try == 0 and len(max_tries) > 1:
                            self._before_retry(self._retry_after(exc))
                            continue
                    break
                except Exception as exc:  # noqa: BLE001
                    self.seconds += time.monotonic() - started
                    timed_out = isinstance(exc, (TimeoutError, socket.timeout)) or (
                        "timed out" in str(exc).lower()
                    )
                    last_reason = "请求超时" if timed_out else f"连接失败：{exc}"
                    retryable_failure = True
                    if http_try == 0 and len(max_tries) > 1:
                        self._before_retry(self.retry_backoff)
                        timeout = min(self.timeout, 30)  # 缩水超时重试，压住最坏等待
                        continue
                    break
                else:
                    elapsed = time.monotonic() - started
                    self.seconds += elapsed
                    self.calls += 1
                    self.consecutive_failures = 0
                    if fallback_from:
                        self.fallbacks += 1
                    usage = response_body.get("usage")
                    self._merge_usage(usage)
                    self._merge_tier_usage(resolved_tier, model_name, elapsed, usage)
                    self._record_call(
                        purpose,
                        elapsed,
                        usage,
                        attempt,
                        tier=resolved_tier,
                        model=model_name,
                        fallback_from=fallback_from,
                    )
                    try:
                        return response_body["choices"][0]["message"]["content"]
                    except (KeyError, IndexError) as exc:
                        self.consecutive_failures += 1
                        self.last_failure = "模型返回结构异常"
                        raise LLMError(f"模型返回结构异常：{str(response_body)[:200]}") from exc

            if not retryable_failure:
                break

        self.consecutive_failures += 1
        self.last_failure = last_reason
        raise LLMError(f"模型接口调用失败：{last_reason}")

    def _before_retry(self, wait: float) -> None:
        self.retries += 1
        time.sleep(max(0.0, wait))

    def _retry_after(self, exc: urllib.error.HTTPError) -> float:
        """尊重服务端 Retry-After（上限 10 秒），没有则用默认退避。"""

        try:
            value = exc.headers.get("Retry-After") if exc.headers else None
            if value:
                return min(float(value), 10.0)
        except (TypeError, ValueError):
            pass
        return self.retry_backoff

    def _merge_usage(self, usage: object) -> None:
        """累加接口返回的 token 用量。服务端不给 usage 时保持为 0，报告里如实写「未提供」。"""

        if not isinstance(usage, dict):
            return
        for key in self.usage:
            value = usage.get(key)
            if isinstance(value, (int, float)):
                self.usage[key] += int(value)

    def _merge_tier_usage(
        self, tier: str, model: str, elapsed: float, usage: object
    ) -> None:
        prompt = completion = 0
        if isinstance(usage, dict):
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
        bucket = self.tier_usage.setdefault(
            tier,
            {
                "model": model,
                "calls": 0,
                "seconds": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
        )
        bucket["model"] = model
        bucket["calls"] = int(bucket["calls"]) + 1
        bucket["seconds"] = round(float(bucket["seconds"]) + elapsed, 3)
        bucket["prompt_tokens"] = int(bucket["prompt_tokens"]) + prompt
        bucket["completion_tokens"] = int(bucket["completion_tokens"]) + completion

    def _record_call(
        self,
        purpose: str,
        elapsed: float,
        usage: object,
        attempt: int = 1,
        tier: str = "default",
        model: str = "",
        fallback_from: str = "",
    ) -> None:
        """记录一次成功调用的明细。token 字段以接口单次返回为准，未返回则记 0 并如实呈现。"""

        prompt = completion = 0
        if isinstance(usage, dict):
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
        entry = {
            "index": self.calls,
            "purpose": purpose or "未标注环节",
            "attempt": max(1, int(attempt)),
            "tier": tier,
            "model": model or self.model,
            "seconds": round(elapsed, 2),
            "prompt_tokens": prompt,
            "completion_tokens": completion,
        }
        if fallback_from:
            entry["fallback_from"] = fallback_from
        self.call_log.append(entry)

    # ------------------------------------------------------------------ JSON 调用
    def chat_json(
        self,
        system: str,
        user: str,
        temperature: float = 0.1,
        max_tokens: int = 1500,
        retries: int = 2,
        purpose: str = "",
        tier: str = "default",
    ) -> dict:
        """要求模型只输出 JSON，并解析成字典。解析失败会重试一次。"""

        last_error: Exception | None = None
        pass_tier = _accepts_kwarg(self.chat, "tier")
        for index in range(retries + 1):
            try:
                chat_kwargs = {
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "purpose": purpose,
                    "attempt": index + 1,
                }
                if pass_tier:
                    chat_kwargs["tier"] = tier
                text = self.chat(system, user, **chat_kwargs)
                return extract_json(text)
            except (LLMError, ValueError) as exc:
                # JSON 被截断或格式不对时也要重试：
                # 只捕获 LLMError 会让「最后一个 } 被截掉」直接掉进规则版兜底
                last_error = exc
        self.failures += 1
        self.last_failure = f"JSON 解析失败：{last_error}"
        raise LLMError(f"无法解析模型返回的 JSON：{last_error}")


def extract_json(text: str) -> dict:
    """从模型输出里抠出第一个 JSON 对象。"""

    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
    cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise LLMError(f"模型没有返回 JSON：{text[:200]}")
    return json.loads(cleaned[start : end + 1])
