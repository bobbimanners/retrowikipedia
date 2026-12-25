import os
import tempfile
from pathlib import Path
import re
import pty
import fcntl
import struct
import termios
import errno
import select
import time
import signal
import socket
import subprocess
import threading
import unittest
import sys
from types import SimpleNamespace, ModuleType
from unittest.mock import patch

import server

ARTICLE = """<!doctype html><html><head><title>Test</title></head>
<body><main><h1>Toronto</h1>
<div class="hatnote" role="note">For other uses, see <a>Toronto (disambiguation)</a>.</div>
<table class="infobox">
<tr><th class="infobox-above" colspan="2">Toronto</th></tr>
<tr><td class="infobox-image" colspan="2"><img alt="City picture"><div class="infobox-caption">An actual photo caption.</div><div class="switcher">Show map of Canada</div></td></tr>
<tr><th>Province</th><td>Ontario</td></tr>
<tr><th>Communities</th><td><ul><li><a>East York</a></li><li><a>Etobicoke</a></li><li><a>North York</a></li></ul></td></tr>
<tr><th>Government</th><td>A single-tier municipality with a long description that will wrap on an ordinary terminal.</td></tr>
</table>
<p>Toronto is a city — café, 2°C. <b><a href="./City_Hall">City Hall</a></b>
is downtown.<sup class="reference">[1]</sup><br>Next line. <a href="./City_Hall">Hall again</a>. <a href="https://example.org/">External</a>.</p>
<h2>History<span class="mw-editsection">[edit]</span></h2>
<p>Early history.</p><h3>Settlement</h3><p>More history.</p>
<h2>Geography</h2><p>Lake Ontario.</p>
<ul><li>First<ul><li>Nested</li></ul></li><li>Second</li></ul>
<figure><img><figcaption>A caption.</figcaption></figure>
<table><tr><td>A</td><td>B</td></tr></table>
<div class="navbox">IGNORE ME</div><script>BAD</script>
</main></body></html>"""


class Fixture:
    def article(self, query, mode):
        if query == "Navigation":
            return "Navigation", """<main><p>Some <b>bold</b> and <em>italic text across a wrapped line with more words</em>.
                A claim<sup class="reference"><a href="#cite_note-1">[1]</a></sup>.</p>
                <h2 id="History">History</h2><p>Earlier events.</p>
                <figure><img src="../I/test.png" alt="Test image"><figcaption>A picture.</figcaption></figure>
                <h2 id="References">References</h2><ol><li id="cite_note-1">A source.</li></ol></main>""", "Navigation"
        if query == "Ontario":
            return "Ontario", "<h1>Ontario</h1><p>Province of Canada.</p>", "Ontario"
        if query == "City_Hall":
            return "City Hall", "<h1>City Hall</h1><p>Municipal building. <a href='./Toronto'>Toronto</a>.</p>", "City_Hall"
        if query.lower() != "toronto" and mode != "RANDOM":
            raise server.RequestError("Article not found")
        return "Toronto", ARTICLE, "Toronto"

    def image(self, path):
        from PIL import Image
        from io import BytesIO
        if path != "I/test.png":
            raise server.RequestError("Image not found")
        buf = BytesIO()
        Image.new("RGB", (24, 12), (255, 0, 0)).save(buf, format="PNG")
        return buf.getvalue()

    def search(self, query, titles):
        return [("Toronto", "Toronto", "" if titles else "City in Canada")]


