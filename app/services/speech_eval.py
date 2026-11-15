"""Pronunciation check for a recorded French utterance.

Two pipelines run on the same audio:

  1. What you meant: faster-whisper transcribes it. Whisper's language model smooths over
     accents, which is what we want here: the intended sentence.
  2. What you said: a wav2vec2 model fine-tuned to output IPA phonemes directly
     (Cnam-LMSSC/wav2vec2-french-phonemizer-v2), with no language model, so a /u/ said
     for /y/ comes out as /u/.

The intended sentence is turned into its expected IPA with espeak-ng (via phonemizer), and
the two phoneme sequences are aligned with difflib to find substitutions, deletions and
insertions. Substitutions between sounds many native speakers merge (e/ɛ, o/ɔ, a/ɑ, ø/œ,
ɛ̃/œ̃) are reported as "minor" and barely count against the score.

The models are large, so they load on first use (or when warm_up() is called) and stay in
memory. Configure with env vars:
  SPEAK_WHISPER_MODEL   faster-whisper model name (default "base", ~0.8 s per turn on CPU;
                        "small" is more accurate on accented speech but ~3x slower)
  SPEAK_WHISPER_DEVICE  "cpu" (default) or "cuda"
  SPEAK_PHONEME_MODEL   HuggingFace model id (default Cnam-LMSSC/wav2vec2-french-phonemizer-v2)
"""

import difflib
import logging
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import threading
import unicodedata
from functools import cache

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MAX_SECONDS = 30
WHISPER_MODEL = os.environ.get("SPEAK_WHISPER_MODEL", "base")
WHISPER_DEVICE = os.environ.get("SPEAK_WHISPER_DEVICE", "cpu")
PHONEME_MODEL = os.environ.get("SPEAK_PHONEME_MODEL", "Cnam-LMSSC/wav2vec2-french-phonemizer-v2")

# Each model handles one recording at a time; Whisper and wav2vec run side by side (both release the GIL).
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="speech")


class SpeechEvalError(Exception):
    """The audio couldn't be decoded or a model couldn't run."""


# ---- Audio ----


def decode_audio(data: bytes) -> np.ndarray:
    """Any format the browser records (WebM/Opus, MP4/AAC, Ogg, WAV) -> 16 kHz mono float32, via ffmpeg."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-t", str(MAX_SECONDS),
             "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1"],
            input=data, capture_output=True, timeout=30, check=True,
        )
    except FileNotFoundError as exc:
        raise SpeechEvalError("ffmpeg isn't installed") from exc
    except subprocess.CalledProcessError as exc:
        raise SpeechEvalError(f"couldn't decode the recording: {exc.stderr.decode(errors='replace').strip()[:200]}") from exc
    audio = np.frombuffer(proc.stdout, dtype=np.float32)
    if audio.size < SAMPLE_RATE // 4:
        raise SpeechEvalError("the recording is too short")
    return audio


# ---- Models (loaded lazily, once) ----


@cache
def _whisper():
    from faster_whisper import WhisperModel

    logger.info("Loading faster-whisper %r on %s…", WHISPER_MODEL, WHISPER_DEVICE)
    return WhisperModel(WHISPER_MODEL, device=WHISPER_DEVICE, compute_type="int8")


@cache
def _phonemizer_model():
    import torch
    from transformers import AutoModelForCTC, AutoProcessor

    logger.info("Loading %s…", PHONEME_MODEL)
    processor = AutoProcessor.from_pretrained(PHONEME_MODEL)
    model = AutoModelForCTC.from_pretrained(PHONEME_MODEL).eval()
    torch.set_num_threads(max(1, (os.cpu_count() or 2) // 2))
    return processor, model


@cache
def _espeak_ready() -> None:
    """Use the espeak-ng bundled with the espeakng-loader package when there's no system copy."""
    try:
        import espeakng_loader
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
    except ImportError:
        return  # rely on a system espeak-ng
    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    os.environ.setdefault("ESPEAK_DATA_PATH", espeakng_loader.get_data_path())


