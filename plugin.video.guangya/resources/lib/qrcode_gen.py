# -*- coding: utf-8 -*-
"""最小纯 Python 二维码编码器(字节模式,纠错等级 M)+ PNG 输出。

仅用标准库,可在 Kodi 内运行。版本范围 1-10,足够覆盖设备授权链接长度。
RS 分块表与 QR 规范一致;格式信息与版本信息按规范公式实时计算。
"""

import struct
import zlib

# RS 分块表(纠错等级 M):每组为 (块数, 每块总码字数, 每块数据码字数)
_RS_BLOCKS_M = {
    1: ((1, 26, 16),),
    2: ((1, 44, 28),),
    3: ((1, 70, 44),),
    4: ((2, 50, 32),),
    5: ((2, 67, 43),),
    6: ((4, 43, 27),),
    7: ((4, 49, 31),),
    8: ((2, 60, 38), (2, 61, 39)),
    9: ((3, 58, 36), (2, 59, 37)),
    10: ((4, 69, 43), (1, 70, 44)),
}

_ALIGN = {
    2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
    7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50],
}

# ---- GF(256),本原多项式 0x11D ----
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_divisor(degree):
    result = bytearray([0] * (degree - 1) + [1])
    root = 1
    for _ in range(degree):
        for j in range(len(result)):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < len(result):
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = bytearray([0] * len(divisor))
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for j, coef in enumerate(divisor):
            result[j] ^= _gf_mul(coef, factor)
    return bytes(result)


def _total_data_codewords(version):
    return sum(n * dc for n, _t, dc in _RS_BLOCKS_M[version])


def _capacity_bytes(version):
    total_bits = _total_data_codewords(version) * 8
    count_bits = 16 if version >= 10 else 8
    return (total_bits - 4 - count_bits - 4) // 8


def _choose_version(length):
    for v in range(1, 11):
        if length <= _capacity_bytes(v):
            return v
    raise ValueError("内容过长,二维码放不下(超过版本 10 容量)")


