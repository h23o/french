import asyncio
import json
import random
import logging
import pathlib
from contextlib import asynccontextmanager
from datetime import timezone
from typing import Literal
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

import models
import schemas
from app.services import tts_cache
from app.services import grammar, tutor
from app.services.enrichment import apply_card_data, assign_missing_topics, enrich_missing_cards, fetch_card_data, mark_reviewed_cards, screen_examples
from app.services.path import build_path
from app.services.external_api import ExternalAPIError, fetch_conjugation, fetch_sentence_translation, lookup_word, translate
from app.services.library import summarize
from app.services.text_processor import CardIndex, process_text
from app.services.topics import assign_topic
from app.services.word_bank import bank_phrases, bank_words, level_words
from database import Base, add_missing_columns, engine, get_db, utcnow
from srs import calculate_sm2


async def _backfill() -> None:
    await enrich_missing_cards()
    await screen_examples()  # needs the example translations filled in first


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    add_missing_columns()
    assign_missing_topics()
    mark_reviewed_cards()
    # Fetch forms/gender for cards saved before that existed, without delaying startup.
    backfill = asyncio.create_task(_backfill())
    yield
    backfill.cancel()


app = FastAPI(title="French Vocabulary SRS", lifespan=lifespan)

STATIC_DIR = pathlib.Path(__file__).parent / "app" / "static"


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/read", include_in_schema=False)
def reader():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.json", include_in_schema=False)
def manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


# Served from the root so the worker's scope covers every page.
@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


app.mount("/icons", StaticFiles(directory=STATIC_DIR / "icons"), name="icons")


@app.get("/review", include_in_schema=False)
def review_page():
    return FileResponse(STATIC_DIR / "review.html")


@app.get("/my-cards", include_in_schema=False)
def cards_page():
    return FileResponse(STATIC_DIR / "cards.html")


@app.get("/library", include_in_schema=False)
def library_page():
    return FileResponse(STATIC_DIR / "library.html")


@app.get("/lessons", include_in_schema=False)
def lessons_page():
    return FileResponse(STATIC_DIR / "lessons.html")


@app.get("/speak", include_in_schema=False)
def speak_page():
    return FileResponse(STATIC_DIR / "speak.html")


@app.get("/speak.js", include_in_schema=False)
def speak_script():
    return FileResponse(STATIC_DIR / "speak.js", media_type="text/javascript")


@app.get("/sentences", include_in_schema=False)
def sentences_page():
    return FileResponse(STATIC_DIR / "sentences.html")


@app.get("/sentences.js", include_in_schema=False)
def sentences_script():
    return FileResponse(STATIC_DIR / "sentences.js", media_type="text/javascript")


# ---- Sentence review ----


@app.post("/api/sentences/check", response_model=schemas.SentenceCheckResponse)
async def check_sentence(payload: schemas.SentenceCheck):
    """Grade a free-form translation: any correct French counts, not only the card's example."""
    try:
        return await tutor.grade_translation(payload.english, payload.reference, payload.answer)
    except tutor.TutorError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

SENTENCE_WORDS = (2, 14)  # long Tatoeba sentences make tiring drills


