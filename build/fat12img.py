"""生成 FAT12 映像（可含子目录），给光盘当 El Torito 的 UEFI 引导映像用。

    from fat12img import make
    make(输出路径, {'EFI/BOOT/BOOTX64.EFI': 数据, 'SHELLX64.EFI': 数据}, label='EFISECTOR')

能放下时用 2.88 MB 软盘的标准参数（固件兼容性最好）；放不下就加大簇，扇区数照算。
文件名必须是 8.3 格式（大写），只写短文件名目录项。
"""
import math, struct, time

BPS = 512


def _dostime(t):
    lt = time.localtime(t)
    return (lt.tm_hour << 11 | lt.tm_min << 5 | lt.tm_sec // 2), ((lt.tm_year - 1980) << 9 | lt.tm_mon << 5 | lt.tm_mday)


def _name83(n):
    base, _, ext = n.upper().partition('.')
    if not (1 <= len(base) <= 8 and len(ext) <= 3): raise ValueError(f'不是 8.3 文件名：{n}')
    return base.ljust(8).encode('ascii') + ext.ljust(3).encode('ascii')


def _entry(name, attr, clus, size, now):
    tm, dt = _dostime(now)
    return name + bytes([attr, 0, 0]) + struct.pack('<HHHHHHHI', tm, dt, dt, 0, tm, dt, clus, size)


def make(path, files, label='EFISECTOR'):
    now = time.time()
    # 目录树：{名字: 子树或 bytes}
    tree = {}
    for p, data in files.items():
        node = tree; parts = p.replace('\\', '/').split('/')
        for d in parts[:-1]: node = node.setdefault(d.upper(), {})
        node[parts[-1].upper()] = data

    def need_clusters(spc):
        csize = spc * BPS; n = 0
        def walk(node, is_root):
            nonlocal n
            if not is_root: n += math.ceil((len(node) + 2) * 32 / csize)       # 子目录：. 和 .. 加子项
            for v in node.values():
                if isinstance(v, dict): walk(v, False)
                else: n += math.ceil(len(v) / csize)
        walk(tree, True); return n

    # 2.88 MB 软盘：每簇 2 扇区、根目录 240 项、每个 FAT 9 扇区
    spc, nroot, total, media, spt, heads = 2, 240, 5760, 0xF0, 36, 2
    if need_clusters(spc) + 16 > (total - 1 - 2 * 9 - nroot * 32 // BPS) // spc:
        spc = 4
        while need_clusters(spc) + 64 > 4000: spc *= 2                           # FAT12 最多 4084 个簇
        clusters = need_clusters(spc) + 64; media, spt, heads = 0xF8, 63, 255
        total = 1 + 2 * 9 + nroot * 32 // BPS + clusters * spc
    fatsz = math.ceil(((total // spc) + 2) * 1.5 / BPS)
    root_sec = 1 + 2 * fatsz; data_sec = root_sec + nroot * 32 // BPS
    nclus = (total - data_sec) // spc
    if nclus >= 4085: raise ValueError('簇太多，不是 FAT12 了')
    img = bytearray(total * BPS)
    # 引导扇区（BPB）
    bs = bytearray(BPS)
    bs[0:3] = b'\xeb\x3c\x90'; bs[3:11] = b'MSDOS5.0'
    struct.pack_into('<HBHBHHBHHHII', bs, 11, BPS, spc, 1, 2, nroot, total if total < 65536 else 0, media, fatsz, spt, heads, 0,
                     0 if total < 65536 else total)
    bs[36] = 0; bs[38] = 0x29; struct.pack_into('<I', bs, 39, int(now) & 0xFFFFFFFF)
    bs[43:54] = label.upper().encode('ascii').ljust(11)[:11]; bs[54:62] = b'FAT12   '; bs[510:512] = b'\x55\xaa'
    img[0:BPS] = bs
    fat = [0] * (nclus + 2); fat[0] = 0xF00 | media; fat[1] = 0xFFF
    nxt = [2]

    def alloc(nbytes):
        n = max(1, math.ceil(nbytes / (spc * BPS))); first = nxt[0]
        if first + n > nclus + 2: raise ValueError('映像空间不够')
        for i in range(first, first + n - 1): fat[i] = i + 1
        fat[first + n - 1] = 0xFFF; nxt[0] += n
        return first

    def put(clus, data):
        o = (data_sec + (clus - 2) * spc) * BPS; img[o:o + len(data)] = data

    def write_dir(node, own, parent):
        ents = []
        if own: ents += [_entry(b'.          ', 0x10, own, 0, now), _entry(b'..         ', 0x10, parent, 0, now)]
        for name, v in sorted(node.items()):
            if isinstance(v, dict):
                c = alloc((len(v) + 2) * 32); put(c, write_dir(v, c, own)); ents.append(_entry(_name83(name), 0x10, c, 0, now))
            else:
                c = alloc(len(v)) if v else 0
                if v: put(c, v)
                ents.append(_entry(_name83(name), 0x20, c, len(v), now))
        return b''.join(ents)

    root = _entry(label.upper().encode('ascii').ljust(11)[:11], 0x08, 0, 0, now) + write_dir(tree, 0, 0)
    if len(root) > nroot * 32: raise ValueError('根目录项太多')
    img[root_sec * BPS:root_sec * BPS + len(root)] = root
    fb = bytearray(fatsz * BPS)
    for i, v in enumerate(fat):
        o = i * 3 // 2
        if i % 2 == 0: fb[o] = v & 0xFF; fb[o + 1] = (fb[o + 1] & 0xF0) | (v >> 8)
        else: fb[o] = (fb[o] & 0x0F) | ((v & 0x0F) << 4); fb[o + 1] = v >> 4
    for k in range(2): img[(1 + k * fatsz) * BPS:(1 + (k + 1) * fatsz) * BPS] = fb
    open(path, 'wb').write(img)
    return total * BPS
