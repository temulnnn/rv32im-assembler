# 어셈블러 동작 상세

## 1. 전체 흐름

```
prog.s ──▶ Pass 1 (주소 배정) ──▶ 레이아웃 결정 ──▶ Pass 2 (인코딩) ──▶ prog.bin / prog.lst (/ prog.elf)
```

### 줄 분해
- `#` 부터 줄 끝까지 주석. 단, `"…#…"` 문자열과 `'#'` 문자 상수 안의 `#` 은 주석이 아님 (`strip_comment`)
- 줄 앞의 `이름:` 은 라벨 (한 줄에 여러 개도 가능)
- 피연산자는 쉼표로 나누되, 괄호·문자열·문자 상수 안의 쉼표는 무시 (`split_operands`)
- 파일 맨 앞에 영역 지시어가 없으면 `.text` 로 시작

### Pass 1 — 주소 배정
- `.text / .data / .bss` 가 각자 위치 카운터를 가짐. 같은 영역이 여러 번 나오면 이어 붙임
- 라벨 → (영역, 영역 내 오프셋) 기록. 중복이면 오류
- `.equ NAME, 식` → 식 문자열을 저장 (재정의 불가). 값은 필요할 때 계산 (앞뒤 순서 무관, 순환 참조 검출)
- 명령 크기: 기본 4바이트, `la` 는 항상 8바이트
- `li` 크기: 식이 **레이아웃과 무관한 상수**(숫자·`.equ`·`_stack_top`)로 계산되고 −2048..2047 이면 4바이트,
  그 외(큰 값, 또는 라벨·`_data_start` 등 레이아웃에 의존하는 값)는 항상 8바이트(`lui+addi`) — Pass 1 과 Pass 2 의 크기가 반드시 같도록
- 지시어 크기: `.byte` n, `.half` 2n, `.word` 4n, `.ascii` 길이, `.asciz` 길이+1, `.space n`, `.align k` → `(2^k − pc % 2^k) % 2^k`
- 명령이 4의 배수가 아닌 주소에 오면 오류 (`.align 2` 필요)

### 레이아웃 결정 (고정)
```
.text  = 0x00010000
.data  = align16(.text 끝)        = _data_start
.bss   = align16(.data 끝)        = _bss_start,  _bss_end = .bss 끝
_stack_top = 0x00040000,  TEXT_START = 0x00010000
```

### Pass 2 — 인코딩
- 라벨 주소 = 영역 시작 주소 + 오프셋
- 각 명령을 32비트로 인코딩 (가상 명령은 실제 명령으로 확장)
- 인코딩된 워드 수 × 4 가 Pass 1 의 크기와 다르면 내부 오류로 처리 (주소 어긋남 방지)
- 오류가 난 명령도 크기만큼 0 을 채워 이후 주소가 밀리지 않게 하고, 모든 오류를 한 번에 보고

### 출력
- `.bin` = text 바이트 ‖ 0 패딩(data 시작까지) ‖ data 바이트. `.bss` 는 포함하지 않음. data 가 없으면 text 만
- `.lst` = `주소  기계어  확장된 실제 명령  원본 소스` + 심볼 테이블 (이름, 주소, T/D/B, G=globl, `=` .equ)
- `.elf` (`--elf`) = `.bin` 과 같은 바이트를 0x00010000 PT_LOAD 세그먼트 하나로 감싼 ELF32 (진입점 0x00010000).
  CPUlator 의 `Load ELF executable` 로 바로 올리기 위한 것

## 2. 상수 식 계산기

예제들이 식을 사용하므로 (예: `li t0, (1 << IRQ_TIMER) | (1 << IRQ_KEY)`, `li t1, SCREEN_H * 512 / 4`,
`addi a0, a0, -'a' + 10`) 작은 재귀 하강 파서를 넣었다.

- 피연산자: 10진수, `0x` 16진수, `0b` 2진수, `'A'` / `'\n'` 문자 상수, `.equ` 이름, 라벨, 미리 정의된 심볼
- 우선순위(낮음→높음): `|` → `^` → `&` → `<< >>` → `+ -` → `* / %` → 단항 `- + ~`, 괄호
- `/` 와 `%` 는 C 와 같이 0 방향 절사

