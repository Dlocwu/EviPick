from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from typing import (
    Any,
    Dict,
    Optional,
)

from .transport import Transport, post_json
from .schemas import (
    JsonSchema,
    LLMMessage,
    LLMProviderError,
    LLMResponse,
    Messages,
)


def _responses_content(message: LLMMessage) -> Any:
    """OpenAI Responses API 的多模态内容：文本 + 图片 URL。"""
    if not message.images:
        return message.content
    blocks: list = [{"type": "input_text", "text": message.content}]
    for url in message.images:
        blocks.append({"type": "input_image", "image_url": url})
    return blocks


def _chat_message(message: LLMMessage) -> Dict[str, Any]:
    """Chat Completions 兼容格式的多模态消息。"""
    if not message.images:
        return {"role": message.role, "content": message.content}
    content: list = [{"type": "text", "text": message.content}]
    for url in message.images:
        content.append({"type": "image_url", "image_url": {"url": url}})
    return {"role": message.role, "content": content}


def _anthropic_content(message: LLMMessage) -> Any:
    if not message.images:
        return message.content
    blocks: list = [{"type": "text", "text": message.content}]
    for url in message.images:
        blocks.append({"type": "image", "source": {"type": "url", "url": url}})
    return blocks


class BaseLLMProvider(ABC):
    provider_name = "base"

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str,
        timeout_seconds: float = 60.0,
        transport: Optional[Transport] = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key must not be empty")
        if not model:
            raise ValueError("model must not be empty")
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    @abstractmethod
    async def complete(
        self,
        messages: Messages,
        max_tokens: int = 2048,
        temperature: Optional[float] = None,
        json_schema: Optional[JsonSchema] = None,
    ) -> LLMResponse:
        raise NotImplementedError

    async def complete_json(
        self,
        messages: Messages,
        json_schema: JsonSchema,
        max_tokens: int = 2048,
        temperature: Optional[float] = None,
    ) -> Dict[str, Any]:
        for attempt in range(2):
            attempt_max_tokens = max_tokens if attempt == 0 else min(max_tokens * 2, 4096)
            try:
                response = await self.complete(
                    messages, attempt_max_tokens, temperature, json_schema
                )
                value = _json_object(response.text)
                return value
            except LLMProviderError as exc:
                if not exc.retryable or attempt == 1:
                    raise
                await asyncio.sleep(0.1)
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                if attempt == 1:
                    raise LLMProviderError(
                        self.provider_name, "model returned invalid JSON", retryable=True
                    ) from exc
                await asyncio.sleep(0.1)
        raise LLMProviderError(self.provider_name, "provider returned no response", retryable=True)


class OpenAIProvider(BaseLLMProvider):
    provider_name = "openai"

    async def complete(
        self,
        messages: Messages,
        max_tokens: int = 2048,
        temperature: Optional[float] = None,
        json_schema: Optional[JsonSchema] = None,
    ) -> LLMResponse:
        instructions = "\n\n".join(
            message.content for message in messages if message.role in {"system", "developer"}
        )
        input_messages = [
            {"role": message.role, "content": _responses_content(message)}
            for message in messages
            if message.role not in {"system", "developer"}
        ]
        payload: Dict[str, Any] = {
            "model": self.model,
            "input": input_messages,
            "max_output_tokens": max_tokens,
            "store": False,
        }
        if instructions:
            payload["instructions"] = instructions
        if temperature is not None:
            payload["temperature"] = temperature
        if json_schema is not None:
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "evipick_output",
                    "strict": True,
                    "schema": json_schema,
                }
            }
        data = await post_json(
            self.provider_name,
            self.base_url + "/responses",
            {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
            payload,
            self.timeout_seconds,
            self.transport,
        )
        text = data.get("output_text") or _openai_output_text(data)
        if not text:
            raise LLMProviderError(
                self.provider_name, "response contained no output text", retryable=True
            )
        usage = data.get("usage") or {}
        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model", self.model)),
            text=text,
            response_id=data.get("id"),
            finish_reason=data.get("status"),
            usage={
                "input_tokens": int(usage.get("input_tokens", 0)),
                "output_tokens": int(usage.get("output_tokens", 0)),
                "total_tokens": int(usage.get("total_tokens", 0)),
            },
            raw=data,
        )


