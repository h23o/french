"""The learning path: every lesson in a set order, grouped into units, like a course.

app/data/path.json lists the first units by hand, mixing vocabulary and grammar lessons.
Vocabulary lessons you have no cards for are skipped; every other lesson you do have cards
for follows in "More …" units, chapter by chapter. A lesson is done once each of its cards
has been reviewed at least once, and mastered once each is three weeks out; the first lesson
that isn't done is where you are.
"""

import json
from collections import defaultdict
from functools import cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services import grammar
from app.services.topics import VOCAB_CHAPTERS
from database import utcnow
from models import Card

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MASTERED_DAYS = 21
MORE_UNIT_SIZE = 5

ICONS = {
    "Family": "👪", "Jobs & work": "💼", "People": "🧑", "Food & drink": "🍎", "Animals": "🐶",
    "Body & health": "🩺", "Clothing": "👕", "Transport & travel": "🚆", "Home": "🏠",
    "School & learning": "🎒", "Time & calendar": "🕒", "Nature & weather": "🌳",
    "Places & buildings": "🏛️", "Money & shopping": "💶", "Sport & leisure": "⚽", "Arts & media": "🎨",
    "Technology": "💻", "Communication & language": "💬", "Feelings": "😊", "Society & politics": "⚖️",
    "Objects & materials": "🔧", "Actions & events": "🎬", "Ideas & thinking": "💡",
    "Qualities & amounts": "📏", "Other nouns": "📦",
    "Verbs": "⚡", "Adjectives": "✨", "Adverbs": "⏩", "Pronouns": "👤", "Articles & determiners": "🔤",
    "Prepositions": "📍", "Conjunctions": "🔗", "Numbers": "🔢", "Expressions": "❗", "Phrases": "🗣️",
    "Other": "📦", "grammar": "📘",
}


@cache
def _units() -> list[dict]:
    return json.loads((DATA_DIR / "path.json").read_text(encoding="utf-8"))


def _title(chapter: str, lesson: str) -> str:
    """ "Verbs 3" for numbered lessons; topic lessons keep their name ("Food & drink 2")."""
    if lesson.startswith("Lesson "):
        return f"{chapter} {lesson.removeprefix('Lesson ')}"
    return lesson


def _icon(chapter: str, lesson: str) -> str:
    if chapter == "Nouns":
        return ICONS.get(lesson.rstrip(" 0123456789").removesuffix(": more"), "📦")
    return ICONS.get(chapter, "📦")


def _stats(cards: list[tuple]) -> dict:
    now = utcnow()
    total = len(cards)
    seen = sum(1 for reviewed_at, _, _ in cards if reviewed_at is not None)
    mastered = sum(1 for _, interval, _ in cards if interval >= MASTERED_DAYS)
    due = sum(1 for _, _, next_review in cards if next_review <= now)
    status = "new" if seen == 0 else "mastered" if total and mastered == total else "done" if seen == total else "started"
    return {"total": total, "seen": seen, "mastered": mastered, "due": due, "status": status}


def build_path(db: Session) -> dict:
    by_lesson: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    lesson_order: dict[tuple[str, str], int] = {}
    rows = db.execute(select(Card.chapter, Card.lesson, Card.lesson_order, Card.kind, Card.reviewed_at, Card.interval, Card.next_review))
    reviews_due = 0
    now = utcnow()
    for chapter, lesson, order, kind, reviewed_at, interval, next_review in rows:
        key = ("grammar", lesson) if kind == "conjugation" else (chapter or "Other", lesson or "My words")
        by_lesson[key].append((reviewed_at, interval, next_review))
        lesson_order.setdefault(key, order or 0)
        if reviewed_at is not None and next_review <= now:
            reviews_due += 1

    grammar_lessons = {g["id"]: g for g in grammar.lessons()}
    used: set[tuple[str, str]] = set()

    def vocab(chapter: str, lesson: str) -> dict | None:
        cards = by_lesson.get((chapter, lesson))
        if not cards:
            return None
        used.add((chapter, lesson))
        return {"type": "vocab", "chapter": chapter, "lesson": lesson, "title": _title(chapter, lesson),
                "icon": _icon(chapter, lesson), **_stats(cards)}

    def drill(lesson_id: str) -> dict:
        g = grammar_lessons[lesson_id]
        used.add(("grammar", g["title"]))
        return {"type": "grammar", "chapter": "Grammar", "lesson": g["title"], "grammar_id": lesson_id,
                "title": g["title"], "icon": ICONS["grammar"], "added": bool(by_lesson.get(("grammar", g["title"]))),
                **_stats(by_lesson.get(("grammar", g["title"]), []))}

    units = []
    for unit in _units():
        lessons = [drill(name) if chapter == "grammar" else vocab(chapter, name) for chapter, name in unit["lessons"]]
        units.append({"title": unit["title"], "description": unit["description"], "lessons": [l for l in lessons if l]})

    # Grammar lessons not placed by hand, then everything else you have cards for, chapter by chapter.
    extra_grammar = [drill(g["id"]) for g in grammar.lessons() if ("grammar", g["title"]) not in used]
    if extra_grammar:
        units.append({"title": "More grammar", "description": "More conjugation practice.", "lessons": extra_grammar})
    chapter_order = {chapter: i for i, chapter in enumerate(VOCAB_CHAPTERS)}
    remaining = sorted(
        (key for key in by_lesson if key[0] != "grammar" and key not in used),
        key=lambda key: (chapter_order.get(key[0], 99), lesson_order[key], key[1]),
    )
    by_chapter: dict[str, list] = defaultdict(list)
    for chapter, lesson in remaining:
        by_chapter[chapter].append(vocab(chapter, lesson))
    for chapter, lessons in by_chapter.items():
        chunks = [lessons[i : i + MORE_UNIT_SIZE] for i in range(0, len(lessons), MORE_UNIT_SIZE)]
        for n, chunk in enumerate(chunks, start=1):
            title = f"More {chapter.lower()}" + (f" {n}" if len(chunks) > 1 else "")
            units.append({"title": title, "description": f"The rest of your {chapter.lower()}, most common first.", "lessons": chunk})

    units = [u for u in units if u["lessons"]]
    current = next(
        ([u, l] for u, unit in enumerate(units) for l, lesson in enumerate(unit["lessons"]) if lesson["status"] in ("new", "started")),
        None,
    )
    return {"units": units, "current": current, "reviews_due": reviews_due}
