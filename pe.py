import struct

BASE = 0x140000000
SECT, FILE = 0x1000, 0x200


def up(n, a):
    return (n + a - 1) // a * a


def import_table(imports, rva):
    dlls = list(imports)
    at = 20 * (len(dlls) + 1)
    layout = []
    for dll in dlls:
        n = 8 * (len(imports[dll]) + 1)
        layout.append((at, at + n))
        at += 2 * n
    tail, slots, desc, tables = bytearray(), {}, b'', b''
    start = at
    for dll, (ilt, iat) in zip(dlls, layout):
        entries = b''
        for i, name in enumerate(imports[dll]):
            entries += struct.pack('<Q', rva + start + len(tail))
            slots[dll, name] = rva + iat + 8 * i
            tail += b'\0\0' + name.encode() + b'\0'
            tail += bytes(len(tail) % 2)
        entries += bytes(8)
        tables += entries * 2
        desc += struct.pack('<5I', rva + ilt, 0, 0, rva + start + len(tail), rva + iat)
        tail += dll.encode() + b'\0'
        tail += bytes(len(tail) % 2)
    return desc + bytes(20) + tables + bytes(tail), slots


def icon_section(ico, rva):
    count = struct.unpack_from('<H', ico, 4)[0]
    images, group = [], struct.pack('<3H', 0, 1, count)
    for i in range(count):
        head = ico[6 + 16 * i:18 + 16 * i]
        size, off = struct.unpack_from('<II', ico, 14 + 16 * i)
        images.append(ico[off:off + size])
        group += head + struct.pack('<H', i + 1)

    def directory(entries):
        return struct.pack('<IIHHHH', 0, 0, 0, 0, 0, len(entries)) + \
            b''.join(struct.pack('<II', a, b) for a, b in entries)

    sub = 0x80000000
    leaves = images + [group]
    icons_at = 16 + 8 * 2
    group_at = icons_at + 16 + 8 * count
    langs_at = group_at + 24
    data_at = langs_at + 24 * len(leaves)
    out = directory([(3, sub | icons_at), (14, sub | group_at)])
    out += directory([(i + 1, sub | langs_at + 24 * i) for i in range(count)])
    out += directory([(1, sub | langs_at + 24 * count)])
    for i in range(len(leaves)):
        out += directory([(1033, data_at + 16 * i)])
    blob, blob_at, heads = b'', data_at + 16 * len(leaves), b''
    for leaf in leaves:
        heads += struct.pack('<4I', rva + blob_at + len(blob), len(leaf), 0, 0)
        blob += leaf + bytes(-len(leaf) % 8)
    return out + heads + blob


def build(gen, entry, gui, icon):
    text_rva = SECT
    rdata_rva = text_rva + up(len(gen.code), SECT)
    imports_at = up(len(gen.rdata), 16)
    table, slots = import_table(gen.imports, rdata_rva + imports_at)
    rdata = bytes(gen.rdata) + bytes(imports_at - len(gen.rdata)) + table
    sections = [(b'.text', bytes(gen.code), len(gen.code), 0x60000020),
                (b'.data', rdata, len(rdata), 0xC0000040)]
    bss_rva = rdata_rva + up(len(rdata), SECT)
    if gen.bss_size:
        sections.append((b'.bss', b'', gen.bss_size, 0xC0000080))
    rsrc_rva = bss_rva + up(gen.bss_size, SECT)
    rsrc = icon_section(icon, rsrc_rva) if icon else b''
    if rsrc:
        sections.append((b'.rsrc', rsrc, len(rsrc), 0x40000040))

    code = bytearray(gen.code)
    for at, kind, target in gen.fixups:
        rva = {'label': lambda: text_rva + gen.labels[target],
               'rdata': lambda: rdata_rva + target,
               'bss': lambda: bss_rva + target,
               'import': lambda: slots[target]}[kind]()
        struct.pack_into('<i', code, at, rva - (text_rva + at + 4))
    sections[0] = (b'.text', bytes(code), len(code), 0x60000020)

    headers = up(0x80 + 24 + 240 + 40 * len(sections), FILE)
    rva, off, heads, body = SECT, headers, b'', b''
    for name, data, vsize, flags in sections:
        raw = data + bytes(-len(data) % FILE)
        heads += struct.pack('<8sIIIIIIHHI', name, vsize, rva, len(raw),
                             off if raw else 0, 0, 0, 0, 0, flags)
        body += raw
        off += len(raw)
        rva += up(vsize, SECT)

    dirs = [(0, 0)] * 16
    dirs[1] = (rdata_rva + imports_at, len(table))
    if rsrc:
        dirs[2] = (rsrc_rva, len(rsrc))
    optional = struct.pack(
        '<HBBIIIIIQIIHHHHHHIIIIHHQQQQII', 0x20B, 1, 0, up(len(code), FILE),
        up(len(rdata), FILE), up(gen.bss_size, FILE), text_rva + entry, text_rva,
        BASE, SECT, FILE, 6, 0, 0, 0, 6, 0, 0, rva, headers, 0, 2 if gui else 3,
        0x8100, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    optional += b''.join(struct.pack('<II', *d) for d in dirs)
    coff = struct.pack('<4sHHIIIHH', b'PE\0\0', 0x8664, len(sections), 0, 0, 0,
                       len(optional), 0x0023)
    dos = b'MZ' + bytes(58) + struct.pack('<I', 0x80) + bytes(64)
    out = dos + coff + optional + heads
    return out + bytes(headers - len(out)) + body