class LibzimCompatibility(unittest.TestCase):
    def test_random_old_and_new(self):
        backend = server.ZimBackend.__new__(server.ZimBackend)
        backend.lock = threading.Lock()
        article = SimpleNamespace(title="Toronto", path="Toronto", is_redirect=False,
                                  get_item=lambda: SimpleNamespace(
                                      mimetype="text/html", size=11, content=b"<p>Test</p>"))
        image = SimpleNamespace(is_redirect=False, get_item=lambda: SimpleNamespace(
            mimetype="image/png", size=100))
        redirect = SimpleNamespace(is_redirect=True)
        entries = [image, redirect, article]
        backend.archive = SimpleNamespace(
            all_entry_count=len(entries), _get_entry_by_id=entries.__getitem__)
        with patch.object(server.random, "randrange", side_effect=[0, 1, 2]):
            self.assertEqual(backend.article("", "RANDOM"), ("Toronto", "<p>Test</p>", "Toronto"))
        backend.archive = SimpleNamespace(get_random_entry=lambda: article)
        self.assertEqual(backend.article("", "RANDOM"), ("Toronto", "<p>Test</p>", "Toronto"))
        backend.archive = SimpleNamespace(all_entry_count=0, _get_entry_by_id=entries.__getitem__)
        with self.assertRaises(server.RequestError):
            backend.article("", "RANDOM")

    def test_old_and_new_fulltext_results(self):
        class Query:
            def set_query(self, query):
                self.query = query
                return self

        class OldSearch:
            def getResults(self, offset, count):
                self.args = (offset, count)
                return ["Toronto", b"Ontario"]

        class NewSearch:
            def get_results(self, offset, count):
                self.args = (offset, count)
                return [SimpleNamespace(path="Toronto", title="Toronto",
                                        snippet="A <b>city</b>"),
                        SimpleNamespace(path="Ontario")]

        package = ModuleType("libzim")
        package.__path__ = []
        module = ModuleType("libzim.search")
        module.Query = Query
        backend = server.ZimBackend.__new__(server.ZimBackend)
        backend.lock = threading.Lock()
        backend.archive = SimpleNamespace(get_entry_by_path=lambda path:
                                           SimpleNamespace(path=path, title=path))
        with patch.dict(sys.modules, {"libzim": package, "libzim.search": module}):
            for result, expected in (
                (OldSearch(), [("Toronto", "Toronto", ""), ("Ontario", "Ontario", "")]),
                (NewSearch(), [("Toronto", "Toronto", "A city"), ("Ontario", "Ontario", "")]),
            ):
                backend.searcher = SimpleNamespace(search=lambda query: result)
                self.assertEqual(backend.search("Toronto"), expected)
                self.assertEqual(result.args, (0, 20))
        backend.suggest = SimpleNamespace(suggest=lambda query: OldSearch())
        self.assertEqual(backend.search("Tor", titles=True)[0], ("Toronto", "Toronto", ""))


