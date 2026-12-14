"""JYPE 构建脚本。全程不挂载镜像、不需要管理员、不改动本机系统。

  python build\\build.py            完整构建（最大压缩）
  python build\\build.py --fast     调试用，不重新压缩基底
  python build\\build.py --arch arm64    构建 ARM64 版，配置在 config\\jype.arm64.toml，产物在 out\\arm64
产物在 out\\：boot.wim、usb\\（复制到 FAT32 U 盘即可启动），纯 PE 的 ISO 是 out\\JYPE_x64.iso / JYPE_ARM64.iso
"""
import argparse, fnmatch, hashlib, json, os, re, shutil, struct, subprocess, sys, time, tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'build'))
from hive import Hive, apply_reg, SZ
from pe import apiset_map, authenticode_hashes, closure

# 架构差异集中在这里。--arch 在导入时就要确定，make_disc.py 和 depcheck.py 也靠它
ARCHES = {
    'x64': dict(inf='amd64', mach=0x8664, efi='bootx64', winfsp='winfsp-x64', bios=True, cfg='jype.toml', sub=(), drivers='drivers', tools=('tools',)),
    'arm64': dict(inf='arm64', mach=0xaa64, efi='bootaa64', winfsp='winfsp-a64', bios=False, cfg='jype.arm64.toml', sub=('arm64',), drivers='drivers-arm64', tools=('tools', 'tools-arm64')),
}
ARCH = sys.argv[sys.argv.index('--arch') + 1] if '--arch' in sys.argv[:-1] else 'x64'
if ARCH not in ARCHES: sys.exit(f'不支持的架构 {ARCH}，可用：{" ".join(ARCHES)}')
A = ARCHES[ARCH]


def P(*a):
    """工程内的路径。ARM64 版的 cache / work / out 各自放在 arm64 子目录，不和 x64 版混在一起。"""
    return os.path.join(ROOT, a[0], *A['sub'], *a[1:]) if a[0] in ('cache', 'work', 'out') else os.path.join(ROOT, *a)


WIMLIB = P('build', 'bin', 'wimlib-imagex.exe')
T0 = time.time()


def say(*a): print(f'[{time.time() - T0:6.1f}s]', *a, flush=True)


def run(cmd, inp=None):
    r = subprocess.run(cmd, input=inp, capture_output=True)
    if r.returncode:
        out = (r.stdout + b'\n' + r.stderr).decode('utf-8', 'replace')
        sys.exit(f'命令失败（{r.returncode}）：{" ".join(map(str, cmd))[:400]}\n{out[-3000:]}')
    return r.stdout


def wipe(path):
    """删除构建目录里的旧内容，只允许 work / out 之下的子目录。"""
    path = os.path.abspath(path)
    assert path.startswith((P('work') + os.sep, P('out') + os.sep)), path
    def force(fn, f, _): os.chmod(f, 0o666); fn(f)          # 系统文件常带只读属性
    if os.path.isdir(path): shutil.rmtree(path, onexc=force)


def mirror(src, dst):
    """让 dst 与 src 一致。"""
    wipe(dst)
    if src: shutil.copytree(src, dst)
    else: os.makedirs(dst)


def glob_rx(p):
    p = p.replace('\\', '/').lower(); o = ''; i = 0
    while i < len(p):
        if p[i:i + 2] == '**': o += '.*'; i += 2
        elif p[i] == '*': o += '[^/]*'; i += 1
        elif p[i] == '?': o += '[^/]'; i += 1
        else: o += re.escape(p[i]); i += 1
    return re.compile(o + r'\Z')


def lines(path):
    with open(path, encoding='utf-8-sig') as f:
        return [s.replace('{arch}', A['inf']) for s in (x.strip() for x in f) if s and not s.startswith('#')]


class Wim:
    """WIM 内容清单：path(小写) -> (原始路径, sha1, 压缩大小, 是否目录)"""
    def __init__(self, path, index=1):
        self.path, self.index, self.files, cur = path, index, {}, None
        txt = run([WIMLIB, 'dir', path, str(index), '--detailed']).decode('utf-8', 'replace')
        for l in txt.splitlines():
            if l.startswith('Full Path'):
                cur = [l.split('"', 1)[1].rstrip().rstrip('"').replace('\\', '/'), None, 0, False]
                self.files[cur[0].lower()] = cur
            elif cur is None: continue
            elif 'ATTRIBUTE_DIRECTORY' in l: cur[3] = True
            elif l.startswith('Hash') and cur[1] is None: cur[1] = l.split('0x')[1].strip()
            elif l.startswith('Compressed size') and not cur[2]: cur[2] = int(l.split('=')[1].split()[0])

    def __contains__(self, p): return p.lower() in self.files

    def size(self):
        return sum({f[1]: f[2] for f in self.files.values() if not f[3]}.values())

    def extract(self, paths, dest):
        os.makedirs(dest, exist_ok=True)
        lst = os.path.join(dest, '.list')
        with open(lst, 'w', encoding='utf-8', newline='\n') as f:
            f.writelines(p + '\n' for p in paths)
        run([WIMLIB, 'extract', self.path, str(self.index), '@' + lst, '--dest-dir=' + dest, '--no-acls', '--preserve-dir-structure'])
        os.remove(lst)


# ------------------------------------------------------------------ 步骤

