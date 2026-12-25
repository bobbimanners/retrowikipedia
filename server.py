#!/usr/bin/env python3
"""RetroWiki v0.4: one bounded, read-only request per TCP connection."""
import argparse
import logging
import posixpath
from urllib.parse import urlsplit, unquote
import re
import socketserver
import threading
import unicodedata
from dataclasses import dataclass

from lxml import html

MAX_REQUEST = 8192
MAX_RESPONSE = 32 * 1024 * 1024
PORT = 8086
LOG = logging.getLogger("retrowiki")


class RequestError(Exception):
    pass


@dataclass
class Block:
    kind: str
    text: str
    level: int = 0
    cells: tuple = ()


def clean(text):
    # Never let archive contents inject terminal escape sequences.
    return " ".join("".join(c for c in text if c in "\n\r\t" or
                            unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
                    .split())


def ascii_text(text):
    text = text.translate(str.maketrans({
        "—": "--", "–": "-", "−": "-", "‘": "'", "’": "'", "“": '"',
        "”": '"', "…": "...", "×": "x", "÷": "/", "°": " deg",
        "²": "2", "³": "3", "½": "1/2", "¼": "1/4", "¾": "3/4",
        "ß": "ss", "ø": "o", "ł": "l", "æ": "ae", "œ": "oe",
        "•": "*", "→": "->", "←": "<-", "α": "alpha", "β": "beta",
    }))
    text = "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))
    return text.encode("ascii", "replace").decode("ascii")


def columns(s):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in ("F", "W") else 1
               for c in s)


def wrap(text, width):
    if not width:
        return [text]
    out, line = [], ""
    for word in text.split():
        if line and columns(line) + 1 + columns(word) > width:
            out.append(line)
            line = ""
        if columns(word) > width:
            for c in word:
                if line and columns(line + c) > width:
                    out.append(line)
                    line = ""
                line += c
        else:
            line += (" " if line else "") + word
    if line:
        out.append(line)
    return out or [""]


# Classes that are presentation rather than encyclopedic content. Match
# complete class names rather than substrings (e.g. "map" in "maple").
HIDE_CLASSES = {
    "mw-editsection", "navbox", "vertical-navbox", "metadata", "noprint",
    "mw-kartographer-map", "mw-kartographer-maplink", "mapframe",
    "locmap", "locator-map", "maptable", "map-switcher", "switcher",
    "switcher-label", "switcher-toggle", "mw-collapsible-toggle",
    "mw-indicators", "sistersitebox", "portalbox", "shortdescription",
    "mw-jump-link", "magnify", "mw-ui-button", "mw-interlanguage-selector",
}
INLINE_BREAK = {"br", "div", "p", "li", "dt", "dd", "tr", "td", "th",
                "ul", "ol", "table", "section", "figure", "figcaption"}
BLOCK_TAGS = INLINE_BREAK | {"blockquote", "pre", "hr", "h1", "h2", "h3",
                             "h4", "h5", "h6", "dl", "article", "main", "body"}
MEDIA = {"img", "svg", "audio", "video", "object", "iframe"}
LINK_MARKER = re.compile(r"\ue000(\d+)\ue001")
VISIBLE_LINK = re.compile(r"\[L\d+\]")
MAX_LINKS = 4096
CITATION = re.compile(r"\[(?:\d+(?:\s*[,–-]\s*\d+)*|[a-z])\]")


def classes(el):
    return set(el.get("class", "").split())


def inline(el, skip=(), linker=None):
    """Keep inline siblings and punctuation together, but separate blocks."""
    if not isinstance(el.tag, str) or el.tag in MEDIA or el.tag in skip:
        return ""
    if el.tag == "math":
        return el.get("alttext") or el.text_content()
    parts = [el.text or ""]
    previous = None
    for child in el:
        tag = child.tag
        if (previous is not None and previous.tag == "a" and tag == "a"
                and not previous.tail):
            left, right = inline(previous).rstrip(), inline(child).lstrip()
            if left and right and left[-1].isalnum() and right[0].isalnum():
                parts.append(" ")
        if tag in INLINE_BREAK:
            parts.append(" ")
        parts.append(inline(child, skip, linker))
        if tag in INLINE_BREAK:
            parts.append(" ")
        parts.append(child.tail or "")
        previous = child
    text = "".join(parts)
    return text + linker(el, text) if linker and el.tag == "a" else text


