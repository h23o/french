// Speaking practice: push-to-talk conversation with the local tutor (see /api/speak/*).

const $ = (sel) => document.querySelector(sel);
const player = new Audio();
const ARTICLES = { m: "un", f: "une", mf: "un/une" };
const MIN_RECORDING_MS = 400;

const state = {
  level: localStorage.getItem("speak-level") || "A2",
  vocab: [],
  history: [], // [{role: "user" | "tutor", text}], sent back each turn
  target: null, // sentence to repeat; the next recording is checked against it
  busy: false,
  stream: null,
  recorder: null,
  chunks: [],
  startedAt: 0,
};

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

async function api(path, options = {}) {
  const json = options.body && !(options.body instanceof FormData);
  const resp = await fetch(path, { ...options, headers: json ? { "Content-Type": "application/json" } : undefined });
  const body = await resp.json().catch(() => null);
  if (!resp.ok) {
    const detail = typeof body?.detail === "string" ? body.detail : `Request failed (${resp.status})`;
    throw Object.assign(new Error(detail), { status: resp.status });
  }
  return body;
}

// ---- Status ----

async function showStatus() {
  const list = $("#status");
  try {
    const s = await api("/api/speak/status");
    const items = tutorStatus(s.llm);
    if (s.models === "ready") items.push(el("li", { className: "ok", textContent: "Speech models loaded" }));
    else if (s.models === "error") items.push(el("li", { className: "warn", textContent: `Speech models failed to load: ${s.models_error}` }));
    else items.push(el("li", { className: "wait", textContent: "Loading the speech models… (the very first time, they download, a few hundred MB)" }));
    if (!window.isSecureContext) items.push(el("li", { className: "warn", textContent: "The microphone only works on localhost or over HTTPS." }));
    list.replaceChildren(...items);
    // Check again until everything is loaded, so the list turns into ticks.
    if (s.models === "loading" || s.models === "not loaded") setTimeout(showStatus, 3000);
  } catch (err) {
    list.replaceChildren(el("li", { className: "warn", textContent: `Couldn't check status: ${err.message}` }));
  }
}

// The tutor line(s): cloud model and its offline fallback, or the local model alone.
function tutorStatus(llm) {
  const code = (text) => el("code", { textContent: text });
  const ollamaFix = (state, model) => state === "no model" ? ["Run ", code(`ollama pull ${model}`)] : ["Start Ollama with ", code("ollama serve")];
  const items = [];
  if (llm.mode === "local") {
    if (llm.state === "ok") items.push(el("li", { className: "ok" }, `Tutor: ${llm.model} (local, offline). For better grammar feedback, set `, code("GROQ_API_KEY"), " or ", code("GEMINI_API_KEY"), "."));
    else items.push(el("li", { className: "warn" }, `The local tutor (${llm.model}) isn't available. `, ...ollamaFix(llm.state, llm.model), ". Or set ", code("GROQ_API_KEY"), " / ", code("GEMINI_API_KEY"), " to use a cloud tutor."));
    return items;
  }
  if (llm.state === "ok") items.push(el("li", { className: "ok", textContent: `Tutor: ${llm.model} (${llm.provider})` }));
  else if (llm.state === "unreachable") items.push(el("li", { className: "warn", textContent: `Can't reach ${llm.provider}. Using the offline tutor until it's back.` }));
  else items.push(el("li", { className: "warn", textContent: `${llm.provider}: ${llm.detail || llm.state}. Using the offline tutor instead.` }));
  if (llm.fallback_state === "ok") items.push(el("li", { className: "ok", textContent: `Offline fallback: ${llm.fallback_model}` }));
  else items.push(el("li", { className: llm.state === "ok" ? "wait" : "warn" }, `No offline fallback (${llm.fallback_model}). `, ...ollamaFix(llm.fallback_state, llm.fallback_model), "."));
  return items;
}

// ---- Starting ----

$("#level").value = state.level;
$("#level").addEventListener("change", (e) => {
  state.level = e.target.value;
  localStorage.setItem("speak-level", state.level);
});

$("#start").addEventListener("click", async () => {
  const btn = $("#start");
  btn.disabled = true;
  btn.textContent = "Starting… (the tutor is thinking)";
  $("#start-error").hidden = true;
  // Ask for the microphone now, inside the click, rather than in the middle of the first hold.
  getStream().catch(() => {});
  try {
    const start = await api("/api/speak/start", { method: "POST", body: JSON.stringify({ level: state.level }) });
    state.vocab = start.vocab;
    state.history = [];
    $("#vocab").replaceChildren(...start.vocab.map((v) => el("span", { lang: "fr", title: v.translation, textContent: v.word })));
    $("#intro").hidden = true;
    $("#session").hidden = false;
    $("#dock").hidden = false;
    addTutorMessage(start);
  } catch (err) {
    $("#start-error").textContent = err.message;
    $("#start-error").hidden = false;
    btn.disabled = false;
    btn.textContent = "Start conversation";
    showStatus();
  }
});