def prepare_sources(cfg):
    """从 ISO 取 install.wim / WinRE / 启动文件，结果缓存在 cache\\。"""
    iso, z = cfg['source']['iso'], cfg['source']['seven_zip']
    st = os.stat(iso); key = f'{iso}|{st.st_size}|{int(st.st_mtime)}'
    stamp = P('cache', 'source.json')
    if os.path.exists(stamp) and json.load(open(stamp, encoding='utf-8')).get('key') == key:
        say('使用缓存的 Windows 源'); return
    say('从 ISO 提取 Windows 源（只在第一次或更换 ISO 时执行）')
    os.makedirs(P('cache'), exist_ok=True)
    run([z, 'x', iso, '-o' + P('cache', 'iso'), '-y', 'sources/install.wim', 'boot', 'efi', 'bootmgr', 'bootmgr.efi'])
    w = P('cache', 'iso', 'sources', 'install.wim')
    run([WIMLIB, 'extract', w, '1', '/Windows/System32/Recovery/Winre.wim', '--dest-dir=' + P('cache'), '--no-acls'])
    json.dump({'key': key}, open(stamp, 'w', encoding='utf-8'))


def pe_signers(path):
    """读取 PE 内嵌签名的证书使用者名称，用来确认启动文件由哪个 CA 签发。"""
    d = open(path, 'rb').read(); o = int.from_bytes(d[0x3c:0x40], 'little') + 24 + 112 + 32
    va, sz = int.from_bytes(d[o:o + 4], 'little'), int.from_bytes(d[o + 4:o + 8], 'little')
    sig = d[va:va + sz]
    return [c for c in (b'Windows UEFI CA 2023', b'Microsoft Windows Production PCA 2011') if c in sig]


