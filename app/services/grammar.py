"""Grammar lessons (app/data/grammar.json) and the conjugation drill cards made from them.

A drill is a real sentence from Tatoeba with one verb form blanked out: "Nous ___ (parler)
français." The verb tables come from the dictionary; one card is made per person (je, tu,
il/elle, nous, vous, ils/elles) and verb, each with its own sentence.
"""

import asyncio
import json
import re
from functools import cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.external_api import ExternalAPIError, _client, fetch_conjugation, fetch_examples
from app.services.text_processor import normalize_word, tokenize
from app.services.topics import _topics
from database import utcnow
from models import Card

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TENSE_NAMES = {"present": "présent", "futur_proche": "futur proche", "passe_recent": "passé récent"}
MAX_SENTENCE = 110  # characters; short sentences make better drills


@cache
def lessons() -> list[dict]:
    return json.loads((DATA_DIR / "grammar.json").read_text(encoding="utf-8"))


def lesson_by_id(lesson_id: str) -> dict | None:
    return next((lesson for lesson in lessons() if lesson["id"] == lesson_id), None)


def _phrases(subject: str, form: str, tense: str) -> list[str]:
    """What to search Tatoeba for: "il parle" / "elle parle", "j'aime", "je viens de"."""
    subjects = subject.split("/")
    joined = [f"{s}{form}" if s.endswith("'") else f"{s} {form}" for s in subjects]
    if tense == "passe_recent":
        joined = [f"{p} de" for p in joined]
    return joined


def _fits(sentence: str, phrase: str, tense: str) -> bool:
    match = re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", sentence, re.IGNORECASE)
    if not match or len(sentence) > MAX_SENTENCE:
        return False
    if tense == "futur_proche":
        # aller + infinitive ("je vais manger"), not aller as "to go somewhere" ("je vais à Paris").
        after = sentence[match.end():]
        return re.match(r"\s+(?:\w+\s+)?\w+(?:er|ir|re|oir)\b", after) is not None
    return True


def _plainness(sentence: str, forms: set[str]) -> tuple[float, int]:
    """How everyday a sentence is: the share of its words in the word lists (so "J'aime sextoter."
    loses to "J'aime le chocolat."), then shortness. Inflections are matched loosely."""
    known = _topics()
    words = [normalize_word(t).rstrip("'") for t in tokenize(sentence)]
    def common(w):
        return w in forms or any(w[: len(w) - n] in known for n in (0, 1, 2, 3) if len(w) - n >= 2) or len(w) <= 2
    return sum(map(common, words)) / max(len(words), 1), -len(sentence)


async def _drills_for_verb(client, lesson: dict, verb: str, order: int) -> tuple[list[Card], list[str]]:
    table = await fetch_conjugation(verb)
    if table is None:
        return [], [verb]
    present = next(t for t in table["tenses"] if t["name"] == "Présent")
    conjugation = " · ".join(f"{row['subject']}{'' if row['subject'].endswith(chr(39)) else ' '}{row['form']}" for row in present["rows"])
    tense = lesson["tense"]
    label = TENSE_NAMES[tense]
    cards, missing, used = [], [], set()
    for row in present["rows"]:
        form = row["form"].split(" / ")[0]
        person = row["subject"].rstrip("'") if row["subject"] != "j'" else "je"
        found = None
        for phrase in _phrases(row["subject"], form, tense):
            all_forms = {r["form"].split(" / ")[0] for r in present["rows"]} | {verb}
            # Exact forms first; Tatoeba's normal search also matches other tenses ("nous finirons").
            for exact in (True, False):
                try:
                    examples = await fetch_examples(client, phrase, count=10, word_count="3-20" if exact else "3-14", exact=exact)
                except ExternalAPIError:
                    examples = []
                fitting = [ex for ex in examples if ex["french"] not in used and _fits(ex["french"], phrase, tense)]
                found = max(fitting, key=lambda ex: _plainness(ex["french"], all_forms), default=None)
                if found:
                    break
            if found:
                break
        if not found:
            missing.append(f"{row['subject']} {form}".replace("' ", "'"))
            continue
        used.add(found["french"])
        cards.append(Card(
            kind="conjugation",
            word=verb,
            translation=found["english"],
            example_sentence=found["french"],
            example_translation=found["english"],
            forms=[form],
            ipa="",
            chapter="Grammar",
            lesson=lesson["title"],
            lesson_order=order,
            note=f"{verb} · {label} · {person}\n{verb} (présent): {conjugation}",
            next_review=utcnow(),
        ))
    return cards, missing


async def add_lesson(db: Session, lesson: dict) -> dict:
    """Create the lesson's drill cards, skipping any it already has."""
    order = lessons().index(lesson)
    existing = {
        note.split("\n")[0]
        for note in db.scalars(select(Card.note).where(Card.kind == "conjugation", Card.lesson == lesson["title"]))
        if note
    }
    async with _client() as client:
        results = await asyncio.gather(*(_drills_for_verb(client, lesson, verb, order) for verb in lesson["verbs"]))
    added, missing = 0, []
    for cards, lacking in results:
        missing += lacking
        for card in cards:
            if card.note.split("\n")[0] not in existing:
                db.add(card)
                added += 1
    db.commit()
    return {"added": added, "missing": missing}
