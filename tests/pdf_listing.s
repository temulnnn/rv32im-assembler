        .equ LEDR, 0xFF200000
        .globl _start
_start: li     sp, _stack_top
        li    t0, LEDR
        la    t1, count
loop:   lw    t2, 0(t1)
        addi t2, t2, 1
        sw    t2, 0(t1)
        sw    t2, 0(t0)
        j     loop
        .data
count:  .word 0
