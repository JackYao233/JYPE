"""测试用：在宿主机上生成 FAT32 磁盘镜像文件（不碰任何真实磁盘），给虚拟机当 U 盘或数据盘。

    python build\\fat32img.py 镜像 大小MB 文件... [--boot] [--start 63]

--boot 写入和 jyusb.exe 相同的引导代码（2003 的 MBR 和 FAT32 卷引导代码），分区设为活动分区，可直接启动；
不加则是一块没有引导代码、没有活动分区的 FAT32 盘（相当于刚格式化的 U 盘），用来测试 jyusb.exe。
文件放在根目录，名字必须是 8.3 格式。分区类型 0x0C（FAT32 LBA），簇 4 KB，保留扇区 32 个，备份引导扇区在第 6 扇区。
"""
import argparse, os, shutil, struct, sys, time

SPC, RSV, NFATS = 8, 32, 2


def chs(lba, heads=255, spt=63):
    c, r = divmod(lba, heads * spt); h, s = divmod(r, spt)
    if c > 1023: c, h, s = 1023, 254, 63
    return bytes((h, ((c >> 2) & 0xC0) | (s + 1), c & 0xFF))


def short_name(n):
    base, _, ext = n.upper().partition('.')
    assert 1 <= len(base) <= 8 and len(ext) <= 3, n
    return base.ljust(8).encode('ascii') + ext.ljust(3).encode('ascii')


def make(path, size_mb, files, boot=None, start=63, label='JYPE2003'):
    total = size_mb * 2048; count = total - start
    fatsz = -(-(count - RSV) // ((256 * SPC + NFATS) // 2))
    clusters = (count - RSV - NFATS * fatsz) // SPC
    if clusters < 65525: raise SystemExit('镜像太小，FAT32 至少要 65525 个簇')
    data0 = RSV + NFATS * fatsz                                                # 数据区起点（卷内扇区号），簇 2 在这里
    f = open(path, 'wb'); f.truncate(total * 512)

    def put(sector, data): f.seek(sector * 512); f.write(data)

    # MBR
    mbr = bytearray(512)
    if boot: mbr[:440] = boot[0]
    mbr[440:444] = struct.pack('<I', int(time.time()) & 0xFFFFFFFF)
    mbr[446:462] = bytes((0x80 if boot else 0,)) + chs(start) + b'\x0c' + chs(total - 1) + struct.pack('<II', start, count)
    mbr[510:512] = b'\x55\xaa'; put(0, mbr)
    # 引导扇区
    bpb = struct.pack('<8sHBHBHHBHHHII', b'MSWIN4.1', 512, SPC, RSV, NFATS, 0, 0, 0xF8, 0, 63, 255, start, count)
    bpb += struct.pack('<IHHIHH12sBBBI11s8s', fatsz, 0, 0, 2, 1, 6, bytes(12), 0x80, 0, 0x29, int(time.time()) & 0xFFFFFFFF,
                       label.upper().ljust(11).encode('ascii'), b'FAT32   ')
    s0 = bytearray(boot[1]) if boot else bytearray(b'\xeb\x58\x90' + bytes(509))
    s0[3:0x5A] = bpb; s0[510:512] = b'\x55\xaa'
    fsinfo = bytearray(512); fsinfo[0:4] = b'RRaA'; fsinfo[484:488] = b'rrAa'; fsinfo[508:512] = b'\x00\x00\x55\xaa'
    # FAT 和文件：根目录占簇 2，文件从簇 3 起连续存放
    fat = [0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF]; root = bytearray(SPC * 512)
    root[0:32] = label.upper().ljust(11).encode('ascii') + b'\x08' + bytes(20); e = 32
    for name, src in files:
        size = os.path.getsize(src); n = max(1, -(-size // (SPC * 512))); first = len(fat)
        fat += list(range(first + 1, first + n)) + [0x0FFFFFFF]
        root[e:e + 32] = short_name(name) + struct.pack('<BBBHHHHHHHI', 0x20, 0, 0, 0, 0x21, 0x21, first >> 16, 0, 0x21, first & 0xFFFF, size); e += 32
        with open(src, 'rb') as s:
            f.seek((start + data0 + (first - 2) * SPC) * 512); shutil.copyfileobj(s, f, 1 << 20)
    if len(fat) - 2 > clusters: raise SystemExit('镜像放不下这些文件')
    fsinfo[488:496] = struct.pack('<II', clusters - (len(fat) - 2), len(fat))
    for s, data in ((0, s0), (1, fsinfo), (6, s0), (7, fsinfo)): put(start + s, data)
    if boot: put(start + 12, boot[2])
    fatb = b''.join(struct.pack('<I', x) for x in fat)
    for i in range(NFATS): put(start + RSV + i * fatsz, fatb)
    put(start + data0, root)
    f.close()


def main():
    a = argparse.ArgumentParser(); a.add_argument('image'); a.add_argument('size', type=int); a.add_argument('files', nargs='*')
    a.add_argument('--boot', action='store_true'); a.add_argument('--start', type=int, default=63); a = a.parse_args()
    boot = None
    if a.boot:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import build_2003; boot = build_2003.boot_code()
    make(a.image, a.size, [(os.path.basename(p), p) for p in a.files], boot, a.start)


if __name__ == '__main__':
    main()
