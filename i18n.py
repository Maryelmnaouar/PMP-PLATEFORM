# -*- coding: utf-8 -*-
"""
Traduction de l'interface (français → anglais / portugais).

Seule l'interface est traduite : les textes saisis par les utilisateurs ne le sont jamais.
- translate_source() traduit le texte fixe des gabarits Jinja au chargement (une fois par langue) ;
- translate_html() traduit ensuite, dans la page produite, les libellés venant du code
  (statuts, rôles, messages…) quand un nœud de texte correspond exactement à un libellé connu.
Les valeurs envoyées par les formulaires restent en français (une option traduite garde sa valeur d'origine).
"""
import json
import os
import re

from jinja2 import BaseLoader

LANGS = [("fr", "Français"), ("en", "English"), ("pt", "Português")]
LANG_CODES = {code for code, _ in LANGS}
DEFAULT = "fr"
_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "translations")

# valeurs comparées dans les gabarits (statuts, rôles…) : jamais traduites dans le code Jinja
ENUM = set()


def _load(lang):
    try:
        with open(os.path.join(_DIR, lang + ".json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


RAW = {code: _load(code) for code in LANG_CODES if code != DEFAULT}
try:
    with open(os.path.join(_DIR, "js_keys.json"), encoding="utf-8") as fh:
        JS_KEYS = json.load(fh)
except (OSError, ValueError):
    JS_KEYS = []

_FMT = re.compile(r"%(?:\.\d+)?[sdf]|%%")


def _build(raw):
    exact, patterns = {}, {}
    for fr, tr in raw.items():
        if not tr:
            continue
        if _FMT.search(fr) and re.search(r"%(?:\.\d+)?[sdf]", fr):
            parts = _FMT.split(fr)
            marks = _FMT.findall(fr)
            rx = ""
            for i, part in enumerate(parts):
                rx += re.escape(part)
                if i < len(marks):
                    m = marks[i]
                    rx += "%" if m == "%%" else (r"(-?\d+)" if m == "%d" else (r"(-?[\d.,]+)" if m.endswith("f") else "(.*?)"))
            out_parts = _FMT.split(tr)
            out_marks = [m for m in _FMT.findall(tr)]
            prefix = parts[0].lstrip()[:6]
            rx = rx.strip().replace("\\ ", "\\s*")
            patterns.setdefault(prefix, []).append((re.compile("^" + rx + "$", re.S), out_parts, out_marks))
        else:
            exact[fr] = tr
            exact.setdefault(fr.strip(), tr.strip())
    return exact, patterns


TABLES = {code: _build(raw) for code, raw in RAW.items()}


def _fill(lang, groups, out_parts, out_marks):
    res, gi = "", 0
    for i, part in enumerate(out_parts):
        res += part
        if i < len(out_marks):
            m = out_marks[i]
            if m == "%%":
                res += "%"
            else:
                val = groups[gi] if gi < len(groups) else ""
                gi += 1
                res += lookup(val, lang, patterns=False) or val
    return res


def lookup(text, lang, patterns=True):
    """Traduction d'un libellé entier (espaces autour conservés) ; None si inconnu."""
    if lang not in TABLES or not text:
        return None
    exact, pats = TABLES[lang]
    core = text.strip()
    if not core:
        return None
    lead, trail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
    hit = exact.get(core)
    if hit is not None:
        return lead + hit + trail
    if patterns and len(core) < 400:
        cands = [p for key, lst in pats.items() if core.startswith(key) for p in lst]
        for rx, out_parts, out_marks in cands:
            m = rx.match(core)
            if m:
                return lead + _fill(lang, m.groups(), out_parts, out_marks) + trail
    return None


def tr(text, lang):
    return lookup(text, lang) or text


def js_dict(lang):
    if lang not in TABLES:
        return {}
    exact = TABLES[lang][0]
    return {k: exact[k] for k in JS_KEYS if k in exact}


# ---------------------------------------------------------------------------
# Gabarits : traduction du texte fixe
# ---------------------------------------------------------------------------
_TAGRE = r'''<[a-zA-Z/!](?:\{\{.*?\}\}|\{%.*?%\}|"[^"]*"|'[^']*'|[^>"'{]|\{(?![{%]))*>'''
_TOK = re.compile(r'''(\{%-?\s*block\s+prescript\s*-?%\}.*?\{%-?\s*endblock\s*-?%\}|\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}|'''
                  r'''<script\b.*?</script>|<style\b.*?</style>|<textarea\b.*?</textarea>|<!--.*?-->|''' + _TAGRE + ")", re.S)
_JINJA_SPLIT = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})", re.S)
_ATTR = re.compile(r'''(\b(?:placeholder|title|aria-label|alt|data-confirm)\s*=\s*")((?:\{\{.*?\}\}|\{%.*?%\}|[^"])*)(")''', re.S)
_JSCALL = re.compile(r"""(\b(?:confirm|prompt|alert)\(\s*')((?:[^'\\]|\\.)*)(')""")
_LIT = re.compile(r"""'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)\"""")
_HAS_WORD = re.compile(r"[A-Za-zÀ-ÿ]{2,}")


