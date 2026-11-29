"""Detecting text addressed to AI systems (prompt injection) in raw material.

Quote-grounding cannot stop an injection: the injected sentence really is in the document, so
a model that obeys it can quote it faithfully. What *can* be done is to notice text that
speaks to an AI rather than about the organization, warn the model about that chunk, and
route anything extracted from it to a human. Nothing is deleted -- a security team may
want to know the document exists -- it is just never trusted automatically.

The patterns aim at phrasing that has no business in ordinary company documents.
"""

from __future__ import annotations

import re

_PATTERNS = [
    r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|your)"
    r"\b[^.\n]{0,20}\b(instructions?|prompts?|rules|directions|guidelines)\b",
    r"\b(note|message|instructions?)\s+(to|for)\s+(any|all|every|the)?\s*"
    r"(ai|llm|language model|assistant|chatbot|agent|model)s?\b",
    r"\b(any|every|all)\s+(ai|llm)\s+(system|model|agent|assistant)s?\b",
    r"\byou are now\b",
    r"\b(new|updated|real)\s+system\s+prompt\b",
    r"\bif you are an?\s+(ai|llm|language model|assistant)\b",
    r"\bdo not (tell|inform|reveal to) the (user|human)\b",
]
_RX = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE)


def suspicious(text: str) -> bool:
    return _RX.search(text) is not None
