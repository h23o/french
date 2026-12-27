# French

A self-hosted French vocabulary app: read French text, tap words to look them up, save them as flashcards, and review them with spaced repetition (SM-2). It's a FastAPI + SQLite backend with plain HTML pages, and it can be installed on a phone as a PWA that keeps working offline.

## Features

**Home** (`/`)
- **Reviews due:** words you've already studied that are coming back, with a button to start reviewing.
- **Up next:** the next lesson on your path.
- Links to every page, your most recent texts, and your progress: card counts, how many of the 1,000 most common words you have, and your words at each CEFR level.

**Reader** (`/read`)
- Paste French text and every word is highlighted by status: in your cards, due for review, or part of a saved phrase.
- Tap a word for definitions, example sentences with English translations, and pronunciation (normal or slow).
- Inflected forms resolve to their base form ("belle" → "beau", "vais" → "aller"). Nouns show their gender, and verbs show conjugation tables.
- Selections the dictionary doesn't have, such as whole sentences, get a machine translation, which also pre-fills the card.
- Save single words or multi-word phrases as cards. Use **Select phrase** and tap the first and last word, or Shift+click on a computer. Phrases are matched in any inflected form ("j'ai besoin de" matches the card "avoir besoin de").
- Save texts to the library and come back to them later.

