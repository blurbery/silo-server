"""Copy an MP4 whose moov is last, giving its first track one impossible chunk offset at 40%."""
import struct, sys
done = False

def boxes(b):
    i = 0
    while i < len(b):
        size, = struct.unpack(">I", b[i:i + 4])
        head = 8
        if size == 1:
            size, = struct.unpack(">Q", b[i + 8:i + 16])
            head = 16
        yield b[i:i + head], b[i + 4:i + 8], b[i + head:i + size]
        i += size

def rebuild(b):
    global done
    out = b""
    for _, kind, body in boxes(b):
        if kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
            body = rebuild(body)
        elif kind == b"stco" and not done:
            count, = struct.unpack(">I", body[4:8])
            offsets = list(struct.unpack(f">{count}I", body[8:8 + 4 * count]))
            offsets[count * 2 // 5] = 1 << 62
            kind, body, done = b"co64", body[:8] + struct.pack(f">{count}Q", *offsets), True
        out += struct.pack(">I", len(body) + 8) + kind + body
    return out

data = open(sys.argv[1], "rb").read()
out = b""
for head, kind, body in boxes(data):
    out += rebuild(head + body) if kind == b"moov" else head + body
assert done and kind == b"moov"
open(sys.argv[2], "wb").write(out)
