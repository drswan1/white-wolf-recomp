#!/usr/bin/env python3
"""The pictures that Mullion saves (MULLION_D3D12_DUMP_FRAMES=first:count:every, raw .frame files), as PNG files.

  frames.py FOLDER [WIDTH]      converts and deletes every .frame file in FOLDER; no picture is wider than WIDTH (1280)
"""
import os, re, struct, sys, zlib

RGBA8, BGRA8, RGB10A2 = (28, 29), (87, 91), (24,)   # DXGI_FORMAT
LIGHT = "light.txt"                                 # how bright HDR pictures are, next to them


def read(path):
    """(number, width, height, format, rows). None if it isn't complete: the run was stopped while it was being written"""
    with open(path, "rb") as f:
        head = f.readline()
        if not head.endswith(b"\n"):
            return None
        words = head.decode("ascii").split()
        if words[:2] != ["mullion", "frame"]:
            raise ValueError("%s: not a frame of Mullion's" % path)
        number, width, height, kind, row = map(int, words[2:])
        rows = [f.read(row) for _ in range(height)]
        return (number, width, height, kind, rows) if len(rows[-1]) == row else None


def hdr_tables(white=100):
    """HDR10's 1024 levels (SMPTE ST 2084) as light, in ten-thousandths of `white` cd/m2, and sRGB's levels for that light"""
    m1, m2, c1, c2, c3 = 2610 / 16384, 2523 / 32, 3424 / 4096, 2413 / 128, 2392 / 128
    powers = [(level / 1023) ** (1 / m2) for level in range(1024)]
    light = [(max(p - c1, 0) / (c2 - c3 * p)) ** (1 / m1) * 10000 / white * 10000 for p in powers]
    levels = [n / 10000 for n in range(10001)]
    return light, bytes(round(255 * (12.92 * n if n <= .0031308 else 1.055 * n ** (1 / 2.4) - .055)) for n in levels)


def hdr_row(pixels, light, levels):
    """HDR10 (levels as above, ITU-R BT.2020 colours) as a normal screen shows it; brighter than white is white"""
    out, last, colour = bytearray(), None, None
    for p in pixels:
        if p != last:
            last, r, g, b = p, light[p & 1023], light[p >> 10 & 1023], light[p >> 20 & 1023]
            colour = bytes(levels[0 if n < 0 else 10000 if n > 10000 else int(n)] for n in (
                1.6605 * r - .5876 * g - .0728 * b, -.1246 * r + 1.1329 * g - .0083 * b, -.0182 * r - .1006 * g + 1.1187 * b))
        out += colour
    return bytes(out)


def brightness(width, rows, step=8):
    """HDR10 in cd/m2: mean, median, the brightest hundredth's least, the most. Every step-th pixel of every step-th row"""
    red, green, blue = ([share * n / 100 for n in hdr_tables()[0]] for share in (.2627, .678, .0593))     # ITU-R BT.2020
    found = sorted(red[p & 1023] + green[p >> 10 & 1023] + blue[p >> 20 & 1023]
                   for row in rows[::step] for p in memoryview(row)[:width * 4].cast("I")[::step])
    return sum(found) / len(found), found[len(found) // 2], found[len(found) * 99 // 100], found[-1]


def rgb_rows(width, kind, rows, step, hdr=False):
    """every step-th pixel of every step-th row, as red, green, blue bytes"""
    tables = hdr_tables() if hdr and kind in RGB10A2 else None
    for row in rows[::step]:
        pixels = memoryview(row)[:width * 4].cast("I")[::step]
        if tables:
            yield hdr_row(pixels, *tables)
        elif kind in RGB10A2:
            yield bytes(b for p in pixels for b in ((p >> 2) & 255, (p >> 12) & 255, (p >> 22) & 255))
        elif kind in RGBA8 + BGRA8:
            data, out = pixels.tobytes(), bytearray(3 * len(pixels))
            order = (0, 1, 2) if kind in RGBA8 else (2, 1, 0)
            for i, source in enumerate(order):
                out[i::3] = data[source::4]
            yield bytes(out)
        else:
            raise ValueError("DXGI format %d isn't handled" % kind)


def write_png(path, rows):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    head = struct.pack(">IIBBBBB", len(rows[0]) // 3, len(rows), 8, 2, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + r for r in rows), 6))
                + chunk(b"IEND", b""))


def read_png(path):
    """rows of red, green, blue bytes; only pictures like those of write_png() and of the game's saves"""
    with open(path, "rb") as f:
        data = f.read()
    width, height, *kind = struct.unpack_from(">IIBBBBB", data, 16)
    if data[:8] != b"\x89PNG\r\n\x1a\n" or kind != [8, 2, 0, 0, 0]:
        raise ValueError("%s: not a PNG with 8 bits each of red, green and blue" % path)
    at, packed = 8, b""
    while at < len(data):
        length, name = struct.unpack_from(">I4s", data, at)
        if name == b"IDAT":
            packed += data[at + 8:at + 8 + length]
        at += length + 12
    raw, size, rows, above = zlib.decompress(packed), 3 * width, [], bytes(3 * width)
    for y in range(height):
        method, row = raw[y * (size + 1)], bytearray(raw[y * (size + 1) + 1:][:size])
        for x in range(size) if method else ():
            a, b, c = (row[x - 3], above[x], above[x - 3]) if x >= 3 else (0, above[x], 0)
            row[x] = (row[x] + (a, b, (a + b) // 2, min((a, b, c), key=lambda n: abs(a + b - c - n)))[method - 1]) & 255
        above = bytes(row)
        rows.append(above)
    return rows


def convert(folder, width_limit=1280, hdr=False):
    """The PNG files' names, in the order of the frames: number of the swap chain, number of the frame. hdr: pictures with 10
    bits per colour are HDR10 (the files don't say), and the file LIGHT gets their brightness"""
    made, light = [], []
    for name in sorted(os.listdir(folder)):
        found = re.fullmatch(r".*_swap_\d+_(\d+)_\d+\.frame", name)
        if not found:
            continue
        path = os.path.join(folder, name)
        frame = read(path)
        if not frame:
            print("%s isn't complete: the run ended while it was being written" % name)
            os.remove(path)
            continue
        number, width, height, kind, rows = frame
        picture = "%s-%06d.png" % (found[1], number)
        write_png(os.path.join(folder, picture), list(rgb_rows(width, kind, rows, -(-width // width_limit), hdr)))
        if hdr and kind in RGB10A2:
            light.append("%-16s %8.2f %8.2f %8.2f %8.2f\n" % (picture, *brightness(width, rows)))
        os.remove(path)
        made.append(picture)
    if light:
        with open(os.path.join(folder, LIGHT), "w") as f:
            f.write("%-16s %8s %8s %8s %8s\n" % ("cd/m2", "mean", "median", "99%", "most") + "".join(light))
    return made


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    print("\n".join(convert(sys.argv[1], *map(int, sys.argv[2:]))))
