"""Conversation tutor: an LLM that chats in French, corrects your grammar and uses your deck.

By default it uses a free cloud model for accurate grammar feedback, and falls back to a small
local model in Ollama when there's no API key or the cloud can't be reached. Pronunciation is
checked locally and separately (speech_eval.py); the LLM never judges sounds.

Configure with env vars:
  GROQ_API_KEY        a Groq key: uses https://api.groq.com/openai/v1 with openai/gpt-oss-120b
  GEMINI_API_KEY      a Google AI Studio key: uses the Gemini OpenAI-compatible API with gemini-3.8-flash
  TUTOR_API_KEY       a key for any OpenAI-compatible API (overrides the two above)
  TUTOR_API_BASE      that API's base URL (default: chosen from the key; local Ollama if there's no key)
  TUTOR_LLM_MODEL     model name (default depends on the API: see DEFAULT_MODELS)
  TUTOR_REASONING_EFFORT  sent as reasoning_effort ("" to leave it out); by default "none" for qwen3,
                          "minimal" for Gemini 3, "low" for gpt-oss, and left out otherwise
Every request is a plain OpenAI-format POST {base}/chat/completions, so no SDK is needed.
"""

import asyncio
import json
import logging
import os
import random
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from database import utcnow
from models import Card

logger = logging.getLogger(__name__)

GROQ_BASE = "https://api.groq.com/openai/v1"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
OLLAMA_BASE = "http://localhost:11434/v1"
# gpt-oss-120b rather than Llama 3.3 70B on Groq: free keys can use it, and in testing it answered
# in 0.5–0.7 s with accurate corrections.
DEFAULT_MODELS = {GROQ_BASE: "openai/gpt-oss-120b", GEMINI_BASE: "gemini-3.8-flash", OLLAMA_BASE: "qwen2.5:3b"}
FALLBACK_MODEL = "qwen2.5:3b"  # small enough to sit entirely in a 4 GB GPU
KEEP_ALIVE = "60m"  # how long Ollama keeps the fallback model loaded between turns
CLOUD_TIMEOUT = 5.0  # seconds; slower than this and the local model answers instead
LOCAL_TIMEOUT = 180.0  # loading the local model into the GPU can take a while
MAX_TOKENS = 350
MAX_HISTORY = 12  # turns sent back to the model
LEVELS = {"A1": "beginner (A1): very short, simple sentences in the present tense",
          "A2": "elementary (A2): short everyday sentences, present, passé composé and futur proche",
          "B1": "intermediate (B1): natural everyday French, any common tense"}
# Vocabulary worth weaving into a conversation (not "de", "le", "et"…).
CONTENT_CHAPTERS = ("Nouns", "Verbs", "Adjectives", "Phrases")
MIN_WORD_LENGTH = 4

NULLABLE = {"anyOf": [{"type": "string"}, {"type": "null"}]}
REPLY_SCHEMA = {
    "type": "object",
    "properties": {"correction": NULLABLE, "explanation_en": NULLABLE, "reply_fr": {"type": "string"}},
    "required": ["correction", "explanation_en", "reply_fr"],
}


class TutorError(Exception):
    """The LLM couldn't be reached or gave nothing usable."""


@dataclass(frozen=True)
class Endpoint:
    base: str
    model: str
    key: str = field(default="", repr=False)  # never in logs

    @property
    def is_ollama(self) -> bool:
        return self.base.rstrip("/") == OLLAMA_BASE

    @property
    def provider(self) -> str:
        host = urlsplit(self.base).hostname or self.base
        return {"api.groq.com": "Groq", "generativelanguage.googleapis.com": "Gemini"}.get(
            host, "Ollama" if self.is_ollama else host)

    @property
    def label(self) -> str:
        return f"{self.model} ({self.provider})"

    @property
    def timeout(self) -> float:
        return LOCAL_TIMEOUT if urlsplit(self.base).hostname in ("localhost", "127.0.0.1") else CLOUD_TIMEOUT


def _configure() -> tuple[Endpoint, Endpoint | None]:
    """(the endpoint to ask first, local Ollama to fall back to, or None if that's the first one)."""
    groq, gemini = os.environ.get("GROQ_API_KEY", ""), os.environ.get("GEMINI_API_KEY", "")
    key = os.environ.get("TUTOR_API_KEY") or groq or gemini
    base = os.environ.get("TUTOR_API_BASE", "").rstrip("/")
    if not base:
        if key and (key == groq or key.startswith("gsk_")):
            base = GROQ_BASE
        elif key and (key == gemini or key.startswith("AIza")):
            base = GEMINI_BASE
        else:
            base = OLLAMA_BASE  # no key: local only
    model = os.environ.get("TUTOR_LLM_MODEL") or DEFAULT_MODELS.get(base, FALLBACK_MODEL)
    primary = Endpoint(base, model, key)
    if primary.is_ollama:
        return primary, None
    return primary, Endpoint(OLLAMA_BASE, FALLBACK_MODEL)


