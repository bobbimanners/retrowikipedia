CC = cc
CFLAGS = -O2 -Wall -W -std=c89 -pedantic
PREFIX = /usr/local
PYTHON = python3

all: wiki

wiki: wiki.c
	$(CC) $(CFLAGS) -o wiki wiki.c $(LDFLAGS)

test: wiki
	$(PYTHON) -m unittest discover -s tests -v

install: wiki
	mkdir -p "$(DESTDIR)$(PREFIX)/bin"
	cp wiki "$(DESTDIR)$(PREFIX)/bin/wiki"
	chmod 755 "$(DESTDIR)$(PREFIX)/bin/wiki"

clean:
	rm -f wiki
	rm -rf __pycache__ tests/__pycache__

.PHONY: all test install clean
