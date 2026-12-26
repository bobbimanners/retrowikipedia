# RetroWiki 0.9.1

Offline Wikipedia from a Unix command prompt, for Linuxes old and new.
One server holds a Kiwix ZIM file; each client is a small, portable C
program. No internet is required once the archive and dependencies
have been installed. The server does not extract the archive or build a
second index.

## Server (modern Linux)

Python 3.11+ recommended, with official libzim bindings, lxml and Pillow (image decoding).
The Python packages normally have Linux binary wheels. On Debian/Ubuntu:

    sudo apt install python3 python3-venv
    python3 -m venv .venv
    . .venv/bin/activate
    pip install -r requirements.txt

Start the server with your existing Kiwix archive:

    python3 server.py /path/to/wikipedia_en_all_maxi_2026-08.zim

The default is localhost (127.0.0.1), TCP port **8086**. To serve your
retro machines on a trusted LAN:

    python3 server.py --bind 0.0.0.0 /path/to/wikipedia_en_all_maxi_2026-08.zim

Or bind to a particular LAN interface address rather than all interfaces.
There is no authentication or encryption; do not expose it to the internet.
This is a read-only prototype, not a hardened public service. It can run
alongside kiwix-serve because the two programs read the same ZIM file.

## Client (modern or ancient Linux)

<p align="center">
   <img src="Images/x11-desktop.jpg" alt="X11 Desktop" width="80%">
</p>

Requires a C compiler, make and ordinary Unix sockets/termios. The pager
is now built in. No less, libzim, Python, ncurses, or other
third-party libraries needed. Build **on each target machine**; the binary
built on current Linux will not run on an old libc.

    make
    ./wiki --help

Install optionally:

    sudo make install

Default install path is /usr/local/bin; override PREFIX or DESTDIR as needed.
On particularly old compilers, override CFLAGS if necessary:

    make CC=gcc CFLAGS="-O2 -Wall"

Targeting Slackware 8.1 / GCC 2.95 or 3.x-era Linux is intentional, but that
specific platform has not yet been tested. The code uses C89 plus Unix
sockets, ioctl, popen and other longstanding POSIX facilities (IPv4).

## Usage

Set the server address once in your shell startup file:

    export WIKI_HOST=erizodelmar
    export WIKI_PORT=8086

Or specify the host/port on the command line:

    wiki -h erizodelmar -p 8086 Toronto

Examples (use ./wiki if not installed):

    wiki Toronto
    wiki "Alan Turing"
    wiki Toronto | grep -C 10 "City Hall"
    wiki -s "steam locomotive"     # full-text search (20 ranked results)
    wiki -T "Toronto"              # title suggestions (20 results)
    wiki -S Toronto                # lead / introduction
    wiki -t Toronto                # table of contents
    wiki -e "History" Toronto      # a section and its subsections
    wiki -r                        # random article
    wiki --path "Toronto"          # exact archive path (not display title)
    wiki Toronto > toronto.txt

Use -h / --host for the server, --help for help. Quote multi-word section
names; article names may be quoted or supplied as several arguments.
Lookup tries the exact title, common capitalization and path variants,
then a matching title suggestion. A failed lookup suggests using search.
Search results show titles (and snippets where supported); use the title
as the next lookup, or follow the numbered results in the interactive pager.

### Display and pager

- Terminal: detect width with TIOCGWINSZ (fallback COLUMNS, then 80).
  Styled title, headings, facts, captions and references on recognized
  ANSI-compatible terminals. Prose is capped at 112 columns, with smaller
  or no margins on narrow screens. Left and right prose margins match.
  Locale determines UTF-8 vs ASCII. When both stdin and stdout are
  terminals and TERM is ANSI-compatible, the built-in pager is used.
  Otherwise output is streamed without interactive navigation.
- Pipe/file: no ANSI, no pager, no fixed width; one line per text block
  where possible, no numbered links or browsing metadata. This is
  intentional to make grep/awk usable.
- ASCII fallback transliterates common accented characters and symbols;
  scripts without an ASCII equivalent become question marks.
- Width is negotiated once per request; a pager can rewrap narrower
  windows: the native pager requests fresh server formatting on SIGWINCH
  and approximately preserves the reading position.