PRIMARY, FALLBACK = _configure()


# ---- Target vocabulary ----


def target_vocabulary(db: Session, count: int = 8) -> list[dict]:
    """Some recently studied or due words from your deck, shuffled so each chat differs."""
    now = utcnow()
    base = select(Card.word, Card.translation, Card.gender).where(Card.kind.is_(None), Card.chapter.in_(CONTENT_CHAPTERS))
    studied = db.execute(base.where(Card.reviewed_at.is_not(None)).order_by(Card.reviewed_at.desc()).limit(25)).all()
    due = db.execute(base.where(Card.next_review <= now).order_by(Card.next_review).limit(25)).all()
    pool = [row for row in {row.word: row for row in [*studied, *due]}.values() if len(row.word) >= MIN_WORD_LENGTH]
    random.shuffle(pool)
    return [{"word": w, "translation": t, "gender": g} for w, t, g in pool[:count]]


# ---- Prompting ----


def _system_prompt(level: str, vocab: list[dict]) -> str:
    words = ", ".join(f"{v['word']} ({v['translation'].split(';')[0][:40]})" for v in vocab) or "(none yet)"
    return f"""You are a friendly, precise French conversation tutor for an English speaker.
Their level: {LEVELS.get(level, LEVELS['A2'])}.
Words they are learning, to use naturally (one or two per reply, never a list): {words}.

Each turn you get what the learner said, transcribed by speech recognition. Pronunciation is checked
separately, so never comment on sounds or accent.

Reply with a JSON object only, with exactly these keys:
  "correction": If their sentence contains a real grammatical, lexical or tense error (verb
     conjugation or tense, gender and agreement, elision like "je habite", prepositions, word
     order, wrong or non-French words), their whole sentence rewritten as correct, natural French,
     changing as little as possible. Otherwise null. The transcript comes from speech recognition:
     ignore punctuation, capitalisation and missing accents, and never "correct" a sentence that
     is already natural and grammatical just to reword it.
  "explanation_en": null when "correction" is null. Otherwise one or two short sentences in
     English naming the rule (e.g. "Hier needs the passé composé: je suis allé, not je vais.").
  "reply_fr": Your answer in French at their level: react to what they said in one short sentence,
     then ask exactly ONE follow-up question. At most 2 sentences, no English, no emoji."""


