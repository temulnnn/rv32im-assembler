# 오류 검출 테스트: 모든 줄이 오류여야 함
        .text
_start: j       nowhere              # 미정의 라벨
loop:   nop
loop:   nop                          # 중복 라벨
        addi    t0, t0, 5000         # 즉시값 범위 초과
        lw      t0, 4096(sp)         # 오프셋 범위 초과
        add     t0, t1               # 피연산자 개수
        lw      x32, 0(sp)           # 잘못된 레지스터
        fadd.s  f0, f1, f2           # 지원하지 않는 명령
        .section .rodata             # 지원하지 않는 지시어
        slli    t0, t0, 32           # shamt 범위
        .bss
        .word   1                    # .bss 에 값