def compile_prog(cfg, name, libs, includes=(), rc=None, extra=()):
    src, out = P('src', name + '.cpp'), P('work', name + '.exe')
    deps = [src] + [os.path.join(P('src'), f) for f in os.listdir(P('src')) if f.endswith(('.h', '.rc', '.manifest'))]
    if os.path.exists(out) and os.path.getmtime(out) > max(map(os.path.getmtime, deps)): return out
    gxx = cfg['source']['gxx']; env = dict(os.environ, PATH=os.path.dirname(gxx) + os.pathsep + os.environ['PATH']); res = []
    if rc:
        res = [P('work', name + '.res.o')]
        r = subprocess.run([gxx.replace('g++.exe', 'windres.exe'), rc, res[0]], cwd=P('src'), env=env, capture_output=True, text=True)
        if r.returncode: sys.exit(r.stderr)
    # GCC 工具链的静态库是 UCRT 版，必须显式指定，否则默认链接 msvcrt 会缺符号。llvm-mingw 默认就是 UCRT，不认这个参数
    r = subprocess.run([gxx, '-Os', '-s', '-municode', '-mwindows', '-static', *(['-mcrtdll=ucrt'] if ARCH == 'x64' else []), '-Wall', '-Wno-unknown-pragmas', '-Wno-multichar', '-Wno-misleading-indentation', '-Wno-parentheses',
                        '-DUNICODE', '-D_UNICODE', '-I', P('src'), src, *res, *extra, '-o', out, *['-l' + l for l in libs]], env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if r.returncode: sys.exit(r.stderr)
    if r.stderr.strip(): print(r.stderr)
    say(f'编译 {name}.exe {os.path.getsize(out) // 1024} KB'); return out


def compile_init(cfg):
    return compile_prog(cfg, 'jypeinit', ['gdiplus', 'setupapi', 'cfgmgr32', 'ole32', 'uuid', 'shell32', 'advapi32'])


def compile_disk(cfg):
    return compile_prog(cfg, 'jydisk', ['ole32', 'oleaut32', 'uuid', 'shell32', 'advapi32', 'comctl32', 'gdi32'], rc='jydisk.rc', extra=[P('src', 'winfsp', A['winfsp'] + '.lib')])


def removal_list(wim):
    rules = [(not r.startswith('!'), glob_rx(r.lstrip('!'))) for r in lines(P('config', 'remove.txt'))]
    drop = set()
    for k, f in wim.files.items():
        if f[3] or k == '/': continue
        hit = False
        for d, rx in rules:
            if rx.match(k): hit = d
        if hit: drop.add(k)
    # 整个目录都被清空时直接删目录，命令少很多
    alive = set()
    for k, f in wim.files.items():
        if not f[3] and k not in drop:
            while '/' in k[1:]:
                k = k.rsplit('/', 1)[0]; alive.add(k)
    keepdirs = {'/windows/winsxs', '/windows/servicing', '/windows/boot', '/windows/fonts', '/windows/temp', '/windows/winsxs/manifests'}
    had = set()
    for k in drop:
        d = k
        while '/' in d[1:]:
            d = d.rsplit('/', 1)[0]; had.add(d)
    dead = {d for d in had if d not in alive and d not in keepdirs}
    top = {d for d in dead if d.rsplit('/', 1)[0] not in dead}
    cmds = [wim.files[d][0] for d in sorted(top)]
    cmds += [wim.files[k][0] for k in sorted(drop) if not any(p in dead for p in _parents(k))]
    return cmds, drop


def _parents(k):
    while '/' in k[1:]:
        k = k.rsplit('/', 1)[0]; yield k


def windows_files(base, inst):
    """add_from_windows.txt -> 实际要补的文件列表，连同 mui / mun。"""
    names, skip, paths = lines(P('config', 'add_from_windows.txt')), [], []
    extra = P('config', f'add_from_windows.{ARCH}.txt')
    if os.path.exists(extra): names += lines(extra)
    for n in names:
        rep, n = n.startswith('='), n.lstrip('=')
        p = '/Windows/System32/' + n
        if p in base and not rep: continue
        if p not in inst: skip.append(n); continue
        paths.append(inst.files[p.lower()][0])
        for q in (f'/Windows/System32/zh-CN/{n}', f'/Windows/System32/zh-CN/{n}.mui', f'/Windows/SystemResources/{n}.mun', f'/Windows/System32/en-US/{n}'):
            if q in inst and (rep or q not in base): paths.append(inst.files[q.lower()][0])
    names = [n.lstrip('=') for n in names]
    if skip: say('install.wim 里没有，已跳过：', ' '.join(skip))
    return names, paths


def stage_wow64(base, inst):
    """WinRE 的 SysWOW64 缺 kernel32 等核心文件，32 位程序跑不了。这里换成按依赖计算出来的完整子集。"""
    seeds, out = lines(P('config', 'wow64.txt')), P('work', 'wow64'); mirror(None, out)
    if not seeds: return []
    tmp = P('work', 'wow_tmp'); mirror(None, tmp)
    inst.extract([f[0] for k, f in inst.files.items() if not f[3] and re.match(r'^/windows/syswow64/[^/]+\.(dll|exe|com|drv|ocx|tlb)$', k)]
                 + ['/Windows/System32/apisetschema.dll'], tmp)
    src = os.path.join(tmp, 'Windows', 'SysWOW64')
    # smss 会预加载 KnownDLLs 里的每个 32 位 DLL，缺了会在启动徽标处崩溃重启
    base.extract(['/Windows/System32/config/SYSTEM'], tmp)
    known = Hive(os.path.join(tmp, 'Windows', 'System32', 'config', 'SYSTEM'))
    names = {d.decode('utf-16le').strip('\0').lower() for _, d in known.values(r'ControlSet001\Control\Session Manager\KnownDLLs').values()}
    seeds += sorted(n for n in names if os.path.exists(os.path.join(src, n)))
    need, miss = closure(seeds, src, apiset_map(os.path.join(tmp, 'Windows', 'System32', 'apisetschema.dll')))
    need |= {f for f in os.listdir(src) if f.lower() in ('ntdll.dll', 'wow64con.dll')}
    dst = os.path.join(out, 'Windows', 'SysWOW64'); os.makedirs(os.path.join(dst, 'zh-CN'))
    for f in need: shutil.copy2(os.path.join(src, f), dst)
    mui = [inst.files[k][0] for f in need for k in (f'/windows/syswow64/zh-cn/{f.lower()}.mui', f'/windows/syswow64/{f.lower()}.mun') if k in inst.files]
    # 32 位并行程序集。isolationautomation 是 systemcompatible 的必需依赖，缺了所有 32 位程序都报“并行配置不正确”
    sxs = [f[0] for k, f in inst.files.items() if not f[3] and re.match(
        r'^/windows/winsxs/(manifests/)?x86_microsoft\.windows\.(common-controls|gdiplus|systemcompatible|isolationautomation|i\.\.utomation\.proxystub|c\.\.-controls\.resources_[^/]*_zh-cn)[_/.]?', k)
        and not re.match(r'^/windows/winsxs/[^/]+/[rf]/', k)]
    core = [p for p in ('/Windows/System32/wow64.dll', '/Windows/System32/wow64win.dll', '/Windows/System32/wow64cpu.dll', '/Windows/System32/wow64con.dll', '/Windows/System32/wow64base.dll',
                        '/Windows/System32/xtajit.dll', '/Windows/System32/xtajitse.dll') if p in inst and p not in base]      # 后两个是 ARM64 上模拟 x86 指令的
    inst.extract(mui + sxs + core, out)
    say(f'WOW64：{len(need)} 个文件' + (f'，系统里没有 {" ".join(sorted(miss))}' if miss else '') + (f'，补 64 位侧 {len(core)} 个' if core else ''))
    return sorted(need)


def merge_com(dst, src, added, root='Classes'):
    """补进来的 DLL 需要 COM 注册信息，从完整系统的注册表按文件名挑出来。"""
    dll = {os.path.basename(p).lower() for p in added if p.lower().endswith(('.dll', '.ocx'))}
    clsids, n = set(), 0
    have = {k.lower() for k in dst.subkeys(rf'{root}\CLSID')}
    for c in src.subkeys(rf'{root}\CLSID'):
        srv = src.get(rf'{root}\CLSID\{c}\InprocServer32')
        if isinstance(srv, str) and os.path.basename(srv.replace('/', '\\')).lower().strip('"') in dll:
            clsids.add(c.lower())
            if c.lower() not in have: dst.copy_from(src, rf'{root}\CLSID\{c}'); n += 1
    have, m = {k.lower() for k in dst.subkeys(rf'{root}\Interface')}, 0
    for i in src.subkeys(rf'{root}\Interface'):
        if i.lower() in have: continue
        ps = src.get(rf'{root}\Interface\{i}\ProxyStubClsid32')
        if isinstance(ps, str) and ps.lower() in clsids: dst.copy_from(src, rf'{root}\Interface\{i}'); m += 1
    say(f'补充 COM 注册（{root}）：{n} 个 CLSID，{m} 个 Interface')


def sync_sxs(dst, src):
    """32 位并行程序集除了文件，还要在 SideBySide\\Winners 登记版本，否则报“并行配置不正确”。
    只登记 work\\wow64 里真正带了清单文件的：登记了却没有文件，同样会报错。"""
    k, n = r'Microsoft\Windows\CurrentVersion\SideBySide\Winners', 0
    # 清单名 x86_<名称>_<公钥>_<版本>_<语言>_<哈希>.manifest，登记名少了 <版本>，且哈希不同
    have = {}
    for m in os.listdir(P('work', 'wow64', 'Windows', 'WinSxS', 'Manifests')):
        x = re.match(r'(x86_.+_[0-9a-f]{16})_([\d.]+)_([^_]+)_[0-9a-f]{16}\.manifest$', m.lower())
        if x: have.setdefault((x[1], x[3]), set()).add(x[2])
    for s in src.subkeys(k):
        x = re.match(r'(x86_.+_[0-9a-f]{16})_([^_]+)_[0-9a-f]{16}$', s.lower())
        if not x or (x[1], x[2]) not in have: continue
        for g in src.subkeys(k + '\\' + s):
            if src.get(rf'{k}\{s}\{g}') in have[(x[1], x[2])]: dst.copy_from(src, rf'{k}\{s}\{g}'); n += 1
            else: say('并行程序集版本对不上：', s, g, src.get(rf'{k}\{s}\{g}'))
    say(f'登记 32 位并行程序集 {n} 个')


def merge_typelib(dst, src, added):
    dll = {os.path.basename(p).lower() for p in added}; n = 0
    for g in src.subkeys(r'Classes\TypeLib'):
        for v in src.subkeys(rf'Classes\TypeLib\{g}'):
            hit = False
            for l in src.subkeys(rf'Classes\TypeLib\{g}\{v}'):
                for a in ('win32', 'win64'):
                    f = src.get(rf'Classes\TypeLib\{g}\{v}\{l}\{a}')
                    if isinstance(f, str) and re.sub(r'\\\d+$', '', f).rsplit('\\', 1)[-1].lower().strip('"') in dll: hit = True
            if hit and not dst.exists(rf'Classes\TypeLib\{g}\{v}'): dst.copy_from(src, rf'Classes\TypeLib\{g}\{v}'); n += 1
    say(f'补充类型库 {n} 个')


WOW_KEYS = [
    r'Microsoft\Windows\CurrentVersion\SMI',              # 清单里 dpiAware 等设置的 x86 登记，缺了声明 DPI 的 32 位程序全都起不来
    r'WOW6432Node\Microsoft\Command Processor', r'WOW6432Node\Microsoft\Windows Script Host',
    r'WOW6432Node\Microsoft\Windows\CurrentVersion\PropertySystem', r'WOW6432Node\Microsoft\Windows\CurrentVersion\Themes',
    r'WOW6432Node\Microsoft\Windows NT\CurrentVersion\Drivers32', r'WOW6432Node\Microsoft\Windows NT\CurrentVersion\Compatibility32',
]
EXTRA_KEYS = [                                           # MMC 管理单元与文件夹外壳
    r'Microsoft\MMC', r'Classes\mscfile', r'Classes\.msc', r'Classes\Folder', r'Classes\Directory', r'Classes\Drive',
    r'Classes\lnkfile', r'Classes\.lnk', r'Classes\exefile', r'Classes\.exe', r'Classes\cmdfile', r'Classes\.cmd', r'Classes\batfile', r'Classes\.bat',
    r'Classes\Msi.Package', r'Classes\.msi', r'Microsoft\Windows\CurrentVersion\Explorer\FolderDescriptions',
]


def edit_hives(base, inst, added, wow):
    h = P('work', 'hives'); mirror(None, h)
    base.extract([f'/Windows/System32/config/{n}' for n in ('SOFTWARE', 'SYSTEM', 'DEFAULT')], os.path.join(h, 'pe'))
    inst.extract(['/Windows/System32/config/SOFTWARE'], os.path.join(h, 'win'))
    d = os.path.join(h, 'pe', 'Windows', 'System32', 'config')
    soft, system, default = (Hive(os.path.join(d, n)) for n in ('SOFTWARE', 'SYSTEM', 'DEFAULT'))
    win = Hive(os.path.join(h, 'win', 'Windows', 'System32', 'config', 'SOFTWARE'))
    merge_com(soft, win, added)
    merge_typelib(soft, win, added + wow)
    if wow: merge_com(soft, win, wow, r'Classes\WOW6432Node'); sync_sxs(soft, win)
    # ARM64：告诉系统用 xtajit.dll 模拟 x86。x64 程序的模拟不用登记，WinRE 自带
    for k in EXTRA_KEYS + (WOW_KEYS + ([r'Microsoft\Wow64'] if ARCH == 'arm64' else []) if wow else []):
        if win.exists(k): soft.copy_from(win, k)
    n = apply_reg(open(P('config', 'registry.reg'), encoding='utf-8-sig').read(),
                  {r'HKEY_LOCAL_MACHINE\SOFTWARE': soft, r'HKEY_LOCAL_MACHINE\SYSTEM': system, r'HKEY_USERS\.DEFAULT': default})
    for x in (soft, system, default): x.save()
    say(f'registry.reg 写入 {n} 个值'); return d


CATDIR = '/windows/system32/catroot/{f750e6c3-38ee-11d1-85e5-00c04fc295ee}/'


def stage_catalogs(base, inst, folders):
    """系统文件的签名大多不内嵌，而是登记在 CatRoot 的 .cat 里。受保护进程（smss 等）和驱动安装都会校验，
    所以从 install.wim 取来的文件必须带上所属的签名目录。"""
    tmp, out = P('work', 'cat_tmp'), P('work', 'catalogs'); mirror(None, tmp); mirror(None, out)
    have = {f[1] for k, f in base.files.items() if k.startswith(CATDIR)}
    inst.extract([f[0] for k, f in inst.files.items() if k.startswith(CATDIR) and not f[3]], tmp)
    cats = []
    for d, _, fs in os.walk(tmp):
        for f in fs:
            p = os.path.join(d, f); x = open(p, 'rb').read(); cats.append((hashlib.sha1(x).hexdigest() in have, len(x), p, x))
    cats.sort(key=lambda c: (not c[0], c[1]))                 # 优先用 PE 已有的，其次用体积小的
    todo, use, lost = [], {}, []
    for fo in folders:
        for d, _, fs in os.walk(fo):
            todo += [os.path.join(d, f) for f in fs if f.lower().endswith(('.dll', '.exe', '.sys', '.drv', '.ocx', '.cpl', '.inf', '.com'))]
    for f in todo:
        a, b, emb = authenticode_hashes(f)
        for c in list(use.values()) + cats:
            if a in c[3] or b in c[3]: use[c[2]] = c; break
        else:
            if not emb: lost.append(os.path.basename(f))
    dst = os.path.join(out, 'Windows', 'System32', 'CatRoot', '{F750E6C3-38EE-11D1-85E5-00C04FC295EE}'); os.makedirs(dst)
    for had, _, p, _ in use.values():
        if not had: shutil.copy2(p, dst)
    n = os.listdir(dst); say(f'签名目录：{len(todo)} 个文件 -> 补 {len(n)} 个 .cat，{sum(os.path.getsize(os.path.join(dst, x)) for x in n) / 1e6:.1f} MB')
    if lost: say('没有找到签名的文件：', ' '.join(lost[:20]))
    return out


def stage_drivers(cfg, base, inst):
    """系统自带的网卡驱动原生并入 PE（文件 + 签名目录 + DRIVERS 数据库），开机由即插即用直接识别。
    第三方驱动放在 X:\\Drivers，由 jypeinit 按硬件加载。"""
    root = '/windows/system32/driverstore/filerepository/'
    rx = re.compile('^' + re.escape(root) + r'([^/]+?)\.inf_' + A['inf'] + r'_[^/]+$')
    pkgs = {m[1]: f[0] for k, f in inst.files.items() for m in [rx.match(k)] if m and f[3]}
    inbox = {m[1] for k in base.files for m in [rx.match(k)] if m}
    names = cfg['drivers']['inbox']
    miss = [n for n in names if n not in pkgs]
    if miss: sys.exit('install.wim 里没有的驱动：' + ' '.join(miss))
    have = [n for n in names if n in inbox]; take = [n for n in names if n not in inbox]
    if have: say('基底已内置，跳过：', ' '.join(have))

    out = P('work', 'inbox'); mirror(None, out)
    inst.extract([pkgs[n] for n in take], out)
    rep = os.path.join(out, 'Windows', 'System32', 'DriverStore', 'FileRepository'); os.makedirs(os.path.join(out, 'Windows', 'INF'))
    for n in take: shutil.copy2(os.path.join(rep, os.path.basename(pkgs[n]), n + '.inf'), os.path.join(out, 'Windows', 'INF'))

    # 驱动数据库
    h = P('work', 'drvhive'); mirror(None, h)
    base.extract(['/Windows/System32/config/DRIVERS'], os.path.join(h, 'pe')); inst.extract(['/Windows/System32/config/DRIVERS'], os.path.join(h, 'win'))
    hp = [os.path.join(h, x, 'Windows', 'System32', 'config', 'DRIVERS') for x in ('pe', 'win')]
    dst, src = Hive(hp[0]), Hive(hp[1]); infs = {n + '.inf' for n in take}; cnt = 0
    for n in take:
        dst.copy_from(src, rf'DriverDatabase\DriverInfFiles\{n}.inf')
        dst.copy_from(src, rf'DriverDatabase\DriverPackages\{os.path.basename(pkgs[n])}')
    stack = [r'DriverDatabase\DeviceIds', r'DriverDatabase\DriverFiles']
    while stack:
        k = stack.pop(); stack += [k + '\\' + s for s in src.subkeys(k)]
        for v, (ty, d) in src.values(k).items():
            if v.lower() in infs: dst.set(k, v, ty, d); cnt += 1
    dst.save()
    say(f'原生并入 {len(take)} 个网卡驱动，{cnt} 条硬件 ID')

    skip = shutil.ignore_patterns('*.PNF', '.gitkeep')
    mirror(None, P('work', 'drivers'))
    for s in ('storage', 'net'):
        if os.path.isdir(P(A['drivers'], s)): shutil.copytree(P(A['drivers'], s), P('work', 'drivers', s), ignore=skip)
    mirror(None, P('work', 'drivers_ext'))
    if os.path.isdir(P(A['drivers'], 'external')): shutil.copytree(P(A['drivers'], 'external'), P('work', 'drivers_ext'), ignore=skip, dirs_exist_ok=True)
    return hp[0]


def stage_tools(cfg):
    dst = P('work', 'tools'); mirror(None, dst)
    ex, keep = [glob_rx(x) for x in cfg['tools']['exclude']], [glob_rx(x) for x in cfg['tools']['keep']]
    for top in A['tools']:                                    # 先放通用的，再用本架构的覆盖。排除规则只管通用目录
        for d, _, fs in os.walk(P(top)):
            for f in fs:
                s = os.path.join(d, f); r = os.path.relpath(s, P(top)); k = r.replace('\\', '/').lower()
                if top == 'tools' and any(x.match(k) for x in ex) and not any(x.match(k) for x in keep): continue
                t = os.path.join(dst, r); os.makedirs(os.path.dirname(t), exist_ok=True); shutil.copy2(s, t)


def check_inf_match(init):
    """让 jypeinit 自己解析一遍所有第三方 INF，保证每个都能解析出硬件 ID，否则启动时永远匹配不到。"""
    out = P('work', 'inf.txt'); bad = []
    if ARCH != 'x64': init = os.path.join(ROOT, 'work', 'jypeinit.exe')       # 本机跑不了 ARM64 程序，借用 x64 版，解析代码是同一份
    for d in (P('work', 'drivers'), P('work', 'drivers_ext')):
        if not any(f.lower().endswith('.inf') for _, _, fs in os.walk(d) for f in fs): continue
        if not os.path.exists(init): sys.exit('请先构建一次 x64 版，INF 自检要用到它的 jypeinit.exe')
        run([init, '--selftest', d, out]); got = {l.split('|')[0].lower() for l in lines(out)}
        bad += [os.path.join(r, f) for r, _, fs in os.walk(d) for f in fs if f.lower().endswith('.inf') and os.path.join(r, f).lower() not in got]
    if bad: sys.exit('以下驱动解析不出硬件 ID，启动时不会被加载：\n' + '\n'.join(bad))
    say('第三方驱动 INF 自检通过')


def build_wim(cfg, fast):
    say('读取基底 WinRE 与 install.wim 清单')
    base, inst = Wim(P('cache', 'Winre.wim')), Wim(P('cache', 'iso', 'sources', 'install.wim'))
    say(f'基底 {base.size() / 1e6:.0f} MB')
    init = compile_init(cfg)
    names, added = windows_files(base, inst)
    stage = P('work', 'stage'); mirror(None, stage)
    inst.extract(added, stage)
    say(f'从 install.wim 补充 {len(added)} 个文件')
    wow = stage_wow64(base, inst)
    hives = edit_hives(base, inst, ['/Windows/System32/' + n for n in names], wow)
    drvhive = stage_drivers(cfg, base, inst); stage_tools(cfg); check_inf_match(init)
    shutil.copy2(compile_disk(cfg), P('work', 'tools', 'JYDisk'))
    catalogs = stage_catalogs(base, inst, [stage, P('work', 'wow64'), P('work', 'inbox')])

    if os.path.isdir(P('overlay')): shutil.copytree(P('overlay'), stage, dirs_exist_ok=True)
    j = os.path.join(stage, 'JYPE'); os.makedirs(j, exist_ok=True)
    shutil.copy2(init, j); shutil.copy2(P('config', 'shortcuts.txt'), j)
    with open(os.path.join(stage, 'Windows', 'System32', 'winpeshl.ini'), 'w', newline='\r\n') as f:
        f.write('[LaunchApps]\n%SYSTEMDRIVE%\\JYPE\\jypeinit.exe\n')

    cmds, drop = removal_list(base)
    say(f'精简：删除 {len(drop)} 个文件')
    q = lambda s: "'" + s + "'"
    up = [f'delete --force --recursive {q(c)}' for c in cmds]
    up += [f'add --no-acls {q(stage)} /', f'add --no-acls {q(P("work", "drivers"))} /Drivers', f'add --no-acls {q(P("work", "tools"))} /Tools']
    up += [f'add --no-acls {q(os.path.join(hives, n))} /Windows/System32/config/{n}' for n in ('SOFTWARE', 'SYSTEM', 'DEFAULT')]
    if wow: up.append(f'add --no-acls {q(P("work", "wow64"))} /')
    up += [f'add --no-acls {q(catalogs)} /', f'add --no-acls {q(P("work", "inbox"))} /', f'add --no-acls {q(drvhive)} /Windows/System32/config/DRIVERS']
    tmp, out = P('work', 'boot.tmp.wim'), P('out', 'boot.wim')
    for f in (tmp, out):
        if os.path.exists(f): os.remove(f)
    os.makedirs(P('out'), exist_ok=True)
    run([WIMLIB, 'export', base.path, '1', tmp, cfg['image']['name'], '--compress=LZX'])
    run([WIMLIB, 'update', tmp, '1'], '\n'.join(up).encode('utf-8'))
    say('写入最终镜像' + ('（快速）' if fast else '（最大压缩，需要几分钟）'))
    run([WIMLIB, 'export', tmp, '1', out, cfg['image']['name'], 'JYPE Windows PE', '--boot'] + (['--compress=LZX'] if fast else ['--compress=LZX:100', '--recompress']))
    n = cfg['image']['name']                                  # 不改的话会沿用 WinRE 的“Windows (TM) 10 Preinstallation Environment”
    run([WIMLIB, 'info', out, '1', '--image-property', f'DISPLAYNAME={n}', '--image-property', f'DISPLAYDESCRIPTION={n} Windows PE'])
    run([WIMLIB, 'verify', out])
    os.remove(tmp)
    say(f'boot.wim {os.path.getsize(out) / 1048576:.0f} MB，校验通过')
    return Wim(out)


EFI_SHELL_SHA = {'shellx64.efi': '4922d9885ac92d8ab58e5da4eb8ad6cbfbe651ea9cdc03a1ba67355e5ede83b1',
                 'shellaa64.efi': 'ce22900f22bce4e31edc26adc7bdb7608ece852d24370a9cf4095e4a2be5aa9e'}
FONTS = ('chs_boot', 'wgl4_boot', 'msyh_boot', 'msyhn_boot', 'segmono_boot', 'segoe_slboot', 'segoen_slboot')


def efi_shell():
    """本架构的 UEFI Shell：(文件名, 路径)，核对 SHA-256。没下载时返回 (文件名, None)，构建照常，只是不带 Shell"""
    shell = A['efi'].replace('boot', 'shell') + '.efi'                         # shellx64.efi / shellaa64.efi
    sp = os.path.join(ROOT, 'cache', 'dl', 'efishell', shell)                  # 下载目录两个架构共用，不走 P()（ARM64 下 P 会指到 cache\\arm64）
    if not os.path.exists(sp): say('没有', sp, '，不带 UEFI Shell'); return shell, None
    if hashlib.sha256(open(sp, 'rb').read()).hexdigest() != EFI_SHELL_SHA[shell]: sys.exit(f'{sp} 的 SHA-256 不对')
    return shell, sp


def efi_boot_image(src, out, cfg):
    """光盘的 UEFI 引导映像（El Torito，FAT12）里再放一份 UEFI Shell：主板“从文件启动”只看得到这个映像，看不到光盘上的文件。
    微软的映像是 1.44 MB、只剩 330 KB，放不下，按 2.88 MB 软盘格式重做（fat12img）；里面的光盘引导程序原样取出，字节不变。
    纯 PE 的 ISO 和安装盘（make_disc.py，有“按任意键”提示和无提示两种）共用"""
    from fat12img import make as make_fat12
    shell, sp = efi_shell()
    if not sp: return src                                                    # 没有 Shell 就用微软原来的映像
    tmp = P('work', 'efisys_src'); mirror(None, tmp)
    run([cfg['source']['seven_zip'], 'x', src, '-o' + tmp, '-y'])
    loader = os.path.join(tmp, 'EFI', 'BOOT', A['efi'].upper() + '.EFI')
    if pe_signers(loader) != [b'Windows UEFI CA 2023']: sys.exit(f'{loader} 不是 CA 2023 签名，停止')
    name = shell.upper().replace('SHELLAA64', 'SHELLA64')                     # FAT12 映像只写 8.3 短名，SHELLAA64 超长
    make_fat12(out, {f'EFI/BOOT/{A["efi"].upper()}.EFI': open(loader, 'rb').read(), name: open(sp, 'rb').read()})
    return out


def build_media(cfg):
    """U 盘目录与 ISO。UEFI 第一阶段全部换成 Windows UEFI CA 2023 签名的版本。"""
    base = Wim(P('cache', 'Winre.wim')); m, ex = P('out', 'usb'), P('work', 'bootex')
    mirror(None, m); mirror(None, ex)
    base.extract([f[0] for k, f in base.files.items() if not f[3] and re.match(r'/windows/boot/(efi_ex/bootmgfw_ex\.efi|fonts_ex/|dvd_ex/|efi/bootmgfw\.efi)', k)], ex)
    b, iso = os.path.join(ex, 'Windows', 'Boot'), P('cache', 'iso')
    new = os.path.join(b, 'EFI_EX', 'bootmgfw_EX.efi')
    if pe_signers(new) != [b'Windows UEFI CA 2023']: sys.exit('bootmgfw_EX.efi 不是 CA 2023 签名，停止')
    for src, dst in ((new, f'efi/boot/{A["efi"]}.efi'), (os.path.join(b, 'EFI', 'bootmgfw.efi'), f'efi/boot/{A["efi"]}_ca2011.efi'),
                     (P(iso, 'bootmgr'), 'bootmgr'), (P(iso, 'bootmgr.efi'), 'bootmgr.efi'), (P(iso, 'boot/boot.sdi'), 'boot/boot.sdi'),
                     (P(iso, 'boot/bcd'), 'boot/bcd'), (P(iso, 'boot/resources/bootres.dll'), 'boot/resources/bootres.dll'),
                     (P(iso, 'efi/microsoft/boot/bcd'), 'efi/microsoft/boot/bcd'), (P(iso, 'efi/microsoft/boot/boot.stl'), 'efi/microsoft/boot/boot.stl'),
                     (P(iso, 'efi/microsoft/boot/winsipolicy.p7b'), 'efi/microsoft/boot/winsipolicy.p7b'),
                     # Windows 内存诊断（微软签名，安全启动下也能运行）：安装盘的 BCD 本来就把它列在启动管理器的“工具”里，但文件没带过来
                     (P(iso, 'efi/microsoft/boot/memtest.efi'), 'efi/microsoft/boot/memtest.efi'), (P(iso, 'boot/memtest.exe'), 'boot/memtest.exe'),
                     (P(iso, 'efi/microsoft/boot/resources/bootres.dll'), 'efi/microsoft/boot/resources/bootres.dll'),
                     (P('out', 'boot.wim'), 'sources/boot.wim')):
        if not A['bios'] and not os.path.exists(src): say('安装盘里没有，跳过：', dst); continue       # ARM64 没有传统 BIOS 启动文件
        t = os.path.join(m, dst); os.makedirs(os.path.dirname(t), exist_ok=True); shutil.copy2(src, t)
    shutil.copytree(P(iso, 'efi/microsoft/boot/cipolicies'), os.path.join(m, 'efi/microsoft/boot/cipolicies'))
    # UEFI Shell（pbatard/UEFI-Shell 26H2，EDK2 官方源码编译，BSD 许可，SHA-256 与发布页一致）。没有微软签名：只能关掉安全启动后，
    # 从主板自己的启动菜单（“Launch EFI Shell from filesystem device”“从文件启动”）运行；这类菜单会在 U 盘根目录找 shellx64.efi。
    # Windows 启动管理器不能接力启动非微软程序，所以不进 BCD 菜单
    shell, sp = efi_shell()
    if sp: shutil.copy2(sp, os.path.join(m, shell))
    for f in FONTS:
        e = os.path.join(b, 'Fonts_EX', f + '_EX.ttf')
        if not os.path.exists(e): e = P(iso, 'efi/microsoft/boot/fonts', f + '.ttf')        # ARM64 的 WinRE 没有窄体字体的 EX 版
        for d in ('efi/microsoft/boot/fonts', 'boot/fonts'):
            t = os.path.join(m, d, f + '.ttf'); os.makedirs(os.path.dirname(t), exist_ok=True); shutil.copy2(e, t)
    for s in ('boot/bcd', 'efi/microsoft/boot/bcd'):          # 启动项标题改成 JYPE
        p = os.path.join(m, s)
        if not os.path.exists(p): continue
        os.chmod(p, 0o666); h = Hive(p)
        for g in h.subkeys('Objects'):
            k = rf'Objects\{g}\Elements\12000004'
            if 'Setup' in (h.get(k, 'Element') or ''): h.set(k, 'Element', SZ, 'JYPE')
        if os.path.exists(os.path.join(m, 'efi/microsoft/boot/memtest.efi')):   # ARM64 安装盘没有内存诊断，也就不必多等这 5 秒
            # 启动管理器显示菜单（只有一个启动项时默认不显示，“工具”里的内存诊断也就进不去），倒计时从 30 秒改成 5 秒；
            # 菜单里按 Tab 切到“工具”选 Windows 内存诊断
            bm = r'Objects\{9dea862c-5cdd-4e70-acc1-f32b344d4795}\Elements'
            h.set(bm + r'\26000020', 'Element', 3, b'\x01')                       # displaybootmenu = yes（REG_BINARY）
            h.set(bm + r'\25000004', 'Element', 3, struct.pack('<Q', 5))           # timeout = 5 秒
            for g in h.subkeys('Objects'):                                         # 启动菜单样式改成 Legacy（文本菜单）：Standard（图形）样式下
                if h.get(rf'Objects\{g}\Elements\250000c2', 'Element') is not None:   # 只有一个启动项时启动管理器根本不显示菜单
                    h.set(rf'Objects\{g}\Elements\250000c2', 'Element', 3, struct.pack('<Q', 0))
        h.save()
    shutil.copytree(P('work', 'drivers_ext'), os.path.join(m, 'JYPE', 'Drivers'))
    if os.path.isdir(P('usb')): shutil.copytree(P('usb'), m, dirs_exist_ok=True)

    efisys = os.path.join(b, 'DVD_EX', 'EFI', 'en-US', 'efisys_noprompt_EX.bin')
    efisys = efi_boot_image(efisys, P('work', 'efisys_jype.bin'), cfg)
    iso_out = os.path.join(ROOT, 'out', f'JYPE_{ARCH.upper() if ARCH == "arm64" else ARCH}.iso')     # 两个架构的纯 PE 都放在 out\\ 下，名字带架构
    out = run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', P('build', 'mkiso.ps1'), '-Source', m, '-Output', iso_out,
               '-EfiBoot', efisys, *(['-BiosBoot', P(iso, 'boot/etfsboot.com')] if A['bios'] else []), '-Label', cfg['image']['label']])
    say('ISO', out.decode('gbk', 'replace').strip())


def main():
    a = argparse.ArgumentParser(); a.add_argument('--fast', action='store_true'); a.add_argument('--media-only', action='store_true'); a.add_argument('--arch', default='x64', choices=list(ARCHES)); a = a.parse_args()
    cfg = tomllib.load(open(P('config', A['cfg']), 'rb'))
    for d in ('work', 'out'): os.makedirs(P(d), exist_ok=True)
    prepare_sources(cfg)
    if not a.media_only: build_wim(cfg, a.fast)
    build_media(cfg)
    h = hashlib.sha256(open(P('out', 'boot.wim'), 'rb').read()).hexdigest()
    say('完成  boot.wim SHA-256', h)


if __name__ == '__main__':
    main()
