"""检查成品镜像：有没有程序静态/延迟导入了被精简掉的 DLL。
  python build\\depcheck.py            检查 out\\boot.wim 与基底的差异
"""
import os, re, struct, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'build'))
from pe import apiset_map, export_names, import_symbols, imports


def added_files(base, img):
    return [k for k, f in img.files.items() if not f[3] and re.match(r'^/windows/(system32|syswow64)/[^/]+\.(dll|exe|ocx|cpl|drv)$', k)
            and (k not in base.files or base.files[k][1] != f[1])]


def symbols(img, inst_files, tmp):
    """函数级校验：补入或替换的文件所需的每个函数，镜像里的目标 DLL 必须真的导出。"""
    apis = apiset_map(os.path.join(tmp, 'Windows', 'System32', 'apisetschema.dll')); cache, bad = {}, {}
    for k in inst_files:                                          # comctl32 由 WinSxS 并行程序集提供，不查
        d = os.path.join(tmp, *k.split('/')[1:-1]); f = os.path.join(tmp, *k.split('/')[1:])
        if not os.path.exists(f) or not imports(f): continue
        for dll, fn in import_symbols(f).items():
            if dll == 'comctl32.dll': continue
            hosts = apis.get(dll.rsplit('-', 1)[0], []) if dll.startswith(('api-ms-', 'ext-ms-')) else [dll]
            have = set()
            for h in hosts:
                p = os.path.join(d, h)
                if p not in cache: cache[p] = export_names(p) if os.path.exists(p) else set()
                have |= cache[p]
            if hosts and (m := fn - have): bad[(os.path.basename(k), k.split('/')[2], dll)] = sorted(m)
    print(f'函数级校验：{len(inst_files)} 个补入文件，{len(bad)} 处缺失')
    for (f, d, dll), m in sorted(bad.items()): print(f'   {d}\\{f} 需要 {dll} 的 {", ".join(m[:6])}{" …" if len(m) > 6 else ""}')


def main():
    from build import A, Wim, P, wipe
    base, img = Wim(P('cache', 'Winre.wim')), Wim(P('out', 'boot.wim'))
    sysdll = lambda w, d: {os.path.basename(k) for k in w.files if re.match(rf'^/windows/{d}/[^/]+\.(dll|exe|drv|sys|ocx|cpl)$', k)}
    res = {}
    tmp = P('work', 'dep')
    wipe(tmp)
    want = [f[0] for k, f in img.files.items() if not f[3] and re.match(r'^(/windows/(system32|syswow64)/([^/]+|wbem/[^/]+|drivers/[^/]+|dism/[^/]+)|/sources/recovery/[^/]+)\.(dll|exe|drv|sys|ocx|cpl|efi)$', k)]
    img.extract(want, tmp)
    for arch, d in ((A['mach'], 'system32'), (0x14c, 'syswow64')):
        gone = sysdll(base, d) - sysdll(img, d)
        for r, _, fs in [*os.walk(os.path.join(tmp, 'Windows', d)), *(os.walk(os.path.join(tmp, 'sources')) if d == 'system32' else ())]:
            for f in fs:
                x = imports(os.path.join(r, f))
                if not x or x[0] != arch: continue
                for kind, s in (('静态', x[1]), ('延迟', x[2])):
                    for n in s & gone: res.setdefault((d, kind, n), []).append(f.lower())
    symbols(img, inst_files=added_files(base, img), tmp=tmp)
    wipe(tmp)
    for (d, kind, n), u in sorted(res.items(), key=lambda t: (t[0][0], t[0][1] != '静态', t[0][2])):
        print(f'{d:9} {kind} {n:32} <- {" ".join(sorted(u)[:14])}{" …" if len(u) > 14 else ""}')
    print('共', len(res), '项；静态缺失会导致对应程序无法启动，延迟缺失只影响个别功能')


if __name__ == '__main__':
    main()