class TableLayout(unittest.TestCase):
    POP = """<table><caption>Population history</caption>
    <tr><th>Year</th><th>Population</th><th>Change</th></tr>
    <tr><th>1834</th><td>9,252</td><td>—</td></tr>
    <tr><th>1841</th><td>14,249</td><td>+54.0%</td></tr>
    <tr><th>1996 [L386]</th><td>2,385,421</td><td>+4.8%</td></tr>
    <tr><th>2021 [L13]</th><td>2,794,356</td><td>+2.3%</td></tr>
    <tr><td colspan="3">Source: [145][146][147][148][149][150]</td></tr>
    </table>"""

    def render(self, article, width, style="PLAIN"):
        return server.render(server.article_blocks(article), "UTF8", style, width).decode()

    def test_population_alignment(self):
        for width in (40, 80, 200):
            lines = self.render(self.POP, width).splitlines()
            header = next(line for line in lines if "Year" in line)
            rows = [line for line in lines if re.match(r"^\s*(1834|1841|1996|2021)", line)]
            self.assertEqual(len(rows), 4)
            positions = [i for i, c in enumerate(header) if c == "|"]
            for row in rows:
                self.assertEqual([i for i, c in enumerate(row) if c == "|"], positions)
                self.assertEqual(row.index(row.lstrip()[:4]), header.index("Year"))
            self.assertEqual(len({row.split("|")[1].rstrip().__len__() for row in rows}), 1)
            self.assertEqual(len({row.split("|")[2].rstrip().__len__() for row in rows}), 1)
            self.assertTrue(any("-+-" in line for line in lines))
            self.assertTrue(all(server.columns(line) <= min(width, 112) for line in lines))
            self.assertTrue(any("Source:" in line for line in lines))
        narrow = self.render(self.POP, 22)
        self.assertIn("Year:", narrow)
        self.assertIn("Population:", narrow)
        self.assertIn("2,794,356", narrow)
        self.assertIn("[149]", narrow)  # don't split a citation marker
        self.assertTrue(all(server.columns(line) <= 22 for line in narrow.splitlines()))
        pipe = self.render(self.POP, 0)
        self.assertIn("1834 | 9,252 | —", pipe)

    def test_merged_and_wrapped_cells(self):
        source = """<table><thead><tr><th rowspan="2">Year</th><th colspan="2">Statistics</th></tr>
        <tr><th>Population</th><th>Notes</th></tr></thead>
        <tr><td rowspan="2">2021</td><td>1000</td><td>A long description that wraps across multiple lines on a small terminal</td></tr>
        <tr><td>2000</td><td>Another note</td></tr>
        <tr><td colspan="3">Source: data from the fixture</td></tr></table>
        <table><tr><th>Name</th><th>Value</th></tr><tr><td>Other table</td><td>500</td></tr></table>"""
        blocks = server.article_blocks(source)
        rows = [b for b in blocks if b.kind == "table"]
        self.assertEqual(rows[1].layout[0][0], 1)
        self.assertEqual(rows[3].layout[0][0], 1)
        self.assertNotEqual(rows[0].table_id, rows[-1].table_id)
        for width in (10, 22, 40, 80):
            out = self.render(source, width)
            self.assertTrue(all(server.columns(line) <= width for line in out.splitlines()), out)
            self.assertIn("1000", out)
            self.assertIn("2000", out)
            self.assertIn("500", out)
            self.assertIn("Source:", out)
        out = self.render(source, 40)
        self.assertIn("Statistics", out)
        self.assertIn("Another", out)
        self.assertIn("Other table", out)

    def test_table_theme_and_marker_width(self):
        text = self.render(self.POP, 40, "ANSI-CLASSIC")
        self.assertIn("\x1b[0;1;33;44m[L386]", text)
        plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
        self.assertTrue(all(server.columns(line) == 40 for line in plain.splitlines()))


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = server.Server(("127.0.0.1", 0), Fixture())
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.env = dict(os.environ, WIKI_HOST="127.0.0.1",
                       WIKI_PORT=str(cls.srv.server_address[1]), LC_ALL="C")

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join()

    def wiki(self, *args):
        return subprocess.run(["./wiki", *args], env=self.env,
                              capture_output=True, check=False)

    def test_pipe(self):
        p = self.wiki("Toronto")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"City Hall", p.stdout)
        self.assertIn(b"cafe", p.stdout)
        self.assertIn(b"Province | Ontario", p.stdout)
        self.assertIn(b"A | B", p.stdout)
        self.assertIn(b"A caption.", p.stdout)
        self.assertNotIn(b"IGNORE ME", p.stdout)
        self.assertNotIn(b"[edit]", p.stdout)
        self.assertNotIn(b"\x1b", p.stdout)
        self.assertNotIn(b"[L1]", p.stdout)
        self.assertNotIn(b"LINKS\t", p.stdout)
        self.assertEqual(p.stdout.count(b"Toronto\n"), 1)
        self.assertIn(b"  * Nested", p.stdout)

    def test_utf8_color_width(self):
        p = self.wiki("--utf8", "--color", "-w", "22", "Toronto")
        self.assertEqual(p.returncode, 0)
        self.assertIn("café".encode(), p.stdout)
        self.assertIn(b"\x1b[0;1m", p.stdout)
        plain = re.sub(rb"\x1b\[[0-9;]*m", b"", p.stdout).decode()
        self.assertTrue(all(server.columns(x) <= 22 for x in plain.splitlines()))

    def test_extraction_and_order(self):
        p = self.wiki("Toronto")
        self.assertIn(b"For other uses, see Toronto (disambiguation).", p.stdout)
        self.assertIn(b"East York Etobicoke North York", p.stdout)
        self.assertIn(b"An actual photo caption.", p.stdout)
        self.assertNotIn(b"Show map of Canada", p.stdout)
        self.assertLess(p.stdout.index(b"City Hall"), p.stdout.index(b"Province | Ontario"))
        self.assertLess(p.stdout.index(b"Province | Ontario"), p.stdout.index(b"History"))
        self.assertNotIn(b"\x1b", self.wiki("--theme", "classic", "Toronto").stdout)

    def test_themes(self):
        for theme, base in (("dark", "37;40"), ("light", "30;47"),
                            ("classic", "37;44")):
            p = self.wiki("--color", "--theme", theme, "-w", "80", "Toronto")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn((";"+base+"m").encode(), p.stdout)
            stripped = re.sub(rb"\x1b\[[0-9;]*m", b"", p.stdout).decode()
            self.assertTrue(all(server.columns(x) == 80 for x in stripped.splitlines()))
        p = self.wiki("--theme", "classic", "--color", "-w", "80", "Toronto")
        self.assertIn(b"\x1b[0;1;33;44m", p.stdout)
        self.assertIn(b"\x1b[0;36;44m[1]", p.stdout)
        self.assertEqual(self.wiki("--theme", "bad", "Toronto").returncode, 2)
        p = self.wiki("--theme", "classic", "--plain", "-w", "80", "Toronto")
        self.assertNotIn(b"\x1b", p.stdout)

    def test_responsive(self):
        for width in (10, 22, 40, 80, 200):
            p = self.wiki("--plain", "-w", str(width), "Toronto")
            self.assertEqual(p.returncode, 0)
            lines = p.stdout.decode().splitlines()
            self.assertTrue(all(server.columns(x) <= min(width, 112) for x in lines), lines)
            if width >= 70:
                self.assertTrue(any(l.startswith("    Province") and l.endswith("Ontario") for l in lines))
                self.assertTrue(any(l.startswith("    Toronto is a city") for l in lines))
            if width == 22:
                self.assertIn("Province:", lines)
                self.assertIn("  Ontario", lines)

    def test_tty_detection_and_pager(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 25, 40, 0, 0))
        env = dict(self.env, TERM="xterm", WIKI_THEME="classic", WIKI_PAGER="cat")
        env.pop("NO_COLOR", None)
        child = subprocess.Popen(["./wiki", "Toronto"], env=env,
                                 stdout=slave, stderr=subprocess.PIPE)
        os.close(slave)
        data = bytearray()
        try:
            while True:
                try:
                    b = os.read(master, 4096)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    raise
                if not b:
                    break
                data.extend(b)
        finally:
            os.close(master)
        self.assertEqual(child.wait(timeout=5), 0, child.stderr.read())
        child.stderr.close()
        self.assertIn(b"\x1b[0;1;33;44m", data)
        plain = re.sub(rb"\x1b\[[0-9;]*m", b"", data).decode()
        self.assertTrue(all(server.columns(x) == 40 for x in plain.splitlines()))

    def test_link_protocol(self):
        result = server.process(Fixture(), b"WIKI/1\tGET\tASCII\tPLAIN+LINKS\t40\t\tToronto\n")
        self.assertTrue(result.startswith(b"PAGE\tToronto\nLINKS\t1\nCity_Hall\tCity Hall\n"))
        self.assertEqual(result.count(b"[L1]"), 2)
        self.assertIn(b"External.", result)
        search = server.process(Fixture(), b"WIKI/1\tSEARCH\tASCII\tPLAIN+LINKS\t40\t\tcity\n")
        self.assertIn(b"Toronto\tToronto\n", search)
        self.assertIn(b"[L1]", search)

    def test_navigation_protocol(self):
        result = server.process(Fixture(), b"WIKI/1\tGET\tASCII\tANSI+LINKS+NAV\t40\t\tNavigation\n").decode()
        lines = result.splitlines()
        self.assertEqual(lines[1], "LINKS\t2")
        self.assertTrue(lines[2].startswith("@line:"))
        self.assertTrue(lines[3].startswith("@image:I/test.png"))
        self.assertEqual(lines[4], "SECTIONS\t2")
        body = lines[7:]
        citation = int(lines[2].split("\t")[0][6:])
        self.assertIn("A source.", body[citation])
        section = int(lines[5].split("\t")[0])
        self.assertIn("HISTORY", body[section])
        self.assertIn("\x1b[1mbold", result)
        self.assertIn("\x1b[3mitalic", result)
        self.assertIn("[L1]", result)
        self.assertNotIn("?", re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(body)))
        for encoding, style in (("ASCII", "PLAIN"), ("UTF8", "ANSI")):
            request = f"WIKI/1\tIMAGE\t{encoding}\t{style}+LINKS+NAV\t40\t\tI/test.png\n"
            image = server.process(Fixture(), request.encode())
            self.assertTrue(image.startswith(b"PAGE\t\nLINKS\t0\nSECTIONS\t0\n"))
            if encoding == "ASCII":
                self.assertNotIn(b"\x1b", image)
            else:
                self.assertIn("▀".encode(), image)
                self.assertIn(b"38;2;255;0;0", image)
        plain = self.wiki("Navigation").stdout
        self.assertNotIn(b"[L", plain)
        self.assertNotIn(b"SECTIONS", plain)
        self.assertNotIn(b"Image:", plain)

    def test_apple2_page_protocol(self):
        def request(op, section, query, width=80, style="PLAIN"):
            return server.process(Fixture(), ("WIKI/1\t%s\tASCII\t%s\t%d\t%s\t%s\n" %
                                  (op, style, width, section, query)).encode())
        for width in (40, 80):
            response = request("A2PAGE", "GET:0", "Toronto", width)
            lines = response.decode().splitlines()
            self.assertEqual(lines[0].split()[:3], ["A2P", "PATH", "0"])
            self.assertEqual(lines[1], "Toronto")
            self.assertEqual(len(lines), 22)
            self.assertTrue(all(len(line) <= width for line in lines[2:]))
            follow = request("A2FOLLOW", "PATH:0:1", "Toronto", width)
            self.assertIn(b"City_Hall\n", follow)
            self.assertIn(b"Municipal building", follow)
            response = request("A2PAGE", "SEARCH:0", "city", width)
            self.assertIn(b"A2P SEARCH 0", response)
            self.assertIn(b"[L1]", response)
            self.assertIn(b"A2P PATH 0", request("A2FOLLOW", "SEARCH:0:1", "city", width))
        for width in (40, 80):
            _, _, _, body = server.a2_article(Fixture(), "GET", "Toronto", width)
            pages = (len(body) + 21) // 22
            for page in range(pages):
                lines = request("A2PAGE", "GET:%d" % page, "Toronto",
                                width, "PLAIN22").decode().splitlines()
                self.assertEqual(lines[0], "A2P PATH %d %d" % (page, pages))
                expected = body[page * 22:(page + 1) * 22]
                self.assertEqual(lines[2:], expected + [""] * (22 - len(expected)))
                self.assertEqual(len(lines), 24)
            follow = request("A2FOLLOW", "PATH:0:1", "Toronto", width, "PLAIN22")
            self.assertIn(b"City_Hall\n", follow)
            self.assertEqual(len(follow.decode().splitlines()), 24)
            _, _, links, _ = server.a2_article(Fixture(), "GET", "Navigation", width)
            source_page = int(links[0][6:]) // 22
            follow = request("A2FOLLOW", "PATH:0:1", "Navigation", width, "PLAIN22")
            self.assertEqual(int(follow.splitlines()[0].split()[2]), source_page)
            self.assertIn(b"A source.", follow)
            picture = request("A2FOLLOW", "PATH:0:2", "Navigation", width, "PLAIN22")
            self.assertEqual(picture[:4], b"A2I\n")
            self.assertEqual(len(picture), 16388)
        # Citation jumps stay on the current article, to the page holding the note.
        nav = request("A2PAGE", "GET:0", "Navigation", 40)
        self.assertIn(b"[L1]", nav)
        follow = request("A2FOLLOW", "PATH:0:1", "Navigation", 40)
        self.assertIn(b"A source.", follow)
        picture = request("A2FOLLOW", "PATH:0:2", "Navigation", 40)
        self.assertEqual(picture[:4], b"A2I\n")
        self.assertEqual(len(picture), 16388)
        dhgr = request("DHGR", "", "I/test.png", 0)
        self.assertEqual(picture[4:], dhgr)
        with self.assertRaises(server.RequestError):
            request("A2PAGE", "PATH:9999", "Toronto")
        with self.assertRaises(server.RequestError):
            request("A2FOLLOW", "PATH:0:4096", "Toronto")
        self.assertIn(b"A2P PATH 0", request("A2PAGE", "RANDOM:0", ""))
        self.assertIn(b"A2P TITLES 0", request("A2PAGE", "TITLES:0", "Tor"))

    def test_dhgr_bank_layout(self):
        from PIL import Image
        from io import BytesIO
        im = Image.new("RGB", (256, 192), "black")
        # White left half and top half: catches horizontal bank order
        # and interleaved HGR scanline layout.
        im.paste("white", (0, 0, 128, 96))
        buf = BytesIO()
        im.save(buf, format="PNG")
        result = server.render_dhgr(buf.getvalue())
        self.assertEqual(len(result), 16384)
        self.assertTrue(all(x < 128 for x in result))
        main, aux = result[:8192], result[8192:]
        for y in (0, 1, 7, 8, 63, 64, 95, 96, 127, 128, 191):
            row = ((y & 7) << 10) + ((y & 56) << 4) + (y >> 6) * 40
            expected = 127 if y < 96 else 0
            self.assertEqual(main[row], expected)
            self.assertEqual(aux[row], expected)
            self.assertEqual(main[row + 39], 0)
            self.assertEqual(aux[row + 39], 0)
        self.assertEqual(main[120:128], bytes(8))
        self.assertEqual(aux[120:128], bytes(8))

    def test_bitmap_format(self):
        from PIL import Image
        from io import BytesIO
        original = Image.new("RGB", (7, 5))
        for y in range(5):
            for x in range(7):
                original.putpixel((x, y), ((x % 4) * 80, (y % 3) * 80, 100))
        buf = BytesIO()
        original.save(buf, format="PNG")
        for depth in (4, 8):
            bmp = server.render_bitmap(buf.getvalue(), 7, 5, depth)
            self.assertEqual(bmp[:2], b"BM")
            self.assertEqual(struct.unpack_from("<I", bmp, 2)[0], len(bmp))
            self.assertEqual(struct.unpack_from("<H", bmp, 28)[0], depth)
            self.assertEqual(struct.unpack_from("<I", bmp, 30)[0], 0)
            with Image.open(BytesIO(bmp)) as image:
                self.assertEqual(image.size, (7, 5))
                self.assertEqual(image.convert("RGB").tobytes(), original.tobytes())
            request = f"WIKI/1\tBITMAP\tASCII\tBMP{depth}\t11\t9\tI/test.png\n"
            with socket.create_connection(self.srv.server_address) as sock:
                sock.sendall(request.encode())
                with sock.makefile("rb") as f:
                    header = f.readline()
                    self.assertTrue(header.startswith(b"OK "))
                    binary = f.read(int(header.split()[1]))
            with Image.open(BytesIO(binary)) as image:
                self.assertEqual(image.size, (11, 6))
        for size in ("0\t240", "1025\t240", "320\t769"):
            with self.assertRaises(server.RequestError):
                server.process(Fixture(), f"WIKI/1\tBITMAP\tASCII\tBMP8\t{size}\tI/test.png\n".encode())

    def test_external_viewer(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            viewer = Path(folder) / "test viewer"
            viewer.write_text('#!/bin/sh\ncp "$1" "$CAPTURE"\nprintf "%s" "$1" > "$PATH_CAPTURE"\n'
                              'i=0\nwhile [ ! -e "$RELEASE" ] && [ "$i" -lt 30 ]; do sleep 1; i=$((i+1)); done\n')
            viewer.chmod(0o700)
            capture = Path(folder) / "capture.bmp"
            path_capture = Path(folder) / "path"
            release = Path(folder) / "release"
            env = dict(self.env, TERM="xterm", CAPTURE=str(capture), PATH_CAPTURE=str(path_capture),
                       RELEASE=str(release),
                       WIKI_VIEWER=str(viewer), WIKI_IMAGE_SIZE="17x12", WIKI_IMAGE_DEPTH="4")
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 60, 0, 0))
            child = subprocess.Popen(["./wiki", "Navigation"], env=env,
                                     stdin=slave, stdout=slave, stderr=slave)
            def read_until(marker):
                data = bytearray()
                end = time.monotonic() + 5
                while time.monotonic() < end:
                    if select.select([master], [], [], 0.1)[0]:
                        data.extend(os.read(master, 65536))
                        if marker in data:
                            return bytes(data)
                self.fail("Timeout waiting for %r: %r" % (marker, data[-1000:]))
            try:
                read_until(b"2 links")
                os.write(master, b"2\r")
                data = read_until(b"Image viewer launched")
                self.assertIn(b"Some", data)
                end = time.monotonic() + 5
                while (not path_capture.exists() or not path_capture.stat().st_size) and time.monotonic() < end:
                    time.sleep(0.02)
                live_image = Path(path_capture.read_text())
                self.assertTrue(live_image.exists())
                with Image.open(capture) as image:
                    self.assertEqual(image.width, 17)
                    self.assertIn(image.height, (8, 9))
                    self.assertEqual(image.convert("RGB").getpixel((0, 0)), (255, 0, 0))
                self.assertEqual(struct.unpack_from("<H", capture.read_bytes(), 28)[0], 4)
                # Pager can still navigate while the viewer holds the BMP.
                os.write(master, b"t")
                read_until(b"Contents")
                os.write(master, b"q")
                self.assertEqual(child.wait(timeout=5), 0)
                self.assertTrue(live_image.exists())
                release.touch()
                end = time.monotonic() + 5
                while live_image.parent.exists() and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertFalse(live_image.exists())
                self.assertFalse(live_image.parent.exists())
            finally:
                release.touch()
                if child.poll() is None:
                    child.kill()
                    child.wait()
                os.close(master)
                os.close(slave)

    def test_native_pager_sections_notes_images(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 60, 0, 0))
        child = subprocess.Popen(["./wiki", "Navigation"], env=dict(self.env, TERM="xterm"),
                                 stdin=slave, stdout=slave, stderr=slave)
        def read_until(marker):
            data = bytearray()
            end = time.monotonic() + 5
            while time.monotonic() < end:
                if select.select([master], [], [], 0.1)[0]:
                    data.extend(os.read(master, 65536))
                    if marker in data:
                        return bytes(data)
            self.fail("Timeout waiting for %r: %r" % (marker, data[-1000:]))
        try:
            read_until(b"2 links")
            os.write(master, b"t")
            data = read_until(b"Contents")
            self.assertIn(b"History", data)
            os.write(master, b"1\r")
            read_until(b"Earlier events.")
            os.write(master, b"b")
            read_until(b"Some")
            os.write(master, b"1\r")
            read_until(b"A source.")
            os.write(master, b"b")
            read_until(b"Some")
            os.write(master, b"2\r")
            read_until(b"Image (b: return)")
            os.write(master, b"b")
            read_until(b"Some")
            os.write(master, b"q")
            self.assertEqual(child.wait(timeout=5), 0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            os.close(master)
            os.close(slave)

    def test_native_pager_follow_back_search(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 60, 0, 0))
        before = termios.tcgetattr(slave)
        env = dict(self.env, TERM="xterm", WIKI_THEME="classic")
        env.pop("NO_COLOR", None)
        child = subprocess.Popen(["./wiki", "Toronto"], env=env, stdin=slave,
                                 stdout=slave, stderr=slave)
        def read_until(marker):
            data = bytearray()
            end = time.monotonic() + 5
            while time.monotonic() < end:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    data.extend(os.read(master, 65536))
                    if marker in data:
                        return bytes(data)
            self.fail("Timed out waiting for %r; screen %r" % (marker, data[-1200:]))
        try:
            first = read_until(b"1 links")
            self.assertIn(b"[L1]", first)
            self.assertIn(b"Toronto", first)
            os.write(master, b"\x06")   # Ctrl-F pages, not history
            read_until(b"\x1b[7m21/")
            os.write(master, b"\x02")   # Ctrl-B pages back
            read_until(b"\x1b[7m11/")
            os.write(master, b"l")
            data = read_until(b"Links 1/1")
            self.assertIn(b"City Hall", data)
            os.write(master, b"1\r")
            data = read_until(b"Municipal building")
            self.assertIn(b"City Hall", data)
            os.write(master, b"b")
            read_until(b"Toronto is a city")
            os.write(master, b"H")
            data = read_until(b"History 1/2")
            self.assertIn(b">1. Toronto", data)
            self.assertIn(b"2. City_Hall", data)
            os.write(master, b"2\r")
            read_until(b"Municipal building")
            os.write(master, b"\x1b[D")
            read_until(b"Toronto is a city")
            # A failed open must not discard our forward history.
            os.write(master, b"oMissing\r")
            read_until(b"Article not found")
            os.write(master, b"f")
            read_until(b"Municipal building")
            os.write(master, b"b")
            read_until(b"Toronto is a city")
            os.write(master, b"oOntario\r")
            read_until(b"Province of Canada")
            os.write(master, b"f")
            read_until(b"No forward article")
            os.write(master, b"H")
            data = read_until(b"History 2/2")
            self.assertIn(b">2. Ontario", data)
            self.assertNotIn(b"City_Hall", data)
            os.write(master, b"1\r")
            read_until(b"Toronto is a city")
            os.write(master, b"/Government\r")
            read_until(b"Government")
            # A live resize requests freshly wrapped article text.
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 10, 40, 0, 0))
            os.kill(child.pid, signal.SIGWINCH)
            read_until(b"\x1b[H\x1b[2J")
            os.write(master, b"q")
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertEqual(termios.tcgetattr(slave), before)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            os.close(slave)
            os.close(master)

    def test_native_mouse(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 60, 0, 0))
        before = termios.tcgetattr(slave)
        env = dict(self.env, TERM="xterm-256color", WIKI_THEME="classic",
                   LC_ALL="C.UTF-8", WIKI_MOUSE="1")
        env.pop("NO_COLOR", None)
        child = subprocess.Popen(["./wiki", "--utf8", "Toronto"], env=env,
                                 stdin=slave, stdout=slave, stderr=slave)
        def until(marker):
            data = bytearray()
            end = time.monotonic() + 5
            while time.monotonic() < end:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    data.extend(os.read(master, 65536))
                    if marker in data:
                        return bytes(data)
            self.fail("Timed out waiting for %r; screen %r" % (marker, data[-1200:]))
        def click(x, y):
            os.write(master, ("\x1b[<0;%d;%dM\x1b[<0;%d;%dm" % (x,y,x,y)).encode())
        try:
            first = until(b"1 links")
            self.assertIn(b"\x1b[?1000h", first)
            self.assertIn(b"\x1b[?1006h", first)
            # Derive the click coordinates from the precise renderer output.
            rendered = server.process(Fixture(), b"WIKI/1\tGET\tUTF8\tANSI-CLASSIC+LINKS\t60\t\tToronto\n")
            lines = [re.sub(r"\x1b\[[0-9;]*m", "", l)
                     for l in rendered.decode().splitlines()[3:]]
            row = next(i for i, line in enumerate(lines, 1) if "City Hall [L1]" in line)
            line = lines[row - 1]
            label_x = server.columns(line[:line.index("City Hall")]) + 1
            marker_x = server.columns(line[:line.index("[L1]")]) + 1
            # A wheel report moves three rows, and release does not follow anything.
            os.write(master, b"\x1b[<65;1;1M")
            until(b"\x1b[7m14/")
            os.write(master, b"\x1b[<64;1;1M")
            until(b"\x1b[7m11/")
            click(label_x, row)
            until(b"Municipal building")
            os.write(master, b"b")
            until(b"Toronto is a city")
            click(marker_x, row)
            until(b"Municipal building")
            os.write(master, b"b")
            until(b"Toronto is a city")
            # A click on a blank/non-link cell has no navigation effect.
            click(1, 1)
            os.write(master, b"H")
            history = until(b"History 1/2")
            self.assertIn(b">1. Toronto", history)
            click(4, 2)  # choose forward entry from clickable history
            until(b"Municipal building")
            os.write(master, b"b")
            until(b"Toronto is a city")
            os.write(master, b"l")
            until(b"Links 1/1")
            click(3, 1)
            until(b"Municipal building")
            os.write(master, b"q")
            exit_output = until(b"\x1b[?1000l")
            self.assertIn(b"\x1b[?1006l", exit_output)
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertEqual(termios.tcgetattr(slave), before)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            os.close(slave)
            os.close(master)

    def test_mouse_disabled_and_pipe(self):
        p = self.wiki("--mouse", "Toronto")
        self.assertEqual(p.returncode, 0)
        self.assertNotIn(b"\x1b", p.stdout)
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 60, 0, 0))
        env = dict(self.env, TERM="xterm", WIKI_MOUSE="1")
        child = subprocess.Popen(["./wiki", "--no-mouse", "Toronto"], env=env,
                                 stdin=slave, stdout=slave, stderr=slave)
        data = bytearray()
        try:
            end = time.monotonic() + 5
            while b"1 links" not in data and time.monotonic() < end:
                if select.select([master], [], [], 0.1)[0]:
                    data.extend(os.read(master, 65536))
            self.assertIn(b"1 links", data)
            self.assertNotIn(b"\x1b[?1000h", data)
            self.assertNotIn(b"\x1b[?1006h", data)
            os.write(master, b"q")
            self.assertEqual(child.wait(timeout=5), 0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            os.close(slave)
            os.close(master)

    def test_summary(self):
        p = self.wiki("-S", "Toronto")
        self.assertIn(b"City Hall", p.stdout)
        self.assertNotIn(b"Province", p.stdout)
        self.assertNotIn(b"Early history", p.stdout)

    def test_contents_and_section(self):
        p = self.wiki("-t", "Toronto")
        self.assertIn(b"History", p.stdout)
        self.assertIn(b"Settlement", p.stdout)
        self.assertNotIn(b"Early history", p.stdout)
        p = self.wiki("-e", "History", "Toronto")
        self.assertIn(b"More history", p.stdout)
        self.assertNotIn(b"Lake Ontario", p.stdout)

    def test_search(self):
        self.assertIn(b"City in Canada", self.wiki("-s", "city").stdout)
        self.assertIn(b"1. Toronto", self.wiki("-T", "Tor").stdout)
        self.assertIn(b"City Hall", self.wiki("-r").stdout)

    def test_error(self):
        p = self.wiki("nonexistent")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")
        self.assertIn(b"Article not found", p.stderr)

    def test_protocol(self):
        with socket.create_connection(self.srv.server_address) as s:
            s.sendall(b"malformed\n")
            self.assertTrue(s.recv(64).startswith(b"ERR "))
        self.assertEqual(self.wiki("foo\nbar").returncode, 2)

    def test_sanitization(self):
        self.assertEqual(server.clean("foo\x1b[31m\x07bar"), "foo[31mbar")


if __name__ == "__main__":
    unittest.main()