class ArticleLinks:
    def __init__(self, current_path):
        self.path = current_path
        self.links = []
        self.indices = {}

    def add(self, path, label):
        if (not path or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or len(path.encode("utf-8")) > 4000):
            return ""
        if path not in self.indices:
            if len(self.links) >= MAX_LINKS:
                return ""
            self.links.append((path, clean(label)[:256] or path[:256]))
            self.indices[path] = len(self.links)
        return " \ue000%d\ue001" % self.indices[path]

    def anchor(self, el, label):
        href = el.get("href", "")
        if not clean(label) or not href or href.startswith("#") or classes(el) & {
                "external", "new", "mw-redirectedfrom", "reference"}:
            return ""
        try:
            url = urlsplit(href)
        except ValueError:
            return ""
        if url.scheme or url.netloc or url.query or not url.path:
            return ""
        path = unquote(url.path)
        if path.startswith("/wiki/"):
            path = path[6:]
        elif path.startswith("/"):
            path = path.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join(posixpath.dirname(self.path), path))
        if path.startswith("../A/") and not self.path.startswith("A/"):
            path = path[5:]
        if (path.startswith(("../", "I/", "-/", "M/", "X/", "File:", "Special:"))
                or path in (".", self.path)
                or re.search(r"\.(?:png|jpe?g|svg|gif|webp|ogg|pdf|css|js)$", path, re.I)):
            return ""
        return self.add(path, label)

    def finalize(self, blocks, encoding):
        # Re-number by visible order after infobox reordering and section
        # selection. Links removed by formatting do not appear in the menu.
        mapping, selected = {}, []
        def replace(match):
            old = int(match.group(1))
            if not 1 <= old <= len(self.links):
                return ""
            if old not in mapping:
                mapping[old] = len(selected) + 1
                selected.append(self.links[old - 1])
            return "[L%d]" % mapping[old]
        for b in blocks:
            b.text = LINK_MARKER.sub(replace, b.text)
            b.cells = tuple(LINK_MARKER.sub(replace, c) for c in b.cells)
        return [(path, ascii_text(label) if encoding == "ASCII" else label)
                for path, label in selected]


