        .text
        .globl config_read
        .globl config_stage
/* The SDK or system launcher may mark all program pages protected.
 * Release only the two reserved 1K graphics-buffer ranges during
 * MLI I/O. Preserve their original bitmap bytes on the HW stack.
 * BF60 high nibble covers $4000-$43FF; BF64 covers $6000-$63FF. */
config_read:
        lda $bf60
        pha
        and #$0f
        sta $bf60
        lda $bf64
        pha
        and #$0f
        sta $bf64
        lda #$c8
        sta config_stage
        jsr $bf00
        .byte $c8
        .word cfg_open
        bcs cfg_done
        lda cfg_open+5
        sta cfg_read+1
        sta cfg_close+1
        lda #$ca
        sta config_stage
        jsr $bf00
        .byte $ca
        .word cfg_read
        bcc cfg_ok
        cmp #$4c
        bne cfg_save
cfg_ok:
        lda #0
cfg_save:
        pha
        jsr $bf00
        .byte $cc
        .word cfg_close
        bcc cfg_closed
        tax
        pla
        bne cfg_done
        lda #$cc
        sta config_stage
        txa
        jmp cfg_done
cfg_closed:
        pla
cfg_done:
        tax
        pla
        sta $bf64
        pla
        sta $bf60
        txa
        rts
        .data
config_stage:
        .byte 0
cfg_name:
        .byte 13
        .ascii "RETROWIKI.CFG"
cfg_open:
        .byte 3
        .word cfg_name
        .word $4000
        .byte 0
cfg_read:
        .byte 4,0
        .word $6000
        .word 1024
        .word 0
cfg_close:
        .byte 1,0
