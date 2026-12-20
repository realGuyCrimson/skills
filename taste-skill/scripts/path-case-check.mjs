#!/usr/bin/env node
// path-case-check.mjs - report asset, library and script references whose case does not match the file or folder on
// disk. Windows ignores case in paths; Linux does not. Run from anywhere:
//   node <skill>/scripts/path-case-check.mjs [--all]
// Without --all only references whose exact spelling is missing but whose case-insensitive spelling exists are listed.
// With --all, local references with no file at all are listed too.
import './lib/help.mjs';   // first: --help prints the comment at the top and exits before anything runs
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const ALL = process.argv.includes('--all');
const EXTS = new Set(['.html', '.htm', '.css', '.js', '.mjs', '.json', '.svg', '.md', '.txt', '.glsl', '.frag', '.vert', '.xml', '.webmanifest']);
const PATH_EXT = '(?:html?|css|m?js|json|svg|png|jpe?g|webp|avif|gif|ico|woff2?|ttf|otf|mp4|webm|glb|glsl|frag|vert|txt|md|mp3|wav|ogg|flac|pdf|xml)';
const LOOKS_PATH = new RegExp(`\\.${PATH_EXT}$`, 'i');
const TOKEN = new RegExp(`(?<![\\w./:@-])((?:\\.{1,2}/|/)?[\\w@][\\w@.-]*(?:/[\\w@.-]+)+\\.${PATH_EXT})(?![\\w])`, 'gi');

const files = [], dirs = [];
(function walk(dir) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    if (e.name === '.git' || e.name === 'node_modules') continue;
    const p = path.join(dir, e.name);
    if (e.isDirectory()) { dirs.push(p); walk(p); } else files.push(p);
  }
})(ROOT);
const rel = (p) => path.relative(ROOT, p).split(path.sep).join('/');
const real = new Map(files.map((p) => [rel(p), p]));
const dirSet = new Map(dirs.map((p) => [rel(p), p]));
const lower = new Map();
for (const k of [...real.keys(), ...dirSet.keys()]) { const l = k.toLowerCase(); if (!lower.has(l)) lower.set(l, []); lower.get(l).push(k); }

