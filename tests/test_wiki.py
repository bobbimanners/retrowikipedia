import os
import socket
import subprocess
import threading
import unittest

import server

ARTICLE = """<!doctype html><html><head><title>Test</title></head>
<body><main><h1>Toronto</h1><table class="infobox">
<tr><th>Province</th><td>Ontario</td></tr></table>
<p>Toronto is a city — café, 2°C. <b>City Hall</b>
is downtown.<br>Next line.</p>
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
        if query.lower() != "toronto" and mode != "RANDOM":
            raise server.RequestError("Article not found")
        return "Toronto", ARTICLE

    def search(self, query, titles):
        return [("Toronto", "Toronto", "" if titles else "City in Canada")]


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
        self.assertEqual(p.stdout.count(b"Toronto\n"), 1)
        self.assertIn(b"  * Nested", p.stdout)

    def test_utf8_color_width(self):
        p = self.wiki("--utf8", "--color", "-w", "22", "Toronto")
        self.assertEqual(p.returncode, 0)
        self.assertIn("café".encode(), p.stdout)
        self.assertIn(b"\x1b[1m", p.stdout)
        import re
        plain = re.sub(rb"\x1b\[[0-9;]*m", b"", p.stdout).decode()
        self.assertTrue(all(server.columns(x) <= 22 for x in plain.splitlines()))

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
