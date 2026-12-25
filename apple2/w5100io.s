        .text
        .globl wiz_set_slot
        .globl wiz_get_mode
        .globl wiz_set_mode
        .globl wiz_seek
        .globl wiz_get_data
        .globl wiz_put_data
/* W5100 auto-increment data port must never see a dummy read.
 * Uthernet-II manual: use a page-crossing indexed access so the
 * phantom bus read is in $BFxx, not the $C0xx I/O page.
 *
 * X = slot*16+$88: $BFFC,X = $C0n4, $BFFD,X = $C0n5,
 * $BFFE,X = $C0n6, $BFFF,X = $C0n7 (n=slot+8).
 * llvm-mos ABI: uint8_t in A; uint16_t in A(low), X(high). */
wiz_set_slot:
        asl a
        asl a
        asl a
        asl a
        ora #$88
        sta wiz_index
        rts
wiz_get_mode:
        ldx wiz_index
        lda $bffc,x
        rts
wiz_set_mode:
        ldx wiz_index
        sta $bffc,x
        rts
wiz_seek:
        pha
        txa
        ldx wiz_index
        sta $bffd,x
        pla
        sta $bffe,x
        rts
wiz_get_data:
        ldx wiz_index
        lda $bfff,x
        rts
wiz_put_data:
        ldx wiz_index
        sta $bfff,x
        rts
        .data
wiz_index:
        .byte 0