def _tr_static(text, lang):
    """Traduit les morceaux de texte fixe autour des expressions Jinja."""
    out = []
    for piece in _JINJA_SPLIT.split(text):
        if piece.startswith(("{{", "{%")) or not _HAS_WORD.search(piece):
            out.append(piece)
        else:
            out.append(lookup(piece, lang, patterns=False) or piece)
    return "".join(out)


def _tr_jinja(code, lang):
    def rep(m):
        q = "'" if m.group(1) is not None else '"'
        raw = m.group(1) if m.group(1) is not None else m.group(2)
        val = raw.replace("\\" + q, q)
        if not _HAS_WORD.search(val) or val in ENUM:
            return m.group(0)
        before = code[:m.start()].rstrip()
        after = code[m.end():].lstrip()
        if (before.endswith(("==", "!=", "[", "get(", " in", "(in")) or after.startswith(("==", "!=", " in ", "in ", "]"))
                or re.search(r"\bin\s*[\(\[](?:\s*(?:'[^']*'|\"[^\"]*\")\s*,)*\s*$", before)
                or re.search(r"\bnot\s+in\s*$", before)):
            return m.group(0)
        t = lookup(val, lang, patterns=False)
        if t is None:
            return m.group(0)
        return q + t.replace("\\", "\\\\").replace(q, "\\" + q) + q
    return _LIT.sub(rep, code)


def translate_source(src, lang):
    if lang not in TABLES:
        return src
    out = []
    pos = 0
    last_tag = None
    for m in _TOK.finditer(src):
        if m.start() > pos:
            out.append(_text(src[pos:m.start()], lang, out, last_tag))
            last_tag = None
        tok = m.group(0)
        if tok.startswith("<textarea"):
            head_end = re.match(_TAGRE, tok, re.S)
            if head_end:
                head = _ATTR.sub(lambda mm: mm.group(1) + _tr_static(mm.group(2), lang) + mm.group(3), head_end.group(0))
                tok = head + tok[head_end.end():]
            out.append(tok)
            last_tag = None
        elif re.match(r"\{%-?\s*block\s+prescript", tok) or tok.startswith(("<script", "<style", "<!--", "{#")):
            if tok.startswith("<script"):
                tok = _JSCALL.sub(lambda mm: mm.group(1) + _js_escape(lookup(mm.group(2).replace("\\'", "'"), lang, False)
                                                                      or None, mm.group(2)) + mm.group(3), tok)
            out.append(tok)
            last_tag = None
        elif tok.startswith("{"):
            out.append(_tr_jinja(tok, lang))
        else:
            tok = _ATTR.sub(lambda mm: mm.group(1) + _tr_static(mm.group(2), lang) + mm.group(3), tok)
            tok = _JSCALL.sub(lambda mm: mm.group(1) + _js_escape(lookup(mm.group(2).replace("\\'", "'"), lang, False), mm.group(2))
                              + mm.group(3), tok)
            out.append(tok)
            last_tag = len(out) - 1 if re.match(r"<option\b", tok) and not re.search(r"\bvalue\s*=", tok) else None
        pos = m.end()
    if pos < len(src):
        out.append(_text(src[pos:], lang, out, last_tag))
    return "".join(out)