def _messages(level: str, vocab: list[dict], history: list[dict], user_turn: str | None) -> list[dict]:
    messages = [{"role": "system", "content": _system_prompt(level, vocab)}]
    for turn in history[-MAX_HISTORY:]:
        text = str(turn.get("text", ""))[:600]
        if turn.get("role") == "tutor":
            reply = {"correction": None, "explanation_en": None, "reply_fr": text}
            messages.append({"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)})
        elif text:
            messages.append({"role": "user", "content": f'Learner said: "{text}"'})
    messages.append({"role": "user", "content": user_turn or (
        "Start the conversation: greet the learner warmly and ask one simple question about their day "
        "or life that uses one of their learning words. correction and explanation_en are null.")})
    return messages


# ---- Calling the model ----


def _reasoning_effort(model: str) -> str | None:
    """Keep thinking to a minimum: it adds seconds and the answers here are short."""
    override = os.environ.get("TUTOR_REASONING_EFFORT")
    if override is not None:
        return override or None
    name = model.lower()
    if "qwen3" in name:
        return "none"
    if "gpt-oss" in name:
        return "low"  # can't be switched off
    if name.startswith("gemini-2.5"):
        return "none"
    if name.startswith("gemini"):
        return "minimal"  # Gemini 3 and later can't turn thinking off
    return None


def _request(endpoint: Endpoint, messages: list[dict], schema: dict = REPLY_SCHEMA, max_tokens: int = MAX_TOKENS,
             effort: str | None = None) -> dict:
    body = {"model": endpoint.model, "messages": messages, "temperature": 0.6 if schema is REPLY_SCHEMA else 0.1,
            "max_tokens": max_tokens}
    # Groq: plain JSON mode. Gemini only documents schema-based output, and the small local model
    # drops keys in plain JSON mode, so both get the schema.
    if endpoint.is_ollama or endpoint.provider == "Gemini":
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": schema}}
    else:
        body["response_format"] = {"type": "json_object"}
    effort = effort or _reasoning_effort(endpoint.model)
    if endpoint.is_ollama:
        body["keep_alive"] = KEEP_ALIVE
        if effort == "none" and "qwen3" in endpoint.model.lower():
            # Ollama's switch for qwen3 thinking is this tag in the prompt.
            body["messages"] = [*messages[:-1], {**messages[-1], "content": messages[-1]["content"] + " /no_think"}]
    elif effort:
        body["reasoning_effort"] = effort
    return body


async def _chat(endpoint: Endpoint, messages: list[dict], schema: dict = REPLY_SCHEMA, max_tokens: int = MAX_TOKENS,
                timeout: float | None = None, effort: str | None = None) -> str:
    headers = {"Authorization": f"Bearer {endpoint.key}"} if endpoint.key else {}
    url = f"{endpoint.base.rstrip('/')}/chat/completions"
    timeout = timeout or endpoint.timeout
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3.0), headers=headers) as client:
                resp = await client.post(url, json=_request(endpoint, messages, schema, max_tokens, effort))
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"] or ""
    except TimeoutError as exc:
        raise TutorError(f"{endpoint.label} took longer than {timeout:.0f} s") from exc
    except httpx.ConnectError as exc:
        hint = f" Is Ollama running? Try: ollama serve, then ollama pull {endpoint.model}" if endpoint.is_ollama else ""
        raise TutorError(f"Can't reach {endpoint.provider} at {endpoint.base}.{hint}") from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        detail = {401: "the API key was rejected", 403: "the API key isn't allowed to use this model",
                  429: "rate limit reached"}.get(status, exc.response.text[:200])
        if status == 404 and endpoint.is_ollama:
            detail = f"model {endpoint.model!r} not found; run: ollama pull {endpoint.model}"
        raise TutorError(f"{endpoint.provider} returned HTTP {status}: {detail}") from exc
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
        raise TutorError(f"The request to {endpoint.provider} failed: {exc!r}") from exc