// ---- Messages ----

// French text as tappable words. Elided clitics ("l'", "qu'") stay plain text.
const WORD_RE = /\p{L}+(?:['’-]\p{L}+)*/gu;
const ELISION_RE = /^(qu|jusqu|lorsqu|puisqu|[cdjlmnst])['’](?=\p{L})/iu;

function frenchText(text) {
  const p = el("p", { className: "fr", lang: "fr" });
  let last = 0;
  for (const match of text.matchAll(WORD_RE)) {
    p.append(text.slice(last, match.index));
    let word = match[0];
    const clitic = word.match(ELISION_RE);
    if (clitic) {
      p.append(clitic[0]);
      word = word.slice(clitic[0].length);
    }
    const btn = el("button", { type: "button", className: "w", textContent: word });
    btn.dataset.word = word.toLowerCase().replace(/’/g, "'");
    btn.addEventListener("click", () => openWord(btn, text));
    p.append(btn);
    last = match.index + match[0].length;
  }
  p.append(text.slice(last));
  markKnown(p, text);
  return p;
}

// Underline words that are already cards.
async function markKnown(container, text) {
  try {
    const tokens = await api("/api/process-text", { method: "POST", body: JSON.stringify({ text }) });
    const known = new Set(tokens.filter((t) => t.in_database).map((t) => t.normalized));
    container.querySelectorAll(".w").forEach((b) => b.classList.toggle("known", known.has(b.dataset.word)));
  } catch {
    /* highlighting is optional */
  }
}

function audioChip(url, label, slow = false) {
  const chip = el("button", { type: "button", className: "chip", textContent: label });
  chip.addEventListener("click", () => play(slow ? `${url}&speed=slow` : url, chip));
  return chip;
}

function addTutorMessage(turn) {
  const msg = el("li", { className: "msg tutor" });
  if (turn.tutor_note) msg.append(el("p", { className: "note", textContent: turn.tutor_note }));
  if (turn.tutor_correction) {
    msg.append(el("p", { className: "feedback" }, el("b", { textContent: "Grammar: " }), turn.tutor_feedback || ""));
    msg.append(el("p", { className: "correction" }, "Better: ", el("span", { className: "fr", lang: "fr", textContent: turn.tutor_correction })));
  }
  msg.append(el("div", { className: "bubble" }, frenchText(turn.tutor_reply_fr)));
  const repeat = el("button", { type: "button", className: "chip", textContent: "🎯 Repeat this", title: "Say this sentence; your pronunciation is checked against it", ariaPressed: "false" });
  repeat.addEventListener("click", () => setTarget(state.target === turn.tutor_reply_fr ? null : turn.tutor_reply_fr));
  repeat.dataset.target = turn.tutor_reply_fr;
  const tools = el("div", { className: "tools" },
    turn.tutor_audio_url ? audioChip(turn.tutor_audio_url, "▶ Play") : null,
    turn.tutor_audio_url ? audioChip(turn.tutor_audio_url, "🐢 Slowly", true) : null,
    repeat,
  );
  msg.append(tools);
  $("#chat").append(msg);
  state.history.push({ role: "tutor", text: turn.tutor_reply_fr });
  msg.scrollIntoView({ behavior: "smooth", block: "end" });
  if (turn.tutor_audio_url) play(turn.tutor_audio_url, tools.querySelector(".chip"));
}

function addUserPlaceholder() {
  const msg = el("li", { className: "msg user" }, el("div", { className: "bubble typing", textContent: "Listening to your recording…" }));
  $("#chat").append(msg);
  msg.scrollIntoView({ behavior: "smooth", block: "end" });
  return msg;
}

function fillUserMessage(msg, result) {
  msg.replaceChildren(el("div", { className: "bubble", lang: "fr", textContent: result.user_transcript || "(nothing recognised)" }));
  msg.append(scorecard(result));
}

function addNote(text, isError = false) {
  const note = el("li", { className: `msg tutor` }, el("p", { className: isError ? "error" : "hint", textContent: text }));
  $("#chat").append(note);
  note.scrollIntoView({ behavior: "smooth", block: "end" });
}

// ---- Pronunciation scorecard ----

function scorecard(r) {
  const card = el("div", { className: "score" });
  if (r.pronunciation_score === null || r.pronunciation_score === undefined) {
    card.append(el("p", { className: "hint", textContent: r.pronunciation_error || "No pronunciation check for this turn." }));
    return card;
  }
  const grade = r.pronunciation_score >= 90 ? "good" : r.pronunciation_score >= 70 ? "ok" : "bad";
  card.append(el("div", { className: "score-head" },
    el("span", {}, el("span", { className: `score-num ${grade}`, textContent: `${r.pronunciation_score}%` }), r.target_text ? " · repeating the tutor" : " pronunciation"),
    el("span", { className: "hint", textContent: r.phoneme_diffs.filter((d) => !d.minor).length ? "red: wrong or missing · amber: minor" : "" }),
  ));

  // Expected phonemes, coloured by what was heard; a gap between words.
  const expected = el("div", { className: "ipa" }, "/");
  r.expected_tokens.forEach((t, i) => {
    if (i && t.word !== r.expected_tokens[i - 1].word) expected.append(el("span", { className: "gap" }));
    const span = el("span", { className: `p ${t.mark === "ok" ? "" : t.mark}`, textContent: t.phoneme });
    if (t.word) span.title = t.word;
    expected.append(span);
  });
  expected.append("/");
  card.append(el("div", {}, el("div", { className: "label", textContent: "Expected" }), expected));
  card.append(el("div", {}, el("div", { className: "label", textContent: "Heard" }), el("div", { className: "ipa", textContent: `/${r.heard_ipa}/` })));

  if (r.pronunciation_tips?.length) {
    card.append(el("div", { className: "tips" }, el("div", { className: "label", textContent: "How to fix it" }),
      ...r.pronunciation_tips.map((t) => el("p", { textContent: t }))));
  }
  const shown = r.phoneme_diffs.slice(0, 6);
  if (shown.length) {
    card.append(el("ul", { className: "diffs" }, ...shown.map((d) => {
      const where = d.word ? ` in “${d.word}”` : "";
      const text = d.type === "substitution" ? `/${d.expected}/ sounded like /${d.heard}/${where}`
        : d.type === "deletion" ? `/${d.expected}/ missing${where}` : `extra /${d.heard}/${where}`;
      return el("li", { className: d.minor ? "minor" : "", textContent: d.minor ? `${text} (minor)` : text });
    })));
  }
  return card;
}

// ---- Repeat mode ----

function setTarget(text) {
  state.target = text;
  $("#target-bar").hidden = !text;
  $("#target-text").textContent = text || "";
  document.querySelectorAll("[data-target]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.target === text)));
  $("#mic-hint").textContent = text ? "Hold and say the sentence above" : "Hold to talk · or hold Space";
}
$("#target-clear").addEventListener("click", () => setTarget(null));

// ---- Recording ----

async function getStream() {
  if (state.stream?.active) return state.stream;
  state.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  return state.stream;
}

function pickMimeType() {
  const types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
  return types.find((t) => window.MediaRecorder?.isTypeSupported?.(t)) || "";
}

async function startRecording() {
  if (state.busy || state.recorder) return;
  let stream;
  try {
    stream = await getStream();
  } catch (err) {
    $("#mic-hint").textContent = `Microphone unavailable: ${err.message}`;
    return;
  }
  player.pause();
  const mimeType = pickMimeType();
  const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
  state.recorder = recorder;
  state.chunks = [];
  state.startedAt = performance.now();
  recorder.ondataavailable = (e) => e.data.size && state.chunks.push(e.data);
  recorder.onstop = () => {
    const duration = performance.now() - state.startedAt;
    const blob = new Blob(state.chunks, { type: recorder.mimeType || "audio/webm" });
    state.recorder = null;
    $("#mic").classList.remove("recording");
    if (duration < MIN_RECORDING_MS || !blob.size) {
      $("#mic-hint").textContent = "Too short. Hold the button the whole time you speak.";
      return;
    }
    sendTurn(blob);
  };
  recorder.start();
  $("#mic").classList.add("recording");
  $("#mic-hint").textContent = "Recording… release to send";
}

function stopRecording() {
  if (state.recorder?.state === "recording") state.recorder.stop();
}

const mic = $("#mic");
mic.addEventListener("pointerdown", (e) => {
  e.preventDefault();
  mic.setPointerCapture?.(e.pointerId);
  startRecording();
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) mic.addEventListener(type, stopRecording);
mic.addEventListener("contextmenu", (e) => e.preventDefault()); // long-press menu on phones

document.addEventListener("keydown", (e) => {
  if (e.code !== "Space" || e.repeat || $("#dock").hidden || e.target.closest?.("input, select, textarea")) return;
  e.preventDefault();
  startRecording();
});
document.addEventListener("keyup", (e) => {
  if (e.code === "Space") stopRecording();
});

// ---- Sending a turn ----

async function sendTurn(blob) {
  state.busy = true;
  mic.disabled = true;
  $("#mic-hint").textContent = "Checking your French…";
  const placeholder = addUserPlaceholder();
  const form = new FormData();
  const ext = blob.type.includes("mp4") ? "m4a" : blob.type.includes("ogg") ? "ogg" : "webm";
  form.append("audio", blob, `turn.${ext}`);
  form.append("history", JSON.stringify(state.history));
  form.append("vocab", JSON.stringify(state.vocab));
  form.append("level", state.level);
  if (state.target) form.append("target", state.target);
  try {
    const result = await api("/api/speak/turn", { method: "POST", body: form });
    fillUserMessage(placeholder, result);
    if (result.user_transcript) state.history.push({ role: "user", text: result.user_transcript });
    if (result.target_text) setTarget(null);
    if (result.tutor_reply_fr) addTutorMessage(result);
    else if (result.tutor_error) addNote(result.tutor_error, true);
  } catch (err) {
    placeholder.remove();
    addNote(`Couldn't process that: ${err.message}`, true);
  } finally {
    state.busy = false;
    mic.disabled = false;
    if (!state.target) $("#mic-hint").textContent = "Hold to talk · or hold Space";
  }
}

// ---- Audio ----

function play(url, chip) {
  player.pause();
  document.querySelectorAll(".chip.playing").forEach((c) => c.classList.remove("playing"));
  player.src = url;
  chip?.classList.add("playing");
  const done = () => chip?.classList.remove("playing");
  player.onended = player.onerror = player.onpause = done;
  player.play().catch(done); // autoplay can be blocked until the first tap
}

// ---- Word lookup sheet ----

const sheet = $("#sheet");
let sheetFor = null;

function closeSheet() {
  sheet.hidden = true;
  sheetFor?.classList.remove("active");
  sheetFor = null;
}
document.addEventListener("keydown", (e) => e.key === "Escape" && closeSheet());

async function openWord(btn, sentence) {
  if (sheetFor === btn) return closeSheet();
  sheetFor?.classList.remove("active");
  sheetFor = btn;
  btn.classList.add("active");
  const word = btn.dataset.word;
  const close = el("button", { type: "button", className: "icon-btn", ariaLabel: "Close", textContent: "×", onclick: closeSheet });
  const heading = el("h2", { id: "sheet-word", className: "sheet-word", lang: "fr", textContent: word });
  const loading = el("p", { className: "hint", textContent: "Looking up…" });
  sheet.replaceChildren(el("div", { className: "sheet-head" }, heading, close), loading);
  sheet.hidden = false;

  let result = null;
  let fallback = null;
  try {
    result = await api(`/api/lookup/${encodeURIComponent(word)}`);
  } catch (err) {
    if (err.status === 404) fallback = await api(`/api/translate?text=${encodeURIComponent(word)}`).then((r) => r.translation).catch(() => null);
  }
  if (sheetFor !== btn) return;

  if (result?.gender && result.definition) {
    heading.replaceChildren(el("span", { className: "article", textContent: `${ARTICLES[result.gender]} ` }), word);
    if (result.gender !== "mf") heading.className = `sheet-word g-${result.gender}`;
  }
  const spoken = result?.gender && result.gender !== "mf" && result.definition ? `${ARTICLES[result.gender]} ${word}` : word;
  const url = `/api/tts/fr?text=${encodeURIComponent(spoken)}`;
  const parts = [el("div", { className: "tools" }, audioChip(url, "▶ Play"), audioChip(url, "🐢 Slowly", true),
    result?.ipa ? el("span", { className: "hint", textContent: result.ipa }) : null)];
  if (result) {
    for (const m of result.meanings.slice(0, 3)) {
      parts.push(el("h3", { textContent: m.part_of_speech }), el("ol", {}, ...m.definitions.slice(0, 3).map((d) => el("li", { textContent: d }))));
    }
  } else {
    parts.push(el("p", { className: "hint", textContent: fallback ? `Machine translation: ${fallback}` : "No dictionary entry." }));
  }

  if (btn.classList.contains("known")) {
    parts.push(el("p", { className: "hint", textContent: "✓ This word is in your cards." }));
  } else {
    const translation = el("input", { required: true, autocomplete: "off", value: result?.definition ?? fallback ?? "", ariaLabel: "Translation" });
    const save = el("button", { type: "submit", className: "btn primary", textContent: `Save “${word}” to cards` });
    const error = el("p", { className: "error", hidden: true });
    const form = el("form", {}, el("h3", { textContent: "Translation" }), translation, save, error);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      save.disabled = true;
      try {
        await api("/cards/", {
          method: "POST",
          body: JSON.stringify({ word, translation: translation.value.trim(), gender: result?.gender ?? null, example_sentence: sentence }),
        });
        document.querySelectorAll(`.w[data-word="${CSS.escape(word)}"]`).forEach((b) => b.classList.add("known"));
        form.replaceWith(el("p", { className: "hint", textContent: "✓ Saved to your cards." }));
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
        save.disabled = false;
      }
    });
    parts.push(form);
  }
  loading.replaceWith(...parts);
}

showStatus();