def warm_up() -> None:
    """Load every model now (e.g. in a background thread) so the first turn isn't slow."""
    with _lock:
        _whisper()
        _phonemizer_model()
        _espeak_ready()


# ---- The two pipelines ----


def transcribe(audio: np.ndarray) -> str:
    segments, _ = _whisper().transcribe(
        audio, language="fr", beam_size=3, vad_filter=True, condition_on_previous_text=False
    )
    return " ".join(s.text.strip() for s in segments).strip()


def heard_phonemes(audio: np.ndarray) -> str:
    """IPA straight from the waveform, words separated by spaces."""
    import torch

    processor, model = _phonemizer_model()
    inputs = processor(audio, sampling_rate=SAMPLE_RATE, return_tensors="pt")
    with torch.inference_mode():
        logits = model(inputs.input_values).logits
    ids = torch.argmax(logits, dim=-1)[0]
    text = processor.decode(ids)
    return " ".join(text.replace("|", " ").split())


def expected_phonemes(sentence: str) -> list[tuple[str, str]]:
    """[(word, its IPA)] for the sentence, from espeak-ng. Liaisons stay on the word before
    ("les enfants" -> [("les", "lez"), ("enfants", "ɑ̃fɑ̃")])."""
    from phonemizer import phonemize
    from phonemizer.separator import Separator

    _espeak_ready()
    ipa = phonemize(sentence, language="fr-fr", backend="espeak", strip=True, with_stress=False,
                    preserve_punctuation=False, separator=Separator(word=" ", phone=""))
    ipa_words = ipa.split()
    # espeak keeps one IPA word per written word, except around punctuation, hyphens or numbers;
    # if the counts don't match, still score the whole sentence, just without per-word labels.
    words = [w for w in sentence.replace("-", " ").split() if any(ch.isalnum() for ch in w)]
    if len(words) != len(ipa_words):
        return [("", w) for w in ipa_words]
    return [(w.strip(".,;:!?«»\"()…"), p) for w, p in zip(words, ipa_words)]


# ---- Comparing phonemes ----

# Symbols that aren't separate sounds: stress, length, syllable breaks, ties, espeak's
# language-switch markers.
IGNORED = set("ˈˌːˑ.‿͡-()|")
# Different spellings of the same French phoneme.
SAME = {"r": "ʁ", "ʀ": "ʁ", "g": "ɡ", "ɐ": "a", "ɜ": "ɛ", "ɑ̃": "ɑ̃"}
# Contrasts many native speakers don't make: a mismatch here is "minor".
MINOR = [{"e", "ɛ"}, {"o", "ɔ"}, {"a", "ɑ"}, {"ø", "œ", "ə"}, {"ɛ̃", "œ̃"}]
NASAL = "̃"


def tokenize_ipa(ipa: str) -> list[str]:
    """Split IPA into phonemes, keeping a nasal vowel ("ɑ̃") as one unit."""
    tokens: list[str] = []
    for ch in unicodedata.normalize("NFD", ipa):
        if ch == NASAL and tokens:
            tokens[-1] += ch
        elif ch.isspace() or ch in IGNORED or unicodedata.combining(ch):
            continue
        else:
            tokens.append(ch)
    return [SAME.get(t, t) for t in tokens]


