# RetroWiki 0.1

Offline Wikipedia from a Unix command prompt, for Linuxes old and new.
One server holds a Kiwix ZIM file; each client is a small, portable C
program. No internet is required once the archive and dependencies
have been installed. The server does not extract the archive or build a
second index.

## Server (modern Linux)

Python 3.11+ recommended, with official libzim bindings and lxml.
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

Requires a C compiler, make, ordinary Unix sockets and a pager (less
recommended, more fallback). No libzim, Python, ncurses, or other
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
as the next lookup. No interactive hyperlink browser yet.

### Display and pager

- Terminal: detect width with TIOCGWINSZ (fallback COLUMNS, then 80).
  Styled title and headings on recognized ANSI-compatible terminals.
  Locale determines UTF-8 vs ASCII. The client uses less or more, so
  Space / b / arrows / /search / n / q behave as in a man page with less.
- Pipe/file: no ANSI, no pager, no fixed width; one line per text block
  where possible. This is intentional to make grep/awk usable.
- ASCII fallback transliterates common accented characters and symbols;
  scripts without an ASCII equivalent become question marks.
- Width is negotiated once per request; a pager can rewrap narrower
  windows, but full server reflow after resizing needs a new request.
- Paragraphs, headings, nested lists, captions, and simple tables/infobox
  rows are supported. Table cells are pipe-separated (not a full table
  layout engine). Images are not transmitted. Inline bold/italics and
  mathematical layout are future improvements.

Overrides:

    wiki --ascii --plain Toronto
    wiki --width 40 Toronto
    wiki --utf8 --color Toronto
    wiki --no-pager Toronto

WIKI_PAGER overrides PAGER; an empty WIKI_PAGER disables the pager.
The default is less -R for ANSI or less for plain text, falling back to
more if less isn't installed. NO_COLOR disables automatic color.
LC_ALL=C forces the ASCII fallback (unless --utf8 is specified).
--color can explicitly force styling even in a pipeline.

## Wire protocol (WIKI/1)

Simple byte-counted TCP framing, designed for future CP/M, ProDOS, Mode 7
and other rather less extravagant computers. One request and one response
per connection. All request fields are UTF-8; ASCII is a valid subset.
Tabs separate fields; LF terminates the request (CRLF also accepted).
No field may contain tabs or newlines.

    WIKI/1<TAB>MODE<TAB>ENCODING<TAB>STYLE<TAB>WIDTH<TAB>SECTION<TAB>QUERY<LF>

- MODE: GET, PATH, SEARCH, TITLES, SUMMARY, CONTENTS, SECTION, RANDOM.
- ENCODING: ASCII or UTF8.
- STYLE: PLAIN or ANSI.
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

## Tests

    make test

Tests use synthetic HTML and a fixture archive adapter, exercising the
actual TCP server and compiled C client. They do not require libzim or a
Wikipedia download (but lxml is required).

For an actual ZIM on the server:

    python3 tests/smoke_zim.py /path/to/wikipedia.zim

This exercises libzim's lookup, rendering, suggestions and full-text
search against your real archive. For another language/archive supply
--article and --query.

## Status / next steps

Version 0.1 deliberately limits itself to the Unix man-style viewer.
One archive per server; no authentication, session management, image
conversion, interactive linked articles, or multi-archive selection yet.
The renderer is intentionally server-side. New client display profiles
and paginated fetch commands can be added without adding libzim or HTML
parsing to those clients.

The server uses the documented libzim Python API. At release, the
development environment was unable to download the libzim wheel; real
archive integration and testing on vintage Linux remain to be performed.
