#!/usr/bin/env python3
"""RetroWiki v0.1: one bounded, read-only request per TCP connection."""
import argparse
import logging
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


def article_blocks(source):
    root = html.fromstring(source)
    for el in root.xpath(
        '//script|//style|//noscript|//nav|//button|//input|'
        '//*[contains(concat(" ",normalize-space(@class)," ")," mw-editsection ")'
        ' or contains(concat(" ",normalize-space(@class)," ")," navbox ")'
        ' or contains(concat(" ",normalize-space(@class)," ")," metadata ")'
        ' or contains(concat(" ",normalize-space(@class)," ")," noprint ")'
        ' or @id="toc" or @hidden or @aria-hidden="true"]'
    ):
        if el.getparent() is not None:
            el.drop_tree()

    # Kiwix editions use different HTML wrappers. Prefer the article body.
    bodies = root.xpath('//*[@id="mw-content-text"]//*[contains(concat(" ",normalize-space(@class)," ")," mw-parser-output ")]')
    if not bodies:
        bodies = root.xpath('//*[@id="mw-content-text"]|//article|//main|//body')
    if bodies:
        root = bodies[0]
    blocks = []

    def emit(kind, text, level=0):
        text = clean(text)
        if text:
            blocks.append(Block(kind, text, level))

    def inline(el):
        # itertext preserves words spanning inline markup; add spaces for br.
        return "".join(el.itertext())

    def walk(el, depth=0):
        if not isinstance(el.tag, str):
            return
        tag = el.tag.lower()
        if re.fullmatch(r"h[1-6]", tag):
            emit("heading", inline(el), int(tag[1]))
        elif tag == "p":
            emit("paragraph", inline(el))
        elif tag in ("ul", "ol"):
            n = 0
            for child in el:
                if child.tag != "li":
                    continue
                n += 1
                parts = [child.text or ""]
                for c in child:
                    if c.tag not in ("ul", "ol"):
                        parts.append(inline(c))
                    parts.append(c.tail or "")
                prefix = ("%d. " % n) if tag == "ol" else "* "
                emit("list", prefix + "".join(parts), depth)
                for c in child:
                    if c.tag in ("ul", "ol"):
                        walk(c, depth + 1)
        elif tag == "table":
            for row in el.xpath("./caption|./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
                if row.tag == "caption":
                    emit("caption", inline(row))
                else:
                    cells = [clean(inline(c)) for c in row if c.tag in ("th", "td")]
                    if cells:
                        emit("table", " | ".join(cells))
        elif tag in ("figcaption", "caption"):
            emit("caption", inline(el))
        elif tag == "figure":
            for c in el.xpath(".//figcaption"):
                walk(c, depth)
        elif tag in ("dt", "dd"):
            emit("paragraph", inline(el))
        elif tag in ("pre", "blockquote"):
            for line in inline(el).splitlines():
                emit("quote", line)
        elif tag in ("img", "svg", "math", "audio", "video"):
            return
        else:
            if el.text and clean(el.text):
                emit("paragraph", el.text)
            for child in el:
                walk(child, depth)
                if child.tail and clean(child.tail):
                    emit("paragraph", child.tail)

    for br in root.xpath(".//br"):
        br.tail = " " + (br.tail or "")
    walk(root)
    return blocks


def render(blocks, encoding, style, width):
    lines = []
    for block in blocks:
        text = ascii_text(block.text) if encoding == "ASCII" else block.text
        if style == "ANSI" and block.kind == "heading" and block.level <= 2:
            text = text.upper()
        indent = min(block.level * 2, 8) if block.kind == "list" else 0
        if width:
            indent = min(indent, max(0, width - 8))
        rows = wrap(text, max(1, width - indent) if width else 0)
        sgr = {"title": "1;36", "heading": "1", "caption": "2",
               "quote": "3"}.get(block.kind)
        for row in rows:
            row = " " * indent + row
            if style == "ANSI" and sgr:
                row = "\x1b[" + sgr + "m" + row + "\x1b[0m"
            lines.append(row)
        if block.kind not in ("list", "table"):
            lines.append("")
    return ("\n".join(lines).rstrip() + "\n").encode("ascii" if encoding == "ASCII" else "utf-8")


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
        get_results = getattr(suggestion, "get_results", None) or suggestion.getResults
        results = get_results(0, 20)
        out = []
        for result in results:
            # libzim releases have returned paths or suggestion result objects.
            path = result if isinstance(result, str) else result.path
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
            results = self.searcher.search(Query().set_query(query)).get_results(0, 20)
            out = []
            for result in results:
                if isinstance(result, str):
                    entry = self.archive.get_entry_by_path(result)
                    out.append((entry.title, entry.path, ""))
                else:
                    snippet = result.snippet or ""
                    if snippet:
                        snippet = html.fromstring("<div>" + snippet + "</div>").text_content()
                    out.append((result.title, result.path, clean(snippet)))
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
            return entry.title, bytes(item.content).decode("utf-8", "replace")


def process(backend, request):
    fields = request.decode("utf-8").rstrip("\r\n").split("\t")
    if len(fields) != 7 or fields[0] != "WIKI/1":
        raise RequestError("Expected WIKI/1 request (7 tab-separated fields)")
    _, mode, encoding, style, width, section, query = fields
    if mode not in ("GET", "PATH", "SEARCH", "TITLES", "SUMMARY", "CONTENTS", "SECTION", "RANDOM"):
        raise RequestError("Unknown operation")
    if encoding not in ("ASCII", "UTF8") or style not in ("PLAIN", "ANSI"):
        raise RequestError("Unknown format")
    if not width.isdecimal() or int(width) not in range(0, 513) or 0 < int(width) < 10:
        raise RequestError("Width must be 0 or 10..512")
    width = int(width)
    if mode != "RANDOM" and not query.strip():
        raise RequestError("Empty query")
    if mode in ("SEARCH", "TITLES"):
        hits = backend.search(query, mode == "TITLES")
        blocks = [Block("title", "Search: " + clean(query))]
        for i, (title, path, snippet) in enumerate(hits, 1):
            blocks.append(Block("heading", "%d. %s" % (i, clean(title)), 3))
            if snippet:
                blocks.append(Block("paragraph", clean(snippet)))
        if not hits:
            blocks.append(Block("paragraph", "No results."))
    else:
        title, source = backend.article(query, mode)
        blocks = article_blocks(source)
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
        blocks.insert(0, Block("title", clean(title)))
    data = render(blocks, encoding, style, width)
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