- Paragraphs, headings, nested lists, captions, and simple tables/infobox
  rows are supported. Lead infoboxes follow the introductory prose.
  Infobox labels and values line up at normal terminal widths (with hanging
  indents); at widths below 45 columns they stack vertically. Regular
  tables calculate shared column widths, align numbers to the right, reserve
  room for trailing numbered links and references, highlight headings,
  and wrap long text within its own cell. Colspan merges column widths;
  rowspan reserves empty grid positions on later rows. Wide tables use a
  labelled vertical record layout when they cannot fit legibly. This is
  a text renderer, not a full CSS/HTML table engine. Pipe mode still emits
  one pipe-separated line per source row, without ANSI or wrapping.
  Captions are retained where identifiable;
  map controls, navigation boxes and other UI debris are suppressed.
  Inline punctuation and links stay together. Citation numbers are subdued
  in ANSI mode. Images are not transmitted. Inline bold/italics and
  mathematical layout are future improvements.

Overrides:

    wiki --ascii --plain Toronto
    wiki --width 40 Toronto
    wiki --utf8 --color Toronto
    wiki --no-pager Toronto

The native pager replaces less and more; PAGER and WIKI_PAGER are no
longer used. Use --no-pager to bypass it even on a terminal. NO_COLOR
disables automatic color, but navigation remains available on a capable
terminal.
LC_ALL=C forces the ASCII fallback (unless --utf8 is specified).
--color can explicitly force styling even in a pipeline.

### Native pager

Article links are marked [L1], [L2], etc. Type the number and Enter to
follow the link, or press l to view the article's link list. A repeated
target uses the same number. Full-text and title search results are also
followable. All navigation is local to the ZIM archive.

| Key | Action |
| --- | --- |
| Space / Ctrl-F / Page Down | Next screen |
| Ctrl-B / Page Up | Previous screen |
| j / Down / Enter | Scroll down |
| k / Up | Scroll up |
| g / Home | Start |
| G / End | End |
| / | Find text in the current article |
| n / N | Next / previous match |
| l | Toggle link list |
| digits, Enter | Follow numbered link |
| b / B / Left / Backspace | Previous article (or leave menu) |
| f / F / Right | Forward to next history entry |
| H | Show browsing history (number + Enter jumps directly) |
| o | Open an article by title |
| s | Search the Wikipedia index |
| ? / h | Help |
| q | Quit |

Article history retains up to 64 destinations with their scroll positions.
The history list (H) shows the entire chronological trail; > marks the current
entry. You can scroll the list and type its entry number followed by Enter
to jump to it. Back and Forward move a cursor through this trail. A new
successful article lookup or search after going back discards the forward
branch; failed lookups preserve it. Returning to an article fetches it
again rather than retaining all those articles in RAM. History is in-memory
for the current client session, not saved to disk. The active article is limited to an 8 MiB rendered
response; use --no-pager for larger articles. In-article find is
case-insensitive for ASCII characters, and matches within a rendered
line. External URLs, citation anchors and same-page fragment links are not
followed. A link to a different article with a fragment opens that article
at the top. Unresolved links display the server error without losing your
current article.

### Mouse support

On xterm-compatible graphical terminals, mouse tracking is enabled
automatically (including typical GNOME Terminal, Konsole, xterm, kitty,
alacritty and tmux sessions). The client understands SGR mouse reports
and older normal tracking reports; no X11 library, server change or
external browser is required.

- Left-click a numbered [L123] marker to follow the link in RetroWiki.
- The matching link label is clickable when it occurs immediately before
  its marker on the same line. Markers also work for links whose text
  wraps or whose repeated display label differs.
- Click rows in the link list or history to open them.
- The scroll wheel moves three lines.
- Keyboard shortcuts and Ctrl-B/Ctrl-F still work.

    wiki --mouse Toronto
    wiki --no-mouse Toronto

WIKI_MOUSE=0 disables automatic detection; WIKI_MOUSE=1 enables tracking
in the interactive pager. Command-line switches override the environment.
Most graphical terminals allow Shift-drag to select terminal contents
while mouse tracking is active; disable mouse mode if yours does not.
Plain streaming and --no-pager never enable mouse reports. Tracking is
disabled again when the pager exits. A terminal with no mouse-reporting
support continues to work with the keyboard.

### Colour themes

    wiki --theme dark Toronto
    wiki --theme light Toronto
    wiki --theme classic Toronto
    wiki --theme auto Toronto

Or put this in your shell startup file:

    export WIKI_THEME=classic

The built-in themes use traditional 8-colour ANSI SGR sequences:

| Theme | Body | Heading | Other |
| --- | --- | --- | --- |
| auto (default) | terminal defaults | bold / cyan title | dim citations, captions |
| dark | white on black | bold white | subdued white |
| light | black on white | bold black | subdued black |
| classic | white on blue | yellow major headings | cyan subheadings, facts, references |

