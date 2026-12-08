/* x-research relay card. Loaded into T3 Code's inline frame (or the popup window) by a small stub.
   Everything it shows comes from the relay's /api/state; all text is set with textContent. */
(function () {
"use strict";
const me = document.currentScript;
const src = new URL(me.src);
const BASE = src.origin;
const TOKEN = src.searchParams.get("t") || "";
const IN_WINDOW = me.dataset.window === "1";
const COARSE = !!(window.matchMedia && window.matchMedia("(pointer: coarse)").matches);
let TOUCH = false;  // remote card on a touch screen
const root = document.getElementById("xr-relay");
if (!root || root.dataset.ready) return;
root.dataset.ready = "1";

const CSS = `
.xr{font-size:14px;line-height:1.5;color:var(--foreground);display:flex;flex-direction:column;gap:10px;max-width:100%;min-width:0}
.xr *{box-sizing:border-box}
.xr a{color:var(--ring);overflow-wrap:anywhere}
.xr-open{font-size:13px;align-self:center}
.xr [hidden]{display:none!important}
.xr-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.xr-push{margin-left:auto}
.xr-muted{color:var(--muted-foreground);font-size:13px}
.xr-purpose{margin:0;flex:1 1 260px;overflow-wrap:anywhere}
.xr-live{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted-foreground)}
.xr-box{background:var(--card);border:1px solid var(--border);border-radius:var(--radius,10px);padding:14px 16px}
.xr h2{font-size:14px;font-weight:600;margin:0}
.xr button{font:inherit;font-size:13px;color:inherit;min-height:32px;padding:0 12px;border-radius:7px;border:1px solid var(--border);background:var(--card);cursor:pointer}
.xr button:hover:not(:disabled){background:var(--secondary)}
.xr button:active:not(:disabled){transform:translateY(1px)}
.xr button:disabled{cursor:not-allowed;opacity:.55}
.xr button.primary{background:var(--primary);border-color:var(--primary);color:var(--primary-foreground);font-weight:600}
.xr button.primary:hover:not(:disabled){background:var(--primary);opacity:.88}
.xr button.quiet{border-color:transparent;background:transparent;color:var(--muted-foreground);padding:0 8px}
.xr button:focus-visible,.xr textarea:focus-visible,.xr input:focus-visible,.xr summary:focus-visible{outline:2px solid var(--ring);outline-offset:1px}
.xr-seg{display:inline-flex;background:var(--secondary);border-radius:8px;padding:2px}
.xr-seg button{min-height:28px;border:0;background:transparent;color:var(--muted-foreground)}
.xr-seg button[aria-pressed=true]{background:var(--card);color:var(--foreground);font-weight:600}
.xr textarea,.xr input[type=text]{width:100%;font:12.5px/1.5 var(--font-mono,monospace);color:var(--foreground);background:var(--background);border:1px solid var(--border);border-radius:8px;padding:9px 11px}
.xr input[type=text]{font:13px var(--font-sans,sans-serif)}
.xr textarea::placeholder,.xr input::placeholder{color:var(--muted-foreground)}
.xr textarea.drop{resize:none;height:64px;border-style:dashed;border-width:1.5px;margin-top:8px;font-family:var(--font-sans,sans-serif);font-size:13px}
.xr textarea.drop:focus{border-style:solid}
.xr details{margin-top:8px}
.xr summary{cursor:pointer;width:fit-content;font-size:13px;color:var(--muted-foreground)}
.xr pre{margin:8px 0 0;padding:10px 12px;max-height:220px;overflow:auto;border-radius:8px;background:var(--code-background,var(--secondary));font:12px/1.55 var(--font-mono,monospace);white-space:pre-wrap;overflow-wrap:anywhere}
.xr-note{margin-top:8px;font-size:13px}
.xr-msg{padding:6px 10px;border-radius:7px;font-size:13px;margin-top:6px}
.xr-msg.warn,.xr-msg.info{background:var(--warning-surface);color:var(--warning-foreground)}
.xr-msg.bad{background:var(--destructive-surface);color:var(--destructive-foreground)}
.xr-msg.ok{color:var(--success-foreground,var(--success));padding-left:0}
.xr-dot{width:8px;height:8px;border-radius:50%;flex:none;border:1.5px solid var(--muted-foreground)}
.xr-dot.ok{background:var(--success);border-color:var(--success)}
.xr-dot.warn{background:var(--warning);border-color:var(--warning)}
.xr-dot.bad{background:var(--destructive);border-color:var(--destructive)}
.xr-dot.skip{border-style:dashed}
.xr-list{padding:2px 16px}
.xr-req{border-top:1px solid var(--border);padding:8px 0}
.xr-req:first-child{border-top:0}
.xr-req-head{display:flex;align-items:center;gap:10px}
.xr .xr-name{flex:1;min-width:0;display:flex;gap:8px;align-items:baseline;text-align:left;border:0;background:transparent;padding:4px 0}
.xr .xr-name:hover:not(:disabled){background:transparent;text-decoration:underline;text-underline-offset:3px}
.xr-name b{white-space:nowrap}
.xr-name span{color:var(--muted-foreground);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.xr-state{font-size:12px;color:var(--muted-foreground);white-space:nowrap}
.xr-body{padding:2px 0 6px 18px}
.xr-items{list-style:none;margin:8px 0 0;padding:0;max-height:340px;overflow:auto}
.xr-items li{padding:6px 0;border-top:1px solid var(--border)}
.xr-who{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;font-size:13px}
.xr-who span{font-size:12px;color:var(--muted-foreground);overflow-wrap:anywhere}
.xr-prev{font-size:13px;color:var(--muted-foreground);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.xr-flag{font-size:12px;color:var(--warning-foreground)}
.xr-body textarea.raw{height:150px;resize:vertical;margin-top:8px}
.xr-banner{padding:10px 12px;border-radius:8px;background:var(--destructive-surface);color:var(--destructive-foreground)}
@media (max-width:480px){.xr button{min-height:40px}.xr-name{flex-wrap:wrap}.xr-body{padding-left:0}}
@media (max-width:400px){.xr-seg{width:100%}.xr-seg button{flex:1 1 auto}}
@media (pointer:coarse){.xr.xr-remote textarea,.xr.xr-remote input[type=text],.xr.xr-remote textarea.drop{font-size:16px}}
`;

const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
};
const btn = (cls, text, onclick) => {
  const b = el("button", cls, text);
  b.type = "button";
  if (onclick) b.onclick = onclick;
  return b;
};
const add = (parent, ...kids) => { parent.append(...kids); return parent; };
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

let S = null, finished = false, armed = null, lastCopied = null;
const open = new Set();      // expanded request rows
const rows = [];
const pending = new Map();   // index -> unsent edit
let editTimer = null, queue = Promise.resolve();
const ui = {};

async function call(path, body) {
  const res = await fetch(BASE + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-XR-Token": TOKEN, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `error ${res.status}`);
  return data;
}

/* one request at a time, so a slow earlier answer can never overwrite a later one */
function send(path, body) {
  const next = queue.then(() => call(path, body)).then(data => {
    if (data.state) { S = data.state; paint(); }
    return data;
  });
  queue = next.catch(() => {});
  return next;
}

function say(box, level, text) {
  box.replaceChildren(...(text ? [el("div", `xr-msg ${level}`, text)] : []));
}

function flash(button, text) {
  if (!button.dataset.label) button.dataset.label = button.textContent;
  button.textContent = text;
  clearTimeout(button._t);
  button._t = setTimeout(() => { button.textContent = button.dataset.label; }, 2200);
}

function promptText(kind, index) {
  if (kind === "prompt") return index === null ? S.combined_prompt : S.requests[index].prompt;
  if (kind === "continue") return index === null ? S.continue_all : S.requests[index].continue_prompt;
  if (kind === "more" && index !== null) return S.requests[index].more_prompt;
  return "";
}

function targetUrl() {
  return (S.targets && S.targets[S.target]) || "https://grok.com/";
}

function manualHint(failed) {
  if (TOUCH) return failed ? "Could not copy. Long-press to copy the selected text."
                            : "Long-press to copy the selected text.";
  return failed ? "Could not set the clipboard. Press Ctrl+C on the selected text."
                : "Press Ctrl+C on the selected text.";
}

function execCopy(text) {
  try {
    const t = document.createElement("textarea");
    t.value = text;
    t.setAttribute("readonly", "");
    t.style.position = "fixed";
    t.style.top = "-1000px";
    t.style.left = "-1000px";
    document.body.appendChild(t);
    t.focus();
    t.select();
    t.setSelectionRange(0, text.length);
    const ok = document.execCommand("copy");
    t.remove();
    return ok;
  } catch (e) { return false; }
}

function showManual(text, failed) {
  ui.manual.hidden = false;
  ui.manualMsg.textContent = manualHint(failed);
  ui.manualText.value = text;
  ui.manualText.select();
}

/* remote: copy in this browser, synchronously in the click, then tell the relay which is current */
function copyRemote(kind, index, openGrok, button) {
  const text = promptText(kind, index);
  lastCopied = index;
  ui.manual.hidden = true;
  send("/api/copy", { kind, index, open: false }).catch(() => {});
  // Grok opens only once the text is on the clipboard: leaving the page first can lose the copy
  const copied = () => {
    if (openGrok) window.open(targetUrl(), "_blank", "noopener");
    flash(button, openGrok ? "Copied, now paste in Grok" : "Copied");
  };
  const failed = () => {
    showManual(text, false);
    flash(button, "Select and copy");
  };
  // execCommand first: it is synchronous, so it still counts as part of the tap if it works
  if (execCopy(text)) return copied();
  if (!navigator.clipboard || !navigator.clipboard.writeText) return failed();
  navigator.clipboard.writeText(text).then(copied, failed);
}

/* on the laptop the relay writes the clipboard; a remote card does it in its own browser */
async function copyOut(kind, index, openGrok, button) {
  if (S && S.remote) return copyRemote(kind, index, openGrok, button);
  ui.manual.hidden = true;
  try {
    const r = await send("/api/copy", { kind, index, open: openGrok });
    lastCopied = index;
    if (r.ok) return flash(button, openGrok ? "Copied, now paste in Grok" : "Copied");
    showManual(r.text, true);
  } catch (e) { flash(button, "Failed"); say(ui.result, "bad", e.message); }
}

/* Selecting rendered text can hide links behind chips: keep the ones plain text would lose. */
function pasted(data) {
  const plain = data.getData("text/plain");
  const html = data.getData("text/html");
  if (!html) return plain;
  const lost = new Map();
  for (const a of new DOMParser().parseFromString(html, "text/html").querySelectorAll("a[href^='http']")) {
    const href = a.getAttribute("href");
    if (/(x|twitter)\.com\/[^/]+\/(status|article)\/\d+/.test(href) && !plain.includes(href.split("?")[0]))
      lost.set(href, a.textContent.trim().slice(0, 60));
  }
  if (!lost.size) return plain;
  return `${plain}\n\nLINKS HIDDEN IN THE PASTE:\n${[...lost].map(([h, t]) => `- ${t}: ${h}`).join("\n")}\n`;
}

async function deliver(text) {
  if (!text.trim() || finished) return;
  try {
    const r = await send("/api/paste", { text, fallback: lastCopied });
    ui.drop.value = "";
    ui.addBtn.hidden = true;
    if (r.error) return say(ui.result, "bad", r.error);
    const parts = r.added.map(a => {
      const q = S.requests[a.index];
      if (q.check.level !== "ok") open.add(a.index);
      const what = a.how === "already there" ? "already added" : `${a.how}, ${plural(a.items, "item")}`;
      return `${q.label}: ${what}`;
    });
    paint();
    say(ui.result, r.note ? "warn" : "ok", `${parts.join(" · ")}${r.note ? ". " + r.note : ""}`);
  } catch (e) {
    ui.drop.value = text;
    ui.addBtn.hidden = false;
    say(ui.result, "bad", `Not added: ${e.message}. Your text is still in the box.`);
  }
}

function queueEdit(index, change) {
  pending.set(index, Object.assign(pending.get(index) || {}, change));
  clearTimeout(editTimer);
  editTimer = setTimeout(flushEdits, 450);
}
function flushEdits() {
  clearTimeout(editTimer);
  const all = [...pending];
  pending.clear();
  return Promise.all(all.map(([index, change]) => send("/api/set", Object.assign({ index }, change))
    .catch(e => say(ui.result, "bad", `Could not save: ${e.message}`))));
}

function rowStatus(q) {
  const a = q.answer, c = q.check, n = c.items.length;
  if (a.skipped) return ["skip", "skipped"];
  if (!a.text.trim()) return ["", "waiting"];
  if (c.status === "no_x_search") return ["bad", "Grok could not search X"];
  if (c.level === "bad") return ["bad", "problem, open it"];
  if (c.status === "none" && c.complete) return ["ok", "nothing found"];
  if (c.level === "ok") return ["ok", plural(n, "item")];
  return ["warn", c.complete ? `${plural(n, "item")}, check` : n ? `${plural(n, "item")}, unfinished` : "check it"];
}

function buildRow(i) {
  const r = {};
  r.box = el("div", "xr-req");
  r.dot = el("span", "xr-dot");
  r.label = el("b");
  r.title = el("span");
  r.name = add(btn("xr-name", "", () => { open.has(i) ? open.delete(i) : open.add(i); paint(); }), r.label, r.title);
  r.state = el("span", "xr-state");
  r.copy = btn("", "Copy & open", () => copyOut("prompt", i, true, r.copy));
  const head = add(el("div", "xr-req-head"), r.dot, r.name, r.state, r.copy);

  r.body = el("div", "xr-body");
  r.msgs = el("div");
  r.items = el("ul", "xr-items");
  r.empty = el("div", "xr-muted", "Nothing pasted yet.");
  r.raw = el("textarea", "raw");
  r.raw.spellcheck = false;
  r.raw.setAttribute("aria-label", "Pasted reply, editable");
  r.raw.oninput = () => queueEdit(i, { text: r.raw.value });
  const rawBox = add(el("details"), el("summary", "", "Pasted text"), r.raw);
  r.note = el("input");
  r.note.type = "text";
  r.note.maxLength = 500;
  r.note.placeholder = "Why you skipped it (optional)";
  r.note.setAttribute("aria-label", "Why you skipped this request");
  r.note.oninput = () => queueEdit(i, { note: r.note.value });
  r.prompt = btn("quiet", "Copy this prompt", () => copyOut("prompt", i, false, r.prompt));
  r.cont = btn("quiet", 'Copy "continue"', () => copyOut("continue", i, false, r.cont));
  r.more = btn("quiet", 'Copy "more results"', () => copyOut("more", i, false, r.more));
  r.skip = btn("quiet", "Skip", () => send("/api/set", { index: i, skipped: !S.requests[i].answer.skipped }));
  r.clear = btn("quiet", "Clear", () => { r.raw.value = ""; send("/api/set", { index: i, text: "" }); say(ui.result, "", ""); });
  const actions = add(el("div", "xr-row"), r.prompt, r.cont, r.more, r.skip, r.clear);
  actions.style.marginTop = "6px";
  add(r.body, r.msgs, r.empty, r.items, rawBox, r.note, actions);
  r.rawBox = rawBox;
  add(r.box, head, r.body);
  return r;
}

function paintRow(i) {
  const q = S.requests[i], r = rows[i], c = q.check, a = q.answer;
  const [dot, word] = rowStatus(q);
  r.dot.className = `xr-dot ${dot}`;
  r.label.textContent = q.label;
  r.title.textContent = q.title;
  r.name.title = q.title;
  r.name.setAttribute("aria-expanded", String(open.has(i)));
  r.state.textContent = word;
  r.copy.hidden = S.mode === "all" && S.requests.length > 1;
  r.body.hidden = !open.has(i);
  const has = a.text.trim() !== "";
  r.empty.hidden = has || a.skipped;
  r.rawBox.hidden = !has || a.skipped;
  r.note.hidden = !a.skipped;
  if (document.activeElement !== r.note) r.note.value = a.note;
  if (document.activeElement !== r.raw && !pending.has(i)) r.raw.value = a.text;
  r.msgs.replaceChildren(...(a.skipped ? [] : c.messages.map(m => el("div", `xr-msg ${m.level}`, m.text))));
  r.items.hidden = a.skipped || !c.items.length;
  r.items.replaceChildren(...c.items.map(it => {
    const who = add(el("div", "xr-who"), el("b", "", it.who));
    if (it.date) who.append(el("span", "", it.date));
    if (it.url) who.append(el("span", "", it.url.replace(/^https?:\/\/(www\.)?/, "")));
    const li = add(el("li"), who, el("div", "xr-prev", it.preview));
    if (it.flags.length) li.append(el("div", "xr-flag", it.flags.join(" · ")));
    return li;
  }));
  r.cont.hidden = !has || c.complete || a.skipped;
  r.more.hidden = !has || a.skipped;
  r.skip.textContent = a.skipped ? "Undo skip" : "Skip";
  r.clear.hidden = !has;
}

function paint() {
  if (finished || !S) return;
  const many = S.requests.length > 1;
  const all = many && S.mode === "all";
  ui.purpose.textContent = S.purpose;
  ui.modes.hidden = !many;
  ui.modes.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === S.mode)));
  ui.targets.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === S.target)));
  ui.openLink.href = targetUrl();
  ui.openLink.hidden = !S.remote;
  ui.openCard.href = S.link || "#";
  ui.openCard.hidden = !S.remote || IN_WINDOW || !S.link;
  ui.askHint.textContent = all
    ? `One prompt covers all ${S.requests.length} requests. Paste it into Grok and press Enter.`
    : many ? "Use Copy & open on each request below, then paste it into Grok and press Enter."
           : "Copy the prompt, paste it into Grok and press Enter.";
  const single = !many || all;
  ui.copyOpen.hidden = ui.copyOnly.hidden = ui.see.hidden = !single;
  ui.prompt.textContent = S.combined_prompt;

  S.requests.forEach((_, i) => paintRow(i));

  const done = S.requests.filter(q => !q.answer.skipped && q.answer.text.trim()).length;
  const skipped = S.requests.filter(q => q.answer.skipped).length;
  const unfinished = S.requests.filter(q => !q.answer.skipped && q.answer.text.trim() && !q.check.complete).length;
  const empty = S.requests.length - done - skipped;
  ui.contAll.hidden = !(all && unfinished);
  ui.summary.textContent = `${done} of ${S.requests.length} pasted${skipped ? `, ${skipped} skipped` : ""}`;
  ui.send.disabled = done + skipped === 0;
  ui.send.textContent = armed === "send" ? `Send with ${empty} empty?` : "Send to agent";
  ui.send.classList.toggle("primary", done > 0);
  ui.copyOpen.classList.toggle("primary", done === 0);
  ui.stop.textContent = armed === "stop" ? "Really stop?" : "Stop";
}

