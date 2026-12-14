"""最小的 ISO9660 + Joliet + El Torito（无仿真）生成器，按 Windows 2003 原版光盘的格式：

- ISO9660 文件名不带“;1”版本号，允许长文件名（和微软 CDIMAGE 一样）。2003 的光盘引导扇区和 SETUPLDR
  按这种名字查找 \\I386\\SETUPLDR.BIN，Windows 自带的 IMAPI 一定会加“;1”，所以用不了。
- 同时写 Joliet，Windows 里看到的是原始大小写的文件名。名字最长 110 个字符（标准是 64，见 Node.joliet_id）。

  python build\\isowriter.py <目录> <输出.iso> [--boot 引导扇区文件] [--label 卷标]
"""
import argparse, os, struct, time

SECTOR = 2048


def both16(v): return struct.pack('<H', v) + struct.pack('>H', v)
def both32(v): return struct.pack('<I', v) + struct.pack('>I', v)


def dtime(t):
    g = time.localtime(t); off = -(time.altzone if g.tm_isdst else time.timezone) // 900
    return bytes([g.tm_year - 1900, g.tm_mon, g.tm_mday, g.tm_hour, g.tm_min, g.tm_sec, off & 0xFF])


def vtime(t):
    g = time.localtime(t); off = -(time.altzone if g.tm_isdst else time.timezone) // 900
    return time.strftime('%Y%m%d%H%M%S00', g).encode() + bytes([off & 0xFF])


class Node:
    def __init__(self, path, name, parent):
        self.path, self.name, self.parent, self.isdir = path, name, parent, os.path.isdir(path)
        self.kids, self.lba, self.size, self.jlba, self.jsize = [], 0, 0 if self.isdir else os.path.getsize(path), 0, 0
        self.mtime = os.path.getmtime(path)

    def iso_id(self):
        n = self.name.upper().encode('ascii', 'replace')
        if len(n) > 180: raise ValueError(f'文件名太长（ISO9660 最多 180 字节）：{self.path}')
        return n

    def joliet_id(self):
        # Joliet 标准只允许 64 个字符，但 WinSxS 里的程序集名常有八九十个字符，截断后程序集就找不到了（还会重名）。
        # 和 mkisofs -joliet-long 一样放宽：一条目录记录最多 255 字节，名字最多 110 个字符，2003 的光盘驱动能读
        if len(self.name) > 110: raise ValueError(f'文件名超过 110 个字符，光盘上存不下：{self.path}')
        return self.name.encode('utf-16-be')


def scan(path, name='', parent=None):
    n = Node(path, name, parent)
    if n.isdir:
        for e in os.listdir(path): n.kids.append(scan(os.path.join(path, e), e, n))
    return n


def dirrec(ident, lba, size, mtime, isdir):
    r = bytearray(33 + len(ident) + (0 if len(ident) % 2 else 1))
    r[0] = len(r); r[2:10] = both32(lba); r[10:18] = both32(size); r[18:25] = dtime(mtime); r[25] = 2 if isdir else 0
    r[28:32] = both16(1); r[32] = len(ident); r[33:33 + len(ident)] = ident                    # 卷序号
    return bytes(r)


def dir_records(node, joliet):
    key = (lambda c: c.joliet_id()) if joliet else (lambda c: c.iso_id())
    me = (node.jlba, node.jsize) if joliet else (node.lba, node.size)
    par = node.parent or node; pp = (par.jlba, par.jsize) if joliet else (par.lba, par.size)
    recs = [dirrec(b'\0', *me, node.mtime, True), dirrec(b'\1', *pp, par.mtime, True)]
    for c in sorted(node.kids, key=key):
        loc = ((c.jlba, c.jsize) if joliet else (c.lba, c.size)) if c.isdir else (c.lba, c.size)
        recs.append(dirrec(key(c), *loc, c.mtime, c.isdir))
    return recs