def _comparable(text: str) -> str:
    """For spotting a "correction" that only changes punctuation, capitals or accents (ASR noise)."""
    text = unicodedata.normalize("NFD", text.lower().replace("’", "'"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w' -]+", " ", text).split())


def _null(value) -> str | None:
    text = str(value).strip() if value is not None else ""
    return None if text.lower() in ("", "null", "none") else text


def _parse(raw: str, said: str = "") -> dict:
    """The model's JSON, tolerating code fences or text around it. Plain text becomes the reply."""
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    data = None
    if match:
        try:
            data = json.loads(match.group(0))
        except ValueError:
            data = None
    if not isinstance(data, dict):
        data = {"reply_fr": raw.strip()}
    reply = _null(data.get("reply_fr"))
    if not reply:
        raise TutorError("The LLM gave an empty reply")
    correction, explanation = _null(data.get("correction")), _null(data.get("explanation_en"))
    if correction and said and _comparable(correction) == _comparable(said):
        correction = explanation = None  # nothing actually changed
    if not correction:
        explanation = None
    return {"tutor_feedback": explanation, "tutor_correction": correction, "tutor_reply_fr": reply}


async def _ask_one(endpoint: Endpoint, messages: list[dict], said: str) -> dict:
    try:
        return _parse(await _chat(endpoint, messages), said)
    except TutorError as exc:
        if "empty reply" not in str(exc) or not endpoint.is_ollama:
            raise
        return _parse(await _chat(endpoint, messages), said)  # the small model sometimes slips; once more


async def _ask(messages: list[dict], said: str = "") -> dict:
    """Ask the configured model; if it fails or is too slow, ask local Ollama once instead."""
    try:
        return {**await _ask_one(PRIMARY, messages, said), "tutor_model": PRIMARY.label, "tutor_note": None}
    except TutorError as exc:
        if FALLBACK is None:
            raise
        logger.warning("Tutor: %s; falling back to %s", exc, FALLBACK.label)
        first_error = exc
    try:
        result = await _ask_one(FALLBACK, messages, said)
    except TutorError as exc:
        raise TutorError(f"{first_error}. The offline tutor failed too: {exc}") from exc
    note = f"{first_error}, so the offline tutor ({FALLBACK.model}) answered. Its grammar feedback is less reliable."
    return {**result, "tutor_model": FALLBACK.label, "tutor_note": note}


# ---- Status and warm-up ----


async def _ollama_state(model: str) -> str:
    """ "ok", "no model" (Ollama up, model not pulled) or "unreachable"."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0)) as client:
            resp = await client.get(OLLAMA_BASE.removesuffix("/v1") + "/api/tags")
            resp.raise_for_status()
            names = {m.get("name") for m in resp.json().get("models", [])}
    except (httpx.HTTPError, ValueError):
        return "unreachable"
    return "ok" if model in names or f"{model}:latest" in names else "no model"


async def _cloud_state(endpoint: Endpoint) -> tuple[str, str | None]:
    """Check the key and model with GET /models (free: no tokens used). (state, detail)."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(4.0), headers={"Authorization": f"Bearer {endpoint.key}"}) as client:
            resp = await client.get(f"{endpoint.base.rstrip('/')}/models")
    except httpx.HTTPError:
        return "unreachable", None
    if resp.status_code in (401, 403):
        return "bad key", "The API key was rejected."
    if resp.status_code == 429:
        return "rate limited", "Rate limit reached for now."
    if not resp.is_success:
        return "unreachable", f"HTTP {resp.status_code}"
    try:
        ids = {str(m.get("id", "")).removeprefix("models/") for m in resp.json().get("data", [])}
    except (ValueError, AttributeError):
        return "ok", None
    if ids and endpoint.model not in ids:
        chat = sorted(i for i in ids if not any(x in i for x in ("whisper", "guard", "embed", "tts", "orpheus", "image")))
        return "model unavailable", f"{endpoint.model} isn't available to this key. Try one of: {', '.join(chat[:8])}"
    return "ok", None


async def status() -> dict:
    """What the Speak page shows, and whether the local model should be loaded now."""
    fallback = FALLBACK or PRIMARY  # the local Ollama endpoint either way
    local_state = await _ollama_state(fallback.model)
    if PRIMARY.is_ollama:
        state, detail = local_state, None
    else:
        state, detail = await _cloud_state(PRIMARY)
    # Load Ollama into the GPU only if it will actually answer: no key, or the cloud is unusable.
    preload_local = local_state == "ok" and (PRIMARY.is_ollama or state != "ok")
    return {"mode": "local" if PRIMARY.is_ollama else "cloud", "model": PRIMARY.model, "provider": PRIMARY.provider,
            "base": PRIMARY.base, "state": state, "detail": detail,
            "fallback_model": None if PRIMARY.is_ollama else fallback.model,
            "fallback_state": None if PRIMARY.is_ollama else local_state, "preload_local": preload_local}


async def preload() -> None:
    """Load the local model into the GPU now, so its first reply doesn't wait for it."""
    endpoint = FALLBACK or PRIMARY
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=3.0)) as client:
            await client.post(OLLAMA_BASE.removesuffix("/v1") + "/api/generate", json={"model": endpoint.model, "keep_alive": KEEP_ALIVE})
    except httpx.HTTPError as exc:
        logger.warning("Couldn't preload %s: %r", endpoint.model, exc)


# ---- Conversation ----


async def opening(level: str, vocab: list[dict]) -> dict:
    return await _ask(_messages(level, vocab, [], None))


async def reply(level: str, vocab: list[dict], history: list[dict], evaluation: dict) -> dict:
    said = evaluation.get("user_transcript") or ""
    target = evaluation.get("target_text")
    if target:
        # Repeating the tutor's own sentence: there's no grammar to correct, just carry on.
        turn = (f'Learner repeated your sentence "{target}" to practise pronunciation. '
                "correction and explanation_en are null. Continue the conversation.")
        return await _ask(_messages(level, vocab, history, turn))
    return await _ask(_messages(level, vocab, history, f'Learner said: "{said}"'), said)


# ---- Sentence translation checks ----

GRADE_SCHEMA = {
    "type": "object",
    "properties": {"correct": {"type": "boolean"}, "corrected": NULLABLE, "explanation_en": NULLABLE},
    "required": ["correct", "corrected", "explanation_en"],
}
SCREEN_SCHEMA = {
    "type": "object",
    "properties": {"results": {"type": "array", "items": {
        "type": "object", "properties": {"id": {"type": "integer"}, "ok": {"type": "boolean"}}, "required": ["id", "ok"]}}},
    "required": ["results"],
}


def _json(raw: str) -> dict:
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise TutorError("The LLM didn't return JSON")
    return data