const findings = new Map();
function add(kind, from, ref, detail) {
  const k = `${kind}\0${from}\0${ref}\0${detail}`;
  findings.set(k, { kind, from, ref, detail });
}
function checkRef(src, raw, wantDir = false) {
  let ref = String(raw || '').trim();
  if (!ref || ref.length > 300) return;
  if (/^(?:[a-z][a-z0-9+.-]*:|\/\/|#)/i.test(ref)) return;
  if (/[<>{}*$|\\]/.test(ref)) return;
  const trailing = ref.endsWith('/');
  const rootRelative = ref.startsWith('/');
  ref = ref.replace(/[?#].*$/, '').replace(/\/+$/, '');
  if (rootRelative) ref = ref.replace(/^\/+/, '');
  if (!ref) return;
  const isDir = wantDir || trailing;
  if (!isDir && !LOOKS_PATH.test(ref)) return;
  try { ref = decodeURIComponent(ref); } catch { return; }
  for (const base of rootRelative ? [ROOT] : [...new Set([path.dirname(src), ROOT, path.join(ROOT, 'assets')])]) {
    const abs = path.resolve(base, ref);
    const relPath = rel(abs);
    if (relPath.startsWith('../') || relPath === '..') continue;
    if (!isDir && real.has(relPath)) return;
    if (isDir && dirSet.has(relPath)) return;
    if (!isDir && dirSet.has(relPath)) return; // a folder reference
    const hits = lower.get(relPath.toLowerCase()) || [];
    const hit = hits.find((h) => h !== relPath);
    if (hit) { add('case', rel(src), ref + (isDir ? '/' : ''), `${relPath} -> on disk ${hit}`); return; }
  }
  if (ALL) add('missing', rel(src), ref, 'no such file or folder under the skill');
}

function walkJson(v, src, key = '') {
  if (typeof v === 'string') {
    const s = v.trim();
    if (!s) return;
    if (/^[^\s,]+(?:,\s*[^\s,]+)+$/.test(s) && s.split(',').every((x) => LOOKS_PATH.test(x.trim()))) { for (const x of s.split(',')) checkRef(src, x.trim()); return; }
    if (!/\s/.test(s) && (/^assets\//.test(s) || /^library\//.test(s) || /^references\//.test(s) || /^scripts\//.test(s) || /^tools\//.test(s) || /^subskills\//.test(s) || /^\.\.\//.test(s)) && !/^[a-z]+:/i.test(s)) {
      checkRef(src, s, s.endsWith('/'));
    } else if (!/\s/.test(s) && LOOKS_PATH.test(s) && !/^[a-z]+:/i.test(s)) {
      checkRef(src, s);
    }
    for (const m of s.matchAll(TOKEN)) checkRef(src, m[1]);
  } else if (Array.isArray(v)) for (const x of v) walkJson(x, src, key);
  else if (v && typeof v === 'object') for (const [k, x] of Object.entries(v)) {
    if (/^assets\//.test(k)) checkRef(src, k, k.endsWith('/'));
    walkJson(x, src, k);
  }
}

for (const file of files) {
  const ext = path.extname(file).toLowerCase();
  if (!EXTS.has(ext)) continue;
  let text;
  try { text = fs.readFileSync(file, 'utf8'); } catch { continue; }
  if (ext === '.json') {
    let data;
    try { data = JSON.parse(text); } catch { add('parse', rel(file), '', 'invalid JSON'); continue; }
    walkJson(data, file);
    continue;
  }
  // strip remote URLs and data URIs so their path segments are not read as local files
  let clean = text
    .replace(/data:[^\s"'<>)]+/gi, ' ')
    .replace(/\b(?:https?:)?\/\/[^\s"'<>)]+/gi, ' ');
  if (ext === '.md') {
    for (const m of clean.matchAll(/\]\(([^)\s]+)(?:\s+["'][^)]*)?\)/g)) checkRef(file, m[1]);
    for (const m of clean.matchAll(/`([^`\n]+)`/g)) {
      const s = m[1].trim();
      if (!/\s/.test(s) && (LOOKS_PATH.test(s) || /^(?:assets|library|references|scripts|tools|subskills|\.\.)\//.test(s))) checkRef(file, s, s.endsWith('/'));
      for (const t of s.matchAll(TOKEN)) checkRef(file, t[1]);
    }
    continue;
  }
  // quoted strings (HTML attributes, JS imports/strings, CSS url strings)
  for (const m of clean.matchAll(/(["'`])([^"'`\n]{1,300})\1/g)) {
    const s = m[2].trim();
    if (!s) continue;
    if (/[\s<>{}*$]/.test(s)) {
      for (const t of s.matchAll(TOKEN)) checkRef(file, t[1]);
      continue;
    }
    if (LOOKS_PATH.test(s) || /^(?:assets|library|references|scripts|tools|subskills|\.\.)\//.test(s)) checkRef(file, s, s.endsWith('/'));
  }
  // unquoted HTML/CSS paths and url(...)
  for (const m of clean.matchAll(/(?:src|href|poster|action|data-src|data-poster|content)\s*=\s*([^\s"'`>]+)/gi)) checkRef(file, m[1], m[1].endsWith('/'));
  for (const m of clean.matchAll(/url\(\s*([^)"'\s]+)\s*\)/gi)) checkRef(file, m[1]);
  for (const m of clean.matchAll(/@import\s+(?:url\()?\s*["']?([^"');\s]+)/gi)) checkRef(file, m[1]);
  // inline path tokens in HTML/JS labels (e.g. data-product="assets/...json")
  for (const m of clean.matchAll(TOKEN)) checkRef(file, m[1]);
}

const rows = [...findings.values()].filter((r) => r.kind === 'case' || ALL || r.kind === 'parse');
for (const r of rows) console.log(`${r.kind.toUpperCase()} ${r.from}: ${r.ref}${r.detail ? `  (${r.detail})` : ''}`);
console.log(`${rows.length} finding${rows.length === 1 ? '' : 's'}`);
process.exitCode = rows.length ? 1 : 0;
