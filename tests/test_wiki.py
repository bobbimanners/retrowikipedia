import os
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
<figure><img src="test.png"><figcaption>A caption.</figcaption></figure>
<table><tr><td>A</td><td>B</td></tr></table>
<div class="navbox">IGNORE ME</div><script>BAD</script>
</main></body></html>"""


class Fixture:
    def article(self, query, mode):
        if query == "Ontario":
            return "Ontario", "<h1>Ontario</h1><p>Province of Canada.</p>", "Ontario"
        if query == "City_Hall":
            return "City Hall", "<h1>City Hall</h1><p>Municipal building. <a href='./Toronto'>Toronto</a>.</p>", "City_Hall"
        if query.lower() != "toronto" and mode != "RANDOM":
            raise server.RequestError("Article not found")
        return "Toronto", ARTICLE, "Toronto"

    def search(self, query, titles):
        return [("Toronto", "Toronto", "" if titles else "City in Canada")]


class LibzimCompatibility(unittest.TestCase):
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
            os.write(master, b"l")
            data = read_until(b"Links 1/1")
            self.assertIn(b"City Hall", data)
            os.write(master, b"1\r")
            data = read_until(b"Municipal building")
            self.assertIn(b"City Hall", data)
            os.write(master, b"B")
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
            os.write(master, b"\x1b[C")
            read_until(b"Municipal building")
            os.write(master, b"B")
            read_until(b"Toronto is a city")
            os.write(master, b"oOntario\r")
            read_until(b"Province of Canada")
            os.write(master, b"F")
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