class OpenAICompatibleProvider(BaseLLMProvider):
    """供 DeepSeek 和 GLM 使用的 Chat Completions 适配器。"""

    def __init__(self, provider_name: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.provider_name = provider_name

    async def complete(
        self,
        messages: Messages,
        max_tokens: int = 2048,
        temperature: Optional[float] = None,
        json_schema: Optional[JsonSchema] = None,
    ) -> LLMResponse:
        request_messages = [_chat_message(message) for message in messages]
        if json_schema is not None and not any(
            "json" in message.content.lower() for message in messages
        ):
            # DeepSeek 要求提示词显式提及 JSON，否则会拒绝
            # response_format=json_object。此保护放在模型服务层，避免新增的
            # 结构化角色意外触发 HTTP 400。
            request_messages.insert(
                0,
                {
                    "role": "system",
                    "content": "Return a valid JSON object that conforms to the requested schema.",
                },
            )
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": request_messages,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if json_schema is not None:
            # 两个模型服务都支持 JSON 对象模式；调用方仍会防御性地归一化结果结构。
            payload["response_format"] = {"type": "json_object"}
        data = await post_json(
            self.provider_name,
            self.base_url + "/chat/completions",
            {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
            payload,
            self.timeout_seconds,
            self.transport,
        )
        choice = data["choices"][0]
        text = choice["message"].get("content")
        if not text:
            raise LLMProviderError(
                self.provider_name, "response contained no output text", retryable=True
            )
        usage = data.get("usage") or {}
        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model", self.model)),
            text=text,
            response_id=data.get("id"),
            finish_reason=choice.get("finish_reason"),
            usage={
                "input_tokens": int(usage.get("prompt_tokens", 0)),
                "output_tokens": int(usage.get("completion_tokens", 0)),
                "total_tokens": int(usage.get("total_tokens", 0)),
            },
            raw=data,
        )


class AnthropicProvider(BaseLLMProvider):
    provider_name = "anthropic"

    async def complete(
        self,
        messages: Messages,
        max_tokens: int = 2048,
        temperature: Optional[float] = None,
        json_schema: Optional[JsonSchema] = None,
    ) -> LLMResponse:
        system = "\n\n".join(
            message.content for message in messages if message.role in {"system", "developer"}
        )
        conversation = [
            {"role": message.role, "content": _anthropic_content(message)}
            for message in messages
            if message.role in {"user", "assistant"}
        ]
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": conversation,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if system:
            payload["system"] = system
        if temperature is not None:
            payload["temperature"] = temperature
        if json_schema is not None:
            payload["output_config"] = {
                "format": {"type": "json_schema", "schema": json_schema}
            }
        data = await post_json(
            self.provider_name,
            self.base_url + "/v1/messages",
            {
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            payload,
            self.timeout_seconds,
            self.transport,
        )
        blocks = data.get("content", [])
        text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        if not text:
            raise LLMProviderError(
                self.provider_name, "response contained no output text", retryable=True
            )
        usage = data.get("usage") or {}
        input_tokens = int(usage.get("input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model", self.model)),
            text=text,
            response_id=data.get("id"),
            finish_reason=data.get("stop_reason"),
            usage={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            },
            raw=data,
        )


def _openai_output_text(data: Dict[str, Any]) -> str:
    parts = []
    for item in data.get("output", []):
        if item.get("type") != "message":
            continue
        for block in item.get("content", []):
            if block.get("type") == "output_text" and block.get("text"):
                parts.append(block["text"])
    return "".join(parts)


def _json_object(text: str) -> Dict[str, Any]:
    clean = text.strip()
    if clean.startswith("```") and clean.endswith("```"):
        clean = clean[3:-3].strip()
        if clean.lower().startswith("json"):
            clean = clean[4:].lstrip()
    value = json.loads(clean)
    if not isinstance(value, dict):
        raise ValueError("JSON response must be an object")
    return value