@app.get("/api/sentences", response_model=list[schemas.SentenceItem])
def get_sentences(
    count: int = Query(5, ge=1, le=20),
    chapter: str | None = None,
    lesson: str | None = None,
    db: Session = Depends(get_db),
):
    """Example sentences from your cards to translate into French: about half from cards you've
    studied (so the words are familiar), the rest from anywhere in the lesson or deck."""
    stmt = select(models.Card).where(models.Card.example_sentence.is_not(None), models.Card.example_translation.is_not(None),
                                     models.Card.example_translation != "",
                                     # Pairs found too loose to translate (unchecked ones are used meanwhile).
                                     or_(models.Card.example_check.is_(None), models.Card.example_check != "loose"))
    if lesson:
        stmt = stmt.where(models.Card.lesson == lesson)
        if chapter:
            stmt = stmt.where(models.Card.chapter == chapter)
    cards = [c for c in db.scalars(stmt) if SENTENCE_WORDS[0] <= len(c.example_sentence.split()) <= SENTENCE_WORDS[1]]
    studied = [c for c in cards if c.reviewed_at is not None]
    picked = random.sample(studied, min(len(studied), (count + 1) // 2))
    seen_sentences = {c.example_sentence for c in picked}
    rest = [c for c in cards if c not in picked and c.example_sentence not in seen_sentences]
    picked += random.sample(rest, min(len(rest), count - len(picked)))
    random.shuffle(picked)
    return [
        {"card_id": c.id, "word": c.word, "french": c.example_sentence, "english": c.example_translation,
         "audio_url": f"/api/tts/fr?text={quote(c.example_sentence)}"}
        for c in picked
    ]


@app.post("/cards/", response_model=schemas.CardResponse, status_code=201)
async def create_card(card: schemas.CardCreate, db: Session = Depends(get_db)):
    db_card = models.Card(**card.model_dump())
    # Fetch inflected forms now so the reader matches "maisons" as soon as "maison" is saved.
    # If the dictionary is unreachable the card is still saved and forms are retried at startup.
    needs_translation = db_card.example_sentence and db_card.example_translation is None
    data, english = await asyncio.gather(
        fetch_card_data(db_card.word),
        fetch_sentence_translation(db_card.example_sentence) if needs_translation else asyncio.sleep(0),
    )
    apply_card_data(db_card, data, fill_gender="gender" not in card.model_fields_set)
    if needs_translation:
        db_card.example_translation = english  # None (Tatoeba unreachable) is retried at startup
    assign_topic(db_card)
    db.add(db_card)
    db.commit()
    db.refresh(db_card)
    return db_card


@app.get("/cards/", response_model=list[schemas.CardResponse])
def list_cards(db: Session = Depends(get_db)):
    stmt = select(models.Card).order_by(models.Card.created_at.desc(), models.Card.id.desc())
    return db.scalars(stmt).all()


@app.patch("/cards/{card_id}", response_model=schemas.CardResponse)
async def update_card(card_id: int, changes: schemas.CardUpdate, db: Session = Depends(get_db)):
    card = db.get(models.Card, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found")

    updates = changes.model_dump(exclude_unset=True)
    if "example_sentence" in updates:
        updates["example_sentence"] = updates["example_sentence"] or None  # "" clears it
        if updates["example_sentence"] != card.example_sentence:
            updates["example_check"] = None  # check the new pair
        if updates["example_sentence"] != card.example_sentence and "example_translation" not in updates:
            # The old translation belongs to the old sentence; look the new one up.
            updates["example_translation"] = (
                await fetch_sentence_translation(updates["example_sentence"]) if updates["example_sentence"] else None
            )
    word_changed = "word" in updates and updates["word"] != card.word
    for field, value in updates.items():
        setattr(card, field, value)
    if word_changed:
        # The old forms belong to the old word; keep whatever gender the user has set.
        card.forms = card.phrase_forms = card.ipa = None
        apply_card_data(card, await fetch_card_data(card.word), fill_gender=False)
        assign_topic(card)
    db.commit()
    db.refresh(card)
    return card


@app.delete("/cards/{card_id}", status_code=204)
def delete_card(card_id: int, db: Session = Depends(get_db)):
    card = db.get(models.Card, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found")
    db.delete(card)
    db.commit()


@app.get("/cards/due", response_model=list[schemas.CardResponse])
def get_due_cards(db: Session = Depends(get_db)):
    stmt = (
        select(models.Card)
        .where(models.Card.next_review <= utcnow())
        .order_by(models.Card.next_review)
    )
    return db.scalars(stmt).all()


@app.post("/cards/{card_id}/review", response_model=schemas.CardResponse)
def review_card(card_id: int, review: schemas.CardReview, db: Session = Depends(get_db)):
    card = db.get(models.Card, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found")

    reviewed_at = None
    if review.reviewed_at is not None:
        reviewed_at = review.reviewed_at
        if reviewed_at.tzinfo is not None:
            reviewed_at = reviewed_at.astimezone(timezone.utc).replace(tzinfo=None)
        reviewed_at = min(reviewed_at, utcnow())
        # A queued review that was already applied (a resend), or the card was reviewed
        # again since: keep the result that's there.
        if card.next_review > reviewed_at:
            return card

    card.repetitions, card.interval, card.easiness, card.next_review = calculate_sm2(
        review.quality, card.repetitions, card.interval, card.easiness, now=reviewed_at
    )
    card.reviewed_at = reviewed_at or utcnow()
    db.commit()
    db.refresh(card)
    return card


@app.get("/texts/", response_model=list[schemas.TextSummary])
def list_texts(db: Session = Depends(get_db)):
    index = CardIndex(db)
    texts = db.scalars(select(models.SavedText).order_by(models.SavedText.updated_at.desc())).all()
    return [summarize(db, text, index) for text in texts]


@app.post("/texts/", response_model=schemas.TextResponse, status_code=201)
def create_text(text: schemas.TextCreate, db: Session = Depends(get_db)):
    db_text = models.SavedText(**text.model_dump())
    db.add(db_text)
    db.commit()
    db.refresh(db_text)
    return db_text


@app.get("/texts/{text_id}", response_model=schemas.TextResponse)
def get_text(text_id: int, db: Session = Depends(get_db)):
    text = db.get(models.SavedText, text_id)
    if text is None:
        raise HTTPException(status_code=404, detail="Text not found")
    return text


@app.patch("/texts/{text_id}", response_model=schemas.TextResponse)
def update_text(text_id: int, changes: schemas.TextUpdate, db: Session = Depends(get_db)):
    text = db.get(models.SavedText, text_id)
    if text is None:
        raise HTTPException(status_code=404, detail="Text not found")
    for field, value in changes.model_dump(exclude_unset=True).items():
        setattr(text, field, value)
    db.commit()
    db.refresh(text)
    return text


@app.delete("/texts/{text_id}", status_code=204)
def delete_text(text_id: int, db: Session = Depends(get_db)):
    text = db.get(models.SavedText, text_id)
    if text is None:
        raise HTTPException(status_code=404, detail="Text not found")
    db.delete(text)
    db.commit()


@app.get("/api/bank/words", response_model=schemas.BankWordsResponse)
def get_bank_words(
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    q: str = "",
    pos: Literal["noun", "verb", "adjective", "adverb", "other"] | None = None,
    hide_known: bool = False,
    db: Session = Depends(get_db),
):
    return bank_words(db, offset=offset, limit=limit, q=q, pos=pos, hide_known=hide_known)


@app.get("/api/bank/levels", response_model=schemas.LevelWordsResponse)
def get_level_words(
    level: schemas.Level = "A1",
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    q: str = "",
    pos: Literal["noun", "verb", "adjective", "adverb", "other"] | None = None,
    hide_known: bool = False,
    db: Session = Depends(get_db),
):
    return level_words(db, level=level, offset=offset, limit=limit, q=q, pos=pos, hide_known=hide_known)


@app.get("/api/path")
def get_path(db: Session = Depends(get_db)):
    """The learning path: units of lessons in order, each with progress, and where you are."""
    return build_path(db)


@app.get("/api/grammar", response_model=list[schemas.GrammarLesson])
def get_grammar_lessons():
    return grammar.lessons()


@app.post("/api/grammar/{lesson_id}", response_model=schemas.GrammarAdded)
async def add_grammar_lesson(lesson_id: str, db: Session = Depends(get_db)):
    """Create the lesson's conjugation drills (skipping ones already made)."""
    lesson = grammar.lesson_by_id(lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="No such lesson")
    return await grammar.add_lesson(db, lesson)


@app.get("/api/bank/phrases", response_model=list[schemas.PhraseCategory])
def get_bank_phrases(db: Session = Depends(get_db)):
    return bank_phrases(db)


@app.post("/api/process-text", response_model=list[schemas.TokenResponse])
def process_text_endpoint(payload: schemas.ProcessTextRequest, db: Session = Depends(get_db)):
    return process_text(db, payload.text)


@app.get("/api/lookup/{word}", response_model=schemas.LookupResponse)
async def lookup(word: str = Path(min_length=1, max_length=100)):
    try:
        result = await lookup_word(word)
    except ExternalAPIError as exc:
        raise HTTPException(status_code=502, detail=f"Upstream lookup failed: {exc}")
    if not result["meanings"] and not result["examples"]:
        raise HTTPException(status_code=404, detail=f"No definitions or examples found for '{word}'")
    return result


@app.get("/api/translate", response_model=schemas.TranslationResponse)
async def translate_text(text: str = Query(min_length=1, max_length=450)):
    if not text.strip():
        raise HTTPException(status_code=422, detail="text must not be blank")
    try:
        translation = await translate(text)
    except ExternalAPIError as exc:
        raise HTTPException(status_code=502, detail=f"Translation failed: {exc}")
    return {"text": text, "translation": translation, "source": "MyMemory machine translation"}


@app.get("/api/conjugate/{verb}", response_model=schemas.ConjugationResponse)
async def conjugate(verb: str = Path(min_length=1, max_length=60)):
    try:
        result = await fetch_conjugation(verb)
    except ExternalAPIError as exc:
        raise HTTPException(status_code=502, detail=f"Upstream lookup failed: {exc}")
    if result is None:
        raise HTTPException(status_code=404, detail=f"No conjugation found for '{verb}'")
    return result


# The same text always produces the same audio, so browsers may cache it indefinitely.
AUDIO_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}


# Path parameters can't be optional, so /api/tts (no lang) is the "defaults to fr" form.
@app.get("/api/tts", response_class=StreamingResponse, responses={200: {"content": {"audio/mpeg": {}}}})
@app.get("/api/tts/{lang}", response_class=StreamingResponse, responses={200: {"content": {"audio/mpeg": {}}}})
async def text_to_speech(
    text: str = Query(min_length=1, max_length=1000),
    lang: str = "fr",
    speed: Literal["normal", "slow"] = "normal",
):
    voice = tts_cache.VOICES.get(lang)
    if voice is None:
        raise HTTPException(status_code=404, detail=f"Unsupported language '{lang}'")
    if not tts_cache.normalize_text(text):
        raise HTTPException(status_code=422, detail="text must not be blank")

    path = tts_cache.cache_path(text, voice, speed)
    if path.exists():
        return FileResponse(path, media_type="audio/mpeg", headers=AUDIO_HEADERS)

    try:
        stream = await tts_cache.open_audio_stream(text, voice, path, speed)
    except tts_cache.TTSError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return StreamingResponse(stream, media_type="audio/mpeg", headers=AUDIO_HEADERS)


# ---- Speaking practice ----

logger = logging.getLogger(__name__)
MAX_UPLOAD = 10 * 1024 * 1024  # a 30-second recording is well under this
_warming: asyncio.Task | None = None
_llm_preload: asyncio.Task | None = None


def _speech():
    """The speech module, imported on first use: it needs the optional speech packages."""
    try:
        from app.services import speech_eval
    except ImportError as exc:
        raise HTTPException(status_code=503, detail=f"Speech packages aren't installed ({exc.name}). Run: pip install -r requirements.txt")
    return speech_eval


def _warm_up_models() -> None:
    """Start loading the speech models in the background (the first load takes a while)."""
    global _warming
    if _warming is None or (_warming.done() and _warming.exception()):
        _warming = asyncio.create_task(asyncio.to_thread(_speech().warm_up))
        _warming.add_done_callback(lambda t: t.exception() and logger.error("Loading speech models failed: %r", t.exception()))


def _tutor_audio(text: str) -> str:
    """URL of the tutor's reply as speech. Not synthesized here: /api/tts streams it (and caches it),
    so playback starts about 0.7 s after the browser asks, instead of the reply waiting ~1 s for it."""
    return f"/api/tts/fr?text={quote(text)}"


def _json_list(raw: str, name: str) -> list:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} must be a JSON list")
    if not isinstance(value, list):
        raise HTTPException(status_code=422, detail=f"{name} must be a JSON list")
    return value


@app.get("/api/speak/status")
async def speak_status():
    """Whether the speech models are loaded and the tutor LLM is usable. Opening the Speak page calls
    this, so it also starts loading the local speech models, and the local LLM too when it's the one
    that will answer (no API key, or the cloud API unreachable). With a working cloud key the local
    LLM stays out of the GPU."""
    llm = await tutor.status()
    if llm["preload_local"]:
        global _llm_preload
        if _llm_preload is None or _llm_preload.done():
            _llm_preload = asyncio.create_task(tutor.preload())
    try:
        _warm_up_models()
    except HTTPException:
        pass  # speech packages missing; reported when you speak
    loading = _warming is not None and not _warming.done()
    error = repr(_warming.exception()) if _warming is not None and _warming.done() and _warming.exception() else None
    ready = _warming is not None and _warming.done() and not error
    return {"models": "ready" if ready else "loading" if loading else "error" if error else "not loaded",
            "models_error": error, "llm": llm}


@app.post("/api/speak/start")
async def speak_start(level: Literal["A1", "A2", "B1"] = Body("A2", embed=True), db: Session = Depends(get_db)):
    """Start a conversation: pick target words from your deck and get the tutor's opening line."""
    _warm_up_models()
    vocab = tutor.target_vocabulary(db)
    try:
        opening = await tutor.opening(level, vocab)
    except tutor.TutorError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"level": level, "vocab": vocab, **opening, "tutor_audio_url": _tutor_audio(opening["tutor_reply_fr"])}


@app.post("/api/speak/turn")
async def speak_turn(
    audio: UploadFile = File(...),
    history: str = Form("[]"),
    vocab: str = Form("[]"),
    level: Literal["A1", "A2", "B1"] = Form("A2"),
    target: str | None = Form(None),
):
    """One spoken turn: transcribe it, check pronunciation, and get the tutor's feedback and reply.

    history: JSON list of {"role": "user" | "tutor", "text"}; vocab: the list /start returned;
    target: a sentence the learner was asked to repeat (checked against instead of the transcript)."""
    data = await audio.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Recording too long")
    turns, words = _json_list(history, "history"), _json_list(vocab, "vocab")
    speech = _speech()
    _warm_up_models()
    try:
        evaluation = await asyncio.to_thread(speech.evaluate, data, (target or "").strip() or None)
    except speech.SpeechEvalError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    result = {**evaluation, "tutor_feedback": None, "tutor_correction": None, "tutor_reply_fr": None,
              "tutor_audio_url": None, "tutor_model": None, "tutor_note": None, "tutor_error": None}
    if not evaluation["user_transcript"]:
        result["tutor_error"] = "I didn't catch anything. Hold the button while you speak."
        return result
    try:
        result.update(await tutor.reply(level, words, turns, evaluation))
    except tutor.TutorError as exc:
        result["tutor_error"] = str(exc)  # still show the transcript and pronunciation
        return result
    result["tutor_audio_url"] = _tutor_audio(result["tutor_reply_fr"])
    return result
