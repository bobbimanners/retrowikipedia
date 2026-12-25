/* Standalone ProDOS SYS: preserve the SDK stack and $2000 entry.
 * Low shadow uses $0800-$1DFF; uninitialized scratch uses $1E00-$1FFF.
 * Main DHGR page 2 is $4000-$5FFF, upper shadow $6000-$69FF. */
MEMORY {
    shadowram (rw) : ORIGIN = 0x0800, LENGTH = 0x1600
    scratchram (rw) : ORIGIN = 0x1e00, LENGTH = 0x0200
}
SECTIONS {
    .shadowlow 0x0800 (NOLOAD) : {
        KEEP(*(.shadowlow))
    } > shadowram
    .lowscratch 0x1e00 (NOLOAD) : {
        KEEP(*(.lowscratch))
    } > scratchram
    .dhgr 0x4000 (NOLOAD) : {
        KEEP(*(.dhgr))
    } > c_writeable
    .hightext 0x6a00 : {
        *(.hightext .hightext.*)
    } > c_readonly
} INSERT AFTER .bss;
ASSERT(ADDR(.shadowlow) == 0x0800, "low shadow must start at $0800")
ASSERT(SIZEOF(.shadowlow) == 0x1600, "low shadow must occupy 5.5 KiB")
ASSERT(ADDR(.lowscratch) == 0x1e00, "scratch must start at $1E00")
ASSERT(SIZEOF(.lowscratch) <= 0x200, "scratch exceeds 512 bytes")
ASSERT(ADDR(.dhgr) == 0x4000, "DHGR must start at $4000")
ASSERT(SIZEOF(.dhgr) == 0x2a00, "DHGR and upper shadow must occupy 10.5 KiB")
ASSERT(ADDR(.hightext) == 0x6a00, "upper code must follow graphics")
ASSERT(ADDR(.bss) + SIZEOF(.bss) <= 0x4000, "low BSS overlaps DHGR")