def _encode_data(data, version):
    total_data = _total_data_codewords(version)
    bits = []

    def put(value, length):
        for i in range(length - 1, -1, -1):
            bits.append((value >> i) & 1)

    put(0b0100, 4)  # 字节模式
    put(len(data), 16 if version >= 10 else 8)
    for b in data:
        put(b, 8)
    cap_bits = total_data * 8
    put(0, min(4, cap_bits - len(bits)))  # 终止符
    while len(bits) % 8:
        bits.append(0)
    pad = (0xEC, 0x11)
    i = 0
    while len(bits) < cap_bits:
        put(pad[i % 2], 8)
        i += 1
    out = bytearray()
    for k in range(0, len(bits), 8):
        byte = 0
        for bit in bits[k:k + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return bytes(out)


def _interleave(data_codewords, version):
    groups = _RS_BLOCKS_M[version]
    blocks = []
    ecc_len = None
    off = 0
    for count, total, dc in groups:
        ecc_len = total - dc
        for _ in range(count):
            blocks.append(data_codewords[off:off + dc])
            off += dc
    ecc_blocks = []
    for block in blocks:
        divisor = _rs_divisor(ecc_len)
        ecc_blocks.append(_rs_remainder(block, divisor))
    result = bytearray()
    max_dc = max(len(b) for b in blocks)
    for i in range(max_dc):
        for b in blocks:
            if i < len(b):
                result.append(b[i])
    for i in range(ecc_len):
        for e in ecc_blocks:
            result.append(e[i])
    return bytes(result)


def _format_bits(mask):
    # 纠错等级 M 的格式位为 00
    data = (0 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version):
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


def _mask_bit(mask, r, c):
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _penalty(modules):
    size = len(modules)
    penalty = 0
    # 规则 1:行/列中连续 5 个以上同色
    for line in list(modules) + [[modules[y][x] for y in range(size)] for x in range(size)]:
        run = 1
        prev = line[0]
        for v in line[1:]:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    penalty += run - 5 + 3
                run = 1
                prev = v
        if run >= 5:
            penalty += run - 5 + 3
    # 规则 2:2x2 同色块
    for y in range(size - 1):
        for x in range(size - 1):
            v = modules[y][x]
            if v == modules[y][x + 1] == modules[y + 1][x] == modules[y + 1][x + 1]:
                penalty += 3
    # 规则 3:类定位图案 1011101 前后各 4 个浅色
    def scan(line):
        nonlocal penalty
        n = len(line)
        for i in range(n - 10):
            if (line[i] and not line[i + 1] and line[i + 2] and line[i + 3]
                    and line[i + 4] and not line[i + 5] and line[i + 6]
                    and not any(line[i + 7:i + 11])):
                penalty += 40
            if (not any(line[i:i + 4]) and line[i + 4] and not line[i + 5]
                    and line[i + 6] and line[i + 7] and line[i + 8]
                    and not line[i + 9] and line[i + 10]):
                penalty += 40
    for line in list(modules) + [[modules[y][x] for y in range(size)] for x in range(size)]:
        scan(line)
    # 规则 4:深色比例偏离 50%
    dark = sum(sum(row) for row in modules)
    total = size * size
    k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
    penalty += k * 10
    return penalty


def _build_matrix(version, codewords):
    size = version * 4 + 17
    modules = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_func(x, y, dark):
        modules[y][x] = dark
        func[y][x] = True

    # 定位图案 + 分隔带
    for dx, dy in ((0, 0), (size - 7, 0), (0, size - 7)):
        for i in range(-1, 8):
            for j in range(-1, 8):
                x, y = dx + i, dy + j
                if 0 <= x < size and 0 <= y < size:
                    dark = ((0 <= i <= 6 and j in (0, 6))
                            or (0 <= j <= 6 and i in (0, 6))
                            or (2 <= i <= 4 and 2 <= j <= 4))
                    set_func(x, y, dark)
    # 时序图案
    for i in range(8, size - 8):
        set_func(i, 6, i % 2 == 0)
        set_func(6, i, i % 2 == 0)
    # 校正图案
    for a in _ALIGN.get(version, []):
        for b in _ALIGN.get(version, []):
            if (a == 6 and b == 6) or (a == 6 and b == size - 7) or (a == size - 7 and b == 6):
                continue
            for i in range(-2, 3):
                for j in range(-2, 3):
                    set_func(a + i, b + j, max(abs(i), abs(j)) == 2 or (i == 0 and j == 0))
    # 预留格式信息与版本信息区域
    for i in range(9):
        func[8][i] = True
        func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        func[size - 1 - i][8] = True
    if version >= 7:
        for i in range(18):
            func[i // 3][size - 11 + i % 3] = True
            func[size - 11 + i % 3][i // 3] = True
    # 放置数据位(之字形,跳过第 6 列)
    bit_index = 0
    total_bits = len(codewords) * 8
    for right in range(size - 1, 0, -2):
        if right <= 6:
            right -= 1
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if not func[y][x]:
                    bit = False
                    if bit_index < total_bits:
                        bit = ((codewords[bit_index >> 3] >> (7 - (bit_index & 7))) & 1) == 1
                    modules[y][x] = bit
                    bit_index += 1
    # 选掩码(罚分最低)
    best_mask = 0
    best_penalty = None
    for mask in range(8):
        trial = [row[:] for row in modules]
        for y in range(size):
            for x in range(size):
                if not func[y][x] and _mask_bit(mask, y, x):
                    trial[y][x] = not trial[y][x]
        p = _penalty(trial)
        if best_penalty is None or p < best_penalty:
            best_penalty = p
            best_mask = mask
    mask = best_mask
    for y in range(size):
        for x in range(size):
            if not func[y][x] and _mask_bit(mask, y, x):
                modules[y][x] = not modules[y][x]
    # 写入格式信息
    fmt = _format_bits(mask)

    def bit(v, i):
        return ((v >> i) & 1) == 1

    for i in range(6):
        set_func(8, i, bit(fmt, i))
    set_func(8, 7, bit(fmt, 6))
    set_func(8, 8, bit(fmt, 7))
    set_func(7, 8, bit(fmt, 8))
    for i in range(9, 15):
        set_func(14 - i, 8, bit(fmt, i))
    for i in range(8):
        set_func(size - 1 - i, 8, bit(fmt, i))
    for i in range(8, 15):
        set_func(8, size - 15 + i, bit(fmt, i))
    set_func(8, size - 8, True)  # 深色模块
    # 写入版本信息
    if version >= 7:
        ver = _version_bits(version)
        for i in range(18):
            b = bit(ver, i)
            set_func(size - 11 + i % 3, i // 3, b)
            set_func(i // 3, size - 11 + i % 3, b)
    return modules


def qr_matrix(text):
    """返回 (version, matrix);matrix 为 list[list[bool]],True 为深色模块。"""
    data = text.encode("utf-8")
    version = _choose_version(len(data))
    codewords = _interleave(_encode_data(data, version), version)
    return version, _build_matrix(version, codewords)


def _png_bytes(matrix, scale=8, border=4):
    n = len(matrix)
    px = (n + border * 2) * scale
    raw = bytearray()
    for y in range(px):
        raw.append(0)  # 无滤波
        my = y // scale - border
        for x in range(px):
            mx = x // scale - border
            dark = 0 <= mx < n and 0 <= my < n and matrix[my][mx]
            raw.append(0 if dark else 255)
    def chunk(typ, data):
        out = struct.pack(">I", len(data)) + typ + data
        return out + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", px, px, 8, 0, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", ihdr)
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")
    return png


def qr_png_bytes(text, scale=8, border=4):
    _version, matrix = qr_matrix(text)
    return _png_bytes(matrix, scale, border)


def write_qr_png(text, path, scale=8, border=4):
    """生成二维码 PNG 并写入 path,返回 path。"""
    with open(path, "wb") as f:
        f.write(qr_png_bytes(text, scale, border))
    return path
