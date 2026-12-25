        .text
        .globl copy_aux
        .globl __rc2
        .globl __rc3
        .globl __rc4
        .globl __rc5
/* Copy split shadow $0800-$1DFF, $6000-$69FF to $4000-$5FFF in aux.
 * 80STORE OFF,
 * RAMRD MAIN, ALTZP MAIN. No C code, stack in main, interrupts masked while
 * RAMWRT=AUX. RC2..RC5 are caller-saved under the LLVM-MOS C ABI. */
copy_aux:
        lda #$00
        sta __rc2
        lda #$08
        sta __rc3
        lda #$00
        sta __rc4
        lda #$40
        sta __rc5
        ldx #$16
        ldy #$00
        php
        sei
        sta $c005
1:
        lda (__rc2),y
        sta (__rc4),y
        iny
        bne 1b
        inc __rc3
        inc __rc5
        dex
        bne 1b
        lda __rc5
        cmp #$60
        beq 2f
        lda #$60
        sta __rc3
        ldx #$0a
        bne 1b
2:
        sta $c004
        plp
        rts

        .globl copy_text_aux
        .globl auxaddr
        .globl auxtext
/* Write only the 40 visible bytes of an 80-column text row in AUX.
 * No screen holes, no banked stack/code references. RAMRD stays MAIN. */
copy_text_aux:
        lda auxaddr
        sta __rc2
        lda auxaddr+1
        sta __rc3
        ldy #0
        php
        sei
        sta $c005
3:
        lda auxtext,y
        sta (__rc2),y
        iny
        cpy #40
        bne 3b
        sta $c004
        plp
        rts
