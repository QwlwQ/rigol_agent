"""Provider boundary: standard HTTP only; no provider SDK leaks."""
import json
import os
import time
from pathlib import Path
import httpx
from pydantic import ValidationError
from models.errors import AgentError
from models.operation import OperationPlan


def _load_project_env() -> None:
    """Load the project .env when python-dotenv is unavailable."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
        return
    except ImportError:
        pass

    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = value


class LLMClient:
    def __init__(self, *, model=None, base_url=None, api_key=None, timeout=30,
                 retries=2, structured_output="json_object", transport=None):
        _load_project_env()
        self.model = model or os.getenv("RIGOL_MODEL")
        key = api_key or os.getenv("RIGOL_API_KEY")
        if not key or not self.model:
            raise AgentError("请配置 RIGOL_API_KEY 和 RIGOL_MODEL。")
        if structured_output not in {"json_object", "json_schema"}:
            raise AgentError("未知 structured_output 配置")
        self.format = structured_output
        self.retries = max(0, min(int(retries), 5))
        self.client = httpx.Client(
            base_url=(base_url or os.getenv("RIGOL_BASE_URL", "https://api.openai.com/v1")).rstrip("/") + "/",
            headers={"Authorization": "Bearer " + key},
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )

    def plan_operation(self, messages):
        """Ask the text model for a compact operation plan.

        The planner receives summaries and state expectations only.  Images and
        click coordinates remain in the VLM/observation layer.
        """
        if self.format == "json_schema":
            response_format = {"type": "json_schema", "json_schema": {
                "name": "operation_plan",
                "schema": OperationPlan.model_json_schema(),
                "strict": False,
            }}
        else:
            response_format = {"type": "json_object"}
        normalized_messages = [self._normalize_message(message) for message in messages]
        repair_requested = False
        for attempt in range(self.retries + 1):
            try:
                response = self.client.post("chat/completions", json={
                    "model": self.model,
                    "messages": normalized_messages,
                    "response_format": response_format,
                })
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt < self.retries:
                        time.sleep(min(2 ** attempt, 4))
                        continue
                response.raise_for_status()
                choice = response.json()["choices"][0]
                if choice.get("finish_reason") != "stop":
                    raise AgentError("模型输出被截断或未完成，请缩小任务后重试。")
                message = choice["message"]
                if message.get("refusal"):
                    raise AgentError("模型拒绝了该请求。")
                return OperationPlan.model_validate_json(message["content"])
            except httpx.TransportError:
                if attempt < self.retries:
                    time.sleep(min(2 ** attempt, 4))
                    continue
                raise AgentError("模型连接失败或超时，请检查网络和 API 地址。") from None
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
                if not repair_requested and attempt < self.retries:
                    repair_requested = True
                    normalized_messages.append(self._normalize_message({
                        "role": "user",
                        "content": f"上一份操作计划未通过校验：{detail}。请按下列 schema 重新输出原任务的完整 JSON。"
                                   + json.dumps(OperationPlan.model_json_schema(), ensure_ascii=False),
                    }))
                    continue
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
