#!/usr/bin/env python3
"""T0.10: write the small shaders that t10_d3d12.cpp uses, as DXBC (shader model 5.0). They are ours, not the game's.

  t10_shaders.py OUTDIR       writes cs.dxbc, rows.dxbc, back.dxbc, last.dxbc, slots.dxbc, vs.dxbc, ps.dxbc

cs: buffer u0[thread * 4] = thread * 3 + 7, 64 threads per group
rows: thread n (64 of them) stores rows n, 3, 20 and 63 of the constants b0, one number of each
back: each thread hands a number on through its texel of two textures, 40 times: it only comes out right if every read sees
    what the same thread wrote just before
last: 65,536 threads write a texel each and count themselves; the last one counts the texels that aren't there yet. Direct3D doesn't
    promise that there are none, but the game's depth pyramid (FidelityFX SPD) relies on it
slots: 16 bytes each for what textures in eight slots answer to reads, samples, a gather, a comparison and questions for their size (SLOT_READS)
vs: a triangle that covers the lower left half of the target, from SV_VertexID
ps: the colour in root constants b0
Token layout: Microsoft's d3d12TokenizedProgramFormat.hpp. Hash: HLSL specification INF-0004.
"""
import math, os, struct, sys

X, Y, Z, W = 1, 2, 4, 8
TEMP, INPUT, OUTPUT, IMMEDIATE, SAMPLER, RESOURCE, CBUFFER, NULL, UAV, THREAD_ID = 0, 1, 2, 4, 6, 7, 8, 13, 30, 32


def reg(kind, *index, mask=None, swizzle=None, select=None):
    """An operand: a register with a write mask, a swizzle such as 'xyxx', or one selected component."""
    token = kind << 12 | len(index) << 20
    if mask is not None:
        token |= 2 | mask << 4
    elif swizzle is not None:
        token |= 2 | 1 << 2 | sum("xyzw".index(c) << (4 + 2 * i) for i, c in enumerate(swizzle))
    elif select is not None:
        token |= 2 | 2 << 2 | "xyzw".index(select) << 4
    return [token, *index]


def row(select):
    """The operand b0[r0.x]: a row that the shader calculates"""
    token, number = reg(CBUFFER, 0, 0, select=select)[:2]
    return [token | 2 << 25, number, *reg(TEMP, 0, select="x")]


def imm(*values):
    words = [struct.unpack("<I", struct.pack("<f", v))[0] if isinstance(v, float) else v & 0xffffffff for v in values]
    return [(1 if len(words) == 1 else 2) | IMMEDIATE << 12, *words]


def op(code, *operands, controls=0):
    words = [w for o in operands for w in o]
    return [code | controls | (len(words) + 1) << 24, *words]


AND, ADD, IADD, IMUL, ISHL, MOV, RET, UTOF = 1, 0, 30, 38, 41, 54, 62, 86
BREAKC, ELSE, ENDIF, ENDLOOP, IF, LOOP, UGE, UMAD, DCL_UAV_TYPED, LD_UAV_TYPED, STORE_UAV_TYPED = 3, 18, 21, 22, 31, 48, 80, 82, 156, 163, 164
IEQ, INE, USHR, IMM_ATOMIC_IADD = 32, 39, 85, 180
LD, RESINFO, SAMPLE_C_LZ, SAMPLE_L, DCL_RESOURCE, DCL_SAMPLER, GATHER4 = 45, 61, 71, 72, 88, 90, 109
DCL_CB, DCL_INPUT, DCL_INPUT_SGV, DCL_OUTPUT, DCL_OUTPUT_SIV, DCL_TEMPS = 89, 95, 96, 101, 103, 104
DCL_FLAGS, DCL_GROUP, DCL_UAV_RAW, STORE_RAW = 106, 155, 157, 166
REFACTORING, IF_NOT_ZERO, TEXTURE_2D, DYNAMIC = 1 << 11, 1 << 18, 3 << 11, 1 << 11


def signature(elements):
    """elements: (name, index, system value, component type, register, mask, read/write mask)"""
    names, at, out = b"", 8 + 24 * len(elements), []
    for name, index, value, kind, register, mask, rw in elements:
        out.append(struct.pack("<IIIIIBBH", at + len(names), index, value, kind, register, mask, rw, 0))
        names += name.encode() + b"\0"
    names += b"\xab" * (-len(names) % 4)
    return struct.pack("<II", len(elements), 8) + b"".join(out) + names