The three explicit themes paint the background of the article lines,
including margins, when width is known. The native pager controls the status line and uses the chosen theme for
the article and link list.
Actual RGB colours depend on the terminal palette. The dark and light theme names also accept white-on-black and
black-on-white, respectively.
Plain mode and redirected stdout ignore the theme unless --color is
explicitly selected. The theme table lives in server.py (THEMES); no
terminal palette is changed, and each output line ends with an SGR reset.

### Sections, citations and images (v0.7)

- Press **t** in the native pager for the article's section list, then
  select a numbered section (or click it). Press t or Escape to return.
- Numbered links following citation markers jump to the corresponding
  reference when its HTML anchor is present. Back (b) and forward (f)
  also remember local jumps, including the previous reading position.
- Bold and italic inline prose use ANSI SGR, including across wrapped
  lines. ASCII and plain text remain usable; tables retain their existing
  cell formatting.
- Image links in figure captions and infobox image rows open a separate
  pageable image view. The server reads the referenced bitmap directly
  from the ZIM and uses Pillow to thumbnail it. UTF-8 colour clients
  receive truecolour half-block characters; ASCII or plain clients see
  a luminance-based character approximation. Press b to return.
  SVGs and other formats unsupported by Pillow show an error; external
  images are never fetched. No SIXEL support is required.

Upgrade both server and interactive client. Run pip install -r
requirements.txt again on the server to install Pillow. Existing
streaming clients and v0.3–0.6 interactive clients work with the v0.7
server. Non-interactive output does not include the new navigation
metadata or image thumbnails.

### External image viewer (v0.8)

For an X11 workstation, including a 486 with an old copy of xv:

    wiki --viewer xv Toronto
    wiki --viewer xv --image-size 320x240 --image-depth 4 Toronto

Or configure defaults in the shell:

    export WIKI_VIEWER=xv
    export WIKI_IMAGE_SIZE=320x240
    export WIKI_IMAGE_DEPTH=8

Selecting an image link now requests an uncompressed, indexed Windows
BMP directly from the server instead of a terminal preview. Actual
4-bit (16 colours) and 8-bit (256 colours) formats are supported.
The image fits within the requested bounding box without distortion or
upscaling. The defaults are 320x240 and 8 bits per pixel. Width may be
1..1024 and height 1..768. Both thumbnailing and palette quantization
are server-side. Approximate maximum sizes at 320x240 are 76 KiB for
8-bit and 38 KiB for 4-bit (including BMP headers and palettes).

The viewer is a program name or executable path, invoked directly with
the temporary BMP as its sole argument, without a shell. To pass extra
viewer options, use a small executable wrapper script. The viewer runs
in the background, so the client resumes immediately at the same
reading position and multiple images can be open at once. A detached
supervisor removes the temporary file when the viewer exits, even if
RetroWiki itself has quit. Use a viewer that remains running while it
displays the image (do not daemonize or background it in a wrapper). Unset
WIKI_VIEWER or use --viewer "" to restore ASCII/ANSI previews. Pipe
output is unaffected. BMP conversion requires Pillow on the server,
but the client needs no image decoder, X libraries, or extra dependency
other than the chosen external viewer. Real xv and 486 tests are pending.

## Wire protocol (WIKI/1)

Simple byte-counted TCP framing, designed for future CP/M, ProDOS, Mode 7
and other rather less extravagant computers. One request and one response
per connection. All request fields are UTF-8; ASCII is a valid subset.
Tabs separate fields; LF terminates the request (CRLF also accepted).
No field may contain tabs or newlines.

    WIKI/1<TAB>MODE<TAB>ENCODING<TAB>STYLE<TAB>WIDTH<TAB>SECTION<TAB>QUERY<LF>

- MODE: GET, PATH, SEARCH, TITLES, SUMMARY, CONTENTS, SECTION, RANDOM, IMAGE.
- ENCODING: ASCII or UTF8.
- STYLE: PLAIN, ANSI (auto), ANSI-DARK, ANSI-LIGHT or ANSI-CLASSIC.
  The three new styles require the v0.2 server. Existing v0.1 clients remain
  compatible with the updated server. The native pager (v0.3) requires
  a v0.3 server; streaming works with earlier versions.
- WIDTH: 0 (unwrapped), or 10..512.
- SECTION: empty except for SECTION.
- QUERY: article title, archive path or search expression; empty for RANDOM.

Example using netcat (literal tabs generated by printf):

    printf 'WIKI/1\tGET\tASCII\tPLAIN\t40\t\tToronto\n' | nc localhost 8086

Response:

    OK <decimal byte count><LF>
    <exactly that many payload bytes>

or ERR with the same framing and a diagnostic message (UTF-8).
The payload is text terminated by LF. ANSI responses may contain SGR
escape sequences. The server closes the connection after the response.
Maximum request 8192 bytes; maximum response 32 MiB. Clients can consume
payload incrementally without allocating a complete article.

