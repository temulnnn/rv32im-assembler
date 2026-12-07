#!/usr/bin/env python3
"""
rvasm.py - 최소 기능 RV32IM (+Zicsr) 2-pass 어셈블러

사용법:
    python3 rvasm.py prog.s            -> prog.bin, prog.lst 생성
    python3 rvasm.py prog.s -o out.bin -> out.bin, out.lst 생성
    python3 rvasm.py prog.s --elf      -> 추가로 prog.elf (CPUlator 에서 Load ELF 로 적재)

출력:
    .bin : .text ‖ (16바이트 정렬 패딩) ‖ .data   (0x00010000 에 로드)
    .lst : 주소 · 기계어 · 원본 소스 + 심볼 테이블

메모리 배치 (고정):
    .text  = 0x00010000 부터
    .data  = text 끝을 16바이트로 올린 주소
    .bss   = data 끝을 16바이트로 올린 주소 (파일에는 기록하지 않음)
미리 정의된 심볼: TEXT_START, _data_start, _bss_start, _bss_end, _stack_top
"""

import sys
import os
import re

TEXT_START = 0x00010000
STACK_TOP = 0x00040000


class AsmError(Exception):
    pass


# ---------------------------------------------------------------------------
# 레지스터 / CSR
# ---------------------------------------------------------------------------
ABI_NAMES = ["zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
             "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
             "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
             "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6"]
REGS = {name: i for i, name in enumerate(ABI_NAMES)}
REGS.update({f"x{i}": i for i in range(32)})
REGS["fp"] = 8

CSRS = {
    "mstatus": 0x300, "mie": 0x304, "mtvec": 0x305, "mscratch": 0x340,
    "mepc": 0x341, "mcause": 0x342, "mtval": 0x343, "mip": 0x344,
    "mhartid": 0xF14,
}


def parse_reg(tok):
    t = tok.strip()
    if t not in REGS:
        raise AsmError(f"잘못된 레지스터: '{tok}'")
    return REGS[t]


# ---------------------------------------------------------------------------
# 상수 식 계산기 (숫자, 'A' 문자, 심볼, + - * / % << >> & | ^ ~ 괄호)
# ---------------------------------------------------------------------------
ESCAPES = {"n": 10, "t": 9, "r": 13, "0": 0, "\\": 92, "'": 39, '"': 34,
           "b": 8, "a": 7, "f": 12, "v": 11, "e": 27}

TOKEN_RE = re.compile(r"""
    \s*(?:
      (?P<num>0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|[0-9][0-9_]*)
    | (?P<chr>'(?:\\x[0-9a-fA-F]{1,2}|\\.|[^\\'])')
    | (?P<id>[A-Za-z_.$][A-Za-z0-9_.$]*)
    | (?P<op><<|>>|[-+*/%&|^~()])
    )""", re.VERBOSE)


def char_value(lit):
    body = lit[1:-1]
    if body.startswith("\\x"):
        return int(body[2:], 16)
    if body.startswith("\\"):
        if body[1] not in ESCAPES:
            raise AsmError(f"알 수 없는 이스케이프: {lit}")
        return ESCAPES[body[1]]
    b = body.encode("utf-8")
    if len(b) != 1:
        raise AsmError(f"문자 상수는 1바이트여야 함: {lit}")
    return b[0]


def tokenize_expr(s):
    pos, out = 0, []
    s = s.rstrip()
    while pos < len(s):
        m = TOKEN_RE.match(s, pos)
        if not m or m.end() == pos:
            raise AsmError(f"식을 해석할 수 없음: '{s}'")
        pos = m.end()
        if m.group("num"):
            t = m.group("num").replace("_", "")
            if t[:2] in ("0x", "0X"):
                v = int(t[2:], 16)
            elif t[:2] in ("0b", "0B"):
                v = int(t[2:], 2)
            elif t[:2] in ("0o", "0O"):
                v = int(t[2:], 8)
            else:
                v = int(t, 10)
            out.append(("num", v))
        elif m.group("chr"):
            out.append(("num", char_value(m.group("chr"))))
        elif m.group("id"):
            out.append(("id", m.group("id")))
        else:
            out.append(("op", m.group("op")))
    return out


