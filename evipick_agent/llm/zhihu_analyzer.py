from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    List,
)

from ..core.models import Goal
from ..core.prompts import ZHIHU_ANALYZER_PROMPT
from .schemas import LLMMessage
from .providers import BaseLLMProvider


ZHIHU_ANALYSIS_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "recommendations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "model": {"type": "string", "minLength": 1},
                    "fit_reason": {"type": "string", "minLength": 1},
                    "pros": {"type": "array", "items": {"type": "string"}},
                    "cons": {"type": "array", "items": {"type": "string"}},
                    "evidence_note_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": [
                    "model",
                    "fit_reason",
                    "pros",
                    "cons",
                    "evidence_note_ids",
                    "confidence",
                ],
                "additionalProperties": False,
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["recommendations", "summary"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ZhihuAnalysis:
    models: List[Dict[str, Any]]
    summary: str
    candidate_count: int

    def trace(self) -> Dict[str, Any]:
        return {
            "source": "llm",
            "candidate_count": self.candidate_count,
            "selected_count": len(self.models),
            "selected_models": [item["model"] for item in self.models],
        }


class LLMZhihuEvidenceAnalyzer:
    """根据 Goal 对知乎候选项排序，同时保留来源引用。"""

    def __init__(self, provider: BaseLLMProvider, agent_instructions: str = "") -> None:
        self.provider = provider
        self.agent_instructions = agent_instructions

    async def analyze(
        self,
        goal: Goal,
        notes: List[Dict[str, Any]],
        candidates: List[Dict[str, Any]],
        top_k: int = 3,
    ) -> ZhihuAnalysis:
        safe_notes = _safe_notes(notes)
        candidate_by_name = {
            str(item.get("model", "")).strip(): item
            for item in candidates
            if isinstance(item, dict) and str(item.get("model", "")).strip()
        }
        if not safe_notes or not candidate_by_name:
            raise ValueError("zhihu analysis requires cited notes and model candidates")

        payload = {
            "goal": {
                "raw_text": goal.raw_text,
                "category": goal.category,
                "keyword": goal.keyword,
                "search_query": goal.search_query,
                "platform": goal.platform,
                "budget_min_cents": goal.budget_min_cents,
                "budget_max_cents": goal.budget_max_cents,
                "features": goal.features,
            },
            "candidate_models": list(candidate_by_name),
            "notes": safe_notes,
            "top_k": max(1, min(int(top_k), 3)),
        }
        messages = [
            LLMMessage(
                "system",
                ZHIHU_ANALYZER_PROMPT.render(self.agent_instructions),
            ),
            LLMMessage("user", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
        ]
        data = await self.provider.complete_json(
            messages, ZHIHU_ANALYSIS_SCHEMA, max_tokens=1500, temperature=0
        )
        raw_recommendations = data.get("recommendations")
        if not isinstance(raw_recommendations, list):
            raise ValueError("zhihu recommendations must be a list")

        notes_by_id = {item["note_id"]: item for item in safe_notes}
        selected: List[Dict[str, Any]] = []
        seen = set()
        for raw in raw_recommendations:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("model", "")).strip()
            if name not in candidate_by_name or name in seen:
                continue
            candidate = candidate_by_name[name]
            candidate_urls = {
                str(url)
                for url in candidate.get("evidence_urls", [])
                if isinstance(url, str)
            }
            cited_ids = []
            for note_id in raw.get("evidence_note_ids", []):
                key = str(note_id).strip()
                note = notes_by_id.get(key)
                if note is None:
                    continue
                if note["url"] in candidate_urls or _note_matches_model(note, name):
                    cited_ids.append(key)
            cited_ids = list(dict.fromkeys(cited_ids))[:3]
            if not cited_ids:
                continue
            reason = _text(
                raw.get("fit_reason")
                or raw.get("best_for")
                or raw.get("reason")
                or raw.get("summary")
                or raw.get("caveats"),
                300,
            )
            if not reason:
                reason = "公开点评样本中多次提及，与当前需求相关。"
            base = dict(candidate)
            base.update(
                {
                    "fit_reason": reason,
                    "pros": _string_list(raw.get("pros"), 4),
                    "cons": _string_list(raw.get("cons"), 4),
                    "confidence": _confidence(raw.get("confidence")),
                    "evidence_note_ids": cited_ids,
                    "evidence_urls": [notes_by_id[note_id]["url"] for note_id in cited_ids],
                    "evidence_posts": [
                        {
                            "title": notes_by_id[note_id]["title"] or "知乎公开回答",
                            "url": notes_by_id[note_id]["url"],
                        }
                        for note_id in cited_ids
                    ],
                    "analysis_source": "llm",
                }
            )
            selected.append(base)
            seen.add(name)
            if len(selected) >= payload["top_k"]:
                break
        if not selected:
            raise ValueError("llm did not return any valid cited zhihu recommendation")
        summary_text = data.get("summary")
        if not summary_text and raw_recommendations:
            first = raw_recommendations[0]
            if isinstance(first, dict):
                summary_text = first.get("summary") or first.get("caveats")
        return ZhihuAnalysis(
            selected,
            _text(summary_text, 500),
            len(candidate_by_name),
        )


def _safe_notes(notes: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    result: List[Dict[str, str]] = []
    for note in notes[:20]:
        if not isinstance(note, dict):
            continue
        note_id = str(note.get("note_id", "")).strip()
        url = str(note.get("url", "")).strip()
        if not note_id or not url.startswith(("https://", "http://")):
            continue
        result.append(
            {
                "note_id": note_id,
                "title": _text(note.get("title"), 160),
                "text": _text(note.get("text"), 1200),
                "url": url,
            }
        )
    return result


def _squash(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "").lower())


def _note_matches_model(note: Dict[str, str], model: str) -> bool:
    text = _squash("%s %s" % (note.get("title", ""), note.get("text", "")))
    if not text:
        return False
    target = _squash(model)
    if target and target in text:
        return True
    tokens = [token for token in str(model).lower().split() if re.search(r"[a-z0-9]", token)]
    return bool(tokens) and all(token in text for token in tokens)


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _string_list(value: Any, limit: int) -> List[str]:
    if not isinstance(value, list):
        return []
    return [text for text in (_text(item, 160) for item in value[:limit]) if text]


def _confidence(value: Any) -> float:
    if not isinstance(value, (int, float)):
        return 0.5
    return max(0.0, min(float(value), 1.0))