def pack_records(recs):
    """目录记录不能跨扇区"""
    out = bytearray()
    for r in recs:
        if len(out) % SECTOR + len(r) > SECTOR: out += bytes(SECTOR - len(out) % SECTOR)
        out += r
    return bytes(out) + bytes(-len(out) % SECTOR)


def all_dirs(root):
    """路径表顺序：按层级，再按父目录编号，再按名字"""
    order, level = [root], [root]
    while level:
        nxt = []
        for d in level: nxt += sorted([c for c in d.kids if c.isdir], key=lambda c: c.iso_id())
        order += nxt; level = nxt
    return order


def path_table(dirs, joliet, big):
    num = {id(d): i + 1 for i, d in enumerate(dirs)}; out = bytearray()
    for d in dirs:
        ident = b'\0' if d is dirs[0] else (d.joliet_id() if joliet else d.iso_id())
        loc = d.jlba if joliet else d.lba; par = num[id(d.parent)] if d.parent else 1
        out += bytes([len(ident), 0]) + (struct.pack('>IH', loc, par) if big else struct.pack('<IH', loc, par)) + ident + (b'\0' if len(ident) % 2 else b'')
    return bytes(out)


def write_iso(src, out, boot=None, label='CDROM', pad=0, boot_file=None):
    """boot：单独的引导映像（不出现在文件系统里，2003 的 etfsboot 就这样用）。
    boot_file：改用光盘里的这个文件（相对 src 的路径）当引导映像，并写入引导信息表（同 mkisofs -boot-info-table）；
    ISOLINUX 要这样：它按信息表找到自己，再从自己所在的目录读配置和模块。
    pad：结尾补的空白扇区数。刻成 CD 时按“一次写一轨”（TAO）方式刻录，结尾两个扇区通常读不出来，
    刻盘用的镜像补 150 个（300 KB，和 mkisofs -pad 一样），并计入卷大小"""
    root = scan(src); dirs = all_dirs(root); files = []
    stack = [root]
    while stack:
        d = stack.pop(); files += [c for c in d.kids if not c.isdir]; stack += [c for c in d.kids if c.isdir]
    # 布局：0-15 系统区，16 PVD，17 引导记录，18 Joliet，19 结束符，20 引导目录，21 起引导扇区
    if boot_file: boot = None
    lba = 20; cat_lba = lba if (boot or boot_file) else 0
    if boot_file: lba += 1
    if boot: lba += 1; boot_lba = lba; boot_data = open(boot, 'rb').read(); lba += (len(boot_data) + SECTOR - 1) // SECTOR
    # 路径表大小与目录大小要先算：先给目录占位，按记录数估算
    for joliet in (False, True):
        for d in dirs:
            size = len(pack_records(dir_records(d, joliet)))
            if joliet: d.jsize = size
            else: d.size = size
    ptl = len(path_table(dirs, False, False)); ptj = len(path_table(dirs, True, False)); sec = lambda n: (n + SECTOR - 1) // SECTOR
    pt = {}
    for k, n in (('il', ptl), ('im', ptl), ('jl', ptj), ('jm', ptj)): pt[k] = lba; lba += sec(n)
    for d in dirs: d.lba = lba; lba += d.size // SECTOR
    for d in dirs: d.jlba = lba; lba += d.jsize // SECTOR
    for f in sorted(files, key=lambda f: f.path.lower()): f.lba = lba; lba += sec(f.size) if f.size else 0
    bnode = None
    if boot_file:
        want = os.path.normcase(os.path.abspath(os.path.join(src, boot_file)))
        bnode = next(f for f in files if os.path.normcase(os.path.abspath(f.path)) == want); boot_lba = bnode.lba
    total = lba + pad; now = time.time()
    with open(out, 'wb') as o:
        o.truncate(total * SECTOR)
        def put(at, data): o.seek(at * SECTOR); o.write(data)
        def vd(t, joliet):
            v = bytearray(SECTOR); v[0] = t; v[1:6] = b'CD001'; v[6] = 1
            if joliet: enc = lambda s, n: (s + ' ' * n).encode('utf-16-be')[:n]               # Joliet 用 UCS-2 空格补齐
            else: enc = lambda s, n: s.encode('ascii').ljust(n, b' ')[:n]
            v[8:40] = enc('', 32); v[40:72] = enc(label, 32); v[80:88] = both32(total)
            if joliet: v[88:91] = b'%/E'
            v[120:124] = both16(1); v[124:128] = both16(1); v[128:132] = both16(SECTOR)
            v[132:140] = both32(ptj if joliet else ptl)
            v[140:144] = struct.pack('<I', pt['jl' if joliet else 'il']); v[148:152] = struct.pack('>I', pt['jm' if joliet else 'im'])
            v[156:190] = dirrec(b'\0', root.jlba if joliet else root.lba, root.jsize if joliet else root.size, root.mtime, True)
            for a, n in ((190, 128), (318, 128), (446, 128), (574, 128), (702, 37), (739, 37), (776, 37)): v[a:a + n] = enc('', n)
            v[813:830] = vtime(now); v[830:847] = vtime(now); v[847:864] = b'0' * 16 + b'\0'; v[864:881] = b'0' * 16 + b'\0'; v[881] = 1
            return bytes(v)
        put(16, vd(1, False))
        if boot or boot_file:
            b = bytearray(SECTOR); b[0] = 0; b[1:6] = b'CD001'; b[6] = 1; b[7:39] = b'EL TORITO SPECIFICATION'.ljust(32, b'\0'); b[0x47:0x4B] = struct.pack('<I', cat_lba)
            put(17, bytes(b))
            c = bytearray(SECTOR); c[0] = 1; c[0x1E] = 0x55; c[0x1F] = 0xAA
            c[0x1C:0x1E] = struct.pack('<H', (-sum(struct.unpack('<16H', bytes(c[:32])))) & 0xFFFF)
            c[32] = 0x88; c[33] = 0; c[34:36] = struct.pack('<H', 0); c[38:40] = struct.pack('<H', 4); c[40:44] = struct.pack('<I', boot_lba)
            put(cat_lba, bytes(c))
            if boot: put(boot_lba, boot_data)
        put(18 if (boot or boot_file) else 17, vd(2, True))
        t = bytearray(SECTOR); t[0] = 255; t[1:6] = b'CD001'; t[6] = 1; put(19 if (boot or boot_file) else 18, bytes(t))
        put(pt['il'], path_table(dirs, False, False)); put(pt['im'], path_table(dirs, False, True))
        put(pt['jl'], path_table(dirs, True, False)); put(pt['jm'], path_table(dirs, True, True))
        for d in dirs: put(d.lba, pack_records(dir_records(d, False))); put(d.jlba, pack_records(dir_records(d, True)))
        for f in files:
            o.seek(f.lba * SECTOR)
            if f is bnode:                                                     # 引导信息表：偏移 8 起，PVD 位置、自身位置、长度、从 64 字节起按 32 位相加的校验和
                d = bytearray(open(f.path, 'rb').read()); d += b'\0' * (-len(d) % 4)
                csum = sum(struct.unpack_from(f'<{(len(d) - 64) // 4}I', d, 64)) & 0xFFFFFFFF
                d[8:64] = struct.pack('<4I', 16, f.lba, f.size, csum) + bytes(40); o.write(bytes(d[:f.size])); continue
            with open(f.path, 'rb') as s:
                while (buf := s.read(1 << 20)): o.write(buf)
    return total * SECTOR


if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('src'); a.add_argument('out'); a.add_argument('--boot'); a.add_argument('--label', default='CDROM'); a = a.parse_args()
    print(a.out, f'{write_iso(a.src, a.out, a.boot, a.label) / 1048576:.1f} MB')