def md5_rounds(state, block):
    words = struct.unpack("<16I", block)
    a, b, c, d = state
    for i in range(64):
        r = i // 16
        f, k = [((b & c) | (~b & d), i), ((d & b) | (~d & c), 5 * i + 1), (b ^ c ^ d, 3 * i + 5), (c ^ (b | ~d), 7 * i)][r]
        s = [(7, 12, 17, 22), (5, 9, 14, 20), (4, 11, 16, 23), (6, 10, 15, 21)][r][i % 4]
        t = (a + (f & 0xffffffff) + int(abs(math.sin(i + 1)) * 2**32) + words[k % 16]) & 0xffffffff
        a, d, c, b = d, c, b, (b + (t << s | t >> (32 - s))) & 0xffffffff
    return [(x + y) & 0xffffffff for x, y in zip(state, (a, b, c, d))]


def dxbc_hash(data):
    state = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476]
    full = len(data) // 64 * 64
    for i in range(0, full, 64):
        state = md5_rounds(state, data[i:i + 64])
    rest, bits = data[full:], len(data) * 8
    ending = struct.pack("<I", bits >> 2 | 1)
    if len(rest) >= 56:
        state = md5_rounds(state, (rest + b"\x80").ljust(64, b"\0"))
        last = struct.pack("<I", bits).ljust(60, b"\0")
    else:
        last = (struct.pack("<I", bits) + rest + b"\x80").ljust(60, b"\0")
    return struct.pack("<4I", *md5_rounds(state, last + ending))


def container(program_type, code, inputs, outputs, patch=None):
    """patch: a hull or domain shader's signature of what a patch has once"""
    words = [w for instruction in code for w in instruction]
    program = struct.pack("<II", program_type << 16 | 5 << 4, len(words) + 2) + struct.pack("<%dI" % len(words), *words)
    chunks = [(b"ISGN", signature(inputs)), (b"OSGN", signature(outputs)), *([(b"PCSG", signature(patch))] if patch else []), (b"SHEX", program)]
    body, offsets, at = b"", [], 32 + 4 * len(chunks)
    for name, data in chunks:
        offsets.append(at + len(body))
        body += name + struct.pack("<I", len(data)) + data
    head = struct.pack("<III", 1, at + len(body), len(chunks)) + struct.pack("<%dI" % len(chunks), *offsets)
    return b"DXBC" + dxbc_hash(head + body) + head + body


CS = [
    op(DCL_FLAGS, controls=REFACTORING), op(DCL_UAV_RAW, reg(UAV, 0)), op(DCL_INPUT, reg(THREAD_ID, mask=X)),
    op(DCL_TEMPS, [1]), op(DCL_GROUP, [64, 1, 1]),
    op(IMUL, [NULL << 12], reg(TEMP, 0, mask=X), reg(THREAD_ID, select="x"), imm(3)),
    op(IADD, reg(TEMP, 0, mask=X), reg(TEMP, 0, select="x"), imm(7)),
    op(ISHL, reg(TEMP, 0, mask=Y), reg(THREAD_ID, select="x"), imm(2)),
    op(STORE_RAW, reg(UAV, 0, mask=X), reg(TEMP, 0, select="y"), reg(TEMP, 0, select="x")),
    op(RET),
]


ROWS = [
    op(DCL_FLAGS, controls=REFACTORING), op(DCL_CB, reg(CBUFFER, 0, 64, swizzle="xyzw"), controls=DYNAMIC), op(DCL_UAV_RAW, reg(UAV, 0)),
    op(DCL_INPUT, reg(THREAD_ID, mask=X)), op(DCL_TEMPS, [2]), op(DCL_GROUP, [64, 1, 1]),
    op(MOV, reg(TEMP, 0, mask=X), reg(THREAD_ID, select="x")),
    op(ISHL, reg(TEMP, 0, mask=Y), reg(TEMP, 0, select="x"), imm(4)),
    op(MOV, reg(TEMP, 1, mask=X), row("x")),
    op(MOV, reg(TEMP, 1, mask=Y), reg(CBUFFER, 0, 3, select="y")),
    op(MOV, reg(TEMP, 1, mask=Z), reg(CBUFFER, 0, 20, select="z")),
    op(MOV, reg(TEMP, 1, mask=W), reg(CBUFFER, 0, 63, select="w")),
    op(STORE_RAW, reg(UAV, 0, mask=X | Y | Z | W), reg(TEMP, 0, select="y"), reg(TEMP, 1, swizzle="xyzw")),
    op(RET),
]