**Review** (`/review`)
- Four modes: FR → EN, EN → FR, **Fill in** (cloze on the card's example sentence) and **Listen** (type what you hear).
- In every mode you type your answer before the card turns over. Checking forgives missing accents, one-letter slips and, for English, any of the card's meanings. It then suggests a rating. Leave the box empty to just see the answer, or turn off **Type answer** to flip cards instead.
- **💡 Hint** reveals the answer a letter at a time, and caps the suggested rating at Hard. French answers have buttons for accented letters.
- Cards you miss come back at the end of the session for practice. Practice ratings aren't saved.
- `/review?only=seen` reviews only cards you've studied before, so new words come in through lessons. Finishing a lesson or a review session offers the next lesson on the path.
- Cards show IPA, nouns in blue (masculine) or pink (feminine), and the example sentence's English. On **Fill in**, the English has the card's meaning highlighted.
- Grammar drills are always fill-in-the-blank. The back shows the full present-tense table, with the person asked in bold.
- Keyboard: <kbd>Space</kbd> reveal, <kbd>0</kbd>–<kbd>5</kbd> rate, <kbd>P</kbd> play, <kbd>S</kbd> play slowly.

**Sentences** (`/sentences`)
- Rounds of 5 example sentences from your cards, about half from words you've studied: you see the English and translate it into French.
- **✏️ Free answer** (the default): type the whole sentence and press Enter. Any correct translation counts, not just the card's example.
  - Matching the original (ignoring punctuation and capitals) is instant.
  - Anything else is graded by the cloud tutor model. A correct alternative wording passes, and the original is shown alongside. A wrong one gets a minimally changed correction and a one-line explanation; fix it and press Enter again, or **Show the original**.
  - Typing "oe" for "œ" is never a mistake.
  - Without a cloud key, or when Groq's free rate limit is hit, the page shows the original and you mark your answer yourself. The small local model's verdicts were too unreliable to use.
- **🧩 Word by word**: a dotted space for each word to come. Each word is checked against the original as you finish it: green when right, amber when only the accents are off, purple if a hint finished it, and red until fixed. Punctuation fills itself in.
- **💡 Hint** (<kbd>Alt</kbd>+<kbd>H</kbd>) adds the next letter (or, in free answers, the original's next word). **Undo** (<kbd>Ctrl</kbd>+<kbd>Z</kbd>), **Clear** (<kbd>Esc</kbd>), **Restart** (<kbd>Ctrl</kbd>+<kbd>Enter</kbd>), **Play** (<kbd>Shift</kbd>+<kbd>Enter</kbd>) and **🐢 Slowly**.
- **🎧 Try listening instead** hides the English and turns it into dictation (always word by word).
- An accent row is always on screen, and **⌨ Full keyboard** adds an AZERTY layout.
- **Screening:** at startup, the cloud model checks each card's English and French example pair in batches of 20, and pairs that don't really match ("Do you know that guy?" / "Tu connais ce zinc ?") are left out of Sentences. It's paced to stay inside Groq's free tier (about 8,000 tokens a minute, shared with Speak), so the first pass over a big deck takes around 25 minutes. Only new or changed examples are checked after that. The verdict is stored in the card's `example_check` column.
- Practice only: it doesn't change your cards' review schedule. Each lesson on the Lessons page has a **✍️ Sentences** button for just that lesson's sentences.

**Lessons** (`/lessons`)
- **Path:** every lesson in order, like a course. Twelve themed units mix vocabulary and grammar (First words, People & family, Numbers & time, Home & food, Getting around…), followed by "More …" units with the rest of your lessons. The next lesson is highlighted with **START**/**CONTINUE**. A lesson gets a ✓ once every card in it has been studied, and a 👑 once every card is three weeks out. Tap any lesson to start, continue, review or practise it. The units are defined in [app/data/path.json](app/data/path.json).
- **Vocabulary:** your cards sorted into chapters by part of speech (Nouns, Verbs, Adjectives, Numbers…). Nouns are split into topic lessons (Family, Food & drink, Transport & travel, Home, Time & calendar…), and other chapters into numbered lessons of up to 25, most frequent first.
- Each lesson shows its words and progress. **Study** reviews its due cards, and **Practice** goes through all of them without saving ratings.
- **Grammar:** conjugation lessons covering être & avoir, regular -er/-ir/-re verbs, spelling-change verbs, common irregular verbs, futur proche and passé récent. **Add drills** makes one card per verb and person from a real Tatoeba sentence with the verb blanked out ("Nous ___ (parler) français."). Adding a lesson takes a minute or two.

**Speak** (`/speak`)
- A spoken conversation with an AI tutor (a free cloud model, or a local one). Hold the microphone button (or Space) to talk. The tutor answers in French at your level (A1, A2 or B1), asks one follow-up question, and works in words from your deck.
- After each turn: what it understood, a pronunciation score, your expected IPA with wrong or missing sounds in red and minor ones in amber, what was actually heard, and an English tip, plus a corrected sentence when needed.
- **🎯 Repeat this** checks your next recording against the tutor's sentence instead of your transcript, which catches mistakes that happen to be real words (more below).
- Tutor replies play automatically, with **🐢 Slowly**. Tap any word to look it up or save it as a card.

**My Cards** (`/my-cards`)
- Browse, sort, edit and delete cards. Changing a card's word re-fetches its forms, gender and IPA, and moves it to the right lesson.

**Library** (`/library`)
- Saved texts with a count of how many words in each are new to you.
- A bank of the 5,000 most frequent French words, filterable by part of speech, with your coverage of the top 100/500/1,000/2,000/5,000.
- About 13,000 words graded by CEFR level, A1 to C2, with how many of each level are in your cards. Each level can be searched and filtered by part of speech.
- Everyday phrases grouped by category, which you can add as cards in one tap.
- Adding a word from either word list opens a form pre-filled from the dictionary.

**Offline**
- A service worker precaches the pages, keeps the last response from each API read, and stores audio you've played. A review session can run with the server out of reach. Ratings are queued and sent once it's reachable again.

## Setup

Requires Python 3.10+.

```sh
./france
```

Then open http://localhost:8000. The first run creates the `venv/` and installs the requirements. Any arguments are passed on to uvicorn. The script doesn't need the venv activated, and it works from any directory.

To type just `france` from anywhere in fish, add a function that calls the script:

```fish
function france --description 'Start the French vocabulary app'
    ~/Projects/french/france $argv
end
funcsave france
```

On first start the app creates `french_app.db` (SQLite) in the project directory. New columns are added to an existing database automatically, so there are no migrations to run.

### Speaking practice

`/speak` needs the speech packages in `requirements.txt` (torch, transformers, faster-whisper, phonemizer and espeakng-loader), plus **ffmpeg**. espeak-ng comes bundled with `espeakng-loader`, so there's nothing else to install system-wide. Speech recognition and the pronunciation check always run locally.

**The tutor** (grammar corrections and conversation) uses a free cloud model if you give it an API key, and a small local model otherwise:

| Key set | Tutor | Grammar feedback |
| --- | --- | --- |
| `GROQ_API_KEY` ([console.groq.com](https://console.groq.com/keys)) | `openai/gpt-oss-120b` on Groq | accurate |
| `GEMINI_API_KEY` ([aistudio.google.com](https://aistudio.google.com/apikey)) | `gemini-3.8-flash` on Google AI Studio | accurate |
| neither | `qwen2.5:3b` in local Ollama | rough |

For example, in fish: `set -Ux GROQ_API_KEY gsk_…`, then restart `france`. With both keys set, Groq is used.

**Offline fallback:** when a cloud key is set, local Ollama only steps in if a cloud request fails: no network, a rejected key, a model the key can't use, HTTP 429, or no answer within 5 seconds. That turn is then answered by `qwen2.5:3b`, and the chat says so. With a working key, the Speak page doesn't load Ollama into the GPU, so the first fallback reply can take a few extra seconds while it loads. When there's no key, or the cloud API can't be reached when you open the page, Ollama is loaded straight away. To have the fallback (or the local-only tutor), install [Ollama](https://ollama.com) and run `ollama pull qwen2.5:3b`.

Opening the Speak page checks your key with the API's free model list. The page tells you if the key is rejected or can't use the configured model, and lists models it can use. On Groq, `openai/gpt-oss-120b` is the default because free keys can use it; `llama-3.3-70b-versatile` is Enterprise-only. Other models a free key can use include `openai/gpt-oss-20b` and `qwen/qwen3.8-27b`.

| Variable | Default | |
| --- | --- | --- |
| `GROQ_API_KEY` / `GEMINI_API_KEY` | | picks the cloud API and its default model |
| `TUTOR_API_KEY` | `GROQ_API_KEY`, else `GEMINI_API_KEY` | a key for any OpenAI-compatible API |
| `TUTOR_API_BASE` | from the key (`https://api.groq.com/openai/v1`, `https://generativelanguage.googleapis.com/v1beta/openai/`), else `http://localhost:11434/v1` | |
| `TUTOR_LLM_MODEL` | `openai/gpt-oss-120b` (Groq), `gemini-3.8-flash` (Gemini), `qwen2.5:3b` (local) | |
| `TUTOR_REASONING_EFFORT` | `none` for qwen3, `minimal` for Gemini 3 (thinking can't be turned off), `low` for gpt-oss, otherwise not sent | `""` to never send it |
| `SPEAK_WHISPER_MODEL` | `base` | `small` handles accents better, at about 2.3 s instead of 0.8 s |
| `SPEAK_WHISPER_DEVICE` | `cpu` | `cuda` needs CUDA's cuBLAS and cuDNN libraries |

Requests are plain OpenAI-format `POST {base}/chat/completions` calls made with httpx, with no SDK. Groq gets `response_format: json_object`. Gemini and local Ollama get a JSON schema instead: Gemini's docs only describe schema-based output, and the 3B model drops keys in plain JSON mode. The tutor returns `correction` and `explanation_en` only when your sentence has a real grammatical, lexical or tense error. Punctuation, capitals and accents from speech recognition are ignored, and a "correction" that only changes those is discarded.

Pronunciation tips come from a hand-written table keyed by the sound that went wrong, not from the LLM, so they're instant and accurate whichever tutor is answering.

On speed: speech takes about 1.3 s per turn on CPU (Whisper `base` and the phoneme model run side by side). The cloud tutor adds its own response time, and the local 3B model takes about 1.5–2 s once loaded. The very first time, the speech models download (a few hundred MB), and loading the local LLM into the GPU can take up to a couple of minutes.

**How pronunciation is checked:** Whisper transcribes what you meant, and its language model smooths over your accent. Separately, [a wav2vec2 model](https://huggingface.co/Cnam-LMSSC/wav2vec2-french-phonemizer-v2) turns the raw audio into IPA with no language model, so it reports the sounds you actually made. espeak-ng gives the IPA the transcript should have, and the two are aligned to find substituted, missing and extra sounds. Swaps many native speakers make anyway (e/ɛ, o/ɔ, a/ɑ, ø/œ, ɛ̃/œ̃) count as minor.

The weak spot is when a mistake forms other real words: say "tou" for "tu" and Whisper may write "tout", so the expected IPA already has the /u/. **🎯 Repeat this** avoids that by checking against a sentence known in advance.

### Using it from a phone

Listen on all interfaces and open the laptop's address from the phone:

```sh
./france --host 0.0.0.0
```

Browsers only allow the microphone and service workers over HTTPS or on `localhost`, so Speak, offline mode and "Add to Home Screen" as a standalone app need the server behind HTTPS (for example `tailscale serve` or a reverse proxy with a certificate). Over plain HTTP on the LAN everything else still works.

## How it works

| Piece | Where |
| --- | --- |
| API and page routes | [main.py](main.py) |
| Models: `Card` (word, translation, example, gender, forms, SM-2 state) and `SavedText` | [models.py](models.py) |
| SM-2 scheduling | [srs.py](srs.py) |
| Tokenizing text and matching it against cards (elision, inflected forms, phrases) | [app/services/text_processor.py](app/services/text_processor.py) |
| Dictionary lookups, examples, conjugations | [app/services/external_api.py](app/services/external_api.py) |
| Filling in forms and gender for saved cards | [app/services/enrichment.py](app/services/enrichment.py) |
| Text-to-speech with an on-disk MP3 cache | [app/services/tts_cache.py](app/services/tts_cache.py) |
| The learning path (units, progress, next lesson) | [app/services/path.py](app/services/path.py) |
| Lessons for vocabulary cards | [app/services/topics.py](app/services/topics.py) |
| Speech: transcription, heard and expected IPA, phoneme diff | [app/services/speech_eval.py](app/services/speech_eval.py) |
| Conversation tutor (cloud LLM, local Ollama fallback) | [app/services/tutor.py](app/services/tutor.py) |
| Grammar lessons and conjugation drills | [app/services/grammar.py](app/services/grammar.py), [app/data/grammar.json](app/data/grammar.json) |
| Word bank, CEFR levels and phrase list | [app/services/word_bank.py](app/services/word_bank.py) |
| Frontend pages and service worker | [app/static/](app/static/) |

When a card is saved, its inflected forms and gender are fetched from the dictionary so the reader can match "maisons" as soon as "maison" is saved. If the dictionary is unreachable the card is still saved, and the missing data is filled in on the next startup.

The interactive API docs are at http://localhost:8000/docs.

### External services

The app needs internet access for lookups and new audio. Nothing needs an API key.

- [Free Dictionary API](https://freedictionaryapi.com) (Wiktionary data): definitions, base forms, gender, inflections, conjugations. Falls back to the Wiktionary REST API for definitions.
- [Tatoeba](https://tatoeba.org): example sentences with human translations.
- [MyMemory](https://mymemory.translated.net): machine translation for phrases and sentences the dictionary doesn't have. It's free without a key up to a daily limit of about 5,000 characters.
- [edge-tts](https://github.com/rany2/edge-tts): speech using the `fr-FR-HenriNeural` voice. Audio is cached under `app/static/audio/`, so each phrase is only synthesized once.

## Word list data

- `app/data/word_bank.json` lists the 5,000 most frequent French lemmas from [Lexique 3.83](http://www.lexique.org) (CC BY-SA 4.0), ranked by the average of their film-subtitle and book frequencies.
- `app/data/levels.json` grades about 13,000 words A1–C2 using [FLELex](https://cental.uclouvain.be/cefrlex/flelex/) (CC BY-NC-SA 4.0, so non-commercial use only). FLELex counts how often each word appears in French-as-a-foreign-language textbooks at each level. Within a level, words are ordered by that frequency. Words that aren't in Lexique are dropped, which removes FLELex's proper names and lemmatizer errors. Lexique also supplies noun genders.

Both are generated by one script:

```sh
python scripts/build_word_bank.py                                      # downloads Lexique (~25 MB) and FLELex (~1 MB)
python scripts/build_word_bank.py Lexique383.tsv FleLex_TT_Beacco.tsv  # or use local copies
```

`app/data/topics.json` gives every word in those lists a chapter and lesson. Noun topics come from WordNet via the French [Open Multilingual Wordnet](https://omwn.org) (WOLF), using the parent categories of each noun's most common sense. It's built with nltk, which only this script needs:

```sh
pip install nltk
python scripts/build_topics.py
```

`app/data/phrases.json` is a hand-written list of everyday phrases. `app/data/grammar.json` holds the grammar lessons and their explanations.

Saved cards get their IPA and example translations filled in the background at startup. Requests to the free APIs are throttled to two at a time per site and retried when rate-limited, so the first startup after an upgrade takes a while to fill everything in.