def _js_escape(t, orig):
    if t is None:
        return orig
    return t.replace("\\", "\\\\").replace("'", "\\'").replace('"', "&quot;")


def _text(text, lang, out, last_tag):
    if not _HAS_WORD.search(text):
        return text
    t = lookup(text, lang, patterns=False)
    if t is None:
        return text
    if last_tag is not None:
        tag = out[last_tag]
        out[last_tag] = tag[:-1].rstrip("/") + ' value="' + text.strip().replace('"', "&quot;") + '">'
    return t


class TranslatingLoader(BaseLoader):
    """Charge les gabarits de l'application et en traduit le texte fixe dans la langue donnée."""

    def __init__(self, base, lang):
        self.base, self.lang = base, lang

    def get_source(self, environment, template):
        src, filename, uptodate = self.base.get_source(environment, template)
        return translate_source(src, self.lang), filename, uptodate

    def list_templates(self):
        return self.base.list_templates()


# ---------------------------------------------------------------------------
# Page produite : libellés venant du code (statuts, rôles, messages…)
# ---------------------------------------------------------------------------
_HTML_TOK = re.compile(r"(<script\b.*?</script>|<style\b.*?</style>|<textarea\b.*?</textarea>|<!--.*?-->|<[^>]+>)", re.S | re.I)
_HTML_ATTR = re.compile(r'''(\b(?:placeholder|title|aria-label|alt)\s*=\s*")([^"]*)(")''')


def translate_html(html, lang):
    if lang not in TABLES:
        return html
    html = html.replace('<html lang="fr"', '<html lang="%s"' % lang, 1)
    out = []
    pos = 0
    opt = None
    for m in _HTML_TOK.finditer(html):
        if m.start() > pos:
            out.append(_html_text(html[pos:m.start()], lang, out, opt))
            opt = None
        tok = m.group(0)
        low = tok[:9].lower()
        if low.startswith("<textarea"):
            end = tok.find(">") + 1
            tok = _HTML_ATTR.sub(lambda mm: mm.group(1) + _attr(mm.group(2), lang) + mm.group(3), tok[:end]) + tok[end:]
        elif not low.startswith(("<script", "<style", "<!--")):
            if '="' in tok:
                tok = _HTML_ATTR.sub(lambda mm: mm.group(1) + _attr(mm.group(2), lang) + mm.group(3), tok)
        out.append(tok)
        opt = len(out) - 1 if tok[:7].lower() == "<option" and not re.search(r"\bvalue\s*=", tok) else None
        pos = m.end()
    if pos < len(html):
        out.append(_html_text(html[pos:], lang, out, opt))
    return "".join(out)


def _attr(val, lang):
    if not _HAS_WORD.search(val):
        return val
    t = lookup(_unescape(val), lang)
    return _escape(t) if t is not None else val


def _unescape(s):
    return s.replace("&#39;", "'").replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def _escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def _html_text(text, lang, out, opt):
    if not _HAS_WORD.search(text) or len(text) > 600:
        return text
    plain = _unescape(text)
    t = lookup(plain, lang)
    if t is None or t == plain:
        return text
    if opt is not None:
        tag = out[opt]
        out[opt] = tag[:-1].rstrip("/") + ' value="' + _escape(plain.strip()) + '">'
    return _escape(t)


def translate_json(obj, lang):
    if lang not in TABLES:
        return obj
    if isinstance(obj, dict):
        return {k: (tr(v, lang) if k in ("message", "error") and isinstance(v, str) else translate_json(v, lang)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [translate_json(v, lang) for v in obj]
    return obj