function build() {
  const style = el("style");
  style.textContent = CSS;
  document.head.append(style);
  root.removeAttribute("style");
  root.className = "xr";
  TOUCH = !!S.remote && COARSE;
  root.classList.toggle("xr-remote", !!S.remote);

  ui.purpose = el("p", "xr-purpose xr-muted");
  ui.liveDot = el("span", "xr-dot ok");
  ui.liveText = el("span", "", "Your agent is waiting");
  const top = add(el("div", "xr-row"), ui.purpose, add(el("div", "xr-live xr-push"), ui.liveDot, ui.liveText));

  ui.openCard = el("a", "xr-muted", "Open this card in your browser");
  ui.openCard.target = "_blank";
  ui.openCard.rel = "noopener noreferrer";
  ui.openCard.hidden = !S.remote || IN_WINDOW || !S.link;

  ui.banner = el("div", "xr-banner");
  ui.banner.setAttribute("role", "alert");
  ui.banner.hidden = true;

  const seg = (label, key, options) => {
    const box = el("span", "xr-seg");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", label);
    for (const [value, text] of options) {
      const b = btn("", text, () => send("/api/prefs", { [key]: value }));
      b.dataset.v = value;
      box.append(b);
    }
    return box;
  };
  ui.modes = seg("How to ask", "mode", [["all", "All at once"], ["each", "One by one"]]);
  ui.targets = seg("Which Grok to open", "target", [["grok", "grok.com"], ["x", "Grok on X"]]);
  ui.targets.classList.add("xr-push");
  ui.askHint = el("div", "xr-muted");
  ui.copyOpen = btn("primary", "Copy prompt and open Grok", () => copyOut("prompt", null, true, ui.copyOpen));
  ui.copyOnly = btn("quiet", "Copy only", () => copyOut("prompt", null, false, ui.copyOnly));
  ui.contAll = btn("", 'Cut off? Copy "continue"', () => copyOut("continue", null, false, ui.contAll));
  ui.openLink = el("a", "xr-open", "Open Grok");
  ui.openLink.target = "_blank";
  ui.openLink.rel = "noopener noreferrer";
  ui.openLink.hidden = !S.remote;
  ui.openLink.href = targetUrl();
  const askRow = add(el("div", "xr-row"), ui.copyOpen, ui.copyOnly, ui.contAll, ui.openLink);
  askRow.style.marginTop = "10px";
  ui.prompt = el("pre");
  ui.prompt.tabIndex = 0;
  ui.see = add(el("details"), el("summary", "", "See the prompt"), ui.prompt);
  ui.manualText = el("textarea");
  ui.manualText.rows = 5;
  ui.manualMsg = el("div", "xr-msg warn", manualHint(true));
  ui.manual = add(el("div", "xr-note"), ui.manualMsg, ui.manualText);
  ui.manual.hidden = true;
  const ask = add(el("div", "xr-box"),
    add(el("div", "xr-row"), el("h2", "", "Ask Grok"), ui.modes, ui.targets),
    ui.askHint, askRow, ui.see, ui.manual);

  ui.drop = el("textarea", "drop");
  ui.drop.placeholder = TOUCH
    ? "Tap here, then paste Grok's reply. Each reply finds its own request."
    : "Click here and press Ctrl+V. Each reply finds its own request.";
  ui.drop.setAttribute("aria-label", "Paste Grok's reply");
  ui.drop.spellcheck = false;
  ui.drop.addEventListener("paste", e => { e.preventDefault(); deliver(pasted(e.clipboardData)); });
  ui.drop.addEventListener("drop", e => { e.preventDefault(); deliver(pasted(e.dataTransfer)); });
  ui.drop.oninput = () => { ui.addBtn.hidden = !ui.drop.value.trim(); };
  ui.addBtn = btn("", "Add this text", () => deliver(ui.drop.value));
  ui.addBtn.hidden = true;
  ui.result = el("div");
  ui.result.setAttribute("aria-live", "polite");
  const drop = add(el("div", "xr-box"), el("h2", "", "Paste what Grok says"),
    el("div", "xr-muted", "Use the copy button on Grok's code block."), ui.drop, ui.addBtn, ui.result);

  const list = el("div", "xr-box xr-list");
  S.requests.forEach((_, i) => { rows[i] = buildRow(i); list.append(rows[i].box); });
  if (S.requests.length === 1) open.add(0);

  ui.stop = btn("quiet", "Stop", () => {
    if (armed !== "stop") { armed = "stop"; return paint(); }
    finish("cancel");
  });
  ui.summary = el("span", "xr-muted xr-push");
  ui.send = btn("", "Send to agent", () => {
    const empty = S.requests.filter(q => !q.answer.skipped && !q.answer.text.trim()).length;
    if (empty && armed !== "send") { armed = "send"; return paint(); }
    finish("submit");
  });
  ui.send.title = TOUCH ? "Send" : "Ctrl+Enter";
  const foot = add(el("div", "xr-row"), ui.stop, ui.summary, ui.send);

  root.replaceChildren(top, ui.openCard, ui.banner, ask, drop, list, foot);
}