def _with_ligatures(answer: str, reference: str) -> str:
    """ "soeur" -> "sœur" where the reference spells it with the ligature, so typing oe isn't an error."""
    ref_words = {w.lower() for w in re.findall(r"[\w'’-]+", reference) + re.findall(r"\w+", reference)}
    def fix(m):
        word = m.group(0)
        for plain, lig in (("oe", "œ"), ("ae", "æ"), ("Oe", "Œ")):
            joined = word.replace(plain, lig)
            if joined != word and joined.lower() in ref_words:
                return joined
        return word
    return re.sub(r"[\w'’-]+", fix, answer)


async def grade_translation(english: str, reference: str, answer: str) -> dict:
    """Is the learner's French a correct translation of the English? Any natural wording counts,
    not just the reference. Returns correct, corrected (their sentence fixed, or None), explanation.

    Cloud model only: the small local model's verdicts were wrong too often to be worth showing.
    Raises TutorError when it can't be asked, so the page can let you judge for yourself."""
    if PRIMARY.is_ollama:
        raise TutorError("Checking other wordings needs a cloud model (set GROQ_API_KEY or GEMINI_API_KEY)")
    answer = _with_ligatures(answer, reference)
    messages = [
        {"role": "system", "content": """You grade a learner's French translation of an English sentence.
Judge against the meaning of the English, not the reference. The reference is just one possible
translation, and it may be loose or old-fashioned. Any natural French with the same meaning is correct:
other word choices, word order, tu/vous, synonyms, or a different idiom (for slang or idioms, any natural
French equivalent counts). When in doubt about wording, accept it.

Reply with a JSON object only:
  "correct": true if the learner's French is grammatical and means the same as the English. Ignore
     punctuation, capital letters and missing hyphens. Missing or wrong accents make it incorrect.
  "corrected": null if correct. Otherwise the learner's sentence fixed with as few changes as possible
     (keep their wording when it's valid), not just the reference.
  "explanation_en": null if correct. Otherwise one short sentence in English naming the mistake."""},
        {"role": "user", "content": f'English: "{english}"\nReference: "{reference}"\nLearner: "{answer}"'},
    ]
    for attempt in range(2):
        try:
            # gpt-oss judged hyphens and wording more sensibly at medium effort, in about the same time.
            effort = "medium" if "gpt-oss" in PRIMARY.model.lower() and "TUTOR_REASONING_EFFORT" not in os.environ else None
            data = _json(await _chat(PRIMARY, messages, GRADE_SCHEMA, max_tokens=1000, effort=effort))
            break
        except TutorError as exc:
            logger.warning("Grading with %s failed: %s", PRIMARY.label, exc)
            if attempt == 1:
                raise
            await asyncio.sleep(2.0)  # a blip or a per-minute limit: one short wait
    correct = bool(data.get("correct"))
    return {"correct": correct, "corrected": None if correct else _null(data.get("corrected")),
            "explanation": None if correct else _null(data.get("explanation_en")), "model": PRIMARY.label}


async def screen_pairs(pairs: list[tuple[int, str, str]]) -> dict[int, bool]:
    """Which (id, english, french) pairs are faithful translations? Cloud model only: the small
    local model isn't reliable enough to judge. Raises TutorError if it can't be asked."""
    if PRIMARY.is_ollama:
        raise TutorError("Screening needs a cloud model (set GROQ_API_KEY or GEMINI_API_KEY)")
    listing = "\n".join(f'{i}. EN: "{en}" | FR: "{fr}"' for i, en, fr in pairs)
    messages = [
        {"role": "system", "content": """You check English-French sentence pairs used in a translation exercise,
where a learner sees the English and must produce the French. For each pair, "ok" is true if the French
is a faithful, natural translation of the English: a learner who understood the English could reasonably
arrive at it. "ok" is false if the meaning differs, the French adds or drops information, an idiom is
rendered so loosely that the English doesn't lead to it, or either side is broken.
Reply with a JSON object only: {"results": [{"id": <number>, "ok": <true|false>}, ...]}, one entry per pair."""},
        {"role": "user", "content": listing},
    ]
    data = _json(await _chat(PRIMARY, messages, SCREEN_SCHEMA, max_tokens=60 * len(pairs) + 800, timeout=60))
    ids = {i for i, _, _ in pairs}
    return {int(r["id"]): bool(r["ok"]) for r in data.get("results", []) if isinstance(r, dict) and r.get("id") in ids}
