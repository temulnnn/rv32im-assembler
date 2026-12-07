#!/usr/bin/env python3
"""
verify_llvm.py — 인코딩 교차 검증
rvasm 이 만든 모든 기계어를, rvasm 이 확장한 '실제 명령 텍스트'(숫자 오프셋)를
LLVM 의 공식 RISC-V 어셈블러(llvm-mc)로 다시 어셈블한 결과와 한 워드씩 비교한다.
사용법: python3 verify_llvm.py examples/*.s
"""
import sys, subprocess, tempfile, os
from rvasm import Assembler

def check(path):
    asm = Assembler(open(path, encoding="utf-8").read().splitlines(), os.path.basename(path))
    asm.assemble()
    if asm.errors:
        print("\n".join(asm.errors)); return False
    ins = [(a, c, e) for a, c, s, e in asm.listing if e]
    src = ".option norvc\n" + "\n".join(e for _, _, e in ins) + "\n"
    with tempfile.TemporaryDirectory() as d:
        s, o = os.path.join(d, "x.s"), os.path.join(d, "x.o")
        open(s, "w").write(src)
        subprocess.run(["llvm-mc", "-triple=riscv32", "-mattr=+m,+zicsr", "-filetype=obj", s, "-o", o], check=True)
        b = os.path.join(d, "x.bin")
        subprocess.run(["llvm-objcopy", "-O", "binary", "--only-section=.text", o, b], check=True)
        ref = open(b, "rb").read()
    bad = 0
    for i, (a, c, e) in enumerate(ins):
        r = int.from_bytes(ref[4*i:4*i+4], "little")
        if r != int(c, 16):
            bad += 1
            print(f"  MISMATCH {a:08X}: rvasm {c}  llvm {r:08X}   {e}")
    print(f"{path}: {len(ins)} 명령, 불일치 {bad}")
    return bad == 0

ok = all([check(p) for p in sys.argv[1:]])
sys.exit(0 if ok else 1)
