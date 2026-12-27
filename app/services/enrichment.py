"""Fill in dictionary data (inflected forms, phrase alternatives, gender, IPA) and example
sentence translations for saved cards, and give cards their place on the Lessons page."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select

from app.services.external_api import fetch_phrase_forms, fetch_sentence_translation, fetch_word_info
from app.services.text_processor import tokenize
from app.services.topics import assign_topic
from database import SessionLocal
from models import Card

logger = logging.getLogger(__name__)


def is_phrase(word: str) -> bool:
    return len(tokenize(word)) > 1


async def fetch_card_data(word: str) -> dict | None:
    """Gender, forms and (for multi-word cards) phrase alternatives; None if the dictionary was unreachable."""
    if not is_phrase(word):
        info = await fetch_word_info(word)
        return info and {**info, "phrase_forms": None}
    info, phrase_forms = await asyncio.gather(fetch_word_info(word), fetch_phrase_forms(word))
    if info is None or phrase_forms is None:
        return None
    return {**info, "phrase_forms": phrase_forms}


def apply_card_data(card: Card, data: dict | None, fill_gender: bool) -> None:
    """Store fetched data on a card; with data=None it stays unfetched (NULL) for a retry at startup."""
    if data is None:
        return
    card.forms = data["forms"]
    card.phrase_forms = data["phrase_forms"]
    card.ipa = data.get("ipa", "")
    if fill_gender and card.gender is None:
        card.gender = data["gender"]


def needs_data(card_word: str, forms, phrase_forms, ipa) -> bool:
    return forms is None or ipa is None or (phrase_forms is None and is_phrase(card_word))


def assign_missing_topics() -> None:
    """Lessons for cards saved before there were lessons (no network needed)."""
    with SessionLocal() as db:
        cards = db.scalars(select(Card).where(Card.chapter.is_(None), Card.kind.is_(None))).all()
        for card in cards:
            assign_topic(card)
        db.commit()


def mark_reviewed_cards() -> None:
    """Fill reviewed_at for cards reviewed before it was recorded. A card that has never been
    reviewed is still due from when it was saved; a review always schedules it later."""
    with SessionLocal() as db:
        cards = db.scalars(select(Card).where(Card.reviewed_at.is_(None))).all()
        for card in cards:
            if card.repetitions > 0 or card.next_review > card.created_at + timedelta(hours=1):
                card.reviewed_at = card.next_review - timedelta(days=card.interval)
        db.commit()


WORKERS = 2  # the free APIs rate-limit; leave room for lookups made while you use the app
PAUSE = 0.5  # seconds between a worker's requests


async def _run(jobs, work) -> None:
    """Run `work(job)` over jobs a few at a time; stop early if it returns False (upstream down)."""
    queue = list(reversed(jobs))
    stop = asyncio.Event()

    async def worker():
        while queue and not stop.is_set():
            if await work(queue.pop()) is False:
                stop.set()
            await asyncio.sleep(PAUSE)

    await asyncio.gather(*(worker() for _ in range(WORKERS)))


async def enrich_missing_cards() -> None:
    """Fetch data for cards that don't have it yet (older cards, or saves made while offline)."""
    with SessionLocal() as db:
        rows = db.execute(select(Card.id, Card.word, Card.forms, Card.phrase_forms, Card.ipa, Card.kind)).all()
        examples = db.execute(
            select(Card.id, Card.example_sentence).where(Card.example_sentence.is_not(None), Card.example_translation.is_(None))
        ).all()
    pending = [(i, w) for i, w, forms, pf, ipa, kind in rows if kind is None and needs_data(w, forms, pf, ipa)]
    if pending or examples:
        logger.info("Fetching dictionary data for %d card(s), example translations for %d", len(pending), len(examples))

    async def word_data(job):
        card_id, word = job
        data = await fetch_card_data(word)
        if data is None:
            return False  # dictionary unreachable; try again next startup
        with SessionLocal() as db:
            card = db.get(Card, card_id)
            if card is not None and card.word == word:  # not deleted or renamed meanwhile
                apply_card_data(card, data, fill_gender=True)
                db.commit()

    async def example_translation(job):
        card_id, sentence = job
        english = await fetch_sentence_translation(sentence)
        if english is None:
            return False
        with SessionLocal() as db:
            card = db.get(Card, card_id)
            if card is not None and card.example_sentence == sentence:
                card.example_translation = english
                db.commit()

    await _run(pending, word_data)
    await _run(examples, example_translation)


SCREEN_BATCH = 20  # pairs per request: few requests, well inside the free tier's daily token limit
# Groq's free tier allows about 8,000 tokens a minute, shared with the Speak tutor and answer checks;
# a batch uses ~2,500, so one batch every 30 s leaves room for both.
SCREEN_PAUSE = 30.0
SCREEN_RETRIES = 5


async def screen_examples(limit: int | None = None) -> tuple[int, int]:
    """Mark each card's example as "ok" or "loose" for the Sentences exercise, using the cloud
    tutor model. Only unchecked examples are sent, so this picks up where it stopped.
    Returns (checked, loose)."""
    from app.services import tutor

    with SessionLocal() as db:
        rows = db.execute(
            select(Card.id, Card.example_translation, Card.example_sentence)
            .where(Card.example_check.is_(None), Card.example_sentence.is_not(None),
                   Card.example_translation.is_not(None), Card.example_translation != "")
        ).all()
    rows = rows[:limit] if limit else rows
    checked = loose = 0
    for start in range(0, len(rows), SCREEN_BATCH):
        batch = [(i, en, fr) for i, en, fr in rows[start : start + SCREEN_BATCH]]
        verdicts = None
        for attempt in range(SCREEN_RETRIES):
            try:
                verdicts = await tutor.screen_pairs(batch)
                break
            except tutor.TutorError as exc:
                if "429" not in str(exc) and "longer than" not in str(exc):
                    logger.info("Stopped screening example sentences: %s", exc)
                    return checked, loose
                await asyncio.sleep(SCREEN_PAUSE * (attempt + 1))  # rate limited: wait it out
        if verdicts is None:
            logger.info("Stopped screening example sentences: still rate limited")
            break
        with SessionLocal() as db:
            for card_id, english, french in batch:
                card = db.get(Card, card_id)
                # Skip cards whose example changed meanwhile.
                if card_id in verdicts and card and card.example_sentence == french and card.example_translation == english:
                    card.example_check = "ok" if verdicts[card_id] else "loose"
                    checked += 1
                    loose += not verdicts[card_id]
            db.commit()
        await asyncio.sleep(SCREEN_PAUSE)
    if checked:
        logger.info("Screened %d example sentences, %d too loose for the Sentences exercise", checked, loose)
    return checked, loose