### Optional binary image operation (v0.8)

    WIKI/1<TAB>BITMAP<TAB>ASCII<TAB>BMP8<TAB>320<TAB>240<TAB>image-path<LF>

BMP4 and BMP8 select uncompressed indexed Windows BMP. WIDTH and SECTION
are the maximum image width and height in pixels for this operation.
An OK response carries exactly the advertised number of **binary** BMP
bytes (including header and palette), not text and not a trailing LF.
No +LINKS or +NAV is used for BITMAP. Errors are ordinary framed text.
Older clients can ignore this operation. The server still offers IMAGE
for terminal rendering.

### Optional interactive extension

A v0.3 client requesting link metadata appends +LINKS to STYLE, for
example ANSI-CLASSIC+LINKS or PLAIN+LINKS. The response still has the
same OK byte count framing. Its payload begins with:

    PAGE<TAB>canonical ZIM path (empty for searches)<LF>
    LINKS<TAB>number of links<LF>
    path<TAB>display label<LF>
    ... exactly that many link rows ...
    ... rendered article, including [L1] etc. ...

Paths and metadata are UTF-8 even when the article's requested encoding
is ASCII. Link IDs are implicit from line order, starting at 1. The
client can follow a link using a PATH request with the exact returned
path. Only links in the displayed article or search result are included,
up to 4096. Legacy requests without +LINKS still return only text.
The pager is a client implementation; no server-side session is required.

v0.7 clients append +NAV after +LINKS (e.g. ANSI-CLASSIC+LINKS+NAV).
After the link directory and before the article, the server sends:

    SECTIONS<TAB>number of sections<LF>
    zero-based rendered line number<TAB>section title<LF>
    ... exactly that many section rows ...

With +NAV, link paths beginning @line: are same-page zero-based line
jumps, @image: are archive paths for IMAGE requests, and @anchor: are
unresolved local targets (do not send a PATH request). All other links
are ordinary archive paths. IMAGE returns ordinary rendered text, with
the same optional metadata frame but no links or sections. Both local
jump targets and sections are relative to the rendered page at the
requested width. Re-request when width changes.

## Apple II client (0.9.1)

See [apple2/README.md](apple2/README.md) for the initial ProDOS 8,
enhanced //e and Uthernet-II client. It uses 80-column paginated text,
search/link navigation and server-rendered monochrome DHGR images.
Build on the same LLVM-MOS SDK used for RetroMap; the host tests are
available via make -C apple2 test. Version 0.9 was tested on real Apple II
hardware by the author; 0.9.1 has not yet been built or tested on the target.

## Tests

    make test

Tests use synthetic HTML and a fixture archive adapter, exercising the
actual TCP server and compiled C client. They do not require libzim or a
Wikipedia download (but lxml and Pillow are required).

For an actual ZIM on the server:

    python3 tests/smoke_zim.py /path/to/wikipedia.zim

This exercises libzim's lookup, rendering, suggestions and full-text
search against your real archive. For another language/archive supply
--article and --query.

## Status / next steps

Version 0.9.1 adds a single inverse-video navigation bar, 22 article rows,
and single-line prompts on the Apple II. The existing 20-row protocol
remains supported for 0.9 clients.
Version 0.9 adds the Apple II paginated protocol, monochrome DHGR conversion,
and a ProDOS / Uthernet-II client.
Version 0.8.1 launches external viewers asynchronously.
Version 0.8 adds indexed BMP streaming and optional external image viewers,
plus random article fallback for older libzim bindings.
Version 0.7 adds a section menu, citation jumps, inline prose emphasis, and on-demand image previews.
Version 0.6 adds optional mouse tracking in the client, using the existing
link directory and article rendering protocol; the 0.5 server is unchanged.
Version 0.5 adds adaptive column-based table rendering and separates page
movement (Ctrl-B/Ctrl-F) from history (b/f). Version 0.4 added two-way
navigation history and compatibility with both python-libzim search APIs.
One archive per server; no authentication, server session management,
or multi-archive selection yet.
The renderer is intentionally server-side. New client display profiles
and paginated fetch commands can be added without adding libzim or HTML
parsing to those clients.

The underlying libzim adapter returns the canonical path in addition to
the article title and HTML. Its basic lookup worked in v0.1 and v0.2
against the user's Wikipedia ZIM. The link resolver and native pager now
have synthetic HTML/socket and live pseudo-terminal tests, including
following links, backtracking, in-page search, resize, and terminal
restoration. Real archive link conventions and vintage Linux hardware
remain to be checked.