# How to make each sound, for English speakers. Shown for the sound that went wrong.
TIPS = {
    "y": "/y/ (tu, du): say “ee”, then round your lips tightly as if to whistle, keeping your tongue forward.",
    "u": "/u/ (vous, tout): lips rounded and tongue pulled back, like a short, tense “oo” in “food”.",
    "ø": "/ø/ (deux, peu): say “ay” as in “say”, but with rounded lips.",
    "œ": "/œ/ (heure, sœur): say “e” as in “bed”, but with rounded lips.",
    "ə": "/ə/ (le, je): a short, relaxed “uh” with slightly rounded lips.",
    "ɑ̃": "/ɑ̃/ (dans, enfant): an open “ah” with air going through your nose. Don't close it with an n or ng.",
    "ɔ̃": "/ɔ̃/ (bon, ont): a rounded “oh” with air through your nose, and no n at the end.",
    "ɛ̃": "/ɛ̃/ (pain, vin): “e” as in “bed” with air through your nose, and no n at the end.",
    "œ̃": "/œ̃/ (un): most speakers now say it like /ɛ̃/ in “vin”: a nasal “eh”, with no n.",
    "ʁ": "/ʁ/: made at the back of the throat, like a soft gargle. The tip of your tongue stays down behind your lower teeth.",
    "e": "/e/ (été, parler): a pure “ay” with a slight smile, without gliding into “ee” as in English.",
    "ɛ": "/ɛ/ (mère, est): an open “e” as in “bed”.",
    "i": "/i/ (lit, vie): a short, tense “ee” with spread lips.",
    "o": "/o/ (eau, beau): a pure “oh” with rounded lips, without gliding into “oo” as in English.",
    "ɔ": "/ɔ/ (porte, bol): an open “o”, like British “lot”.",
    "a": "/a/ (chat, la): an open “a”, between “cat” and “father”.",
    "ɥ": "/ɥ/ (huit, nuit): a quick /y/ (lips rounded as for “tu”) gliding into the next vowel.",
    "ɲ": "/ɲ/ (montagne): like the “ny” in “canyon”.",
    "ʒ": "/ʒ/ (je, rouge): like the “s” in “measure”.",
    "ʃ": "/ʃ/ (chat): like English “sh”.",
    "l": "/l/: French l is always light, with the tongue tip behind your upper teeth. Never the dark l of “full”.",
    "p": "/p/: French p has no puff of air. Hold a hand to your mouth and say it without breath.",
    "t": "/t/: French t has no puff of air, and the tongue touches the back of your upper teeth.",
    "k": "/k/: French k has no puff of air.",
    "j": "/j/ (fille, travail): like the “y” in “yes”.",
    "w": "/w/ (oui, moi): like the “w” in “we”.",
}
LIAISON = {"z", "t", "n", "p"}
NASALS = {"ɑ̃", "ɔ̃", "ɛ̃", "œ̃"}


def tips_for(diffs: list[dict], tokens: list[dict]) -> list[str]:
    """Up to two concrete tips for the most important problems (minor ones only if nothing else)."""
    tips: list[str] = []
    for d in sorted(diffs, key=lambda d: d["minor"]):
        if d["minor"] and any(not x["minor"] for x in diffs):
            continue
        exp, got, word = d["expected"], d["heard"], d.get("word") or ""
        if d["type"] == "insertion" and got in ("n", "ŋ", "m"):
            tip = f"Nasal vowels (in “{word}”): don't pronounce an n or m after them. The nose does the work." if word else None
        elif d["type"] == "insertion":
            tip = None
        elif d["type"] == "deletion" and exp in LIAISON and word:
            # The last sound of a word followed by a vowel is a liaison: "les‿enfants".
            ends_word = any(t["word"] == word for t in tokens) and [t for t in tokens if t["word"] == word][-1]["phoneme"] == exp
            tip = (f"Liaison: link “{word}” to the next word with a /{exp}/ (les‿amis sounds like “lé-z-ami”)."
                   if ends_word else TIPS.get(exp))
        elif exp in NASALS and got and got not in NASALS:
            tip = TIPS[exp]
        else:
            tip = TIPS.get(exp)
        if tip and tip not in tips:
            tips.append(tip)
        if len(tips) == 2:
            break
    return tips


def _minor(a: str, b: str) -> bool:
    return any(a in group and b in group for group in MINOR)