async function finish(kind) {
  ui.send.disabled = true;
  try {
    await flushEdits();
    await queue;
    await call(`/api/${kind}`, {});
  } catch (e) { return lost(e.message); }
  const done = S.requests.filter(q => !q.answer.skipped && q.answer.text.trim()).length;
  finished = true;
  const box = add(el("div", "xr-box"),
    el("h2", "", kind === "submit" ? "Sent to your agent" : "Stopped"),
    el("div", "xr-muted", kind === "submit" ? `${done} of ${S.requests.length} answered. It is reading them now.`
      : "Your agent was told you stopped. What you pasted is kept as a draft."),
    el("div", "xr-muted", `Relay ${S.id}`));
  root.replaceChildren(box);
  if (IN_WINDOW) setTimeout(() => window.close(), 2500);
}

function lost(why) {
  ui.banner.hidden = false;
  ui.banner.textContent = `The relay is not answering (${why}). Anything already shown here is saved. `
    + `Ask your agent to reopen ${S.id}.`;
  ui.liveDot.className = "xr-dot bad";
  ui.liveText.textContent = "Not connected";
}

document.addEventListener("paste", e => {
  if (finished || !S || /^(TEXTAREA|INPUT)$/.test(e.target.tagName)) return;
  e.preventDefault();
  deliver(pasted(e.clipboardData));
});
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && S && !finished && !ui.send.disabled) ui.send.click();
});
if (IN_WINDOW) window.addEventListener("pagehide", () => {
  if (!finished) navigator.sendBeacon(`/api/bye?t=${encodeURIComponent(TOKEN)}`, "{}");
});

(async function start() {
  try { S = await call("/api/state"); }
  catch (e) { root.textContent = "This X relay is closed. Ask your agent to reopen it."; return; }
  build();
  S.requests.forEach((q, i) => { if (q.answer.text.trim() && q.check.level !== "ok") open.add(i); });
  paint();
  let misses = 0;
  setInterval(async () => {
    if (finished) return;
    try {
      await call("/api/ping");
      if (misses >= 2) {
        ui.banner.hidden = true;
        ui.liveDot.className = "xr-dot ok";
        ui.liveText.textContent = "Your agent is waiting";
        await send("/api/prefs", {});
      }
      misses = 0;
    } catch (e) { if (++misses >= 2) lost(e.message); }
  }, 4000);
})();
})();
