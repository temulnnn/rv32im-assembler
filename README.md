# RV32IM 어셈블러 (시스템소프트웨어 과제)

텍스트 어셈블리 소스(`.s`)를 읽어 CPUlator `rv32-de10-lite` 에서 그대로 실행되는
raw 바이너리(`.bin`, 0x00010000 적재)와 리스팅(`.lst`)을 만드는 **2-pass 어셈블러**입니다.
Python 3 표준 라이브러리만 사용합니다 (외부 패키지 없음).

> **AI 사용 고지**: 이 어셈블러는 AI(Claude)를 사용하여 작성했습니다.
> 과제 규정에 따라 사용한 프롬프트와 검증 과정을 [`docs/AI_PROMPTS.md`](docs/AI_PROMPTS.md) 에 기록했고,
> 제공된 예제 4개 전부가 수정 없이 어셈블됩니다.

## 사용법

```bash
python3 rvasm.py examples/asm_example1.s -o build/asm_example1.bin --elf
#  -> build/asm_example1.bin  (text ‖ 16B 정렬 패딩 ‖ data, 0x00010000 에 로드)
#  -> build/asm_example1.lst  (주소 · 기계어 · 확장된 실제 명령 · 원본 소스 + 심볼 테이블)
#  -> build/asm_example1.elf  (--elf: 같은 바이트를 0x00010000 PT_LOAD 로 감싼 ELF, CPUlator 적재용)
```

오류가 하나라도 있으면 `.bin` 을 만들지 않고 `파일:줄: 오류: …` 를 출력하며 종료 코드 1 을 반환합니다.

## 폴더 구성

| 경로 | 내용 |
|---|---|
| `rvasm.py` | 어셈블러 본체 (단일 파일) |
| `verify_llvm.py` | 인코딩 교차 검증 스크립트 (LLVM `llvm-mc` 와 워드 단위 비교) |
| `examples/` | 교수님 제공 예제 4개 (수정 없음) |
| `build/` | 예제 4개의 `.bin` / `.lst` / `.elf` 결과물 |
| `tests/` | PDF 슬라이드 예제, 오류 검출 테스트, 분기 거리 초과 테스트 |
| `docs/DESIGN.md` | 어셈블러 동작 상세 (구조, 인코딩, 가상 명령 확장, 메모리 배치) |
| `docs/VERIFICATION.md` | 검증 과정 · 결과 · 발견한 오류와 수정 내역 |
| `docs/AI_PROMPTS.md` | 초기 생성 / 검증 프롬프트 |

## 구현 범위

- **CPU 명령 56개**: RV32I 40 (R 10, I-산술 9, 로드 5, jalr, S 3, B 6, lui/auipc, jal, ecall/ebreak/fence), M 8, Zicsr 6 + mret, wfi
- **가상 명령**: `li la mv nop not neg j jr jal(1-피연산자) call ret beqz bnez bgt ble bgtu bleu csrr csrw csrsi csrci`
  + 예제에서 쓰이는 `bltz bgtz csrs` 와 `bgez blez csrc csrwi seqz snez tail`
- **지시어 11개**: `.text .data .bss .globl/.global .equ .byte .half .word .ascii .asciz .space .align`
- **미리 정의된 심볼 5개**: `TEXT_START _data_start _bss_start _bss_end _stack_top(=0x00040000)`
- **상수 식**: 예제가 `li t0, (1 << IRQ_TIMER) | (1 << IRQ_KEY)`, `li t1, SCREEN_H * 512 / 4`,
  `addi a0, a0, -'a' + 10` 같은 식을 쓰므로 `+ - * / % << >> & | ^ ~ ( )` 와 문자 상수를 지원
- **오류 검출**: 미정의/중복 라벨, 즉시값·오프셋 범위 초과, 분기/jal 거리 초과·홀수 오프셋,
  잘못된 레지스터, 피연산자 개수, 알 수 없는 명령·지시어, `.bss` 안의 값 지시어, `.equ` 재정의

`jal label` 은 교수님 Slack 정정(PDF 11쪽 오류)에 따라 **`jal ra, label`** 로 변환합니다.

## 검증 요약 (자세한 내용은 docs/VERIFICATION.md)

| 검증 | 결과 |
|---|---|
| PDF 출력 형식 슬라이드의 리스팅 예시 11워드 | 모두 일치 |
| 예제 1–4 의 모든 명령(1,015개)을 LLVM `llvm-mc` 로 재어셈블하여 비교 | 불일치 0 |
| 예제 1–4 의 `.data` 바이트를 LLVM 결과와 비교 | 4/4 일치 |
| 오류 테스트(`tests/errors.s`) 10종 | 10개 모두 검출, `.bin` 미생성 |
| CPUlator 에서 실행 | 동영상 참고 |

## CPUlator 에서 실행하기

1. <https://cpulator.01xz.net/?sys=rv32-de10-lite> 접속
2. `File → Load ELF executable` 에서 `build/asm_exampleN.elf` 선택
   (ELF 안의 바이트는 `.bin` 과 완전히 같고, 0x00010000 에 적재되며 진입점도 0x00010000)
3. `Continue (F3)` 로 실행 → 장치 창(HEX, LEDR, JTAG UART 등)에서 동작 확인
4. `Disassembly` 창과 `build/asm_exampleN.lst` 를 한 줄씩 비교
