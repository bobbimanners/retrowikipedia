MOS_CC ?= mos-apple2-clang
HOSTCC ?= cc
CFLAGS = -Oz -flto -Wall -Wextra
LDFLAGS = -Wl,-Map,retrowiki.map,-T,dhgr.ld
SRC = retrowiki.c w5100.c config.c auxcopy.s configio.s w5100io.s

.PHONY: all clean test
all: WIKI.SYSTEM\#FF2000 RETROWIKI.CFG\#040000

WIKI.SYSTEM: $(SRC) config.h w5100.h dhgr.ld
	$(MOS_CC) $(CFLAGS) $(LDFLAGS) -o $@ $(SRC)
	@echo 'Check retrowiki.map: screens $$4000, shadow_low $$0800, no stack overlap.'

WIKI.SYSTEM\#FF2000: WIKI.SYSTEM
	cp WIKI.SYSTEM 'WIKI.SYSTEM#FF2000'

RETROWIKI.CFG\#040000: RETROWIKI.CFG
	cp RETROWIKI.CFG 'RETROWIKI.CFG#040000'

clienttest: clienttest.c retrowiki.c config.c config.h w5100.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -o $@ clienttest.c config.c
nettest: nettest.c w5100.c config.c config.h w5100.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -DNET_TEST -o $@ nettest.c w5100.c config.c
test: clienttest nettest
	./clienttest
	./nettest

clean:
	rm -f WIKI.SYSTEM WIKI.SYSTEM.elf 'WIKI.SYSTEM#FF2000' retrowiki.map clienttest nettest
