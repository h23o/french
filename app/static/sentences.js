// Sentence review: translate (or transcribe) a sentence from your deck into French, word by word.
// Each word is checked when you finish it: green if right, amber if only the accents are off,
// purple if a hint finished it. A wrong word stays put until it's fixed.

const $ = (sel) => document.querySelector(sel);
const player = new Audio();
const ROUND = 5;
const params = new URLSearchParams(location.search);

// Words keep their inner apostrophes and hyphens: "c'est", "aujourd'hui", "demi-sœur", "est-ce".
const WORD_RE = /[\p{L}\p{N}]+(?:['’-][\p{L}\p{N}]+)*/gu;
const ACCENTS = ["à", "â", "æ", "ç", "é", "è", "ê", "ë", "î", "ï", "ô", "œ", "ù", "û", "ü", "ÿ"];
const AZERTY = ["azertyuiop", "qsdfghjklm", "wxcvbn'-"];

// free: type the whole sentence and have any correct translation accepted (not available when listening).
const settings = { listen: false, keyboard: false, free: true, ...JSON.parse(localStorage.getItem("sentences-settings") || "{}") };
const saveSettings = () => localStorage.setItem("sentences-settings", JSON.stringify(settings));
const freeMode = () => settings.free && !settings.listen;

let sentences = [];
let index = 0;
let s = null; // the sentence being worked on (see startSentence)
const history = []; // finished sentences, for the summary

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

// ---- Comparing words ----

const norm = (w) => w.normalize("NFC").replace(/’/g, "'").toLowerCase().replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
const fold = (w) => norm(w).replace(/œ/g, "oe").replace(/æ/g, "ae").normalize("NFD").replace(/\p{M}/gu, "");

// "oe" typed for "œ" is just how the ligature is typed, not a mistake.
const lig = (w) => norm(w).replace(/œ/g, "oe").replace(/æ/g, "ae");

function judge(typed, expected) {
  if (!norm(typed)) return "empty";
  if (lig(typed) === lig(expected)) return "ok";
  if (fold(typed) === fold(expected)) return "accent";
  return "wrong";
}

// ---- Sentence state ----

function tokenize(text) {
  const tokens = [];
  let last = 0;
  for (const m of text.matchAll(WORD_RE)) {
    if (m.index > last) tokens.push({ sep: text.slice(last, m.index) });
    tokens.push({ word: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) tokens.push({ sep: text.slice(last) });
  return tokens;
}

function startSentence() {
  const item = sentences[index];
  const tokens = tokenize(item.french);
  s = {
    item,
    tokens,
    words: tokens.filter((t) => t.word).map((t) => t.word),
    marks: [], // per finished word: "ok" | "accent" | "hinted"
    buffer: "", // the word being typed
    wrong: false, // the buffer was submitted and rejected
    mistakes: 0,
    hints: 0,
    missed: new Set(), // words that took a mistake or a hint
    listened: settings.listen,
    finished: false,
    checking: false, // waiting for the free answer to be graded
  };
  $("#typer").value = "";
  $("#feedback").hidden = true;
  $("#answer").classList.remove("shake");
  $("#result").hidden = true;
  $("#next").hidden = true;
  showMode();
  render();
  updateHeader();
  focusTyper();
  if (settings.listen) setTimeout(() => play(), 250);
}

function accept(mark) {
  $("#answer").classList.remove("shake");
  s.marks.push(mark);
  s.buffer = "";
  s.wrong = false;
  $("#typer").value = "";
  if (s.marks.length === s.words.length) finish();
}

function submit() {
  if (s.finished) return next();
  if (freeMode()) return checkFree();
  const expected = s.words[s.marks.length];
  const verdict = judge(s.buffer, expected);
  if (verdict === "empty") return;
  if (verdict === "wrong") {
    if (!s.wrong) s.mistakes++;
    s.wrong = true;
    s.missed.add(expected);
    shake();
  } else {
    if (verdict === "accent") s.missed.add(expected);
    accept(verdict);
  }
  render();
}

// Typing straight into the input: a space (or a finished word) moves on.
function onInput() {
  if (s.finished) {
    $("#typer").value = "";
    return;
  }
  let value = $("#typer").value;
  if (freeMode()) {
    s.buffer = value;
    return;
  }
  if (value.includes(" ")) {
    const [word, ...rest] = value.split(" ");
    s.buffer = word;
    if (word) submit();
    else {
      $("#typer").value = rest.join(" "); // a leading space after an auto-accepted word
      s.buffer = $("#typer").value;
    }
    render();
    return;
  }
  s.buffer = value;
  s.wrong = false;
  // Exactly right (accents included): accept without waiting for the space.
  const expected = s.words[s.marks.length];
  if (expected && lig(value) === lig(expected)) accept("ok");
  render();
}

function typeText(text) {
  if (s.finished) return;
  if (freeMode()) {
    const t = $("#typer");
    t.setRangeText(text, t.selectionStart ?? t.value.length, t.selectionEnd ?? t.value.length, "end");
    onInput();
    return focusTyper();
  }
  $("#typer").value += text;
  onInput();
  focusTyper();
}

function backspace() {
  if (s.finished) return;
  if (freeMode()) {
    const t = $("#typer");
    const start = t.selectionStart ?? t.value.length;
    const end = t.selectionEnd ?? start;
    t.setRangeText("", start === end ? Math.max(0, start - 1) : start, end, "end");
    onInput();
    return focusTyper();
  }
  if (s.buffer) {
    $("#typer").value = s.buffer.slice(0, -1);
    onInput();
  } else undo();
}

function hint() {
  if (s.finished) return;
  if (freeMode()) {
    const typed = $("#typer").value.trim().split(/\s+/).filter(Boolean);
    let k = 0;
    while (k < typed.length && k < s.words.length && norm(typed[k]) === norm(s.words[k])) k++;
    if (k >= s.words.length) return;
    s.hints++;
    s.missed.add(s.words[k]);
    $("#typer").value = [...s.words.slice(0, k + 1)].join(" ") + " ";
    onInput();
    return focusTyper();
  }
  const expected = s.words[s.marks.length];
  const typed = norm(s.buffer);
  let k = 0;
  while (k < typed.length && k < expected.length && typed[k] === norm(expected)[k]) k++;
  s.hints++;
  s.missed.add(expected);
  const filled = expected.slice(0, k + 1);
  if (filled.length >= expected.length) accept("hinted");
  else {
    s.buffer = filled;
    s.wrong = false;
    $("#typer").value = filled;
  }
  render();
  focusTyper();
}

function undo() {
  if (s.finished) return;
  if (freeMode()) {
    $("#typer").value = $("#typer").value.trimEnd().replace(/\S+$/, "");
    onInput();
    return focusTyper();
  }
  if (s.buffer) s.buffer = "";
  else if (s.marks.length) {
    s.marks.pop();
    s.buffer = "";
  }
  s.wrong = false;
  $("#typer").value = s.buffer;
  render();
  focusTyper();
}

function clearWord() {
  if (s.finished) return;
  if (freeMode()) {
    $("#typer").value = "";
    return onInput();
  }
  s.buffer = "";
  s.wrong = false;
  $("#typer").value = "";
  render();
}

function restart() {
  startSentence();
}

// ---- Drawing ----

function render() {
  $("#answer").classList.toggle("free", freeMode() && !s.finished);
  $("#typer").placeholder = freeMode() ? "Type the whole sentence in French, then press Enter…" : "";
  if (freeMode() && !s.finished) {
    $("#word-count").textContent = "Any correct translation counts · Enter to check";
    $("#word-dots").replaceChildren();
    return;
  }
  const line = $("#line");
  line.replaceChildren();
  let w = 0;
  const done = s.marks.length;
  s.tokens.forEach((t, i) => {
    if (t.sep !== undefined) {
      // Punctuation shows once every word before it is done; ahead of that, just a space.
      const before = s.tokens.slice(0, i).filter((x) => x.word).length;
      line.append(before <= done || s.finished ? t.sep : " ");
      return;
    }
    if (w < done) {
      line.append(el("span", { className: `w ${s.marks[w]}`, textContent: t.word }));
    } else if (w === done && !s.finished) {
      const cur = el("span", { className: `w cur${s.wrong ? " wrong" : ""}`, textContent: s.buffer });
      line.append(cur, el("span", { className: "caret" }));
      if (!s.buffer) line.append(placeholder(t.word, true));
    } else {
      line.append(placeholder(t.word));
    }
    w++;
  });

  $("#word-count").textContent = `${done} of ${s.words.length} words`;
  $("#word-dots").replaceChildren(...s.words.map((_, i) => el("span", { className: s.marks[i] ?? "" })));
}

function placeholder(word, next = false) {
  const letters = word.replace(/[^\p{L}\p{N}]/gu, "").length;
  return el("span", { className: `ph${next ? " next" : ""}`, style: `width: ${Math.max(letters, 1) * 0.55}em` });
}

function shake() {
  const box = $("#answer");
  box.classList.remove("shake");
  void box.offsetWidth;
  box.classList.add("shake");
}

function updateHeader() {
  $("#counter").textContent = matchMedia("(max-width: 560px)").matches ? `${index + 1} / ${sentences.length}` : `Sentence ${index + 1} of ${sentences.length}`;
  $("#steps").replaceChildren(...sentences.map((_, i) => el("span", { className: i < index ? "done" : i === index ? "now" : "" })));
}

function showMode() {
  const listen = settings.listen;
  $("#mode-label").textContent = listen ? "Type what you hear" : "Translate into French";
  $("#mode").textContent = listen ? "📝 Translate instead" : "🎧 Try listening instead";
  $("#free").hidden = listen;
  $("#free").textContent = settings.free ? "🧩 Word by word" : "✏️ Free answer";
  $("#free").title = settings.free ? "Type it word by word, each word checked against the original" : "Type the whole sentence; any correct translation counts";
  $("#english").hidden = listen && !s?.finished;
  $("#english").textContent = s.item.english;
  const prompt = $("#listen-prompt");
  prompt.hidden = !listen || s.finished;
  if (listen) {
    prompt.replaceChildren(
      el("button", { type: "button", className: "tool primary", textContent: "▶ Play sentence", onclick: () => play() }),
      el("button", { type: "button", className: "tool", textContent: "🐢 Slowly", onclick: () => play(true) }),
      el("p", { textContent: "Type the French you hear." }),
    );
  }
}

// outcome (free answers): {perfect, verdict, notes: [nodes]}; word-by-word works it out from the marks.
function finish(outcome = null) {
  s.finished = true;
  $("#english").hidden = false;
  $("#listen-prompt").hidden = true;
  $("#feedback").hidden = true;
  if (outcome) {
    // Show the original sentence in the line, all words done.
    s.marks = s.words.map(() => (outcome.perfect ? "ok" : "hinted"));
  }
  const perfect = outcome ? outcome.perfect : !s.mistakes && !s.hints && !s.marks.includes("accent");
  const bits = [];
  if (s.mistakes) bits.push(`${s.mistakes} mistake${s.mistakes === 1 ? "" : "s"}`);
  if (s.hints) bits.push(`${s.hints} hint${s.hints === 1 ? "" : "s"}`);
  const accents = s.marks.filter((m) => m === "accent").length;
  if (accents) bits.push(`${accents} accent slip${accents === 1 ? "" : "s"}`);
  const verdict = outcome?.verdict ?? (perfect ? "Parfait !" : `Done · ${bits.join(" · ")}`);
  const missed = [...s.missed];
  const differs = outcome?.answer && sentenceKey(outcome.answer) !== sentenceKey(s.item.french);
  $("#result").replaceChildren(...[
    el("p", { className: `verdict${perfect ? " perfect" : ""}`, textContent: verdict }),
    ...(outcome?.notes ?? []),
    el("p", { className: "fr", lang: "fr" }, differs ? el("span", { className: "note", textContent: "Original: " }) : null, s.item.french,
      el("button", { type: "button", className: "tool", textContent: "▶", ariaLabel: "Play", onclick: () => play() }),
      el("button", { type: "button", className: "tool", textContent: "🐢", ariaLabel: "Play slowly", onclick: () => play(true) })),
    missed.length ? el("p", { className: "note" }, "Practise: ", ...missed.flatMap((m, i) => [i ? ", " : "", el("b", { lang: "fr", textContent: m })])) : null,
    el("p", { className: "note" }, "From your card ", el("b", { lang: "fr", textContent: s.item.word }), "."),
  ].filter(Boolean));
  $("#result").hidden = false;
  $("#next").hidden = false;
  $("#next").firstChild.textContent = index + 1 < sentences.length ? "Next sentence → " : "See results → ";
  history.push({ ...s.item, perfect, mistakes: s.mistakes, hints: s.hints, accents, answer: outcome?.answer });
  render();
  play();
}

// ---- Free answers ----

const sentenceKey = (text) => text.split(/\s+/).map(lig).filter(Boolean).join(" ");
const foldKey = (text) => text.split(/\s+/).map(fold).filter(Boolean).join(" ");

function note(label, text, lang = "fr") {
  return el("p", { className: "note" }, `${label} `, el("b", { lang, textContent: text }));
}

async function checkFree() {
  const answer = $("#typer").value.trim();
  if (!answer || s.checking) return;
  const original = s.item.french;
  // The original, give or take punctuation and capitals: no need to ask.
  if (sentenceKey(answer.replace(/[^\p{L}\p{N}'’\s-]/gu, " ")) === sentenceKey(original.replace(/[^\p{L}\p{N}'’\s-]/gu, " "))) {
    return finish({ perfect: !s.hints, verdict: s.hints ? `Done · ${s.hints} hint${s.hints === 1 ? "" : "s"}` : "Parfait !", answer });
  }
  if (foldKey(answer.replace(/[^\p{L}\p{N}'’\s-]/gu, " ")) === foldKey(original.replace(/[^\p{L}\p{N}'’\s-]/gu, " "))) {
    return showFeedback("bad", [el("p", {}, "Almost: check the accents. It's ", el("b", { className: "fr", lang: "fr", textContent: original }))], answer, true);
  }
  s.checking = true;
  showFeedback("wait", [el("p", { textContent: "Checking your translation…" })]);
  let result;
  try {
    const resp = await fetch("/api/sentences/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ english: s.item.english, reference: original, answer }),
    });
    const body = await resp.json().catch(() => null);
    if (!resp.ok) throw new Error(body?.detail || `Request failed (${resp.status})`);
    result = body;
  } catch (err) {
    s.checking = false;
    return showUnsure(answer, err.message);
  }
  s.checking = false;
  if (result.correct) {
    return finish({
      perfect: !s.hints && !s.mistakes,
      verdict: s.mistakes ? "Correct now!" : "✓ Correct! A different wording from the original",
      notes: [note("You wrote:", answer)],
      answer,
    });
  }
  s.mistakes++;
  shake();
  showFeedback("bad", [
    el("p", {}, "Not quite. ", result.explanation ?? ""),
    result.corrected ? el("p", {}, "Better: ", el("b", { className: "fr", lang: "fr", textContent: result.corrected })) : null,
  ], answer, true);
}

// Below the answer box: the verdict, with "show the answer" (and for an unsure check, your own call).
function showFeedback(kind, nodes, answer = "", canGiveUp = false) {
  const box = $("#feedback");
  box.className = `feedback ${kind}`;
  box.replaceChildren(...nodes.filter(Boolean));
  if (canGiveUp) {
    box.append(el("div", { className: "row" },
      el("span", { className: "note", textContent: "Edit your answer and press Enter again, or" }),
      el("button", { type: "button", className: "tool", textContent: "Show the original", onclick: () => giveUp(answer) })));
  }
  box.hidden = false;
  focusTyper();
}

function giveUp(answer) {
  s.mistakes = Math.max(s.mistakes, 1);
  finish({ perfect: false, verdict: "Here's the original", notes: answer ? [note("You wrote:", answer)] : [], answer });
}

// The check couldn't run (offline, no cloud key, rate limit): compare with the original yourself.
function showUnsure(answer, reason) {
  const box = $("#feedback");
  box.className = "feedback unsure";
  box.replaceChildren(
    el("p", {}, "Couldn't check that automatically (", reason, "). Compare it with the original:"),
    el("p", { className: "fr", lang: "fr", textContent: s.item.french }),
    el("div", { className: "row" },
      el("button", { type: "button", className: "tool primary", textContent: "✓ Mine means the same",
        onclick: () => finish({ perfect: !s.hints, verdict: "✓ Marked correct", notes: [note("You wrote:", answer)], answer }) }),
      el("button", { type: "button", className: "tool", textContent: "✗ Mine was wrong", onclick: () => giveUp(answer) })),
  );
  box.hidden = false;
}

function next() {
  index++;
  if (index < sentences.length) return startSentence();
  showSummary();
}

function showSummary() {
  player.pause();
  const perfect = history.filter((h) => h.perfect).length;
  $("#done-title").textContent = perfect === history.length ? "A perfect round!" : `${perfect} of ${history.length} perfect`;
  const mistakes = history.reduce((n, h) => n + h.mistakes, 0);
  const hints = history.reduce((n, h) => n + h.hints, 0);
  $("#done-sub").textContent = `${mistakes} mistake${mistakes === 1 ? "" : "s"} · ${hints} hint${hints === 1 ? "" : "s"}`;
  $("#summary").replaceChildren(...history.map((h) => el("li", {},
    el("span", { className: "mark", textContent: h.perfect ? "✅" : "✏️" }),
    el("span", { className: "fr", lang: "fr", textContent: h.french }),
    el("span", { className: "en", textContent: h.english }),
  )));
  $("#exercise").hidden = true;
  $("#done").hidden = false;
  $("#counter").textContent = "";
  $("#steps").replaceChildren(...sentences.map(() => el("span", { className: "done" })));
}

// ---- Audio ----

function play(slow = false) {
  player.pause();
  player.src = s.item.audio_url + (slow ? "&speed=slow" : "");
  player.play().catch(() => {});
}

// ---- Keyboard ----

function key(label, onPress, cls = "") {
  const btn = el("button", { type: "button", className: `key ${cls}`, textContent: label });
  btn.addEventListener("mousedown", (e) => e.preventDefault()); // keep the focus (and caret) in the answer
  btn.addEventListener("click", onPress);
  return btn;
}

function buildKeyboard() {
  $("#kb-accents").replaceChildren(...ACCENTS.map((ch) => key(ch, () => typeText(ch))));
  const rows = AZERTY.map((row) => el("div", { className: "kb-row" }, ...[...row].map((ch) => key(ch, () => typeText(ch)))));
  rows[2].append(key("⌫", backspace, "wide"));
  rows.push(el("div", { className: "kb-row" }, key("space", () => typeText(" "), "wide space"), key("⏎", submit, "wide")));
  $("#kb-full").replaceChildren(...rows);
  showKeyboard();
}

function showKeyboard() {
  $("#kb-full").hidden = !settings.keyboard;
  $("#kb-toggle").setAttribute("aria-pressed", String(settings.keyboard));
}

$("#kb-toggle").addEventListener("click", () => {
  settings.keyboard = !settings.keyboard;
  saveSettings();
  showKeyboard();
});

// ---- Input and shortcuts ----

const typer = $("#typer");
function focusTyper() {
  typer.focus({ preventScroll: true });
}
typer.addEventListener("input", onInput);
typer.addEventListener("focus", () => $("#answer").classList.add("focused"));
typer.addEventListener("blur", () => $("#answer").classList.remove("focused"));
typer.addEventListener("keydown", (e) => {
  const mod = e.ctrlKey || e.metaKey;
  if (e.key === "Enter" && e.shiftKey) {
    e.preventDefault();
    play();
  } else if (e.key === "Enter" && mod) {
    e.preventDefault();
    restart();
  } else if (e.key === "Enter") {
    e.preventDefault();
    submit();
  } else if (e.altKey && e.code === "KeyH") {
    e.preventDefault();
    hint();
  } else if (mod && e.key.toLowerCase() === "z") {
    e.preventDefault();
    undo();
  } else if (e.key === "Escape") {
    e.preventDefault();
    clearWord();
  } else if (e.key === "Backspace" && !typer.value && !freeMode()) {
    e.preventDefault();
    undo(); // past the start of this word: reopen the previous one
  }
});
// Enter also moves on when focus is elsewhere (e.g. after clicking a tool).
document.addEventListener("keydown", (e) => {
  if (e.target !== typer && e.key === "Enter" && s?.finished && !e.target.closest("button, a")) next();
});

$("#answer").addEventListener("click", focusTyper);
$("#hint").addEventListener("click", hint);
$("#undo").addEventListener("click", undo);
$("#clear").addEventListener("click", () => { clearWord(); focusTyper(); });
$("#play").addEventListener("click", () => play());
$("#play-slow").addEventListener("click", () => play(true));
$("#restart").addEventListener("click", restart);
$("#next").addEventListener("click", next);
$("#mode").addEventListener("click", () => {
  const wasFree = freeMode();
  settings.listen = !settings.listen;
  saveSettings();
  if (s.finished) return showMode();
  if (wasFree || freeMode()) return startSentence(); // free and word-by-word answers don't carry over
  s.listened = s.listened || settings.listen;
  showMode();
  focusTyper();
  if (settings.listen) play();
});
$("#free").addEventListener("click", () => {
  settings.free = !settings.free;
  saveSettings();
  if (!s.finished) startSentence();
  else showMode();
});
$("#again").addEventListener("click", () => load());

// ---- Loading ----

async function load() {
  $("#done").hidden = true;
  $("#exercise").hidden = true;
  $("#loading").hidden = false;
  history.length = 0;
  index = 0;
  const query = new URLSearchParams({ count: ROUND });
  if (params.get("lesson")) {
    query.set("lesson", params.get("lesson"));
    if (params.get("chapter")) query.set("chapter", params.get("chapter"));
  }
  try {
    const resp = await fetch(`/api/sentences?${query}`);
    if (!resp.ok) throw new Error(`Request failed (${resp.status})`);
    sentences = await resp.json();
  } catch (err) {
    $("#loading").querySelector("p").textContent = `Couldn't load sentences: ${err.message}`;
    return;
  }
  if (!sentences.length) {
    $("#loading").querySelector("p").textContent = "No sentences yet. Cards get example sentences (with their English) when you save them from the reader or the Library.";
    return;
  }
  $("#loading").hidden = true;
  $("#exercise").hidden = false;
  startSentence();
}

buildKeyboard();
load();
