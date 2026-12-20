from __future__ import annotations

from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

from ..core.prompts import CONVERSATION_RESPONDER_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider


RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {"reply": {"type": "string", "minLength": 1}},
    "required": ["reply"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ConversationReply:
    text: str


class LLMConversationResponder:
    """处理非购物对话，且不虚构工具计划。"""

    def __init__(self, provider: BaseLLMProvider, agent_instructions: str = "") -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions

    async def respond(
        self,
        message: str,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> ConversationReply:
        safe_history = history if isinstance(history, list) else []
        messages = [
            LLMMessage(
                "system",
                CONVERSATION_RESPONDER_PROMPT.render(self.agent_instructions),
            )
        ]
        for turn in safe_history[-6:]:
            user = turn.get("user") if isinstance(turn, dict) else None
            assistant = turn.get("assistant") if isinstance(turn, dict) else None
            if isinstance(user, str) and user.strip():
                messages.append(LLMMessage("user", user.strip()[:2000]))
            if isinstance(assistant, str) and assistant.strip():
                messages.append(LLMMessage("assistant", assistant.strip()[:3000]))
        messages.append(LLMMessage("user", message))
        data = await self.provider.complete_json(
            messages,
            RESPONSE_SCHEMA,
            max_tokens=350,
            temperature=0.2,
        )
        reply = data.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            raise ValueError("conversation responder returned an empty reply")
        return ConversationReply(reply.strip())
