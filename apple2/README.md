# RetroWiki A2 0.9.2

Initial Apple //e client for the RetroWiki server. Intended for an enhanced
Apple //e with 128 KiB RAM, ProDOS 8, Uthernet-II (W5100), and a monitor
capable of displaying monochrome double-hi-res. The networking, config MLI
and DHGR memory layout are adapted from the user's RetroMap Apple II client
(see LICENSE for its GPL-3.0 license). No additional network stack, image
decoder, floating-point image processing, or whole-article allocation.

<p align="center">
  <img src="../Images/IMG_5574.jpg" alt="Apple //e Screenshot 1" width="30%">
  <img src="../Images/IMG_5575.jpg" alt="Apple //e Screenshot 1" width="30%">
  <img src="../Images/IMG_5576.jpg" alt="Apple //e Screenshot 1" width="30%">
</p>

## Build

Use the same LLVM-MOS SDK installation as RetroMap:

    cd apple2
    make

Outputs `WIKI.SYSTEM#FF2000` (ProDOS SYS type $FF, load address $2000)
and `RETROWIKI.CFG#040000` (ProDOS TXT). The program is named WIKI.SYSTEM
because ProDOS limits file names to 15 characters. Install the files
on a ProDOS volume in the same directory, using your normal ProDOS
transfer/Cadius workflow. Edit RETROWIKI.CFG first, then run make to
update the type-tagged config copy.

    cp RETROWIKI.CFG RETROWIKI.CFG.bak
    # edit slot, MAC, server, and static IP fields if needed
    make

Numeric IPv4 or a unicast DNS hostname is supported. Use a unique MAC on
the LAN; DHCP is the default. The config file accepts CR, LF and CRLF.
An existing RetroMap config can be reused if you change its name and
server port to 8086 (and use a unique MAC if both clients run on
separate machines). The W5100 is reset on startup.

**Toolchain status:** native C and Python tests pass; the LLVM-MOS
compiler and Apple II hardware/emulator are not present in the
development workspace. Versions 0.9 and 0.9.1 were tested on real hardware by the author; this update
has not yet been built or tested on the target. No executable or disk image is included in this source-only
release. If the linker rejects the memory layout, retain the linker
assertions rather than removing them.

Check `retrowiki.map`: main DHGR and its upper aux shadow must occupy
$4000-$69FF, the low aux shadow $0800-$1DFF, the 512-byte receive/header
scratch $1E00-$1FFF, .bss must finish before $4000, upper code begins
$6A00 and must not reach the software stack at $AF00. Startup is
$2000. These are the same graphics reservations and bank-copy strategy
used by RetroMap. The client checks the key graphics addresses at runtime.

## Server

On the modern host, use RetroWiki 0.9.1 or later and your usual archive:

    python3 server.py --bind 0.0.0.0 /data/wikipedia/wikipedia_en_all_maxi_2026-08.zim

Keep the server on a trusted LAN. The original Linux client still works
unchanged. Pillow is sufficient for bitmap conversion; on Ubuntu install
python3-pil if you prefer distro packages.

## Reading

The article viewer uses 80-column text, a page header, 22 article rows,
and a single inverse-video keyboard footer. Press ? for the full help
screen. Input prompts temporarily replace this footer without overwriting
article text. Each page is requested independently,
so even very extensive articles do not require additional Apple II memory.

| Key | Action |
| --- | --- |
| O | Open a title |
| S | Full-text search |
| T | Title suggestions |
| A | Random article |
| Space, N or Ctrl-F | Next page |
| P or Ctrl-B | Previous page |
| L or a digit | Enter the number from [Lnn] and press Return |
| B / F | Back / forward browsing history (six entries) |
| R | Refresh current page |
| ? | Help |
| Q | Exit |
| Esc | Cancel input or an in-progress network request |

Follow article links, search results and citation jumps by their [Lnn]
numbers. An image link opens a fullscreen 560x192 dithered monochrome
DHGR picture; press any key to return directly to the text screen.
Title/path queries are limited to 255 UTF-8 bytes; keyboard input is
ASCII. No full-text find-within-page, clickable section menu, local
image saving, or colour DHGR in this initial version.

Image conversion, quantization, resizing and 4:3 CRT aspect correction
are server-side. The response contains exactly 16 KiB of prepacked
Apple II screen memory, with each bank's screen holes initialized to
zero. It is streamed into main page 2 and the split aux shadow, then
the known RetroMap assembly copy transfers the aux bank. The text
screen is page 1 and is untouched by this transfer. The 80-column
text routine writes only the 40 visible main and aux bytes per row,
preserving the text screen holes.

## Protocol

One byte-counted WIKI/1 request/response per TCP connection. All
fields are tab-separated and LF-terminated.

    WIKI/1<TAB>A2PAGE<TAB>ASCII<TAB>PLAIN22<TAB>80<TAB>GET:0<TAB>Toronto<LF>
    WIKI/1<TAB>A2FOLLOW<TAB>ASCII<TAB>PLAIN22<TAB>80<TAB>PATH:0:123<TAB>Toronto<LF>

PLAIN22 selects the 22-row layout; PLAIN still selects the original
20-row layout for 0.9 clients. Update the server before using 0.9.1.
The width is 40 or 80 (the Apple II client currently uses 80). The
SECTION field carries MODE:zero-based-page[:link-number]. MODE is
GET, PATH, SEARCH, TITLES, or RANDOM (empty query for RANDOM).
For a successful text request, the standard OK byte frame contains:

    A2P PATH 0 42<LF>
    Toronto<LF>
    ... exactly 22 ASCII article lines, padded with blank lines ...

The first line contains the canonical mode, page index, page count.
The second contains the canonical UTF-8 query; send it unchanged for
subsequent requests. `A2FOLLOW` resolves [Lnn] on the server, including
same-page citation jumps. For image links, the frame instead contains:

    A2I<LF>
    <8192 raw main page bytes><8192 raw aux page bytes>

There is no trailing newline after the binary bitmap. For standalone
image conversion, request a known image path via the DHGR mode:

    WIKI/1<TAB>DHGR<TAB>ASCII<TAB>PLAIN<TAB>0<TAB><TAB>image-path<LF>

The payload is exactly 16384 bytes, with no A2I prefix. In each 40-byte
scanline, aux bytes contain the even seven-dot groups and main bytes
the odd groups; bit 0 is the leftmost pixel. HGR scanline address
offset is ((y & 7) << 10) + ((y & 56) << 4) + (y >> 6) * 40.
The old GET/PATH/IMAGE/BITMAP operations are unchanged.

Server re-renders the article when paging or following a link; this
first version holds no per-client sessions and makes no second index.

## Tests

    make test        # native C test, no real Apple II or network needed
    cd ..
    make test        # Python protocol and renderer tests, plus Linux pager

The native W5100 register test simulates final data arriving with TCP FIN,
ring-buffer wraparound, premature EOF, timeout and cancellation.
The native client test fragments TCP reads, checks text main/aux placement,
binary DHGR transfer, history and malformed replies. It does not
emulate the 6502 or the actual soft switches and assembler routines.
