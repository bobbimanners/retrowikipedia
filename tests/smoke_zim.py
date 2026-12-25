#!/usr/bin/env python3
"""Check real libzim access and the same request path used by the TCP server."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server import ZimBackend, process

p = argparse.ArgumentParser()
p.add_argument("zim")
p.add_argument("--article", default="Toronto")
p.add_argument("--query", default="Toronto")
args = p.parse_args()
backend = ZimBackend(args.zim)
print("Article count:", backend.archive.article_count)
for mode, query in (("GET", args.article), ("SUMMARY", args.article),
                    ("CONTENTS", args.article), ("TITLES", args.query),
                    ("SEARCH", args.query)):
    if mode == "SEARCH" and not backend.archive.has_fulltext_index:
        print("SEARCH: skipped (no index)")
        continue
    print("\n", mode, sep="")
    data = process(backend, ("WIKI/1\t%s\tUTF8\tPLAIN\t80\t\t%s\n"
                             % (mode, query)).encode())
    print(data.decode()[:750])
    assert data.strip()
print("\nReal archive smoke test passed.")