def compare(expected: list[tuple[str, str]], heard_ipa: str) -> dict:
    """Align expected and heard phonemes. Returns the score (0–100) and each difference:
    {"type": "substitution" | "deletion" | "insertion", "expected", "heard", "word", "minor"}."""
    exp_tokens: list[str] = []
    exp_words: list[str] = []
    for word, ipa in expected:
        toks = tokenize_ipa(ipa)
        exp_tokens += toks
        exp_words += [word] * len(toks)
    heard_tokens = tokenize_ipa(heard_ipa)

    diffs = []
    # Per expected phoneme, for colouring: "ok", "minor", "wrong" or "missing".
    marks = ["ok"] * len(exp_tokens)
    matcher = difflib.SequenceMatcher(a=exp_tokens, b=heard_tokens, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        pairs = max(i2 - i1, j2 - j1)
        for k in range(pairs):
            i, j = i1 + k, j1 + k
            exp = exp_tokens[i] if i < i2 else None
            got = heard_tokens[j] if j < j2 else None
            # Insertions sit between expected phonemes; label them with the word before.
            word = exp_words[i] if exp is not None else exp_words[i1 - 1] if i1 else (exp_words[0] if exp_words else "")
            if exp and got:
                minor = _minor(exp, got)
                diffs.append({"type": "substitution", "expected": exp, "heard": got, "word": word, "minor": minor})
                marks[i] = "minor" if minor else "wrong"
            elif exp:
                diffs.append({"type": "deletion", "expected": exp, "heard": None, "word": word, "minor": False})
                marks[i] = "missing"
            else:
                diffs.append({"type": "insertion", "expected": None, "heard": got, "word": word, "minor": False})

    cost = sum(0.25 if d["minor"] else 0.5 if d["type"] == "insertion" else 1 for d in diffs)
    score = round(max(0.0, 1 - cost / max(len(exp_tokens), 1)) * 100)
    tokens = [{"phoneme": t, "word": w, "mark": m} for t, w, m in zip(exp_tokens, exp_words, marks)]
    return {"score": score, "diffs": diffs, "expected_tokens": tokens, "tips": tips_for(diffs, tokens)}


# ---- Everything together ----


def evaluate(audio_bytes: bytes, target: str | None = None) -> dict:
    """Run both pipelines on one recording. Blocking: call it from a worker thread.

    target: a sentence the learner was asked to repeat. The expected IPA then comes from it
    rather than the transcript, which catches mistakes that happen to be real words too
    ("tout doux" said for "tu du": Whisper writes what it hears, so the transcript would agree).

    If only the pronunciation part fails (no espeak-ng, say), the transcript is still
    returned, with `pronunciation_error` set."""
    audio = decode_audio(audio_bytes)
    with _lock:
        heard_job = _pool.submit(heard_phonemes, audio)  # meanwhile, Whisper runs on this thread
        try:
            transcript = transcribe(audio)
        except Exception as exc:
            logger.exception("Transcription failed")
            raise SpeechEvalError(f"speech recognition failed: {exc}") from exc
        result = {"user_transcript": transcript, "target_text": target, "expected_ipa": None, "heard_ipa": None,
                  "phoneme_diffs": [], "expected_tokens": [], "pronunciation_tips": [], "pronunciation_score": None, "pronunciation_error": None}
        if not transcript:
            result["pronunciation_error"] = "No speech recognised."
            return result
        try:
            heard = heard_job.result()
            expected = expected_phonemes(target or transcript)
        except Exception as exc:
            logger.exception("Phoneme analysis failed")
            result["pronunciation_error"] = f"Pronunciation check unavailable: {exc}"
            return result
    comparison = compare(expected, heard)
    result.update(
        expected_ipa=" ".join(ipa for _, ipa in expected),
        heard_ipa=heard,
        phoneme_diffs=comparison["diffs"],
        expected_tokens=comparison["expected_tokens"],
        pronunciation_tips=comparison["tips"],
        pronunciation_score=comparison["score"],
    )
    return result