## 3. 인코딩 (6개 포맷)

| 포맷 | 비트 배치 |
|---|---|
| R | `funct7[31:25] rs2[24:20] rs1[19:15] funct3[14:12] rd[11:7] opcode[6:0]` |
| I | `imm[11:0]→31:20` |
| S | `imm[11:5]→31:25, imm[4:0]→11:7` |
| B | `imm[12]→31, imm[10:5]→30:25, imm[4:1]→11:8, imm[11]→7` (offset = 라벨 − 현재 PC, 짝수, ±4 KiB) |
| U | `imm[31:12]→31:12` |
| J | `imm[20]→31, imm[10:1]→30:21, imm[11]→20, imm[19:12]→19:12` (±1 MiB, 짝수) |

offset 을 먼저 정수로 구한 뒤 범위·짝수 검사 → 마스크와 시프트로 각 조각을 뽑아 배치한다 (`enc_b`, `enc_j`).
shift 즉시값(`slli/srli/srai`)은 0..31 검사 후 `srai` 만 imm[11:5]=0100000.
CSR 명령은 imm[11:0] 자리에 CSR 번호, rs1 자리에 레지스터 또는 5비트 상수. CSR 이름 9개는 번호로 바꾸고 그 외는 숫자를 받는다.
고정 인코딩: `ecall 00000073, ebreak 00100073, fence 0FF0000F, mret 30200073, wfi 10500073`.

## 4. 가상 명령 확장

| 가상 명령 | 확장 |
|---|---|
| `li rd, imm` | −2048..2047 → `addi rd, x0, imm`; 그 외 → `lui rd, hi; addi rd, rd, lo` (lo 가 0 이어도 2명령) |
| `la rd, sym` | `auipc rd, hi; addi rd, rd, lo` (delta = sym − auipc 의 PC) |
| hi / lo | `hi = (v + 0x800) >> 12`, `lo = v − (hi << 12)` (lo 가 음수가 되는 경우 hi 에 1 이 더해지는 보정 포함) |
| `mv / not / neg` | `addi rd, rs, 0` / `xori rd, rs, -1` / `sub rd, x0, rs` |
| `nop` | `addi x0, x0, 0` |
| `j L / jr rs` | `jal x0, L` / `jalr x0, 0(rs)` |
| `jal L` | `jal ra, L` (교수님 정정 반영) |
| `call L / ret` | `jal ra, L` / `jalr x0, 0(ra)` |
| `beqz bnez bltz bgez` | `beq/bne/blt/bge rs, x0, L` |
| `blez bgtz` | `bge x0, rs, L` / `blt x0, rs, L` |
| `bgt ble bgtu bleu a, b, L` | `blt bge bltu bgeu b, a, L` (피연산자 교환) |
| `csrr rd, csr` | `csrrs rd, csr, x0` |
| `csrw / csrs / csrc csr, rs` | `csrrw / csrrs / csrrc x0, csr, rs` |
| `csrwi / csrsi / csrci csr, u` | `csrrwi / csrrsi / csrrci x0, csr, u` |
| `seqz / snez` | `sltiu rd, rs, 1` / `sltu rd, x0, rs` |

## 5. 지시어

| 지시어 | 처리 |
|---|---|
| `.text .data .bss` | 현재 영역 변경 |
| `.globl / .global` | 심볼 테이블에 G 표시 (링커가 없으므로 효과 없음) |
| `.equ NAME, 식` | 상수 정의, 재정의 시 오류 |
| `.byte .half .word` | 리틀엔디안 기록, 범위 검사 (`.byte` −128..255, `.half` −32768..65535), 정렬 안 된 `.half/.word` 는 경고. `.word` 에 라벨 가능(점프 테이블) |
| `.ascii .asciz` | `\n \t \r \0 \\ \" \' \b \xHH` 이스케이프, `.asciz` 는 끝에 0 |
| `.space n` | n 바이트 0 (`.bss` 에서는 크기만 예약) |
| `.align k` | 2^k 경계로 0 채움 |

`.bss` 안에서는 `.space` 와 `.align` 만 허용하고, 값을 넣는 지시어나 명령이 오면 오류.
