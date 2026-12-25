#!/usr/bin/env python3
"""RetroWiki v0.9.1: one bounded, read-only request per TCP connection."""
import argparse
import logging
import posixpath
import random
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
    table_id: int = 0
    layout: tuple = ()  # (column, colspan, is_header) per original cell
    table_header: bool = False
    anchor: str = ""


def clean(text):
    # Never let archive contents inject terminal escape sequences.
    return " ".join("".join(c for c in text if c in "\n\r\t" or
                            unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
                    .split())


STYLE_MARKS = "\ue010\ue011\ue012\ue013"
STYLE_RE = re.compile("([" + STYLE_MARKS + "])")

def visible(text):
    return STYLE_RE.sub("", text)

def ascii_text(text):
    if any(c in text for c in STYLE_MARKS):
        return "".join(c if c in STYLE_MARKS else ascii_text(c)
                       for c in STYLE_RE.split(text))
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
    return sum(0 if c in STYLE_MARKS or unicodedata.combining(c) else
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
            # Keep a citation or numbered link intact when breaking a
            # long run (e.g. [145][146][147] in a narrow table footer).
            for token in re.findall(r"\[L?\d+\]|\[[a-z]\]|.", word):
                for c in ([token] if columns(token) <= width else list(token)):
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
    if linker and el.tag == "a":
        text += linker(el, visible(text))
    if linker and linker.__self__.rich and text:
        if el.tag in ("b", "strong"):
            text = STYLE_MARKS[0] + text + STYLE_MARKS[1]
        elif el.tag in ("i", "em", "cite"):
            text = STYLE_MARKS[2] + text + STYLE_MARKS[3]
    return text


class ArticleLinks:
    def __init__(self, current_path, navigation=False, rich=False):
        self.navigation = navigation
        self.rich = rich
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
            self.links.append((path, clean(visible(label))[:256] or path[:256]))
            self.indices[path] = len(self.links)
        return " \ue000%d\ue001" % self.indices[path]

    def anchor(self, el, label):
        href = el.get("href", "")
        if self.navigation and href.startswith("#") and len(href) > 1:
            return self.add("@anchor:" + unquote(href[1:]), label)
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
        if self.navigation and path == self.path and url.fragment:
            return self.add("@anchor:" + unquote(url.fragment), label)
        if (path.startswith(("../", "I/", "-/", "M/", "X/", "File:", "Special:"))
                or path in (".", self.path)
                or re.search(r"\.(?:png|jpe?g|svg|gif|webp|ogg|pdf|css|js)$", path, re.I)):
            return ""
        return self.add(path, label)

    def image(self, el):
        src = el.get("src", "")
        try:
            url = urlsplit(src)
        except ValueError:
            return ""
        if not url.path or url.scheme or url.netloc or url.query:
            return ""
        path = posixpath.normpath(posixpath.join(posixpath.dirname(self.path), unquote(url.path)))
        if path.startswith("../I/"):
            path = path[3:]
        if path.startswith("../"):
            return ""
        label = clean(el.get("alt", "")) or posixpath.basename(path)
        return "[Image: " + label[:100] + "]" + self.add("@image:" + path.lstrip("/"), label)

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

    def emit(kind, text="", level=0, cells=(), table_id=0, layout=(), table_header=False, anchor=""):
        text = clean(text)
        cells = tuple(clean(visible(c)) for c in cells)
        if text or any(cells):
            blocks.append(Block(kind, text, level, cells, table_id, layout, table_header, anchor))

    nav = linker.__self__ if linker and linker.__self__.navigation else None

    def images(el, kind="caption"):
        if nav:
            for img in el.xpath(".//img"):
                text = nav.image(img)
                if text:
                    emit(kind, text)

    table_number = 0

    def span(cell, attr):
        try:
            return max(1, min(1000 if attr == "rowspan" else 64, int(cell.get(attr, "1"))))
        except ValueError:
            return 1

    def table(el):
        nonlocal table_number
        table_number += 1
        table_id = table_number
        occupied = {}  # logical column -> first row where it becomes free
        row_index = -1
        info = bool(classes(el) & {"infobox", "infobox_v2", "infobox_v3"})
        for row in el.xpath("./caption|./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
            if row.tag == "caption":
                emit("infohead" if info else "caption", inl(row))
                continue
            row_index += 1
            children = [c for c in row if c.tag in ("th", "td")]
            if info and (classes(row) & {"infobox-image", "infobox-map"} or
                         any(classes(c) & {"infobox-image", "infobox-map"}
                             for c in children)):
                images(row, "infocaption")
                # Keep meaningful explicit captions, never the concatenation
                # of image alternatives, map buttons and decorative labels.
                for cap in row.xpath('.//figcaption|.//*[contains(concat(" ",normalize-space(@class)," ")," infobox-caption ")]'):
                    emit("infocaption", inl(cap))
                continue
            cells = [clean(visible(inl(c, skip=("table",)))) for c in children]
            if not any(cells):
                continue
            if info and len(cells) == 1:
                emit("infohead" if children[0].tag == "th" or
                     "infobox-header" in classes(children[0]) else "infonote", cells[0])
            else:
                if info:
                    emit("info", cells=cells)
                else:
                    layout = []
                    col = 0
                    for cell in children:
                        ncol = span(cell, "colspan")
                        while any(occupied.get(j, 0) > row_index
                                  for j in range(col, col + ncol)):
                            col += 1
                        layout.append((col, ncol, cell.tag == "th"))
                        until = row_index + span(cell, "rowspan")
                        for j in range(col, col + ncol):
                            occupied[j] = until
                        col += ncol
                    header = bool(children) and (all(c.tag == "th" for c in children)
                                                 or row.getparent().tag == "thead")
                    emit("table", cells=cells, table_id=table_id,
                         layout=tuple(layout), table_header=header)

    def walk(el, depth=0):
        if not isinstance(el.tag, str):
            return
        tag, cls = el.tag.lower(), classes(el)
        if re.fullmatch(r"h[1-6]", tag):
            emit("heading", inl(el), int(tag[1]), anchor=el.get("id") or next(iter(el.xpath(".//*[@id]/@id")), ""))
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
                emit("list", prefix + inl(child, skip=("ul", "ol")), depth, anchor=child.get("id", ""))
                for c in child:
                    if c.tag in ("ul", "ol"):
                        walk(c, depth + 1)
        elif tag == "table":
            table(el)
        elif tag in ("figcaption", "caption") or cls & {"thumbcaption", "gallerytext"}:
            emit("caption", inl(el))
        elif tag == "figure" or "thumb" in cls:
            images(el)
            for c in el.xpath('.//figcaption|.//*[contains(concat(" ",normalize-space(@class)," ")," thumbcaption ")]'):
                walk(c, depth)
        elif tag in ("dt", "dd"):
            emit("paragraph", inl(el))
        elif tag in ("pre", "blockquote"):
            for line in inl(el).splitlines():
                emit("quote", line)
        elif tag in MEDIA:
            if nav and tag == "img":
                emit("caption", nav.image(el))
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

# Terminal table layout works on visible text (including numbered links),
# before ANSI styling. No terminal escape codes participate in width math.
NUMERIC = re.compile(r"^[+\-−–]?\s*[\$£€]?\s*\d[\d,.\s]*(?:%|‰)?$")
ANNOTATIONS = re.compile(r"(?:\s*\[(?:L\d+|\d+|[a-z])\])+$")


def numeric_parts(text):
    """Split trailing link/citation markers from a numeric value."""
    m = ANNOTATIONS.search(text)
    if m:
        return text[:m.start()].rstrip(), text[m.start():].strip()
    return text, ""


def cell_pad(text, width, right=False):
    spaces = " " * max(0, width - columns(text))
    return spaces + text if right else text + spaces


def logical_cells(row):
    return row.layout or tuple((i, 1, False) for i in range(len(row.cells)))


def table_lines(rows, convert, available):
    """Yield (text, role) for one HTML table.

    Single-cell colspans get the whole merged width; rowspans reserve their
    grid positions on later rows. If sensible minimum widths cannot fit,
    emit a header-labelled vertical record instead of mangling a table.
    """
    ncols = max((col + span for r in rows for col, span, _ in logical_cells(r)), default=0)
    if not ncols:
        return
    data = [(r, [(col, span, convert(cell), header)
                 for (col, span, header), cell in zip(logical_cells(r), r.cells)])
            for r in rows]
    if not available:
        # Preserve the traditional line-oriented pipe output.
        for _, cells in data:
            fields = []
            for col, span, text, _ in cells:
                while len(fields) < col:
                    fields.append("")
                fields.append(text)
                if col + span < ncols:
                    fields.extend([""] * (span - 1))
            yield " | ".join(fields).rstrip(), "base"
        return

    # Capture hierarchical column headings for narrow-screen record views.
    headings = [[] for _ in range(ncols)]
    values = [[] for _ in range(ncols)]
    leading_headers = True
    for row, cells in data:
        if not row.table_header:
            leading_headers = False
        for col, span, text, _ in cells:
            if row.table_header and leading_headers and text:
                for j in range(col, col + span):
                    if text not in headings[j]:
                        headings[j].append(text)
            elif not row.table_header and span == 1 and text:
                values[col].append(text)

    def number_like(s):
        core, _ = numeric_parts(s)
        return bool(NUMERIC.fullmatch(core)) or core in ("-", "--", "—", "–", "−", "N/A")

    numeric = [bool(v) and sum(number_like(s) for s in v) * 3 >= len(v) * 2 for v in values]
    core_width = [0] * ncols
    annotation_width = [0] * ncols
    preferred = [1] * ncols
    minimum = [1] * ncols
    for row, cells in data:
        for col, span, text, _ in cells:
            if span != 1:
                continue
            preferred[col] = max(preferred[col], columns(text))
            # Text may wrap, but avoid columns narrower than their link IDs.
            marker_width = max((columns(m.group()) for m in VISIBLE_LINK.finditer(text)), default=0)
            minimum[col] = max(minimum[col], min(8, columns(text)), marker_width)
            if numeric[col] and not row.table_header and number_like(text):
                core, annotation = numeric_parts(text)
                core_width[col] = max(core_width[col], columns(core))
                annotation_width[col] = max(annotation_width[col], columns(annotation))

    for col in range(ncols):
        if numeric[col]:
            wanted = core_width[col] + (annotation_width[col] + 1 if annotation_width[col] else 0)
            preferred[col] = max(preferred[col], wanted)
            minimum[col] = max(minimum[col], wanted)

    separator = 3
    budget = available - separator * (ncols - 1)
    if budget < sum(minimum):
        # Retain original header associations and row boundaries; span
        # continuations are intentionally blank, not shifted left.
        seen_data = False
        for row, cells in data:
            if row.table_header:
                # A later full-span heading or source note is real content,
                # not merely a column label.
                if seen_data:
                    for _, span, text, _ in cells:
                        if span == ncols:
                            yield "", "base"
                            for chunk in wrap(text, available):
                                yield chunk, "subheading"
                continue
            seen_data = True
            first = True
            for col, span, text, _ in cells:
                if not text:
                    continue
                if span == ncols:
                    label = ""
                elif headings[col]:
                    label = " / ".join(headings[col])
                else:
                    label = "Column %d" % (col + 1)
                if first:
                    yield "", "base"
                    first = False
                if label:
                    for chunk in wrap(label + ":", available):
                        yield chunk, "label"
                    child_indent = 2 if available >= 12 else 0
                else:
                    child_indent = 0
                for chunk in wrap(text, available - child_indent):
                    yield " " * child_indent + chunk, "base"
        # A header-only table is rare but should not lose all content.
        if all(row.table_header for row, _ in data):
            for _, cells in data:
                for _, _, text, _ in cells:
                    for chunk in wrap(text, available):
                        yield chunk, "subheading"
        return

    widths = preferred[:]
    # Shrink wider text columns first. Numeric values and marker suffixes
    # retain enough room to align without splitting the number.
    excess = sum(widths) - budget
    while excess > 0:
        col = max(range(ncols), key=lambda j: widths[j] - minimum[j])
        step = min(excess, max(1, (widths[col] - minimum[col]) // 2))
        widths[col] -= step
        excess -= step
    # For compact tables don't expand to the entire terminal. Spanning cells
    # can use unused room if this helps, otherwise they wrap in merged columns.
    for row, cells in data:
        for col, span, text, _ in cells:
            if span <= 1 or not row.table_header:
                continue
            space = sum(widths[col:col + span]) + separator * (span - 1)
            extra = min(max(0, columns(text) - space), budget - sum(widths))
            if extra:
                each, remainder = divmod(extra, span)
                for j in range(span):
                    widths[col + j] += each + (1 if j < remainder else 0)

    rule = "-+-".join("-" * w for w in widths)
    for rindex, (row, cells) in enumerate(data):
        # Fill unused grid slots from rowspans or ragged markup with blanks.
        segments = []
        next_col = 0
        for col, span, text, _ in cells:
            while next_col < col:
                segments.append((widths[next_col], [""]))
                next_col += 1
            span_width = sum(widths[col:col + span]) + separator * (span - 1)
            if span == 1 and numeric[col] and not row.table_header and number_like(text):
                core, annotation = numeric_parts(text)
                if annotation_width[col]:
                    body = (cell_pad(core, core_width[col], True) + " " +
                            cell_pad(annotation, annotation_width[col]))
                    chunks = [cell_pad(body, span_width)]
                else:
                    chunks = [cell_pad(core, span_width, True)]
            elif row.table_header and span == 1 and numeric[col] and annotation_width[col]:
                # The year column, for instance, reserves room for [L386].
                # Align its header over the number rather than over the link.
                chunks = [cell_pad(cell_pad(chunk, core_width[col], True), span_width)
                          for chunk in wrap(text, span_width)]
            else:
                chunks = [cell_pad(chunk, span_width, row.table_header and
                                   span == 1 and numeric[col])
                          for chunk in wrap(text, span_width)]
            segments.append((span_width, chunks))
            next_col = col + span
        while next_col < ncols:
            segments.append((widths[next_col], [""]))
            next_col += 1
        height = max((len(chunks) for _, chunks in segments), default=1)
        for y in range(height):
            yield " | ".join(cell_pad(chunks[y] if y < len(chunks) else "", w)
                             for w, chunks in segments).rstrip(), (
                                 "subheading" if row.table_header else
                                 "caption" if len(cells) == 1 and cells[0][1] == ncols else "base")
        if row.table_header and (rindex + 1 == len(data) or not data[rindex + 1][0].table_header):
            yield rule, "subheading"


def render(blocks, encoding, style, width, navigation=None):
    theme = THEMES.get(style)
    explicit = theme is not None and style != "ANSI"
    # Cap prose on wide terminals and provide man-style margins. The width
    # remains a hard bound, including margins, on tiny retro displays.
    measure = min(width, 112) if width else 0
    margin = 4 if measure >= 70 else 2 if measure >= 40 else 0
    lines = []
    emphasis = [0, 0]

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
            # Carry nested inline styles over word-wrapped lines, and restore
            # them after link/citation colour changes.
            def active():
                return ("\x1b[1m" if emphasis[0] else "") + ("\x1b[3m" if emphasis[1] else "")
            result = [sgr(role), active()]
            for token in re.split(r"(\x1b\[[0-9;]*m|[" + STYLE_MARKS + "])", body):
                if token and token in STYLE_MARKS:
                    n = STYLE_MARKS.index(token)
                    emphasis[n // 2] = max(0, emphasis[n // 2] + (1 if n % 2 == 0 else -1))
                    result.extend((sgr(role), active()))
                else:
                    result.append(token)
                    if token.startswith("\x1b["):
                        result.append(active())
            plain = "".join(result) + "\x1b[0m"
        else:
            plain = visible(plain)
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
        for j, row in enumerate(wrap(text, max(1, measure - margin - max(indent, continuation)))):
            line(row, role, indent if j == 0 else continuation)

    # Keep a consistent info label column for the article; limit wide labels
    # and switch to vertical presentation on 22/40-column terminals.
    label_width = min(26, max(8, measure // 3),
                      max((columns(convert(b.cells[0])) for b in blocks
                           if b.kind == "info" and b.cells), default=8))
    grouped = {}
    for block in blocks:
        if block.kind == "table":
            grouped.setdefault(block.table_id, []).append(block)
    rendered_tables = set()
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
        if navigation is not None:
            anchors, sections = navigation
            if block.anchor:
                anchors[block.anchor] = len(lines)
            if kind == "heading":
                sections.append((len(lines), "  " * max(0, block.level - 2) + visible(VISIBLE_LINK.sub("", text)).strip()))
        if kind == "table":
            if block.table_id not in rendered_tables:
                rendered_tables.add(block.table_id)
                available = max(1, measure - 2 * margin) if width else 0
                for row, role in table_lines(grouped[block.table_id], convert, available):
                    line(row, role, margin if width else 0)
                if width:
                    line()
        elif kind == "info":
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
                    wrap_width = max(1, measure - 2 * margin - label_width - 2)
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

    def image(self, path):
        with self.lock:
            paths = (path, path[2:]) if path.startswith("I/") else (path, "I/" + path)
            for candidate in paths:
                try:
                    item = self.archive.get_entry_by_path(candidate).get_item()
                except KeyError:
                    continue
                if not item.mimetype.startswith("image/") or item.size > 16 * 1024 * 1024:
                    raise RequestError("Unsupported or oversized image")
                return bytes(item.content)
        raise RequestError("Image not found in archive")

    def _random_entry(self):
        # get_random_entry was added in python-libzim 3.7. Older distro
        # packages expose an indexed lookup instead. The caller holds lock.
        native = getattr(self.archive, "get_random_entry", None)
        if native is not None:
            return native()
        lookup = (getattr(self.archive, "get_entry_by_id", None)
                  or getattr(self.archive, "_get_entry_by_id", None))
        count = getattr(self.archive, "all_entry_count", 0)
        if lookup is None or count <= 0:
            raise RequestError("Random articles unavailable in this archive/libzim")
        for _ in range(1000):
            entry = lookup(random.randrange(count))
            if entry.is_redirect:
                continue
            item = entry.get_item()
            if item.mimetype.startswith("text/html") and item.size <= MAX_RESPONSE:
                return entry
        raise RequestError("Could not find a random article")

    def article(self, query, mode):
        with self.lock:
            if mode == "RANDOM":
                entry = self._random_entry()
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


def decode_image(data):
    from io import BytesIO
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise RequestError("Image viewing requires Pillow on the server")
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > 32000000:
                raise RequestError("Image too large")
            im = ImageOps.exif_transpose(source).convert("RGBA")
            bg = Image.new("RGBA", im.size, "white")
            bg.alpha_composite(im)
            im = bg.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise RequestError("Image format is not supported")
    return im


def render_bitmap(data, width, height, depth):
    """Uncompressed Windows BMP, with a real 4- or 8-bit palette."""
    import struct
    im = decode_image(data)
    im.thumbnail((width, height))
    colors = 1 << depth
    im = im.quantize(colors=colors)
    palette = (im.getpalette() or [])[:colors * 3]
    palette += [0] * (colors * 3 - len(palette))
    table = bytes(c for i in range(0, len(palette), 3)
                  for c in (palette[i + 2], palette[i + 1], palette[i], 0))
    w, h = im.size
    stride = ((w * depth + 31) // 32) * 4
    pixels = im.tobytes()
    rows = []
    for y in range(h - 1, -1, -1):
        row = pixels[y * w:(y + 1) * w]
        if depth == 4:
            if w % 2:
                row += b"\0"
            row = bytes((row[i] << 4) | row[i + 1] for i in range(0, len(row), 2))
        rows.append(row.ljust(stride, b"\0"))
    offset = 54 + len(table)
    file_header = struct.pack("<2sIHHI", b"BM", offset + stride * h, 0, 0, offset)
    dib = struct.pack("<IiiHHIIiiII", 40, w, h, 1, depth, 0, stride * h,
                      0, 0, colors, 0)
    return file_header + dib + table + b"".join(rows)


def render_image(data, encoding, style, width):
    im = decode_image(data)
    im.thumbnail((max(1, min(width or 80, 100) - 2), 44))
    color = encoding == "UTF8" and style in THEMES
    if not color:
        im = im.resize((im.width, max(1, (im.height + 1) // 2))).convert("L")
        shades = "@%#*+=-:. "
        lines = ["".join(shades[im.getpixel((x, y)) * 9 // 255] for x in range(im.width))
                 for y in range(im.height)]
    else:
        lines = []
        for y in range(0, im.height, 2):
            row = []
            for x in range(im.width):
                a, b = im.getpixel((x, y)), im.getpixel((x, min(y + 1, im.height - 1)))
                row.append("\x1b[38;2;%d;%d;%d;48;2;%d;%d;%dm▀" % (a + b))
            lines.append("".join(row) + "\x1b[0m")
    return ("Image (b: return)\n\n" + "\n".join(lines) + "\n").encode("ascii" if encoding == "ASCII" else "utf-8")


A2_ROWS = 20
A2_QUERY_MAX = 255
A2_MODES = ("GET", "PATH", "SEARCH", "TITLES", "RANDOM")


def render_dhgr(data):
    """Full-screen 560x192 monochrome DHGR, main then auxiliary HGR bank.

    Seven consecutive dots occupy bits 0..6 of each memory byte; aux
    precedes main within every pair. Screen holes are initialized to zero.
    Correct for the narrow DHGR dot aspect ratio on a 4:3 CRT.
    """
    im = decode_image(data)
    from PIL import Image
    # Fit in square-pixel physical coordinates, then expand narrow dots.
    im.thumbnail((256, 192))
    w = max(1, round(im.width * 560 / 256))
    im = im.resize((w, im.height), getattr(Image, "Resampling", Image).LANCZOS).convert("L")
    canvas = Image.new("L", (560, 192), 0)
    canvas.paste(im, ((560 - w) // 2, (192 - im.height) // 2))
    mono = canvas.convert("1", dither=getattr(Image, "Dither", Image).FLOYDSTEINBERG)
    main, aux = bytearray(8192), bytearray(8192)
    dots = mono.load()
    for y in range(192):
        row = ((y & 7) << 10) + ((y & 56) << 4) + (y >> 6) * 40
        for g in range(80):
            value = sum((1 << b) for b in range(7) if dots[g * 7 + b, y])
            (main if g & 1 else aux)[row + g // 2] = value
    return bytes(main + aux)


def a2_article(backend, mode, query, width):
    request = ("WIKI/1\t%s\tASCII\tPLAIN+LINKS+NAV\t%d\t\t%s\n" %
               (mode, width, query)).encode("utf-8")
    # Reuse the exact same article/link renderer as the Unix client.
    payload = process(backend, request).decode("utf-8").split("\n")
    canonical = payload[0].split("\t", 1)[1]
    n = int(payload[1].split("\t", 1)[1])
    links = [line.split("\t", 1)[0] for line in payload[2:2 + n]]
    nsections = int(payload[2 + n].split("\t", 1)[1])
    body = payload[3 + n + nsections:]
    if body and body[-1] == "":
        body.pop()
    if mode in ("GET", "PATH", "RANDOM") and canonical:
        mode, query = "PATH", canonical
    return mode, query, links, body


def a2_page(backend, operation, width, section, query, rows=A2_ROWS):
    if width not in (40, 80):
        raise RequestError("Apple II width must be 40 or 80")
    fields = section.split(":")
    if (len(fields) != (3 if operation == "A2FOLLOW" else 2)
            or fields[0] not in A2_MODES or not all(x.isdecimal() and len(x) <= 5 for x in fields[1:])):
        raise RequestError("Expected MODE:page[:link]")
    mode, page = fields[0], int(fields[1])
    if len(query.encode("utf-8")) > A2_QUERY_MAX:
        raise RequestError("Apple II article path too long")
    mode, query, links, body = a2_article(backend, mode, query, width)
    if operation == "A2FOLLOW":
        link = int(fields[2])
        if not 1 <= link <= len(links):
            raise RequestError("No such link")
        target = links[link - 1]
        if target.startswith("@image:"):
            return b"A2I\n" + render_dhgr(backend.image(target[7:]))
        if target.startswith("@line:"):
            page = int(target[6:]) // rows
        elif target.startswith("@anchor:"):
            raise RequestError("Reference target not available")
        else:
            mode, query, links, body = a2_article(backend, "PATH", target, width)
            page = 0
    if len(query.encode("utf-8")) > A2_QUERY_MAX or any(ord(c) < 32 for c in query):
        raise RequestError("Apple II article path too long or invalid")
    pages = max(1, (len(body) + rows - 1) // rows)
    if pages > 65535 or page >= pages:
        raise RequestError("No such page")
    page_lines = body[page * rows:(page + 1) * rows]
    # ASCII body; canonical path retained in UTF-8 for exact lookups.
    return ("A2P %s %d %d\n%s\n" % (mode, page, pages, query)).encode("utf-8") + (
        "\n".join(page_lines + [""] * (rows - len(page_lines))) + "\n").encode("ascii")


def process(backend, request):
    fields = request.decode("utf-8").rstrip("\r\n").split("\t")
    if len(fields) != 7 or fields[0] != "WIKI/1":
        raise RequestError("Expected WIKI/1 request (7 tab-separated fields)")
    _, mode, encoding, style, width, section, query = fields
    if mode in ("A2PAGE", "A2FOLLOW"):
        if encoding != "ASCII" or style not in ("PLAIN", "PLAIN22") or width not in ("40", "80"):
            raise RequestError("Apple II requests require ASCII PLAIN/PLAIN22 40/80")
        return a2_page(backend, mode, int(width), section, query,
                       22 if style == "PLAIN22" else A2_ROWS)
    if mode == "DHGR":
        if encoding != "ASCII" or style != "PLAIN" or width != "0" or section or not query:
            raise RequestError("DHGR requires ASCII PLAIN 0 and an image path")
        return render_dhgr(backend.image(query))
    if mode == "BITMAP":
        if encoding not in ("ASCII", "UTF8") or style not in ("BMP4", "BMP8"):
            raise RequestError("BITMAP requires BMP4 or BMP8")
        if (not width.isdecimal() or not section.isdecimal()
                or not 1 <= int(width) <= 1024 or not 1 <= int(section) <= 768
                or not query.strip()):
            raise RequestError("BITMAP size must be 1..1024 by 1..768 pixels")
        return render_bitmap(backend.image(query), int(width), int(section), int(style[-1]))
    if mode not in ("GET", "PATH", "SEARCH", "TITLES", "SUMMARY", "CONTENTS", "SECTION", "RANDOM", "IMAGE"):
        raise RequestError("Unknown operation")
    navigation = style.endswith("+NAV")
    if navigation:
        style = style[:-4]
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
    links = ArticleLinks("", navigation, navigation and style in THEMES) if browse else None
    if mode == "IMAGE":
        data = render_image(backend.image(query), encoding, style, width)
        return (b"PAGE\t\nLINKS\t0\n" + (b"SECTIONS\t0\n" if navigation else b"") if browse else b"") + data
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
                  b.level == 1 and visible(b.text).casefold() == title.casefold())]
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
                          visible(b.text).casefold() == section.casefold()), None)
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
                     not (b.kind in ("infohead", "infonote") and visible(b.text).casefold() == title.casefold())]
            blocks = [b for b in lead if not b.kind.startswith("info")] + facts + blocks[boundary:]
        blocks.insert(0, Block("title", clean(title)))
    selected = links.finalize(blocks, encoding) if links else []
    anchors, sections = {}, []
    data = render(blocks, encoding, style, width, (anchors, sections) if navigation else None)
    if navigation:
        selected = [("@line:" + str(anchors[path[8:]]) if path.startswith("@anchor:") and path[8:] in anchors and anchors[path[8:]] <= 65535
                     else path, label) for path, label in selected]
    if browse:
        if any(ord(c) < 32 or ord(c) == 127 for c in canonical):
            canonical = ""
        metadata = "PAGE\t%s\nLINKS\t%d\n" % (canonical, len(selected))
        metadata += "".join("%s\t%s\n" % (path, label) for path, label in selected)
        if navigation:
            sections = [(line, label) for line, label in sections if line <= 65535][:MAX_LINKS]
            metadata += "SECTIONS\t%d\n" % len(sections)
            metadata += "".join("%d\t%s\n" % (line, label[:256]) for line, label in sections)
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
