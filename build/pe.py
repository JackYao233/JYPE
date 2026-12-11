"""PE 文件解析：导入表、API Set 映射、依赖闭包。"""
import hashlib, os, struct


def imports(path):
    """返回 (架构, 静态导入, 延迟导入)"""
    with open(path, 'rb') as f: d = f.read()
    if d[:2] != b'MZ' or len(d) < 0x100: return None
    pe = struct.unpack_from('<I', d, 0x3c)[0]
    if d[pe:pe + 4] != b'PE\0\0': return None
    mach, nsec, _, _, _, opt = struct.unpack_from('<HHIIIH', d, pe + 4)
    o = pe + 24; pe64 = struct.unpack_from('<H', d, o)[0] == 0x20b
    dd = o + (112 if pe64 else 96)
    secs = [struct.unpack_from('<IIII', d, o + opt + i * 40 + 8) for i in range(nsec)]

    def off(rva):
        for vs, va, rs, ro in secs:
            if va <= rva < va + max(vs, rs): return rva - va + ro
        return None

    def name(rva):
        p = off(rva)
        if p is None: return None
        return d[p:d.index(b'\0', p)].decode('latin-1').lower()
    out = [set(), set()]
    for k, (idx, step, pos) in enumerate(((1, 20, 12), (13, 32, 4))):
        rva, sz = struct.unpack_from('<II', d, dd + idx * 8)
        p = off(rva) if rva else None
        while p is not None and p + step <= len(d):
            n = struct.unpack_from('<I', d, p + pos)[0]
            if not n: break
            s = name(n)
            if s: out[k].add(s)
            p += step
    return mach, out[0], out[1]


def apiset_map(path):
    """解析 apisetschema.dll（版本 6）：api-ms-win-xxx-l1-1 -> 真正的宿主 DLL"""
    d = open(path, 'rb').read(); pe = struct.unpack_from('<I', d, 0x3c)[0]
    n, opt = struct.unpack_from('<H', d, pe + 6)[0], struct.unpack_from('<H', d, pe + 20)[0]
    for i in range(n):
        s = pe + 24 + opt + i * 40
        if d[s:s + 8].rstrip(b'\0') == b'.apiset':
            sz, o = struct.unpack_from('<II', d, s + 16); m = d[o:o + sz]; break
    ver, _, _, cnt, ent = struct.unpack_from('<IIIII', m, 0)
    assert ver == 6, f'apiset 版本 {ver}'
    st = lambda o, l: m[o:o + l].decode('utf-16le').lower(); r = {}
    for i in range(cnt):
        _, no, nl, hl, vo, vc = struct.unpack_from('<IIIIII', m, ent + i * 24)
        hosts = [struct.unpack_from('<IIIII', m, vo + j * 20) for j in range(vc)]
        r[st(no, hl)] = [st(h[3], h[4]) for h in hosts if h[4]]
    return r


def closure(seeds, folder, apis):
    """从 seeds 出发递归收集静态导入，返回 (文件名集合, 找不到的)"""
    files = {f.lower(): f for f in os.listdir(folder)}; seen, miss, todo = set(), set(), [s.lower() for s in seeds]
    while todo:
        n = todo.pop()
        if n in seen: continue
        if n.startswith(('api-ms-', 'ext-ms-')):
            todo += apis.get(n.rsplit('-', 1)[0], []); continue
        if n not in files: miss.add(n); continue
        seen.add(n); x = imports(os.path.join(folder, files[n]))
        if x: todo += x[1]
    return {files[n] for n in seen}, miss


def authenticode_hashes(path):
    """文件在签名目录（.cat）里登记的哈希：PE 用 Authenticode 摘要，其他文件用普通摘要。返回 (sha256, sha1, 是否内嵌签名)"""
    d = open(path, 'rb').read()
    if d[:2] != b'MZ': return hashlib.sha256(d).digest(), hashlib.sha1(d).digest(), False
    pe = struct.unpack_from('<I', d, 0x3c)[0]
    if d[pe:pe + 4] != b'PE\0\0': return hashlib.sha256(d).digest(), hashlib.sha1(d).digest(), False
    o = pe + 24; chk = o + 64; sec = o + (112 if struct.unpack_from('<H', d, o)[0] == 0x20b else 96) + 32
    va, sz = struct.unpack_from('<II', d, sec); end = va if va else len(d)
    body = d[:chk] + d[chk + 4:sec] + d[sec + 8:end]
    if not va and len(d) % 8: body += b'\0' * (8 - len(d) % 8)
    return hashlib.sha256(body).digest(), hashlib.sha1(body).digest(), bool(va)


def _layout(d):
    pe = struct.unpack_from('<I', d, 0x3c)[0]; n, opt = struct.unpack_from('<H', d, pe + 6)[0], struct.unpack_from('<H', d, pe + 20)[0]
    o = pe + 24; wide = struct.unpack_from('<H', d, o)[0] == 0x20b
    secs = [struct.unpack_from('<IIII', d, o + opt + i * 40 + 8) for i in range(n)]
    off = lambda r: next((r - va + ro for vs, va, rs, ro in secs if va <= r < va + max(vs, rs)), None)
    z = lambda r: d[off(r):d.index(b'\0', off(r))].decode('latin-1')
    return o + (112 if wide else 96), wide, off, z


def export_names(path):
    d = open(path, 'rb').read(); dd, _, off, z = _layout(d); e = struct.unpack_from('<I', d, dd)[0]
    if not e: return set()
    n, _, names = struct.unpack_from('<III', d, off(e) + 24)
    return {z(struct.unpack_from('<I', d, off(names) + 4 * i)[0]) for i in range(n)}


def import_symbols(path):
    """{dll: {函数名}}，只含静态导入、按名称的部分"""
    d = open(path, 'rb').read(); dd, wide, off, z = _layout(d); r, out = struct.unpack_from('<I', d, dd + 8)[0], {}
    if not r: return out
    p, w, fmt, top = off(r), 8 if wide else 4, '<Q' if wide else '<I', 63 if wide else 31
    while True:
        ilt, _, _, nm, iat = struct.unpack_from('<IIIII', d, p); p += 20
        if not nm: return out
        t, s = off(ilt or iat), out.setdefault(z(nm).lower(), set())
        while (v := struct.unpack_from(fmt, d, t)[0]):
            if not v >> top: s.add(z((v & 0x7fffffff) + 2))
            t += w
