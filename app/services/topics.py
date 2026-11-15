"""Chapters and lessons for the Lessons page.

app/data/topics.json (built by scripts/build_topics.py) gives every word in the word lists a
chapter and lesson ("Nouns" › "Food & drink"). Phrases from app/data/phrases.json go under
their category; other words and phrases go into "My words" / "My phrases".
"""

import json
from functools import cache
from pathlib import Path

from app.services.text_processor import normalize_word, tokenize
from models import Card

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

VOCAB_CHAPTERS = [
    "Nouns", "Verbs", "Adjectives", "Adverbs", "Pronouns", "Articles & determiners",
    "Prepositions", "Conjunctions", "Numbers", "Expressions", "Phrases", "Other",
]


@cache
def _topics() -> dict[str, list]:
    return json.loads((DATA_DIR / "topics.json").read_text(encoding="utf-8"))


@cache
def _phrase_lessons() -> dict[str, tuple[str, int]]:
    groups = json.loads((DATA_DIR / "phrases.json").read_text(encoding="utf-8"))
    return {normalize_word(text): (group["category"], i) for i, group in enumerate(groups) for text, _ in group["phrases"]}


def topic_for(word: str) -> tuple[str, str, int]:
    """(chapter, lesson, lesson order) for a vocabulary card."""
    key = normalize_word(word)
    if key in _topics():
        chapter, lesson, order = _topics()[key]
        return chapter, lesson, order
    if len(tokenize(word)) > 1:
        if key in _phrase_lessons():
            category, order = _phrase_lessons()[key]
            return "Phrases", category, order
        return "Phrases", "My phrases", 999
    return "Other", "My words", 0


def assign_topic(card: Card) -> None:
    if card.kind is None:
        card.chapter, card.lesson, card.lesson_order = topic_for(card.word)
