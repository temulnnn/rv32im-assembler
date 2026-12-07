# 검증 과정과 결과

## 1. 검증 계획

| 단계 | 방법 | 확인하는 것 |
|---|---|---|
| ① 슬라이드 예시 | PDF "출력 형식" 슬라이드의 리스팅을 `tests/pdf_listing.s` 로 옮겨 어셈블 | `li` 확장, `la` 의 PC 상대 계산, `j` 의 음수 오프셋, data 16바이트 정렬 |
| ② 명령 인코딩 교차 검증 | `verify_llvm.py`: rvasm 이 확장한 **실제 명령 텍스트**(숫자 오프셋)를 LLVM `llvm-mc`(공식 RISC-V 어셈블러)로 다시 어셈블해 워드 단위 비교 | 56개 명령 포맷의 비트 배치, 가상 명령 확장, 분기/점프 오프셋 |
| ③ 데이터 교차 검증 | 예제의 `.data` 영역을 `llvm-mc` 결과와 바이트 비교 | `.byte .half .word .ascii .asciz .align`, 이스케이프 |
| ④ 오류 검출 | `tests/errors.s`, `tests/far_branch.s` | 반드시 잡아야 하는 오류 목록 |
| ⑤ 실제 실행 | CPUlator rv32-de10-lite 에 `.elf`(=`.bin` 과 같은 바이트) 적재 후 실행 | 전체 동작 (동영상) |

## 2. 결과

### ① PDF 슬라이드 예시 — 일치

```
00010000  00040137     lui sp, 0x40                    _start: li     sp, _stack_top
00010004  00010113     addi sp, sp, 0
00010008  FF2002B7     lui t0, 0xFF200                 li    t0, LEDR
0001000C  00028293     addi t0, t0, 0
00010010  00000317     auipc t1, 0x0                   la    t1, count
00010014  02030313     addi t1, t1, 32
00010018  00032383     lw t2, 0(t1)                    loop:   lw    t2, 0(t1)
0001001C  00138393     addi t2, t2, 1                  addi t2, t2, 1
00010020  00732023     sw t2, 0(t1)                    sw    t2, 0(t1)
00010024  0072A023     sw t2, 0(t0)                    sw    t2, 0(t0)
00010028  FF1FF06F     jal x0, -16                     j     loop
00010030  00 00 00 00                                  count:  .word 0
```
슬라이드의 기계어 11개, `count = 0x00010030` 모두 같음.

### ② 명령 인코딩 — 불일치 0

```
$ python3 verify_llvm.py examples/*.s
examples/asm_example1.s: 170 명령, 불일치 0
examples/asm_example2.s: 166 명령, 불일치 0
examples/asm_example3.s: 200 명령, 불일치 0
examples/asm_example4.s: 479 명령, 불일치 0
```

### ③ 데이터 — 4/4 일치
| 예제 | .data 크기 | LLVM 과 비교 |
|---|---|---|
| 1 스톱워치 | 28 B | 일치 |
| 2 반응 속도 | 124 B | 일치 |
| 3 공 튀기기 | 84 B | 일치 |
| 4 명령 해석기 | 460 B | 일치 |

### 예제 어셈블 결과
| 예제 | .bin 크기 | .text | .data |
|---|---|---|---|
| asm_example1.s | 716 B | 0x00010000 (680 B) | 0x000102B0 |
| asm_example2.s | 796 B | 0x00010000 | 0x000102A0 |
| asm_example3.s | 884 B | 0x00010000 | 0x00010320 |
| asm_example4.s | 2380 B | 0x00010000 | 0x00010780 |

4개 예제 모두 **원본 그대로(수정 없이)** 어셈블됨.

### ④ 오류 검출 — 10/10

```
$ python3 rvasm.py tests/errors.s
errors.s:3: 오류: 정의되지 않은 심볼: 'nowhere'
errors.s:5: 오류: 중복 정의된 라벨: 'loop'
errors.s:6: 오류: 12비트 즉시값 범위 초과: 5000 (허용 -2048..2047)
errors.s:7: 오류: 12비트 즉시값 범위 초과: 4096 (허용 -2048..2047)
errors.s:8: 오류: 'add' 의 피연산자 개수가 잘못됨 (필요 3개, 받은 2개)
errors.s:9: 오류: 잘못된 레지스터: 'x32'
errors.s:10: 오류: 알 수 없는(지원하지 않는) 명령: 'fadd.s'
errors.s:11: 오류: 지원하지 않는 지시어: .section
errors.s:12: 오류: shamt 범위 초과: 32 (허용 0..31)
errors.s:14: 오류: .bss 에는 값을 넣는 지시어(.word)를 쓸 수 없음 (.space 만 허용)
오류 10개 — /tmp/x.bin 을(를) 만들지 않음

$ python3 rvasm.py tests/far_branch.s
far_branch.s:1: 오류: 분기 거리 범위 초과: 5004 (허용 -4096..4094)
```

### ⑤ CPUlator 실행
동영상 링크 참고 (예제 2개를 어셈블 → 적재 → 실행).

## 3. 진행 중 발견한 문제와 수정

| 문제 | 원인 / 판단 | 수정 |
|---|---|---|
| `jal label` 의 변환 | 과제 PDF 11쪽은 `jal a0, label` 로 되어 있지만 예제는 `jal FUNC` 후 `ret` 으로 복귀 → a0 에 저장하면 예제가 동작하지 않음. 교수님이 Slack 에서 PDF 오류라고 정정 | `jal label` → `jal ra, label` |
| 예제가 상수 식을 사용 | `(1 << IRQ_TIMER) \| (1 << IRQ_KEY)`, `SCREEN_H * 512 / 4`, `-'a' + 10` 등. 과제에서는 선택 사항이지만 AI 사용 시 예제 전체가 돌아야 함 | 재귀 하강 식 계산기 추가 |
| 예제가 표 밖의 가상 명령 사용 | `bltz`, `bgtz`, `csrs` | 확장 규칙 추가 (`blt rs,x0` / `blt x0,rs` / `csrrs x0,csr,rs`) |
| `li` 의 크기가 Pass 1/2 에서 달라질 위험 | `li` 값에 라벨이나 `_data_start` 처럼 레이아웃에 의존하는 심볼이 오면 Pass 1 에서는 값을 모름 | 레이아웃 무관 상수일 때만 1명령 판정, 그 외에는 항상 2명령. Pass 2 에서 크기 불일치 시 내부 오류 |
| 주석 처리 | `'#'` 같은 문자 상수나 문자열 안의 `#` 를 주석으로 잘라버릴 수 있음 | 따옴표·문자 상수를 인식하는 주석 제거 |
| 리스팅 가독성 | 가상 명령의 확장이 원본과 섞여 보기 어려움 | `주소 / 기계어 / 확장된 실제 명령 / 원본` 열로 분리 |
| CPUlator 적재 | raw `.bin` 을 0x00010000 에 올리기 위해 | `--elf` 옵션: 같은 바이트를 0x00010000 PT_LOAD 로 감싼 ELF 도 생성 (내용 동일함을 `llvm-objcopy -O binary` 로 확인) |