def read_texel(result, texture):
    return op(LD_UAV_TYPED, reg(TEMP, 2, mask=result), reg(TEMP, 0, swizzle="xyyy"), reg(UAV, texture, swizzle="xxxx"))


def write_texel(texture, value):
    return op(STORE_UAV_TYPED, reg(UAV, texture, mask=X | Y | Z | W), reg(TEMP, 0, swizzle="xyyy"), reg(TEMP, *value, swizzle="xxxx"))


# r0.xy: the thread, r1.x: the first number, r1.y: turns, r2.x: the number. t10_d3d12.cpp calculates the same
BACK = [
    op(DCL_FLAGS, controls=REFACTORING), *(op(DCL_UAV_TYPED, reg(UAV, n), [0x4444], controls=TEXTURE_2D) for n in (0, 1)),
    op(DCL_INPUT, reg(THREAD_ID, mask=X | Y)), op(DCL_TEMPS, [3]), op(DCL_GROUP, [8, 8, 1]),
    op(MOV, reg(TEMP, 0, mask=X | Y), reg(THREAD_ID, swizzle="xyxx")),
    op(UMAD, reg(TEMP, 1, mask=X), reg(TEMP, 0, select="y"), imm(1000), reg(TEMP, 0, select="x")),
    op(MOV, reg(TEMP, 1, mask=Y), imm(0)),
    write_texel(0, [1]),                                                    # the first write is outside the loop
    op(LOOP),
    op(UGE, reg(TEMP, 2, mask=X), reg(TEMP, 1, select="y"), imm(40)),
    op(BREAKC, reg(TEMP, 2, select="x"), controls=IF_NOT_ZERO),
    read_texel(X, 0),                                                       # what the turn before wrote
    op(UMAD, reg(TEMP, 2, mask=X), reg(TEMP, 2, select="x"), imm(5), reg(TEMP, 1, select="y")),
    write_texel(1, [2]),
    op(AND, reg(TEMP, 2, mask=Y), reg(TEMP, 0, select="x"), imm(1)),
    op(IF, reg(TEMP, 2, select="y"), controls=IF_NOT_ZERO),
    read_texel(X, 1),
    op(UMAD, reg(TEMP, 2, mask=X), reg(TEMP, 2, select="x"), imm(3), imm(1)),
    write_texel(0, [2]),
    op(ELSE),
    read_texel(X, 1),
    op(IADD, reg(TEMP, 2, mask=X), reg(TEMP, 2, select="x"), imm(7)),
    write_texel(0, [2]),
    op(ENDIF),
    read_texel(X, 0),                                                       # what one of the two branches wrote
    op(IADD, reg(TEMP, 2, mask=X), reg(TEMP, 2, select="x"), imm(1)),
    write_texel(0, [2]),
    op(IADD, reg(TEMP, 1, mask=Y), reg(TEMP, 1, select="y"), imm(1)),
    op(ENDLOOP),
    op(RET),
]
# r1.x: the number for this texel, r1.y: how many threads were there before, r2: texel, missing ones, two for the calculation
LAST = [
    op(DCL_FLAGS, controls=REFACTORING), op(DCL_CB, reg(CBUFFER, 0, 1, swizzle="xyzw")), op(DCL_UAV_TYPED, reg(UAV, 0), [0x4444], controls=TEXTURE_2D),
    op(DCL_UAV_RAW, reg(UAV, 2)), op(DCL_INPUT, reg(THREAD_ID, mask=X | Y)), op(DCL_TEMPS, [3]), op(DCL_GROUP, [8, 8, 1]),
    op(MOV, reg(TEMP, 0, mask=X | Y), reg(THREAD_ID, swizzle="xyxx")),
    op(UMAD, reg(TEMP, 1, mask=X), reg(TEMP, 0, select="y"), imm(256), reg(TEMP, 0, select="x")),
    op(UMAD, reg(TEMP, 1, mask=X), reg(TEMP, 1, select="x"), imm(7), reg(CBUFFER, 0, 0, select="x")),
    write_texel(0, [1]),
    op(IMM_ATOMIC_IADD, reg(TEMP, 1, mask=Y), reg(UAV, 2), imm(0), imm(1)),
    op(IEQ, reg(TEMP, 1, mask=Y), reg(TEMP, 1, select="y"), imm(65535)),
    op(IF, reg(TEMP, 1, select="y"), controls=IF_NOT_ZERO),
    op(MOV, reg(TEMP, 2, mask=X | Y), imm(0, 0, 0, 0)),
    op(LOOP),
    op(UGE, reg(TEMP, 2, mask=Z), reg(TEMP, 2, select="x"), imm(65536)),
    op(BREAKC, reg(TEMP, 2, select="z"), controls=IF_NOT_ZERO),
    op(AND, reg(TEMP, 0, mask=X), reg(TEMP, 2, select="x"), imm(255)),
    op(USHR, reg(TEMP, 0, mask=Y), reg(TEMP, 2, select="x"), imm(8)),
    read_texel(Z, 0),
    op(UMAD, reg(TEMP, 2, mask=W), reg(TEMP, 2, select="x"), imm(7), reg(CBUFFER, 0, 0, select="x")),
    op(INE, reg(TEMP, 2, mask=Z), reg(TEMP, 2, select="z"), reg(TEMP, 2, select="w")),
    op(AND, reg(TEMP, 2, mask=Z), reg(TEMP, 2, select="z"), imm(1)),
    op(IADD, reg(TEMP, 2, mask=Y), reg(TEMP, 2, select="y"), reg(TEMP, 2, select="z")),
    op(IADD, reg(TEMP, 2, mask=X), reg(TEMP, 2, select="x"), imm(1)),
    op(ENDLOOP),
    op(IADD, reg(TEMP, 2, mask=Y), reg(TEMP, 2, select="y"), imm(1)),       # 1: none was missing, 0 would be: no last thread
    op(STORE_RAW, reg(UAV, 2, mask=X), imm(4), reg(TEMP, 2, select="y")),
    op(ENDIF),
    op(RET),
]
# t0 to t6: 2D, 2D array, cube, 3D, 2D with whole numbers, 2D to compare with, buffer. s0: white outside of the texture, s1 compares
ALL = X | Y | Z | W
SLOT_READS = [
    *(op(LD, reg(TEMP, 0, mask=ALL), imm(at, at, 0, 0), reg(RESOURCE, 0, swizzle="xyzw")) for at in (0, 5)),
    *(op(SAMPLE_L, reg(TEMP, 0, mask=ALL), imm(at, at, 0.0, 0.0), reg(RESOURCE, 0, swizzle="xyzw"), reg(SAMPLER, 0), imm(0.0)) for at in (0.5, 3.0)),
    op(GATHER4, reg(TEMP, 0, mask=ALL), imm(0.5, 0.5, 0.0, 0.0), reg(RESOURCE, 0, swizzle="xyzw"), reg(SAMPLER, 0, select="w")),
    op(LD, reg(TEMP, 0, mask=ALL), imm(0, 0, 0, 0), reg(RESOURCE, 1, swizzle="xyzw")),
    op(SAMPLE_L, reg(TEMP, 0, mask=ALL), imm(3.0, 0.5, 0.0, 0.0), reg(RESOURCE, 1, swizzle="xyzw"), reg(SAMPLER, 0), imm(0.0)),
    op(SAMPLE_L, reg(TEMP, 0, mask=ALL), imm(1.0, 0.0, 0.0, 0.0), reg(RESOURCE, 2, swizzle="xyzw"), reg(SAMPLER, 0), imm(0.0)),
    op(LD, reg(TEMP, 0, mask=ALL), imm(0, 0, 0, 0), reg(RESOURCE, 3, swizzle="xyzw")),
    op(SAMPLE_L, reg(TEMP, 0, mask=ALL), imm(3.0, 3.0, 3.0, 0.0), reg(RESOURCE, 3, swizzle="xyzw"), reg(SAMPLER, 0), imm(0.0)),
    op(LD, reg(TEMP, 0, mask=ALL), imm(0, 0, 0, 0), reg(RESOURCE, 4, swizzle="xyzw")),
    op(SAMPLE_C_LZ, reg(TEMP, 0, mask=ALL), imm(0.5, 0.5, 0.0, 0.0), reg(RESOURCE, 5, swizzle="xxxx"), reg(SAMPLER, 1), imm(0.5)),
    op(LD, reg(TEMP, 0, mask=ALL), imm(0, 0, 0, 0), reg(RESOURCE, 6, swizzle="xyzw")),
    op(LD_UAV_TYPED, reg(TEMP, 0, mask=ALL), imm(0, 0, 0, 0), reg(UAV, 1, swizzle="xyzw")),
    *(op(RESINFO, reg(TEMP, 0, mask=ALL), imm(0), reg(RESOURCE, n, swizzle="xyzw"), controls=2 << 11) for n in (0, 3)),
]
SLOTS = [
    op(DCL_FLAGS, controls=REFACTORING), op(DCL_SAMPLER, reg(SAMPLER, 0)), op(DCL_SAMPLER, reg(SAMPLER, 1), controls=1 << 11),
    *(op(DCL_RESOURCE, reg(RESOURCE, n), [0x4444 if n == 4 else 0x5555], controls=kind << 11) for n, kind in enumerate((3, 8, 6, 5, 3, 3, 1))),
    op(DCL_UAV_RAW, reg(UAV, 0)), op(DCL_UAV_TYPED, reg(UAV, 1), [0x4444], controls=TEXTURE_2D), op(DCL_TEMPS, [1]), op(DCL_GROUP, [1, 1, 1]),
    *(instruction for n, read in enumerate(SLOT_READS)
      for instruction in (read, op(STORE_RAW, reg(UAV, 0, mask=ALL), imm(16 * n), reg(TEMP, 0, swizzle="xyzw")))),
    op(RET),
]
VS = [
    op(DCL_FLAGS, controls=REFACTORING), op(DCL_INPUT_SGV, reg(INPUT, 0, mask=X), [6]),
    op(DCL_OUTPUT_SIV, reg(OUTPUT, 0, mask=X | Y | Z | W), [1]), op(DCL_TEMPS, [1]),
    op(AND, reg(TEMP, 0, mask=X | Y), reg(INPUT, 0, swizzle="xxxx"), imm(1, 2, 0, 0)),
    op(ISHL, reg(TEMP, 0, mask=X), reg(TEMP, 0, select="x"), imm(1)),
    op(UTOF, reg(TEMP, 0, mask=X | Y), reg(TEMP, 0, swizzle="xyxx")),
    op(ADD, reg(OUTPUT, 0, mask=X | Y), reg(TEMP, 0, swizzle="xyxx"), imm(-1.0, -1.0, 0.0, 0.0)),
    op(MOV, reg(OUTPUT, 0, mask=Z | W), imm(0.0, 0.0, 0.0, 1.0)),
    op(RET),
]
PS = [
    op(DCL_FLAGS, controls=REFACTORING), op(DCL_CB, reg(CBUFFER, 0, 1, swizzle="xyzw")),
    op(DCL_OUTPUT, reg(OUTPUT, 0, mask=X | Y | Z | W)),
    op(MOV, reg(OUTPUT, 0, mask=X | Y | Z | W), reg(CBUFFER, 0, 0, swizzle="xyzw")),
    op(RET),
]
UINT, FLOAT = 1, 3
POSITION = ("SV_Position", 0, 1, FLOAT, 0, 15, 0)
SHADERS = {
    "cs": (5, CS, [], []),
    "rows": (5, ROWS, [], []),
    "back": (5, BACK, [], []),
    "last": (5, LAST, [], []),
    "slots": (5, SLOTS, [], []),
    "vs": (1, VS, [("SV_VertexID", 0, 6, UINT, 0, 1, 1)], [POSITION]),
    "ps": (0, PS, [POSITION], [("SV_Target", 0, 0, FLOAT, 0, 15, 0)]),
}


def write(folder):
    os.makedirs(folder, exist_ok=True)
    for name, shader in SHADERS.items():
        with open(os.path.join(folder, name + ".dxbc"), "wb") as f:
            f.write(container(*shader))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write(sys.argv[1])