def article_blocks(source, linker=None):
    root = html.fromstring(source)
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        if (el.tag in ("script", "style", "noscript", "nav", "button", "input")
                or classes(el) & HIDE_CLASSES or el.get("id") == "toc"
                or el.get("hidden") is not None or el.get("aria-hidden") == "true"
                or re.search(r"(?:^|;)\s*display\s*:\s*none\b",
                             el.get("style", ""), re.I)):
            if el.getparent() is not None:
                el.drop_tree()

    bodies = root.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," mw-parser-output ")]')
    if not bodies:
        # Prioritize inner article wrappers over the enclosing HTML body.
        for selector in ('//*[@id="mw-content-text"]', '//article', '//main', '//body'):
            bodies = root.xpath(selector)
            if bodies:
                break
    if bodies:
        root = bodies[0]
    blocks = []

    def inl(el, skip=()):
        return inline(el, skip, linker)

    def emit(kind, text="", level=0, cells=()):
        text = clean(text)
        cells = tuple(clean(c) for c in cells)
        if text or any(cells):
            blocks.append(Block(kind, text, level, cells))

    def table(el):
        info = bool(classes(el) & {"infobox", "infobox_v2", "infobox_v3"})
        for row in el.xpath("./caption|./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
            if row.tag == "caption":
                emit("infohead" if info else "caption", inl(row))
                continue
            children = [c for c in row if c.tag in ("th", "td")]
            if info and (classes(row) & {"infobox-image", "infobox-map"} or
                         any(classes(c) & {"infobox-image", "infobox-map"}
                             for c in children)):
                # Keep meaningful explicit captions, never the concatenation
                # of image alternatives, map buttons and decorative labels.
                for cap in row.xpath('.//figcaption|.//*[contains(concat(" ",normalize-space(@class)," ")," infobox-caption ")]'):
                    emit("infocaption", inl(cap))
                continue
            cells = [clean(inl(c, skip=("table",))) for c in children]
            if not any(cells):
                continue
            if info and len(cells) == 1:
                emit("infohead" if children[0].tag == "th" or
                     "infobox-header" in classes(children[0]) else "infonote", cells[0])
            else:
                emit("info" if info else "table", cells=cells)

    def walk(el, depth=0):
        if not isinstance(el.tag, str):
            return
        tag, cls = el.tag.lower(), classes(el)
        if re.fullmatch(r"h[1-6]", tag):
            emit("heading", inl(el), int(tag[1]))
        elif "hatnote" in cls or "dablink" in cls or el.get("role") == "note":
            emit("note", inl(el))
        elif tag == "p":
            emit("paragraph", inl(el))
        elif tag in ("ul", "ol"):
            n = 0
            for child in el:
                if child.tag != "li":
                    continue
                n += 1
                prefix = ("%d. " % n) if tag == "ol" else "* "
                emit("list", prefix + inl(child, skip=("ul", "ol")), depth)
                for c in child:
                    if c.tag in ("ul", "ol"):
                        walk(c, depth + 1)
        elif tag == "table":
            table(el)
        elif tag in ("figcaption", "caption") or cls & {"thumbcaption", "gallerytext"}:
            emit("caption", inl(el))
        elif tag == "figure" or "thumb" in cls:
            for c in el.xpath('.//figcaption|.//*[contains(concat(" ",normalize-space(@class)," ")," thumbcaption ")]'):
                walk(c, depth)
        elif tag in ("dt", "dd"):
            emit("paragraph", inl(el))
        elif tag in ("pre", "blockquote"):
            for line in inl(el).splitlines():
                emit("quote", line)
        elif tag in MEDIA:
            return
        else:
            # A generic container can mix inline and block children. Flush
            # only at block boundaries: <div>See <a>Toronto</a>.</div> is one
            # paragraph rather than three separate fragments.
            pending = [el.text or ""]
            for child in el:
                if (child.tag in BLOCK_TAGS and child.tag != "br") or (
                        isinstance(child.tag, str) and classes(child) &
                        {"hatnote", "dablink", "thumb", "thumbcaption", "gallerytext"}):
                    emit("paragraph", "".join(pending))
                    pending = []
                    walk(child, depth)
                else:
                    if child.tag == "br":
                        pending.append(" ")
                    pending.append(inl(child))
                pending.append(child.tail or "")
            emit("paragraph", "".join(pending))

    walk(root)
    return blocks


# All roles use standard ANSI SGR (no truecolor or terminal palette changes).
# The first two fields are background and normal foreground. Auto leaves the
# terminal's own background/foreground alone.
THEMES = {
    "ANSI": {"base": "0", "title": "1;36", "heading": "1", "subheading": "1",
             "label": "1", "citation": "2", "note": "2", "caption": "2",
             "quote": "3"},
    "ANSI-DARK": {"base": "0;37;40", "title": "1;37;40", "heading": "1;37;40",
                  "subheading": "1;37;40", "label": "1;37;40",
                  "citation": "2;37;40", "note": "2;37;40",
                  "caption": "2;37;40", "quote": "37;40"},
    "ANSI-LIGHT": {"base": "0;30;47", "title": "1;30;47", "heading": "1;30;47",
                   "subheading": "1;30;47", "label": "1;30;47",
                   "citation": "2;30;47", "note": "2;30;47",
                   "caption": "2;30;47", "quote": "30;47"},
    "ANSI-CLASSIC": {"base": "0;37;44", "title": "1;33;44", "heading": "1;33;44",
                     "subheading": "1;36;44", "label": "36;44",
                     "citation": "36;44", "note": "36;44",
                     "caption": "36;44", "quote": "37;44"},
}


THEMES["ANSI"]["link"] = "1;4"
THEMES["ANSI-DARK"]["link"] = "1;4;37;40"
THEMES["ANSI-LIGHT"]["link"] = "1;4;30;47"
THEMES["ANSI-CLASSIC"]["link"] = "1;33;44"

def render(blocks, encoding, style, width):
    theme = THEMES.get(style)
    explicit = theme is not None and style != "ANSI"
    # Cap prose on wide terminals and provide man-style margins. The width
    # remains a hard bound, including margins, on tiny retro displays.
    measure = min(width, 112) if width else 0
    margin = 4 if measure >= 70 else 2 if measure >= 40 else 0
    lines = []

    def convert(text):
        return ascii_text(text) if encoding == "ASCII" else text

    def sgr(role):
        # Reset attributes first, otherwise dim/bold leaks into body text.
        code = theme.get(role, theme["base"])
        return "\x1b[" + (code if code.startswith("0") else "0;" + code) + "m"

    def line(text="", role="base", indent=0, label_length=0):
        plain = " " * indent + text
        if theme:
            def cite(text, base_role):
                return VISIBLE_LINK.sub(lambda m: sgr("link") + m.group() + sgr(base_role),
                    CITATION.sub(lambda m: sgr("citation") + m.group() + sgr(base_role), text))
            body = cite(plain, role)
            if label_length:
                start = indent
                stop = start + label_length
                body = (plain[:start] + sgr("label") + cite(plain[start:stop], "label") +
                        sgr(role) + cite(plain[stop:], role))
            if explicit and width:
                body += " " * max(0, width - columns(plain))
            plain = sgr(role) + body + "\x1b[0m"
        lines.append(plain)

    def text_rows(text, role="base", indent=0, continuation=None):
        if measure:
            indent = min(indent, max(0, measure - 8))
        if continuation is None:
            continuation = indent
        if not measure:
            line(text, role, indent)
            return
        # Use the smaller available width for hanging indents; avoids
        # overshooting the requested width on all continuation lines.
        for j, row in enumerate(wrap(text, max(1, measure - max(indent, continuation)))):
            line(row, role, indent if j == 0 else continuation)

    # Keep a consistent info label column for the article; limit wide labels
    # and switch to vertical presentation on 22/40-column terminals.
    label_width = min(26, max(8, measure // 3),
                      max((columns(convert(b.cells[0])) for b in blocks
                           if b.kind == "info" and b.cells), default=8))
    previous = None
    for block in blocks:
        kind, text = block.kind, convert(block.text)
        if kind.startswith("info") and (not previous or not previous.startswith("info")):
            if lines and previous not in ("paragraph", "title", "heading", "note", "caption"):
                line()
            if width:
                text_rows("QUICK FACTS", "heading")
                line()
        elif previous and previous.startswith("info") and not kind.startswith("info"):
            line()
        if kind in ("info", "table"):
            cells = [convert(c) for c in block.cells]
            if not width:
                line(" | ".join(cells) if cells else text)
            elif kind == "info" and len(cells) >= 2:
                label, value = cells[0], " | ".join(cells[1:])
                if measure < 45 or columns(label) > label_width:
                    text_rows(label + ":", "label", margin)
                    text_rows(value, "base", margin + 2)
                else:
                    head = label + " " * (label_width - columns(label)) + "  "
                    wrap_width = max(1, measure - margin - label_width - 2)
                    for j, row in enumerate(wrap(value, wrap_width)):
                        line((head if j == 0 else " " * columns(head)) + row,
                             "base", margin, len(label) if j == 0 else 0)
            else:
                text_rows(" | ".join(cells) if cells else text, "base", margin)
        elif kind in ("infohead", "infonote", "infocaption"):
            text_rows(text, "subheading" if kind == "infohead" else
                      "caption" if kind == "infocaption" else "base", margin)
        elif kind == "title":
            text_rows(text, "title")
            if width:
                line("=" * min(measure, max(12, columns(text))), "title")
            line()
        elif kind == "heading":
            major = block.level <= 2
            text_rows(text.upper() if major and width else text,
                      "heading" if major else "subheading", 0 if major else margin // 2)
            line()
        elif kind == "list":
            indent = (margin if width else 0) + min(block.level * 2, 8)
            text_rows(text, "base", indent, min(indent + 2, max(0, measure - 8)) if width else indent)
        else:
            role = kind if kind in ("caption", "quote", "note") else "base"
            text_rows(text, role, margin if width else 0)
            line()
        previous = kind
    # Do not use rstrip() on coloured lines: trailing SGR/background padding
    # is deliberate. Drop only the trailing separator for ordinary text.
    if not theme:
        return ("\n".join(lines).rstrip() + "\n").encode("ascii" if encoding == "ASCII" else "utf-8")
    return ("\n".join(lines) + "\n").encode("ascii" if encoding == "ASCII" else "utf-8")

def search_results(search, offset=0, count=20):
    # python-libzim has shipped both camelCase and snake_case methods.
    get_results = getattr(search, "get_results", None) or getattr(search, "getResults")
    return get_results(offset, count)


class ZimBackend:
    def __init__(self, filename):
        from libzim.reader import Archive
        from libzim.search import Searcher
        from libzim.suggestion import SuggestionSearcher
        self.archive = Archive(filename)
        self.searcher = Searcher(self.archive) if self.archive.has_fulltext_index else None
        self.suggest = SuggestionSearcher(self.archive)
        self.lock = threading.Lock()

    def _lookup(self, query, by_path=False):
        if by_path:
            return self.archive.get_entry_by_path(query)
        for title in dict.fromkeys((query, query.replace("_", " "),
                                    query[:1].upper() + query[1:])):
            try:
                return self.archive.get_entry_by_title(title)
            except KeyError:
                pass
        try:
            return self.archive.get_entry_by_path(query.replace(" ", "_"))
        except KeyError:
            # A single case-insensitive title match is safe to choose.
            for title, path, _ in self._suggest(query):
                if title.casefold() == query.casefold():
                    return self.archive.get_entry_by_path(path)
            raise RequestError("Article not found. Try wiki -s " + query)

    def _suggest(self, query):
        suggestion = self.suggest.suggest(query)
        results = search_results(suggestion)
        out = []
        for result in results:
            # libzim releases have returned paths or suggestion result objects.
            path = result.decode("utf-8") if isinstance(result, bytes) else result if isinstance(result, str) else result.path
            entry = self.archive.get_entry_by_path(path)
            out.append((entry.title, entry.path, ""))
        return out

    def search(self, query, titles=False):
        with self.lock:
            if titles:
                return self._suggest(query)
            if self.searcher is None:
                raise RequestError("No full-text index; try wiki -T instead")
            from libzim.search import Query
            results = search_results(self.searcher.search(Query().set_query(query)))
            out = []
            for result in results:
                if isinstance(result, (str, bytes)):
                    path = result.decode("utf-8") if isinstance(result, bytes) else result
                    entry = self.archive.get_entry_by_path(path)
                    out.append((entry.title, entry.path, ""))
                else:
                    snippet = getattr(result, "snippet", "") or ""
                    if snippet:
                        snippet = html.fromstring("<div>" + snippet + "</div>").text_content()
                    title = getattr(result, "title", "") or self.archive.get_entry_by_path(result.path).title
                    out.append((title, result.path, clean(snippet)))
            return out

    def article(self, query, mode):
        with self.lock:
            if mode == "RANDOM":
                entry = self.archive.get_random_entry()
            else:
                entry = self._lookup(query, mode == "PATH")
            seen = set()
            while entry.is_redirect:
                if entry.path in seen or len(seen) >= 64:
                    raise RequestError("Redirect loop")
                seen.add(entry.path)
                entry = entry.get_redirect_entry()
            item = entry.get_item()
            if not item.mimetype.startswith("text/html"):
                raise RequestError("Entry is not an HTML article")
            if item.size > MAX_RESPONSE:
                raise RequestError("Article too large")
            return entry.title, bytes(item.content).decode("utf-8", "replace"), entry.path


def process(backend, request):
    fields = request.decode("utf-8").rstrip("\r\n").split("\t")
    if len(fields) != 7 or fields[0] != "WIKI/1":
        raise RequestError("Expected WIKI/1 request (7 tab-separated fields)")
    _, mode, encoding, style, width, section, query = fields
    if mode not in ("GET", "PATH", "SEARCH", "TITLES", "SUMMARY", "CONTENTS", "SECTION", "RANDOM"):
        raise RequestError("Unknown operation")
    browse = style.endswith("+LINKS")
    if browse:
        style = style[:-6]
    if encoding not in ("ASCII", "UTF8") or style not in ("PLAIN", *THEMES):
        raise RequestError("Unknown format")
    if not width.isdecimal() or int(width) not in range(0, 513) or 0 < int(width) < 10:
        raise RequestError("Width must be 0 or 10..512")
    width = int(width)
    if mode != "RANDOM" and not query.strip():
        raise RequestError("Empty query")
    canonical = ""
    links = ArticleLinks("") if browse else None
    if mode in ("SEARCH", "TITLES"):
        hits = backend.search(query, mode == "TITLES")
        blocks = [Block("title", "Search: " + clean(query))]
        for i, (title, path, snippet) in enumerate(hits, 1):
            blocks.append(Block("heading", "%d. %s%s" % (i, clean(title), links.add(path, title) if links else ""), 3))
            if snippet:
                blocks.append(Block("paragraph", clean(snippet)))
        if not hits:
            blocks.append(Block("paragraph", "No results."))
    else:
        article = backend.article(query, mode)
        title, source = article[:2]
        canonical = article[2] if len(article) > 2 else query.replace(" ", "_") or title.replace(" ", "_")
        if links:
            links.path = canonical
        blocks = article_blocks(source, links.anchor if links else None)
        # Avoid displaying duplicate article title when present.
        blocks = [b for b in blocks if not (b.kind == "heading" and
                  b.level == 1 and b.text.casefold() == title.casefold())]
        if mode == "SUMMARY":
            # Lead prose only; skip infobox rows and captions.
            lead = []
            for b in blocks:
                if b.kind == "heading":
                    break
                if b.kind in ("paragraph", "list"):
                    lead.append(b)
            blocks = lead
        elif mode == "CONTENTS":
            blocks = [Block("list", b.text, max(0, b.level - 2))
                      for b in blocks if b.kind == "heading"]
        elif mode == "SECTION":
            start = next((i for i, b in enumerate(blocks)
                          if b.kind == "heading" and
                          b.text.casefold() == section.casefold()), None)
            if start is None:
                raise RequestError("Section not found. Try wiki -t " + query)
            level = blocks[start].level
            end = next((i for i in range(start + 1, len(blocks))
                        if blocks[i].kind == "heading" and blocks[i].level <= level),
                       len(blocks))
            blocks = blocks[start:end]
        if mode in ("GET", "PATH", "RANDOM"):
            boundary = next((i for i, b in enumerate(blocks) if b.kind == "heading"), len(blocks))
            lead = blocks[:boundary]
            facts = [b for b in lead if b.kind.startswith("info") and
                     not (b.kind in ("infohead", "infonote") and b.text.casefold() == title.casefold())]
            blocks = [b for b in lead if not b.kind.startswith("info")] + facts + blocks[boundary:]
        blocks.insert(0, Block("title", clean(title)))
    selected = links.finalize(blocks, encoding) if links else []
    data = render(blocks, encoding, style, width)
    if browse:
        if any(ord(c) < 32 or ord(c) == 127 for c in canonical):
            canonical = ""
        metadata = "PAGE\t%s\nLINKS\t%d\n" % (canonical, len(selected))
        metadata += "".join("%s\t%s\n" % (path, label) for path, label in selected)
        data = metadata.encode("utf-8") + data
    if len(data) > MAX_RESPONSE:
        raise RequestError("Response too large")
    return data


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(60)
        try:
            req = self.rfile.readline(MAX_REQUEST + 1)
            if len(req) > MAX_REQUEST or not req.endswith(b"\n"):
                raise RequestError("Invalid or oversized request")
            result = process(self.server.backend, req)
            status = "OK"
        except (RequestError, UnicodeError, KeyError, ValueError) as exc:
            result = (clean(str(exc)) + "\n").encode("utf-8")
            status = "ERR"
        except Exception:
            LOG.exception("Request failed")
            result = b"Server error; see server log.\n"
            status = "ERR"
        try:
            self.wfile.write(("%s %d\n" % (status, len(result))).encode("ascii"))
            self.wfile.write(result)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, backend):
        self.backend = backend
        super().__init__(address, Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zim", help="Path to the ZIM archive")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", default=PORT, type=int)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    backend = ZimBackend(args.zim)
    with Server((args.bind, args.port), backend) as server:
        LOG.info("RetroWiki listening on %s:%d; %s articles, full-text index: %s",
                 *server.server_address, backend.archive.article_count,
                 backend.archive.has_fulltext_index)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