class ExprParser:
    """우선순위: | < ^ < & < (<< >>) < (+ -) < (* / %) < 단항(- + ~)"""
    BINARY = [["|"], ["^"], ["&"], ["<<", ">>"], ["+", "-"], ["*", "/", "%"]]

    def __init__(self, tokens, resolve):
        self.t, self.i, self.resolve = tokens, 0, resolve

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        v = self.level(0)
        if self.i != len(self.t):
            raise AsmError("식 끝에 불필요한 토큰이 있음")
        return v

    def level(self, n):
        if n == len(self.BINARY):
            return self.unary()
        v = self.level(n + 1)
        while True:
            kind, op = self.peek()
            if kind == "op" and op in self.BINARY[n]:
                self.take()
                r = self.level(n + 1)
                v = self.apply(op, v, r)
            else:
                return v

    @staticmethod
    def apply(op, a, b):
        if op == "+": return a + b
        if op == "-": return a - b
        if op == "*": return a * b
        if op in ("/", "%"):
            if b == 0:
                raise AsmError("0 으로 나눔")
            q = abs(a) // abs(b) * (1 if (a >= 0) == (b >= 0) else -1)
            return q if op == "/" else a - q * b
        if op == "<<": return a << b
        if op == ">>": return a >> b
        if op == "&": return a & b
        if op == "|": return a | b
        if op == "^": return a ^ b
        raise AsmError(f"알 수 없는 연산자 {op}")

    def unary(self):
        kind, val = self.take()
        if kind == "op" and val == "-":
            return -self.unary()
        if kind == "op" and val == "+":
            return self.unary()
        if kind == "op" and val == "~":
            return ~self.unary()
        if kind == "op" and val == "(":
            v = self.level(0)
            k2, v2 = self.take()
            if (k2, v2) != ("op", ")"):
                raise AsmError("괄호가 닫히지 않음")
            return v
        if kind == "num":
            return val
        if kind == "id":
            return self.resolve(val)
        raise AsmError("식이 비어 있거나 잘못됨")


def to_signed32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


# ---------------------------------------------------------------------------
# 소스 줄 분해
# ---------------------------------------------------------------------------
def strip_comment(line):
    """따옴표/문자 상수 안의 '#' 는 주석이 아니다."""
    out, i, n = [], 0, len(line)
    while i < n:
        c = line[i]
        if c == '"':
            j = i + 1
            while j < n and line[j] != '"':
                j += 2 if line[j] == "\\" else 1
            out.append(line[i:j + 1]); i = j + 1; continue
        if c == "'":
            m = re.match(r"'(?:\\x[0-9a-fA-F]{1,2}|\\.|[^\\'])'", line[i:])
            if m:
                out.append(m.group(0)); i += m.end(); continue
        if c == "#":
            break
        out.append(c); i += 1
    return "".join(out)


def split_operands(s):
    """쉼표로 분리 (따옴표·괄호·문자 상수 안의 쉼표는 무시)."""
    ops, cur, depth, i, n = [], [], 0, 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            j = i + 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            cur.append(s[i:j + 1]); i = j + 1; continue
        if c == "'":
            m = re.match(r"'(?:\\x[0-9a-fA-F]{1,2}|\\.|[^\\'])'", s[i:])
            if m:
                cur.append(m.group(0)); i += m.end(); continue
        if c == "(": depth += 1
        elif c == ")": depth -= 1
        if c == "," and depth == 0:
            ops.append("".join(cur).strip()); cur = []
        else:
            cur.append(c)
        i += 1
    last = "".join(cur).strip()
    if last or ops:
        ops.append(last)
    return ops


def parse_string(tok):
    tok = tok.strip()
    if len(tok) < 2 or tok[0] != '"' or tok[-1] != '"':
        raise AsmError(f"문자열이 필요함: {tok}")
    body, out, i = tok[1:-1], bytearray(), 0
    while i < len(body):
        c = body[i]
        if c == "\\":
            i += 1
            if i >= len(body):
                raise AsmError("문자열 끝의 잘못된 \\")
            e = body[i]
            if e == "x":
                m = re.match(r"[0-9a-fA-F]{1,2}", body[i + 1:])
                if not m:
                    raise AsmError("\\x 뒤에 16진수가 필요함")
                out.append(int(m.group(0), 16)); i += 1 + m.end(); continue
            if e not in ESCAPES:
                raise AsmError(f"알 수 없는 이스케이프 \\{e}")
            out.append(ESCAPES[e])
        else:
            out += c.encode("utf-8")
        i += 1
    return bytes(out)


LABEL_RE = re.compile(r"^\s*([A-Za-z_.$][A-Za-z0-9_.$]*)\s*:")
MEM_RE = re.compile(r"^(.*?)\(\s*([A-Za-z0-9]+)\s*\)\s*$")


# ---------------------------------------------------------------------------
# 인코더
# ---------------------------------------------------------------------------
R_TYPE = {  # name: (funct7, funct3)
    "add": (0x00, 0), "sub": (0x20, 0), "sll": (0x00, 1), "slt": (0x00, 2),
    "sltu": (0x00, 3), "xor": (0x00, 4), "srl": (0x00, 5), "sra": (0x20, 5),
    "or": (0x00, 6), "and": (0x00, 7),
    "mul": (0x01, 0), "mulh": (0x01, 1), "mulhsu": (0x01, 2), "mulhu": (0x01, 3),
    "div": (0x01, 4), "divu": (0x01, 5), "rem": (0x01, 6), "remu": (0x01, 7),
}
I_ARITH = {"addi": 0, "slti": 2, "sltiu": 3, "xori": 4, "ori": 6, "andi": 7}
I_SHIFT = {"slli": (0x00, 1), "srli": (0x00, 5), "srai": (0x20, 5)}
LOADS = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
STORES = {"sb": 0, "sh": 1, "sw": 2}
BRANCHES = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}
CSR_REG = {"csrrw": 1, "csrrs": 2, "csrrc": 3}
CSR_IMM = {"csrrwi": 5, "csrrsi": 6, "csrrci": 7}
FIXED = {"ecall": 0x00000073, "ebreak": 0x00100073, "fence": 0x0FF0000F,
         "mret": 0x30200073, "wfi": 0x10500073}

