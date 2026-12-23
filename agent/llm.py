"""Provider boundary: standard HTTP only; no provider SDK leaks."""
import json
import os
import time
import httpx
from pydantic import ValidationError
from integration.model_env import load_project_env
from models.errors import AgentError
from models.operation import OperationPlan, RetrievalPlan


class LLMClient:
    def __init__(self, *, model=None, base_url=None, api_key=None,
                 timeout=httpx.Timeout(30.0, connect=8.0, read=60.0),
                 retries=2, structured_output="json_object", transport=None, progress=None):
        load_project_env()
        self.model = model or os.getenv("RIGOL_MODEL")
        key = api_key or os.getenv("RIGOL_API_KEY")
        if not key or not self.model:
            raise AgentError("请配置 RIGOL_API_KEY 和 RIGOL_MODEL。")
        if structured_output not in {"json_object", "json_schema"}:
            raise AgentError("未知 structured_output 配置")
        self.format = structured_output
        self.progress = progress
        self.audit = None
        self.retries = max(0, min(int(retries), 5))
        self.client = httpx.Client(
            base_url=(base_url or os.getenv("RIGOL_BASE_URL", "https://api.openai.com/v1")).rstrip("/") + "/",
            headers={"Authorization": "Bearer " + key},
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )
        self.planning_options = {}
        if self.client.base_url.host == "api.deepseek.com" and self.model == "deepseek-flash":
            effort = os.getenv("RIGOL_PLANNING_EFFORT", "low").strip().lower()
            if effort not in {"low", "high", "max", "default"}:
                raise AgentError("RIGOL_PLANNING_EFFORT 请使用 low、high、max 或 default")
            if effort != "default":
                self.planning_options["reasoning_effort"] = effort

    def plan_operation(self, messages):
        """Ask the text model for a compact operation plan.

        The planner receives summaries and state expectations only.  Images and
        click coordinates remain in the VLM/observation layer.
        """
        return self._request_json(messages, OperationPlan, "operation_plan", self.retries)

    def plan_retrieval(self, messages):
        # This optional, short request must not consume the operation retry budget.
        return self._request_json(messages, RetrievalPlan, "retrieval_plan", 0)

    def _request_json(self, messages, schema, name, retries):
        splitting = schema is RetrievalPlan
        if self.format == "json_schema":
            response_format = {"type": "json_schema", "json_schema": {
                "name": name,
                "schema": schema.model_json_schema(),
                "strict": False,
            }}
        else:
            response_format = {"type": "json_object"}
        normalized_messages = [self._normalize_message(message) for message in messages]
        options = {} if splitting else self.planning_options
        repair_requested = False
        for attempt in range(retries + 1):
            label = f"{self.model} → {self.client.base_url.host}（请求 {attempt + 1}/{retries + 1}）"
            chars = sum(len(part.get("text", "")) for msg in normalized_messages for part in msg["content"]
                        if isinstance(part, dict))
            if self.audit:
                self.audit("llm_request", {"model": self.model, "schema": name, "attempt": attempt + 1,
                           "input_chars": chars, **options, "messages": list(normalized_messages)})
            if self.progress:
                kind = "检索需求拆分" if splitting else "规划响应"
                mode = f"，推理强度 {options['reasoning_effort']}" if options else ""
                self.progress(f"{label}，输入 {chars} 字符{mode}，等待{kind}")
            started = time.perf_counter()
            try:
                response = self.client.post("chat/completions", json={
                    "model": self.model,
                    "messages": normalized_messages,
                    "response_format": response_format,
                    **options,
                }, timeout=httpx.Timeout(20.0, connect=8.0) if splitting else self.client.timeout)
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt < retries:
                        if self.progress:
                            self.progress(f"HTTP {response.status_code}，即将重试")
                        time.sleep(min(2 ** attempt, 4))
                        continue
                response.raise_for_status()
                body = response.json()
                choice = body["choices"][0]
                if choice.get("finish_reason") != "stop":
                    raise AgentError("模型输出被截断或未完成，请缩小任务后重试。")
                message = choice["message"]
                if message.get("refusal"):
                    raise AgentError("模型拒绝了该请求。")
                # Retain counts only. Never log provider reasoning or credentials.
                usage = body.get("usage") or {}
                counts = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                          "prompt_cache_hit_tokens", "prompt_cache_miss_tokens") if isinstance(usage.get(k), int)}
                reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
                if isinstance(reasoning, int):
                    counts["reasoning_tokens"] = reasoning
                if self.audit:
                    self.audit("llm_response", {"model": self.model, "schema": name, "attempt": attempt + 1,
                               "usage": counts, "output_chars": len(message.get("content") or ""),
                               "content": message.get("content"), "elapsed_s": time.perf_counter() - started})
                plan = schema.model_validate_json(message["content"])
                if self.progress:
                    kind = "检索需求" if splitting else ("手册补查请求" if plan.search_queries else "模型计划")
                    stats = "，".join(f"{label} {counts[key]}" for key, label in (
                        ("prompt_tokens", "输入"), ("completion_tokens", "输出"), ("reasoning_tokens", "其中推理"))
                        if key in counts)
                    self.progress(f"收到{kind}，本次请求耗时 {time.perf_counter() - started:.1f}s"
                                  + (f"（token 统计：{stats}）" if stats else ""))
                return plan
            except httpx.TransportError as exc:
                if isinstance(exc, httpx.ReadTimeout):
                    reason = "等待服务端响应数据超时"
                elif isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError)):
                    reason = "建立连接失败或超时，请检查 DNS、网络和 TLS"
                else:
                    reason = "传输中断或超时"
                detail = f"{label} {reason}（{type(exc).__name__}，本次耗时 {time.perf_counter() - started:.1f}s）"
                if attempt < retries:
                    if self.progress:
                        self.progress(f"{detail}，即将重试")
                    time.sleep(min(2 ** attempt, 4))
                    continue
                raise AgentError(detail) from None
            except httpx.HTTPStatusError as exc:
                detail = exc.response.text[:800].replace("\n", " ")
                raise AgentError(
                    f"模型 API 返回 HTTP {exc.response.status_code}；响应摘要：{detail}"
                ) from None
            except AgentError:
                raise
            except ValidationError as exc:
                detail = "；".join(
                    f"{'.'.join(map(str, item['loc'])) or '计划 JSON'}: {item['msg']}"
                    for item in exc.errors(include_input=False)[:5]
                )
                if not repair_requested and attempt < retries:
                    repair_requested = True
                    if self.progress:
                        self.progress("模型已响应，计划格式未通过校验，正在请求修正")
                    normalized_messages.append(self._normalize_message({
                        "role": "user",
                        "content": f"上一份操作计划未通过校验：{detail}。请按下列 schema 重新输出原任务的完整 JSON。"
                                   + json.dumps(schema.model_json_schema(), ensure_ascii=False),
                    }))
                    continue
                if splitting:
                    raise AgentError(f"检索需求校验失败：{detail}") from None
                raise AgentError(f"操作计划校验失败：{detail}；未执行任务。") from None
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise AgentError(f"规划 API 响应结构无效（{type(exc).__name__}: {exc}）；未执行任务。") from None
        raise AgentError("模型重试次数已耗尽。")

    @staticmethod
    def _normalize_message(message):
        content = message.get("content")
        if isinstance(content, str):
            return {
                **message,
                "content": [{"type": "text", "text": content}],
            }
        return message

    def close(self):
        self.client.close()