OP_R, OP_I, OP_LOAD, OP_STORE, OP_BRANCH = 0x33, 0x13, 0x03, 0x23, 0x63
OP_JAL, OP_JALR, OP_LUI, OP_AUIPC, OP_SYSTEM = 0x6F, 0x67, 0x37, 0x17, 0x73


def check_range(v, lo, hi, what):
    if not (lo <= v <= hi):
        raise AsmError(f"{what} 범위 초과: {v} (허용 {lo}..{hi})")


def enc_r(f7, rs2, rs1, f3, rd, op):
    return (f7 << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def enc_i(imm, rs1, f3, rd, op):
    check_range(imm, -2048, 2047, "12비트 즉시값")
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def enc_s(imm, rs2, rs1, f3, op):
    check_range(imm, -2048, 2047, "12비트 오프셋")
    imm &= 0xFFF
    return ((imm >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | ((imm & 0x1F) << 7) | op


def enc_b(off, rs2, rs1, f3):
    if off & 1:
        raise AsmError(f"분기 오프셋이 홀수: {off}")
    check_range(off, -4096, 4094, "분기 거리")
    o = off & 0x1FFF
    return (((o >> 12) & 1) << 31) | (((o >> 5) & 0x3F) << 25) | (rs2 << 20) | (rs1 << 15) | \
           (f3 << 12) | (((o >> 1) & 0xF) << 8) | (((o >> 11) & 1) << 7) | OP_BRANCH


def enc_u(imm20, rd, op):
    if -(1 << 19) <= imm20 < 0:
        imm20 &= 0xFFFFF
    check_range(imm20, 0, 0xFFFFF, "20비트 상위 즉시값")
    return (imm20 << 12) | (rd << 7) | op


def enc_j(off, rd):
    if off & 1:
        raise AsmError(f"jal 오프셋이 홀수: {off}")
    check_range(off, -(1 << 20), (1 << 20) - 2, "jal 거리")
    o = off & 0x1FFFFF
    return (((o >> 20) & 1) << 31) | (((o >> 1) & 0x3FF) << 21) | (((o >> 11) & 1) << 20) | \
           (((o >> 12) & 0xFF) << 12) | (rd << 7) | OP_JAL


def hi_lo(v):
    v = to_signed32(v)
    hi = ((v + 0x800) >> 12) & 0xFFFFF
    lo = v - (((v + 0x800) >> 12) << 12)
    lo = to_signed32(lo)
    if lo > 2047 or lo < -2048:  # 32비트 랩어라운드 보정
        lo = ((lo + 2048) & 0xFFF) - 2048
    return hi, lo


# ---------------------------------------------------------------------------
# 어셈블러 본체
# ---------------------------------------------------------------------------
class Assembler:
    SECTIONS = ("text", "data", "bss")

    def __init__(self, src_lines, filename="<input>"):
        self.lines = src_lines
        self.filename = filename
        self.errors = []
        self.warnings = []
        self.labels = {}      # name -> (section, offset)
        self.equs = {}        # name -> expression text
        self.equ_cache = {}
        self.globls = set()
        self.base = {}
        self.items = []       # pass 1 결과

    # ---- 오류 기록 ----
    def err(self, lineno, msg):
        self.errors.append(f"{self.filename}:{lineno}: 오류: {msg}")

    def warn(self, lineno, msg):
        self.warnings.append(f"{self.filename}:{lineno}: 경고: {msg}")

    # ---- 심볼 값 ----
    def predefined(self):
        return {"TEXT_START": TEXT_START, "_stack_top": STACK_TOP,
                "_data_start": self.base.get("data"),
                "_bss_start": self.base.get("bss"),
                "_bss_end": self.base.get("bss_end")}

    def eval(self, expr, allow_labels=True, stack=()):
        if expr is None or expr.strip() == "":
            raise AsmError("값이 필요함")

        def resolve(name):
            if name in self.equs:
                if name in stack:
                    raise AsmError(f".equ 순환 참조: {name}")
                if name not in self.equ_cache:
                    self.equ_cache[name] = self.eval(self.equs[name], allow_labels, stack + (name,))
                return self.equ_cache[name]
            pre = self.predefined()
            if name in pre:
                if name != "_stack_top" and name != "TEXT_START" and not allow_labels:
                    raise _NeedsLayout()
                if pre[name] is None:
                    raise _NeedsLayout()
                return pre[name]
            if name in self.labels:
                if not allow_labels:
                    raise _NeedsLayout()
                sec, off = self.labels[name]
                return self.base[sec] + off
            if not allow_labels:
                raise _NeedsLayout()
            raise AsmError(f"정의되지 않은 심볼: '{name}'")
        return ExprParser(tokenize_expr(expr), resolve).parse()

    def const_or_none(self, expr):
        """레이아웃과 무관하게 계산 가능한 값이면 반환, 아니면 None."""
        try:
            return self.eval(expr, allow_labels=False)
        except _NeedsLayout:
            return None
        except AsmError:
            return None  # 아직 정의 안 된 라벨일 수 있음 -> pass 2 에서 판단

    # ---- Pass 1 ----
    def instr_size(self, mn, ops):
        if mn == "la":
            return 8
        if mn == "li":
            if len(ops) != 2:
                return 4
            v = self.const_or_none(ops[1])
            if v is not None and -2048 <= v <= 2047:
                return 4
            return 8
        return 4

    def pass1(self):
        sec = "text"
        pc = {s: 0 for s in self.SECTIONS}
        for lineno, raw in enumerate(self.lines, 1):
            line = strip_comment(raw).rstrip()
            try:
                while True:
                    m = LABEL_RE.match(line)
                    if not m:
                        break
                    name = m.group(1)
                    if name in self.labels or name in self.equs or name in self.predefined():
                        raise AsmError(f"중복 정의된 라벨: '{name}'")
                    self.labels[name] = (sec, pc[sec])
                    self.items.append(("label", lineno, raw, sec, pc[sec], name))
                    line = line[m.end():]
                line = line.strip()
                if not line:
                    continue
                parts = line.split(None, 1)
                mn = parts[0].lower() if parts[0].startswith(".") else parts[0]
                rest = parts[1] if len(parts) > 1 else ""

                if mn.startswith("."):
                    d = mn.lower()
                    if d in (".text", ".data", ".bss"):
                        sec = d[1:]
                        continue
                    if d in (".globl", ".global"):
                        for s in split_operands(rest):
                            self.globls.add(s)
                        continue
                    if d in (".equ", ".set"):
                        ops = split_operands(rest)
                        if len(ops) != 2:
                            raise AsmError(".equ NAME, value 형식이어야 함")
                        name = ops[0]
                        if not re.fullmatch(r"[A-Za-z_.$][A-Za-z0-9_.$]*", name):
                            raise AsmError(f"잘못된 이름: {name}")
                        if name in self.equs or name in self.labels:
                            raise AsmError(f".equ 재정의 불가: '{name}'")
                        self.equs[name] = ops[1]
                        continue
                    size, payload = self.directive_size(d, rest, sec, pc[sec], lineno)
                    self.items.append(("dir", lineno, raw, sec, pc[sec], (d, rest)))
                    pc[sec] += size
                    continue

                # 명령
                if sec == "bss":
                    raise AsmError(".bss 영역에는 명령을 둘 수 없음")
                if pc[sec] % 4:
                    raise AsmError("명령 주소가 4의 배수가 아님 (.align 2 필요)")
                ops = split_operands(rest)
                size = self.instr_size(mn, ops)
                self.items.append(("ins", lineno, raw, sec, pc[sec], (mn, ops, size)))
                pc[sec] += size
            except AsmError as e:
                self.err(lineno, str(e))

        align16 = lambda x: (x + 15) & ~15
        self.size = dict(pc)
        self.base["text"] = TEXT_START
        self.base["data"] = align16(TEXT_START + pc["text"])
        self.base["bss"] = align16(self.base["data"] + pc["data"])
        self.base["bss_end"] = self.base["bss"] + pc["bss"]

    def directive_size(self, d, rest, sec, pc, lineno):
        ops = split_operands(rest)
        if sec == "bss" and d not in (".space", ".zero", ".align"):
            raise AsmError(f".bss 에는 값을 넣는 지시어({d})를 쓸 수 없음 (.space 만 허용)")
        if d == ".byte":
            return len(ops), None
        if d == ".half":
            if pc % 2:
                self.warn(lineno, ".half 가 2의 배수가 아닌 주소에 놓임")
            return 2 * len(ops), None
        if d == ".word":
            if pc % 4:
                self.warn(lineno, ".word 가 4의 배수가 아닌 주소에 놓임")
            return 4 * len(ops), None
        if d in (".ascii", ".asciz", ".string"):
            if d == ".string":
                raise AsmError("지원하지 않는 지시어: .string")
            n = sum(len(parse_string(o)) for o in ops)
            return n + (len(ops) if d == ".asciz" else 0), None
        if d in (".space", ".zero"):
            if d == ".zero":
                raise AsmError("지원하지 않는 지시어: .zero (.space 사용)")
            n = self.eval(ops[0], allow_labels=False)
            if n < 0:
                raise AsmError(".space 크기가 음수")
            return n, None
        if d == ".align":
            k = self.eval(ops[0], allow_labels=False)
            check_range(k, 0, 16, ".align 지수")
            a = 1 << k
            return (a - pc % a) % a, None
        raise AsmError(f"지원하지 않는 지시어: {d}")

    # ---- Pass 2 ----
    def pass2(self):
        out = {s: bytearray() for s in ("text", "data")}
        self.listing = []
        for kind, lineno, raw, sec, off, payload in self.items:
            addr = self.base[sec] + off
            try:
                if kind == "label":
                    continue
                if kind == "dir":
                    d, rest = payload
                    data = self.directive_bytes(d, rest, sec, off)
                    if sec != "bss":
                        out[sec] += data
                    self.list_bytes(addr, data, raw, sec == "bss")
                    continue
                mn, ops, size = payload
                words = self.encode(mn, ops, addr, size)
                if len(words) * 4 != size:
                    raise AsmError(f"내부 오류: 크기 불일치 ({mn})")
                for i, (w, txt) in enumerate(words):
                    out[sec] += w.to_bytes(4, "little")
                    self.listing.append((addr + 4 * i, f"{w:08X}",
                                         (raw.rstrip() if i == 0 else "") , txt))
            except AsmError as e:
                self.err(lineno, str(e))
                # 크기를 맞춰 이후 주소가 밀리지 않게 0 으로 채움
                if kind == "ins":
                    out[sec] += bytes(payload[2])
        self.out = out

    def list_bytes(self, addr, data, raw, is_bss):
        if is_bss or not data:
            self.listing.append((addr, "        ", raw.rstrip(), f"({len(data)} bytes)" if is_bss else ""))
            return
        for i in range(0, len(data), 4):
            chunk = data[i:i + 4]
            self.listing.append((addr + i, chunk.hex(" ").upper(), raw.rstrip() if i == 0 else "", ""))

    def directive_bytes(self, d, rest, sec, off):
        ops = split_operands(rest)
        if d == ".byte":
            b = bytearray()
            for o in ops:
                v = self.eval(o)
                check_range(v, -128, 255, ".byte 값")
                b.append(v & 0xFF)
            return bytes(b)
        if d == ".half":
            b = bytearray()
            for o in ops:
                v = self.eval(o)
                check_range(v, -32768, 65535, ".half 값")
                b += (v & 0xFFFF).to_bytes(2, "little")
            return bytes(b)
        if d == ".word":
            b = bytearray()
            for o in ops:
                v = self.eval(o)
                check_range(v, -(1 << 31), (1 << 32) - 1, ".word 값")
                b += (v & 0xFFFFFFFF).to_bytes(4, "little")
            return bytes(b)
        if d in (".ascii", ".asciz"):
            b = bytearray()
            for o in ops:
                b += parse_string(o)
                if d == ".asciz":
                    b.append(0)
            return bytes(b)
        if d == ".space":
            return bytes(self.eval(ops[0], allow_labels=False))
        if d == ".align":
            a = 1 << self.eval(ops[0], allow_labels=False)
            return bytes((a - off % a) % a)
        raise AsmError(f"지원하지 않는 지시어: {d}")

    # ---- 피연산자 도우미 ----
    def nops(self, ops, n, mn):
        if len(ops) != n or any(o == "" for o in ops):
            raise AsmError(f"'{mn}' 의 피연산자 개수가 잘못됨 (필요 {n}개, 받은 {len(ops)}개)")

    def imm(self, expr):
        return self.eval(expr)

    def mem(self, tok):
        m = MEM_RE.match(tok.strip())
        if not m:
            raise AsmError(f"메모리 피연산자는 imm(rs1) 형식이어야 함: '{tok}'")
        off = m.group(1).strip()
        return (self.imm(off) if off else 0), parse_reg(m.group(2))

    def csr(self, tok):
        t = tok.strip()
        if t in CSRS:
            return CSRS[t]
        v = self.eval(t)
        check_range(v, 0, 0xFFF, "CSR 번호")
        return v

    def target(self, expr, pc):
        return self.eval(expr) - pc

    # ---- 명령 인코딩 (가상 명령 확장 포함) ----
    def encode(self, mn, ops, pc, size):
        R = parse_reg
        W = []  # (word, 확장된 명령 텍스트)

        def emit(word, text):
            W.append((word & 0xFFFFFFFF, text))

        # --- 고정 인코딩 ---
        if mn in FIXED:
            if ops:
                raise AsmError(f"'{mn}' 은(는) 피연산자를 받지 않음")
            emit(FIXED[mn], mn); return W

        # --- 가상 명령 ---
        if mn == "nop":
            self.nops(ops, 0, mn) if ops else None
            emit(enc_i(0, 0, 0, 0, OP_I), "addi x0, x0, 0"); return W
        if mn == "li":
            self.nops(ops, 2, mn)
            rd, v = R(ops[0]), to_signed32(self.imm(ops[1]))
            raw_v = self.imm(ops[1])
            check_range(raw_v, -(1 << 31), (1 << 32) - 1, "li 값")
            if size == 4:
                emit(enc_i(v, 0, 0, rd, OP_I), f"addi {ops[0]}, x0, {v}")
            else:
                hi, lo = hi_lo(v)
                emit(enc_u(hi, rd, OP_LUI), f"lui {ops[0]}, 0x{hi:X}")
                emit(enc_i(lo, rd, 0, rd, OP_I), f"addi {ops[0]}, {ops[0]}, {lo}")
            return W
        if mn == "la":
            self.nops(ops, 2, mn)
            rd = R(ops[0])
            delta = to_signed32(self.imm(ops[1]) - pc)
            hi, lo = hi_lo(delta)
            emit(enc_u(hi, rd, OP_AUIPC), f"auipc {ops[0]}, 0x{hi:X}")
            emit(enc_i(lo, rd, 0, rd, OP_I), f"addi {ops[0]}, {ops[0]}, {lo}")
            return W
        if mn == "mv":
            self.nops(ops, 2, mn)
            emit(enc_i(0, R(ops[1]), 0, R(ops[0]), OP_I), f"addi {ops[0]}, {ops[1]}, 0"); return W
        if mn == "not":
            self.nops(ops, 2, mn)
            emit(enc_i(-1, R(ops[1]), 4, R(ops[0]), OP_I), f"xori {ops[0]}, {ops[1]}, -1"); return W
        if mn == "neg":
            self.nops(ops, 2, mn)
            emit(enc_r(0x20, R(ops[1]), 0, 0, R(ops[0]), OP_R), f"sub {ops[0]}, x0, {ops[1]}"); return W
        if mn == "seqz":
            self.nops(ops, 2, mn)
            emit(enc_i(1, R(ops[1]), 3, R(ops[0]), OP_I), f"sltiu {ops[0]}, {ops[1]}, 1"); return W
        if mn == "snez":
            self.nops(ops, 2, mn)
            emit(enc_r(0, R(ops[1]), 0, 3, R(ops[0]), OP_R), f"sltu {ops[0]}, x0, {ops[1]}"); return W
        if mn == "j":
            self.nops(ops, 1, mn)
            off = self.target(ops[0], pc)
            emit(enc_j(off, 0), f"jal x0, {off}"); return W
        if mn == "jal":
            if len(ops) == 1:  # jal label == jal ra, label (교수님 정정: PDF 11p)
                off = self.target(ops[0], pc)
                emit(enc_j(off, 1), f"jal ra, {off}"); return W
            self.nops(ops, 2, mn)
            off = self.target(ops[1], pc)
            emit(enc_j(off, R(ops[0])), f"jal {ops[0]}, {off}"); return W
        if mn == "call":
            self.nops(ops, 1, mn)
            off = self.target(ops[0], pc)
            emit(enc_j(off, 1), f"jal ra, {off}"); return W
        if mn == "tail":
            self.nops(ops, 1, mn)
            off = self.target(ops[0], pc)
            emit(enc_j(off, 0), f"jal x0, {off}"); return W
        if mn == "jr":
            self.nops(ops, 1, mn)
            emit(enc_i(0, R(ops[0]), 0, 0, OP_JALR), f"jalr x0, 0({ops[0]})"); return W
        if mn == "ret":
            if ops:
                raise AsmError("'ret' 은(는) 피연산자를 받지 않음")
            emit(enc_i(0, 1, 0, 0, OP_JALR), "jalr x0, 0(ra)"); return W
        if mn == "jalr":
            if len(ops) == 1 and "(" not in ops[0]:
                emit(enc_i(0, R(ops[0]), 0, 1, OP_JALR), f"jalr ra, 0({ops[0]})"); return W
            if len(ops) == 2:
                imm, rs1 = self.mem(ops[1])
                emit(enc_i(imm, rs1, 0, R(ops[0]), OP_JALR), f"jalr {ops[0]}, {imm}({ABI_NAMES[rs1]})"); return W
            self.nops(ops, 3, mn)
            imm = self.imm(ops[2])
            emit(enc_i(imm, R(ops[1]), 0, R(ops[0]), OP_JALR), f"jalr {ops[0]}, {imm}({ops[1]})"); return W

        zero_br = {"beqz": ("beq", False), "bnez": ("bne", False), "bltz": ("blt", False),
                   "bgez": ("bge", False), "blez": ("bge", True), "bgtz": ("blt", True)}
        if mn in zero_br:
            self.nops(ops, 2, mn)
            base, swap = zero_br[mn]
            rs = R(ops[0]); off = self.target(ops[1], pc)
            rs1, rs2 = (0, rs) if swap else (rs, 0)
            emit(enc_b(off, rs2, rs1, BRANCHES[base]),
                 f"{base} {ABI_NAMES[rs1]}, {ABI_NAMES[rs2]}, {off}"); return W
        swap_br = {"bgt": "blt", "ble": "bge", "bgtu": "bltu", "bleu": "bgeu"}
        if mn in swap_br:
            self.nops(ops, 3, mn)
            base = swap_br[mn]
            off = self.target(ops[2], pc)
            emit(enc_b(off, R(ops[0]), R(ops[1]), BRANCHES[base]),
                 f"{base} {ops[1]}, {ops[0]}, {off}"); return W

        if mn == "csrr":
            self.nops(ops, 2, mn)
            emit(enc_i_csr(self.csr(ops[1]), 0, 2, R(ops[0])), f"csrrs {ops[0]}, {ops[1]}, x0"); return W
        pseudo_csr = {"csrw": ("csrrw", 1), "csrs": ("csrrs", 2), "csrc": ("csrrc", 3)}
        if mn in pseudo_csr:
            self.nops(ops, 2, mn)
            name, f3 = pseudo_csr[mn]
            emit(enc_i_csr(self.csr(ops[0]), R(ops[1]), f3, 0), f"{name} x0, {ops[0]}, {ops[1]}"); return W
        pseudo_csri = {"csrwi": ("csrrwi", 5), "csrsi": ("csrrsi", 6), "csrci": ("csrrci", 7)}
        if mn in pseudo_csri:
            self.nops(ops, 2, mn)
            name, f3 = pseudo_csri[mn]
            u = self.imm(ops[1]); check_range(u, 0, 31, "5비트 CSR 상수")
            emit(enc_i_csr(self.csr(ops[0]), u, f3, 0), f"{name} x0, {ops[0]}, {u}"); return W

        # --- 실제 명령 ---
        if mn in R_TYPE:
            self.nops(ops, 3, mn)
            f7, f3 = R_TYPE[mn]
            emit(enc_r(f7, R(ops[2]), R(ops[1]), f3, R(ops[0]), OP_R), f"{mn} {', '.join(ops)}"); return W
        if mn in I_ARITH:
            self.nops(ops, 3, mn)
            v = self.imm(ops[2])
            emit(enc_i(v, R(ops[1]), I_ARITH[mn], R(ops[0]), OP_I), f"{mn} {ops[0]}, {ops[1]}, {v}"); return W
        if mn in I_SHIFT:
            self.nops(ops, 3, mn)
            f7, f3 = I_SHIFT[mn]
            sh = self.imm(ops[2]); check_range(sh, 0, 31, "shamt")
            emit(enc_r(f7, sh, R(ops[1]), f3, R(ops[0]), OP_I), f"{mn} {ops[0]}, {ops[1]}, {sh}"); return W
        if mn in LOADS:
            self.nops(ops, 2, mn)
            imm, rs1 = self.mem(ops[1])
            emit(enc_i(imm, rs1, LOADS[mn], R(ops[0]), OP_LOAD), f"{mn} {ops[0]}, {imm}({ABI_NAMES[rs1]})"); return W
        if mn in STORES:
            self.nops(ops, 2, mn)
            imm, rs1 = self.mem(ops[1])
            emit(enc_s(imm, R(ops[0]), rs1, STORES[mn], OP_STORE), f"{mn} {ops[0]}, {imm}({ABI_NAMES[rs1]})"); return W
        if mn in BRANCHES:
            self.nops(ops, 3, mn)
            off = self.target(ops[2], pc)
            emit(enc_b(off, R(ops[1]), R(ops[0]), BRANCHES[mn]), f"{mn} {ops[0]}, {ops[1]}, {off}"); return W
        if mn in ("lui", "auipc"):
            self.nops(ops, 2, mn)
            v = self.imm(ops[1])
            emit(enc_u(v, R(ops[0]), OP_LUI if mn == "lui" else OP_AUIPC), f"{mn} {ops[0]}, 0x{v & 0xFFFFF:X}"); return W
        if mn in CSR_REG:
            self.nops(ops, 3, mn)
            emit(enc_i_csr(self.csr(ops[1]), R(ops[2]), CSR_REG[mn], R(ops[0])), f"{mn} {', '.join(ops)}"); return W
        if mn in CSR_IMM:
            self.nops(ops, 3, mn)
            u = self.imm(ops[2]); check_range(u, 0, 31, "5비트 CSR 상수")
            emit(enc_i_csr(self.csr(ops[1]), u, CSR_IMM[mn], R(ops[0])), f"{mn} {ops[0]}, {ops[1]}, {u}"); return W

        raise AsmError(f"알 수 없는(지원하지 않는) 명령: '{mn}'")

    # ---- 전체 실행 ----
    def assemble(self):
        self.pass1()
        # 정의되지 않은 .equ 참조 등은 pass2 에서 잡힘
        self.pass2()
        if "_start" not in self.labels:
            self.warn(0, "_start 라벨이 없음 (첫 명령이 진입점)")
        text = bytes(self.out["text"])
        data = bytes(self.out["data"])
        image = text
        if data:
            image = text + bytes(self.base["data"] - TEXT_START - len(text)) + data
        return image

    def listing_text(self):
        lines = [f"; rvasm listing  — {self.filename}",
                 f"; .text {self.base['text']:08X} ({self.size['text']} B)  "
                 f".data {self.base['data']:08X} ({self.size['data']} B)  "
                 f".bss {self.base['bss']:08X} ({self.size['bss']} B)", ""]
        for addr, code, src, exp in self.listing:
            src = src.replace("\t", " ").strip()
            lines.append(f"{addr:08X}  {code:<11}  {exp:<30}  {src}".rstrip())
        lines += ["", "SYMBOLS"]
        tag = {"text": "T", "data": "D", "bss": "B"}
        for name, (sec, off) in sorted(self.labels.items(), key=lambda kv: self.base[kv[1][0]] + kv[1][1]):
            g = " G" if name in self.globls else ""
            lines.append(f"{name:<20} {self.base[sec] + off:08X} {tag[sec]}{g}")
        for name in self.equs:
            try:
                v = self.eval(self.equs[name]) & 0xFFFFFFFF
                lines.append(f"{name:<20} {v:08X} =")
            except AsmError:
                pass
        for name, v in self.predefined().items():
            lines.append(f"{name:<20} {v:08X} (predefined)")
        return "\n".join(lines) + "\n"


def make_elf(image, load_addr=TEXT_START, entry=TEXT_START):
    """raw 이미지를 PT_LOAD 세그먼트 하나짜리 ELF32 실행 파일로 감싼다.
    (CPUlator 의 File > Load ELF executable 로 바로 올리기 위한 용도.
     내용은 .bin 과 바이트 단위로 같고, 0x00010000 에 적재된다.)"""
    import struct
    ehsize, phsize, shsize = 52, 32, 40
    data_off = 0x1000
    shstr = b"\0.text\0.shstrtab\0"
    shstr_off = data_off + len(image)
    sh_off = (shstr_off + len(shstr) + 3) & ~3
    e_ident = b"\x7fELF" + bytes([1, 1, 1, 0]) + bytes(8)
    eh = e_ident + struct.pack("<HHIIIIIHHHHHH", 2, 0xF3, 1, entry, ehsize, sh_off, 0,
                               ehsize, phsize, 1, shsize, 3, 2)
    ph = struct.pack("<IIIIIIII", 1, data_off, load_addr, load_addr, len(image), len(image), 7, 4)
    sh_null = bytes(shsize)
    sh_text = struct.pack("<IIIIIIIIII", 1, 1, 7, load_addr, data_off, len(image), 0, 0, 4, 0)
    sh_str = struct.pack("<IIIIIIIIII", 7, 3, 0, 0, shstr_off, len(shstr), 0, 0, 1, 0)
    out = bytearray(eh + ph)
    out += bytes(data_off - len(out)) + image + shstr
    out += bytes(sh_off - len(out)) + sh_null + sh_text + sh_str
    return bytes(out)


class _NeedsLayout(Exception):
    pass


def enc_i_csr(csr, rs1, f3, rd):
    return (csr << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | OP_SYSTEM


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    src = argv[1]
    out = argv[argv.index("-o") + 1] if "-o" in argv else os.path.splitext(src)[0] + ".bin"
    lst = os.path.splitext(out)[0] + ".lst"
    with open(src, encoding="utf-8") as f:
        lines = f.read().splitlines()
    asm = Assembler(lines, os.path.basename(src))
    image = asm.assemble()
    for w in asm.warnings:
        print(w, file=sys.stderr)
    if asm.errors:
        for e in sorted(asm.errors, key=lambda x: int(x.split(":")[1])):
            print(e, file=sys.stderr)
        print(f"오류 {len(asm.errors)}개 — {out} 을(를) 만들지 않음", file=sys.stderr)
        return 1
    with open(out, "wb") as f:
        f.write(image)
    with open(lst, "w", encoding="utf-8") as f:
        f.write(asm.listing_text())
    if "--elf" in argv:
        elf = os.path.splitext(out)[0] + ".elf"
        with open(elf, "wb") as f:
            f.write(make_elf(image))
        print(f"  ELF (CPUlator 'Load ELF' 용): {elf}")
    print(f"{src} -> {out} ({len(image)} bytes), {lst}")
    print(f"  .text {asm.base['text']:08X}  .data {asm.base['data']:08X}  "
          f".bss {asm.base['bss']:08X}..{asm.base['bss_end']:08X}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
