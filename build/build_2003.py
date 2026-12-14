"""JYPE 2003：给老电脑用的 PE，基于 Windows Server 2003 R2 SP2（x86）。

  python build\\build_2003.py            构建，产物在 out\\2003\\
  python build\\build_2003.py --source "D:\\2003.iso"   指定系统光盘（默认见 SOURCE）

和 x64 版完全不同：NT5 的 PE 不用 WIM，系统目录就是光盘上的 \\I386（%SystemRoot% = 光盘:\\I386），
由 2003 自带的 SETUPLDR.BIN 以 /minint 方式加载。系统注册表是 \\I386\\SYSTEM32\\SETUPREG.HIV，
其余在 \\I386\\SYSTEM32\\CONFIG。注册表从光盘里的 SETUPREG.HIV 和 HIVE*.INF 模板生成。
"""
import argparse, hashlib, os, re, shutil, struct, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'build'))
from hive import Hive, SZ, EXPAND, BINARY, DWORD, MULTI
from pe import closure

P = lambda *a: os.path.join(ROOT, *a)
# 2003 R2 Enterprise SP2 简体中文 VL 版第一张光盘，换成自己电脑上的路径，或者构建时用 --source 指定
SOURCE = r'D:\ISO\cn_win_srv_2003_r2_enterprise_with_sp2_vl_cd1_X13-46432.iso'
SEVEN_ZIP = r'C:\Program Files\7-Zip\7z.exe'
CACHE, WORK, OUT = P('cache', '2003'), P('work', '2003'), P('out', '2003')
CD, X = os.path.join(CACHE, 'cd'), os.path.join(CACHE, 'x')     # 光盘原样 / 全部展开后的文件
NT5 = (5, 2)
# 第三方工具的下载包和 SHA-256。7-Zip 官方安装包没有数字签名，这个哈希与 SourceForge 官方镜像公布的一致
# 给 2003 编译程序用的编译器（msvcrt 版 llvm-mingw）和参数，原因见 src\\nt5\\nt5rt.cpp
TOOLCHAIN = P('cache', 'tc', 'llvm-mingw-20261202-msvcrt-x86_64', 'bin')
NT5_FLAGS = ['-march=i586', '-O2', '-s', '-municode', '-D__USE_MINGW_ANSI_STDIO=0', '-D_WIN32_WINNT=0x0502', '-fno-exceptions', '-fno-rtti',
             '-fno-asynchronous-unwind-tables', '-nostdlib++', '-Wl,--disable-runtime-pseudo-reloc,--major-os-version,5,--minor-os-version,0,'
             '--major-subsystem-version,5,--minor-subsystem-version,0']
SEVEN_ZIP_PKG = (P('cache', 'dl', '7zip', '7z2606.exe'), '5e38f80c3752de43887e7a99ad10668c14bf64dcc929a636510b54616ea7dec7')
# CPU-Z 1.95 中文版（download.cpuid.com，有 CPUID 签名）。1.96 起用 LoadLibraryEx 的 LOAD_LIBRARY_SEARCH_SYSTEM32（0x800）
# 加载系统 DLL，XP/2003 不认这个标志，结果读不到任何硬件信息；1.95 是最后一个不用它的版本
CPUZ_PKG = (P('cache', 'dl', 'cpuz_old', 'cpu-z_1.95-cn.zip'), '80cce2b5156eb57649e067a9dee83a41d70419a52314b4228f65ae582217fd26')
# PartitionMagic 8.01 英文版：用户提供的零售光盘镜像（官方早已停售，没有下载渠道），只解压 MSI 里的 PMagic.cab，不运行安装程序
PM_ISO = (P('powerquest-partitionmagic-8.0.iso'), '96567d1d8f8bda8dc91a1874cde441f667e136a97019b0c84f477a5b34635af3')
# Ghost 11.5.1.2266：用户提供的 zip（Symantec 签名），只取 32 位的 Ghost32 和 Ghost Explorer。同目录的 Ghost.iso 是 DOS 版 Ghost 的启动软盘，PE 里用不上
GHOST_ZIP = (P('SymantecGhost11512266.zip'), '6abe6b77d91a3023482557a9243996c44a4b876b8ac2ebc3bb7450f8370e1237')
# NTBOOTautofix v2.5.7.1：Win11 版 PE 里那份（tools\Misc，32 位）。RAR 自解压包，运行时解到 %TEMP%（PE 里是 B:\TEMP）再执行批处理；
# 里面的程序和批处理用到的系统命令 2003 都有。修复 NT5（boot.ini + NTLDR）和 NT6（BCD）的引导
NTBOOT_EXE = (P('tools', 'Misc', 'NTBOOTautofix.exe'), '9cbf65de3018a4ddcd03cea0d38a02ea0b8a472a55bfda231aa2f2e0959e0a2d')
# 兼容 XP/2003 的旧版工具（2026-12-14 用户同意下载，都来自官方网站）。CPU 要求（QEMU 实测）：
# TestDisk / PhotoRec（含图形版）、NTPWEdit 要 CMOV，初代奔腾上报 0xC000001D，奔腾 II 起正常；
# DesktopInfo、Explorer++、MemTest、CrystalDiskInfo 在初代奔腾上能用（扫描出的 SSE、FCMOV 指令在常用功能里没走到）
NT5_TOOLS = {
    'DesktopInfo': (P('cache', 'dl', 'nt5tools', 'DesktopInfo2110.zip'), 'ff3b3b41edc360ceeef0e74f8dac9df8d4aeb50df5fe7e475b8cd837ca34388f'),   # 2.11 旧版 32 位，glenn.delahoy.com
    'TestDisk': (P('cache', 'dl', 'nt5tools', 'testdisk-7.0.win.zip'), '3c1fdbaca0ac686677f88b6bbf18d04c82f2c4047488c2e52da8e2347574b320'),     # 7.0：最后支持 Server 2003 的版本，cgsecurity.org，GPL
    'NTPWEdit': (P('cache', 'dl', 'nt5tools', 'ntpwed07.zip'), 'ca832bd62d8eb38541db1108054d1b4b52869837470ee770c39c2a5bea973e31'),            # 0.7，cdslow.org.ru，GPL
    'MemTest': (P('cache', 'dl', 'nt5tools', 'MemTest.zip'), '08960f448f4514e7c2d388420560d7d03f5f0a54ec8f9663d66c887b8e4679e6'),              # HCI MemTest 7.0 免费版，hcidesign.com
    'CrystalDiskInfo': (P('cache', 'dl', 'nt5tools', 'CrystalDiskInfo9_9_5.zip'), '1a4cb60b54f721acd878046fd248e911718662450ec843c717d2608a7b5ce4d7'),   # 9.9.5 绿色版，SourceForge 官方项目（MD5 与官方一致），MIT；安装版不支持 2003
    'Explorer++': (P('cache', 'dl', 'nt5tools', 'explorer++_1.3.5_x86.zip'), '575ac27046fcc685ee6009964d031d4cb30c0292699c54df300bd1bf93e922df'),   # 1.3.5：最后支持 XP 的版本，GPL
}
PM_FILES = ('PMagicNT.exe', 'ROBOEX32.DLL', 'INETWH32.dll', 'UNICODE.FNT', 'PQNTDRV.sys', 'PTEDIT32.EXE', 'PM.HLP', 'pm.cnt',
            'MASTER.CNT', 'About.pqg', 'Splash.pqg', 'Readme.TXT', 'PQPB.RTC')      # NT 版主程序和它的部件；9x 版、DOS 启动版、安装辅助不要
T0 = time.time()


def say(*a): print(f'[{time.time() - T0:6.1f}s]', *a, flush=True)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode: sys.exit(f'命令失败（{r.returncode}）：{" ".join(map(str, cmd))[:300]}\n{(r.stdout + r.stderr).decode("gbk", "replace")[-2000:]}')
    return r.stdout


def wipe(path):
    path = os.path.abspath(path); assert path.startswith((WORK + os.sep, OUT + os.sep)), path
    if os.path.isdir(path): shutil.rmtree(path, onexc=lambda fn, f, _: (os.chmod(f, 0o666), fn(f)))


# ------------------------------------------------------------------ 系统光盘
def prepare(source):
    """解开光盘，把 I386 里的压缩文件和 CAB 全部展开到 cache\\2003\\x。只在第一次执行"""
    if os.path.exists(os.path.join(X, 'ntoskrnl.exe')): say('使用缓存的 2003 文件'); return
    say('解开系统光盘（只读）'); run([SEVEN_ZIP, 'x', source, '-o' + CD, '-y'])
    i386 = os.path.join(CD, 'I386'); os.makedirs(X, exist_ok=True)
    lst = os.path.join(CACHE, 'list.txt')
    with open(lst, 'w') as f: f.writelines(os.path.join(i386, n) + '\n' for n in os.listdir(i386) if n.endswith('_'))
    subprocess.run([SEVEN_ZIP, 'e', '-an', '-ai@' + lst, '-o' + X, '-y'], capture_output=True)      # 个别 *_ 文件不是 CAB，下面原样复制
    os.remove(lst)
    for c in sorted(n for n in os.listdir(i386) if n.upper().endswith('.CAB') and n.upper() != 'SP2.CAB'):
        subprocess.run([SEVEN_ZIP, 'e', os.path.join(i386, c), '-o' + X, '-aos'], capture_output=True)
    run([SEVEN_ZIP, 'e', os.path.join(i386, 'SP2.CAB'), '-o' + X, '-aoa'])                           # SP2 的驱动比 DRIVER.CAB 新
    have = {n.lower() for n in os.listdir(X)}
    for n in os.listdir(i386):
        if os.path.isfile(os.path.join(i386, n)) and n.lower() not in have: shutil.copy2(os.path.join(i386, n), X)
    say(f'展开 {len(os.listdir(X))} 个文件')


def rd(path):
    b = open(path, 'rb').read()
    return b.decode('utf-16') if b[:2] == b'\xff\xfe' else b.decode('gbk', 'replace')


# ------------------------------------------------------------------ INF
def _strip_comment(l):
    q = False
    for i, c in enumerate(l):
        if c == '"': q = not q
        elif c == ';' and not q: return l[:i]
    return l


def inf_sections(text):
    """{小写节名: [行]}，处理续行和注释；同名节合并"""
    out, cur, buf = {}, None, ''
    for raw in text.splitlines():
        l = _strip_comment(raw).rstrip()
        if buf and re.match(r'\s*HK(LM|CU|CR|U|R)\s*,', l, re.I):              # 模板里有续行符后面直接跟新条目的情况，不能拼接
            out.setdefault(cur, []).append(buf.strip()); buf = ''
        if l.endswith('\\'): buf += l[:-1]; continue
        l, buf = (buf + l).strip(), ''
        if not l: continue
        if l[0] == '[' and l.endswith(']'): cur = l[1:-1].strip().lower(); out.setdefault(cur, []); continue
        if cur is not None: out[cur].append(l)
    return out


def inf_fields(line, strings):
    """按逗号拆分，引号内的逗号不算；%名称% 用 [Strings] 替换"""
    out, cur, q, quoted = [], '', False, False
    i = 0
    while i < len(line):
        c = line[i]
        if c == '"':
            if q and i + 1 < len(line) and line[i + 1] == '"': cur += '"'; i += 2; continue
            if not q and not quoted and not cur.strip(): cur = ''                    # 引号前的空白（续行缩进）不属于值
            q, quoted = not q, True
        elif c == ',' and not q: out.append((cur, quoted)); cur, quoted = '', False
        elif quoted and not q and c in ' \t': pass                                   # 引号后的空白也不属于值
        else: cur += c
        i += 1
    out.append((cur, quoted))
    sub = lambda s: re.sub(r'%([^%\s]*)%', lambda m: '%' if m[1] == '' else strings.get(m[1].lower(), m[0]), s)
    return [sub(s if q else s.strip()) for s, q in out]


def inf_strings(secs):
    s = {}
    for l in secs.get('strings', []):
        if '=' in l:
            k, v = l.split('=', 1); v = v.strip()
            s[k.strip().lower()] = v[1:-1].replace('""', '"') if len(v) >= 2 and v[0] == v[-1] == '"' else v
    return s


_SYM = {'REG_SZ': 0, 'REG_EXPAND_SZ': 0x20000, 'REG_MULTI_SZ': 0x10000, 'REG_DWORD': 0x10001, 'REG_BINARY': 1, 'REG_NONE': 0x20001}


def _num(s):
    """INF 里的数字：0x 开头或含 a-f 的按十六进制，其余十进制（可以有前导零）；也认 REG_DWORD 这类符号"""
    s = s.strip()
    if s.upper() in _SYM: return _SYM[s.upper()]
    if s.lower().startswith('0x') or re.fullmatch(r'[0-9a-fA-F]*[a-fA-F][0-9a-fA-F]*', s): return int(s[2:] if s.lower().startswith('0x') else s, 16)
    return int(s, 10) & 0xFFFFFFFF


class Hives:
    """把 INF 里的 HKLM\\SYSTEM、HKLM\\SOFTWARE、HKCR、HKCU 映射到对应的 hive"""
    def __init__(self, system, software, default): self.system, self.software, self.default, self.bad = system, software, default, []

    def route(self, root, key):
        root, k = root.upper(), key.strip('\\')
        if root == 'HKCR': return self.software, 'Classes\\' + k if k else 'Classes'
        if root == 'HKCU': return self.default, k
        if root == 'HKLM':
            top, _, rest = k.partition('\\')
            if top.upper() == 'SOFTWARE': return self.software, rest
            if top.upper() == 'SYSTEM':
                if rest.upper().startswith('CURRENTCONTROLSET'): rest = 'ControlSet001' + rest[len('CurrentControlSet'):]
                return self.system, rest
        return None, None

    def addreg(self, lines, strings):
        n = 0
        for l in lines:
            try: n += self._addreg1(inf_fields(l, strings))
            except (ValueError, IndexError) as e: self.bad.append(f'{l[:160]}  ({e})')
        return n

    def _addreg1(self, f):
        if True:
            hv, key = self.route(f[0], f[1] if len(f) > 1 else '')
            if hv is None: return 0
            name = f[2] if len(f) > 2 else ''
            flags = _num(f[3]) if len(f) > 3 and f[3] else 0
            vals = f[4:]
            if flags & 0x10: hv.create(key); return 0                                    # 只建键
            if flags & 0x4: hv.delete_value(key, name); return 0
            exists = name in hv.values(key)
            if flags & 0x2 and exists: return 0                                          # NOCLOBBER
            if flags & 0x20 and not exists: return 0                                     # OVERWRITEONLY
            t = flags & 0xFFFF0001
            if t == 0x00010001:
                if len(vals) == 4: hv.set(key, name, DWORD, bytes(int(v, 16) for v in vals))                  # 也有写成 4 个字节的
                else: hv.set(key, name, DWORD, _num(vals[0]) if vals and vals[0] else 0)
            elif t == 0x00020001: hv.set(key, name, 0, b'')
            elif flags & 1: hv.set(key, name, flags >> 16 or BINARY, bytes(int(v, 16) for v in vals if v))
            elif t == 0x00010000:
                items = [v for v in vals if v]
                if flags & 0x8 and exists:                                               # APPEND
                    old = hv.values(key)[name][1].decode('utf-16le').split('\0'); items = [x for x in old if x] + [x for x in items if x not in old]
                hv.set(key, name, MULTI, items)
            elif t == 0x00020000: hv.set(key, name, EXPAND, vals[0] if vals else '')
            else: hv.set(key, name, SZ, vals[0] if vals else '')
            return 1

    def delreg(self, lines, strings):
        for l in lines:
            f = inf_fields(l, strings); hv, key = self.route(f[0], f[1] if len(f) > 1 else '')
            if hv is None: continue
            flags = _num(f[3]) if len(f) > 3 and f[3] else 0
            if flags & 0x18002 == 0x18002:                                              # FLG_DELREG_MULTI_SZ_DELSTRING：只从多字符串值里删掉一项
                v = hv.values(key).get(f[2]) if hv.exists(key) else None
                if v and v[0] == 7:
                    items = [x for x in v[1].decode('utf-16le').split('\0') if x]
                    hv.set(key, f[2], MULTI, [x for x in items if x.lower() != (f[4] if len(f) > 4 else '').lower()])
            elif len(f) > 2 and f[2]: hv.delete_value(key, f[2])
            else: hv.delete_key(key)


# ------------------------------------------------------------------ 构建
def txtsetup():
    t = rd(os.path.join(X, 'TXTSETUP.SIF')); secs = inf_sections(t); files = {}
    for sec in ('sourcedisksfiles', 'sourcedisksfiles.x86'):
        for l in secs.get(sec, []):
            if '=' in l:
                k, v = l.split('=', 1); f = v.split(','); files[k.strip().lower()] = f[7].strip() if len(f) > 7 else ''
                if len(f) > 6 and f[6].strip(): BOOTMEDIA.add(k.strip().lower())                  # 第 7 个字段非空：启动时由加载器读取
    return t, secs, files


# 复制进 PE 的程序和 DLL（会连同静态依赖一起复制）
SYSTEM_SEEDS = ' '.join((
    # 内核、HAL、显示和键盘
    'ntoskrnl.exe ntkrnlmp.exe ntkrnlpa.exe ntkrpamp.exe win32k.sys bootvid.dll kdcom.dll hal.dll halacpi.dll halapic.dll halaacpi.dll',
    'halmps.dll halmacpi.dll kbdus.dll vga.dll framebuf.dll vga256.dll vga64k.dll',
    # 会话管理、子系统、登录。sxs.dll 缺了 csrss 无法建进程上下文，任何程序都启动不了
    'smss.exe csrss.exe csrsrv.dll basesrv.dll winsrv.dll sxs.dll winlogon.exe msgina.dll syssetup.dll userinit.exe',
    # 服务和 lsass。下面两组是 lsass 开机时动态加载的安全包、加密服务提供程序和随它运行的服务，
    # 缺了它会以“找不到组件”退出、系统随即重启（具体是其中哪个没有逐一验证，都是 lsass 的正常组件）
    'services.exe svchost.exe rpcss.dll umpnpmgr.dll eventlog.dll lsass.exe lsasrv.dll samsrv.dll msv1_0.dll',
    'kerberos.dll schannel.dll wdigest.dll scecli.dll netlogon.dll',
    'rsaenh.dll dssenh.dll msprivs.dll ipsecsvc.dll pstorsvc.dll psbase.dll oakley.dll winipsec.dll ntlsapi.dll ntfrsapi.dll',
    'ntdsbsrv.dll sclgntfy.dll efsadu.dll ntmarta.dll',
    # 工具
    'cmd.exe regedit.exe notepad.exe reg.exe sfc.dll sfcfiles.dll setupapi.dll newdev.dll',
    # 命令行工具。format/chkdsk 按文件系统动态加载 ufat/untfs
    'find.exe findstr.exe more.com sort.exe xcopy.exe attrib.exe fc.exe comp.exe tree.com where.exe replace.exe expand.exe',
    'format.com chkdsk.exe label.exe convert.exe compact.exe fsutil.exe mountvol.exe subst.exe ufat.dll untfs.dll fmifs.dll',
    'cacls.exe icacls.exe takeown.exe whoami.exe hostname.exe tasklist.exe taskkill.exe sc.exe shutdown.exe bootcfg.exe',
    'mode.com doskey.exe chcp.com choice.exe timeout.exe forfiles.exe clip.exe rundll32.exe regsvr32.exe',
    # 东亚语言组用到的代码页 DLL 和输入法框架（INTL.INF 打开了 LoadImm）
    'c_is2022.dll c_g18030.dll imm32.dll msctf.dll',
    # 网络：协议栈驱动（.sys 已随驱动目录整体复制）、网络配置引擎、各项服务、Winsock 帮助程序、常用命令
    'netcfgx.dll netman.dll dhcpcsvc.dll dnsrslvr.dll wkssvc.dll srvsvc.dll browser.dll lmhsvc.dll wshtcpip.dll wshnetbs.dll mswsock.dll',
    'rasadhlp.dll ntlanman.dll davclnt.dll iphlpapi.dll netmsg.dll netrap.dll mprapi.dll rtutils.dll locator.exe dfssetup.dll dfssvc.exe xactsrv.dll hnetcfg.dll',
    'ipconfig.exe ping.exe net.exe net1.exe netsh.exe ifmon.dll ipmontr.dll tracert.exe nslookup.exe arp.exe route.exe nbtstat.exe netstat.exe',
    # 桌面外壳：explorer 及其动态加载的部件
    'explorer.exe browseui.dll shdocvw.dll shell32.dll uxtheme.dll linkinfo.dll msimg32.dll oleacc.dll oleaccrc.dll ntshrui.dll stobject.dll taskmgr.exe',
    # 磁盘管理：diskpart 通过 COM 拉起 vdsldr，再启动 vds 服务，由它加载基本磁盘和动态磁盘两个提供程序；
    # 动态磁盘那个经 dmadmin/dmserver（逻辑磁盘管理器）工作。注册项来自 DMREG.INF
    'diskpart.exe vdsldr.exe vds.exe vds_ps.dll vdsbas.dll vdsdyndr.dll vdsutil.dll',
    'dmadmin.exe dmserver.dll dmconfig.dll dmintf.dll dmutil.dll dmvdsitf.dll',
    # 只含资源的 DLL：宿主 DLL 初始化时动态加载，按导入关系算不出来，缺了宿主 DLL 初始化失败（0xC0000142）。
    # odbcint.dll 是 odbc32.dll 的资源（MFC42 依赖 odbc32，MemTest 等 VC6 程序因此打不开）
    'odbcint.dll dmdskres.dll comres.dll',   # dmdskres：动态磁盘管理（dmvdsitf）；comres：kernel32 引用的 COM+ 资源
)).split()
BOOTMEDIA = set()
FONTS = re.compile(r'(vga|8514|cga|ega|serif|sserif|small|cour|app85|vgaoem).*\.fon$|^(simsun\.ttc|tahoma\.ttf|tahomabd\.ttf|marlett\.ttf|micross\.ttf|lucon\.ttf)$')


def build_tree(t, secs, files):
    cd = os.path.join(WORK, 'cd'); wipe(cd); i386 = os.path.join(cd, 'I386'); s32 = os.path.join(i386, 'SYSTEM32')
    for d in ('SYSTEM32\\DRIVERS', 'SYSTEM32\\CONFIG', 'FONTS', 'INF'): os.makedirs(os.path.join(i386, d))
    for n in ('SETUPLDR.BIN', 'NTDETECT.COM', 'BOOTFONT.BIN', 'BIOSINFO.INF'): shutil.copy2(os.path.join(X, n), i386)
    shutil.copy2(os.path.join(X, 'BIOSINFO.INF'), s32)                                   # PE 模式下加载器到 SYSTEM32 里找它
    shutil.copy2(os.path.join(X, 'BOOTFONT.BIN'), cd)
    for n in ('WIN51', 'WIN51IA', 'WIN51IA.SP2'): shutil.copy2(os.path.join(CD, n), cd)       # 光盘标记文件，加载器靠它确认是哪张盘
    # TXTSETUP.SIF：让加载器以 PE 方式（/minint）启动
    t2 = re.sub(r'(?mi)^\[SetupData\]\s*$', '[SetupData]\r\nOsLoadOptions = "/fastdetect /minint"', t, count=1)
    open(os.path.join(i386, 'TXTSETUP.SIF'), 'wb').write(t2.encode('gbk'))
    have = {n.lower(): n for n in os.listdir(X)}
    need, miss = closure(SYSTEM_SEEDS, X, {})
    need |= {have[k] for k in have if k.endswith('.nls')}
    need |= {have[k] for k in BOOTMEDIA if k in have and k.endswith(('.fon', '.nls', '.dll', '.exe'))}   # 加载器在 PE 模式下到 SYSTEM32 里找这些（字体、NLS、键盘布局等）
    for n in sorted(need): shutil.copy2(os.path.join(X, n), s32)
    for n in ('explorer.exe', 'regedit.exe', 'notepad.exe'): shutil.copy2(os.path.join(X, n), i386)    # 正常系统里这几个在 Windows 目录下，注册表按这个位置引用
    # 网络组件和网卡驱动的 INF：开机时由 jynet.exe 按它们安装网卡、协议和服务（Windows 默认到 %SystemRoot%\\INF 里找）
    # 光盘只读，INF 里的 CopyFiles 等都删掉；它们要复制的文件（网卡驱动大多不在 TXTSETUP 的清单里）在这里事先放好
    # 只要网卡、协议、客户端和服务这四类；其余 net*.inf 是 .NET、DNS/WINS 服务器、网络监视器等可选组件，
    # 光它们要的文件就有 40 MB 左右，U 盘内存模式下整个镜像都要读进内存，不能带
    infs = [have[k] for k in have if re.match(r'net.*\.inf$', k) or k == 'layout.inf']; payload = set(); kept = []
    for n in infs:
        raw = open(os.path.join(X, n), 'rb').read(); utf16 = raw[:2] == b'\xff\xfe'
        text = raw.decode('utf-16') if utf16 else raw.decode('gbk', 'replace'); isecs = inf_sections(text)
        m = re.search(r'(?mi)^\s*Class\s*=\s*(\w+)', text)
        if n.lower() != 'layout.inf' and (not m or m.group(1).lower() not in ('net', 'nettrans', 'netclient', 'netservice') or n.lower() == 'netdhcps.inf'): continue
        kept.append(n)
        for l in (l for ls in isecs.values() for l in ls if re.match(r'copyfiles\s*=', l, re.I)):
            for item in (x.strip() for x in l.split('=', 1)[1].split(',')):
                if item.startswith('@'): payload.add(item[1:].lower())
                elif item:
                    for fl in isecs.get(item.lower(), []):
                        f = [x.strip() for x in fl.split(',')]; payload.add((f[1] if len(f) > 1 and f[1] else f[0]).lower())
        # StartName（服务账户）也删掉，一律以 LocalSystem 运行：PE 里 NetworkService 等账户登录不了，DHCP 等服务一启动就退出。
        # 复制文件、注册 DLL、改开始菜单在只读光盘上做不了；服务的安全描述符（Security）在 PE 里设不进去（实测 setupapi
        # 报“Failed to secure service”，错误 5，整个 TCP/IP 安装失败），PE 只有 SYSTEM 一个身份，也用不着
        if n.lower() != 'layout.inf':
            text = re.sub(r'(?mi)^[ \t]*(CopyFiles|RegisterDlls|UnregisterDlls|ProfileItems|Security|StartName)[ \t]*=.*$', '', text)
        open(os.path.join(i386, 'INF', n), 'wb').write(text.encode('utf-16') if utf16 else text.encode('gbk', 'replace'))
    extra = [have[f] for f in payload if f in have and f.endswith(('.sys', '.dll', '.exe'))]
    for f in extra: shutil.copy2(os.path.join(X, f), os.path.join(s32, 'DRIVERS') if f.lower().endswith('.sys') else s32)
    say(f'网络 INF {len(kept)} 个，补入它们要的文件 {len(extra)} 个')
    drv = [have[k] for k, d in files.items() if (d == '4' or k in BOOTMEDIA) and k.endswith('.sys') and k in have]   # 含 setupdd.sys 等只在启动时用的
    for n in drv: shutil.copy2(os.path.join(X, n), os.path.join(s32, 'DRIVERS'))
    fonts = [have[k] for k in have if FONTS.search(k)]
    for n in fonts: shutil.copy2(os.path.join(X, n), os.path.join(i386, 'FONTS'))
    say(f'系统文件 {len(need)} 个，驱动 {len(drv)} 个，字体 {len(fonts)} 个' + (f'；源里没有：{" ".join(sorted(miss))}' if miss else ''))
    # 并行程序集（WinSxS）：带清单的程序（7-Zip 文件管理器、记事本等大多数图形界面程序）要靠它找到通用控件 6.0，
    # GDI+ 在 2003 上也只在这里。光盘里的 ASMS01.CAB 已经是装好后的目录结构。其中 setuppolicies 是安装模式下用的版本策略，
    # PE 一直处于安装模式，必须保留：实测去掉后连 cmd 都启动不了，winlogon 随即重启，反复循环。
    # 跳过网络电话组件，以及 VC6 运行库的中文资源（清单文件名 112 个字符，光盘上存不下）
    run([SEVEN_ZIP, 'x', os.path.join(X, 'ASMS01.CAB'), '-o' + os.path.join(i386, 'WinSxS'), '-y', '-xr!*Networking.*', '-xr!*Runtime-Libraries.Resources*'])
    return cd, i386, s32


# TXTSETUP.SIF 里加载器会读进来的驱动段 -> 服务组、类型（2 = 文件系统驱动）
LOAD_SECTIONS = {'bootbusextenders.load': ('Boot Bus Extender', 1), 'busextenders.load': ('System Bus Extender', 1), 'scsi.load': ('SCSI miniport', 1),
                 'scsiclass.load': ('SCSI Class', 1), 'cdromdrivers.load': ('File System', 2), 'filesystems.load': ('Boot File System', 2),
                 'diskdrivers.load': ('System Bus Extender', 1), 'keyboard.load': ('Keyboard Port', 1), 'mousedrivers.load': ('Pointer Class', 1),
                 'inputdevicessupport.load': ('Base', 1), 'display.load': ('Video Save', 1)}


def boot_drivers(sysh, secs):
    """安装程序在运行时才会启用的驱动，PE 里要预先设为开机加载，并生成关键设备数据库（PnP 靠它把硬件和驱动对上）"""
    n = 0; svc = 'ControlSet001\\Services\\'
    for sec, (group, typ) in LOAD_SECTIONS.items():
        for l in secs.get(sec, []):
            if '=' not in l: continue
            name, f = (x.strip() for x in l.split('=', 1)); f = f.split(',')[0].strip()
            if not f.lower().endswith('.sys') or name.upper() == 'STANDARD': name = os.path.splitext(f)[0] if name.upper() == 'STANDARD' else name
            k = svc + name
            sysh.set(k, 'Start', DWORD, 0); sysh.set(k, 'Type', DWORD, typ); sysh.set(k, 'ErrorControl', DWORD, 0)     # 没有对应硬件也不影响启动
            if 'Group' not in sysh.values(k): sysh.set(k, 'Group', SZ, group)
            sysh.set(k, 'ImagePath', EXPAND, 'system32\\DRIVERS\\' + f); n += 1
    # 关键设备数据库：PnP 靠它在没有 INF 安装的情况下把硬件 ID 对到驱动服务（磁盘控制器、光驱等）
    m = 0
    for l in secs.get('hardwareidsdatabase', []):
        if '=' not in l: continue
        hid, f = (x.strip() for x in l.split('=', 1)); f = [x.strip().strip('"') for x in f.split(',')]
        k = 'ControlSet001\\Control\\CriticalDeviceDatabase\\' + hid.strip('"').replace('\\', '#').lower()
        sysh.set(k, 'Service', SZ, f[0])
        if len(f) > 1 and f[1]: sysh.set(k, 'ClassGUID', SZ, f[1])
        m += 1
    # U 盘内存模式：ramdisk.sys 开机时自己上报一个检测到的设备（DetectedInternal\Ramdisk），再给读进内存的 ISO 建一个卷设备
    # （Ramdisk\RamVolume，没有功能驱动，以原始设备方式运行）。TXTSETUP 里没有这两条，PnP 找不到驱动就不会启动它们
    for hid, svc in (('detectedinternal#ramdisk', 'Ramdisk'), ('detected#ramdisk', 'Ramdisk'), ('ramdisk#ramvolume', None)):
        k = 'ControlSet001\\Control\\CriticalDeviceDatabase\\' + hid
        sysh.set(k, 'ClassGUID', SZ, '{9D6D66A6-0B0C-4563-9077-A0E9A7955AE4}')
        if svc: sysh.set(k, 'Service', SZ, svc)
    say(f'开机加载的驱动 {n} 个，关键设备数据库 {m} 条')


# 开始菜单（Programs）和桌面（Desktop）上的快捷方式：(位置, 名称, 目标, 参数, 说明)。PE 的系统盘固定是 X:
SHORTCUTS = [
    (('Programs', 'Desktop'), '命令提示符', '%SystemRoot%\\system32\\cmd.exe', '', '命令行'),
    (('Programs', 'Desktop'), '7-Zip 文件管理器', '%SystemDrive%\\TOOLS\\7-Zip\\7zFM.exe', '', '浏览文件、压缩和解压'),
    (('Programs', 'Desktop'), 'PartitionMagic 分区魔术师', '%SystemDrive%\\TOOLS\\PartitionMagic\\PMagicNT.exe', '/PQB=B:\\TEMP\\PQ_BATCH.PQB', '调整分区大小、合并、转换'),   # 批处理文件默认写在程序目录，光盘上写不了（Error 600）
    (('Programs', 'Desktop'), 'Ghost 备份还原', '%SystemDrive%\\TOOLS\\Ghost\\Ghost32.exe', '', '分区和硬盘的备份、还原、对拷'),
    (('Programs', 'Desktop'), '引导修复 NTBOOTautofix', '%SystemDrive%\\TOOLS\\NTBOOTautofix\\NTBOOTautofix.exe', '', '修复 MBR、分区引导扇区、boot.ini 和 BCD'),
    (('Programs',), '备份恢复\\Ghost 镜像浏览器', '%SystemDrive%\\TOOLS\\Ghost\\Ghostexp.exe', '', '查看 .gho 镜像、提取其中的文件'),
    (('Programs',), '备份恢复\\PhotoRec 文件恢复（图形界面）', '%SystemDrive%\\TOOLS\\TestDisk\\qphotorec_win.exe', '', '按文件类型找回误删、格式化丢失的文件', 'B:\\TEMP'),
    (('Programs',), '备份恢复\\PhotoRec 文件恢复（命令行）', '%SystemDrive%\\TOOLS\\TestDisk\\photorec_win.exe', '', '按文件类型找回误删、格式化丢失的文件', 'B:\\TEMP'),
    (('Programs',), '磁盘工具\\TestDisk 分区恢复', '%SystemDrive%\\TOOLS\\TestDisk\\testdisk_win.exe', '', '找回丢失的分区、修复分区表和引导扇区', 'B:\\TEMP'),
    (('Programs',), '磁盘工具\\CrystalDiskInfo 硬盘健康', '%SystemDrive%\\TOOLS\\CrystalDiskInfo\\DiskInfo32.exe', '', '查看硬盘 SMART 健康状态和温度'),
    (('Programs',), '磁盘工具\\磁盘分区（DiskPart）', '%SystemRoot%\\system32\\cmd.exe', '/k diskpart', '命令行分区工具'),
    (('Programs',), '维护修复\\Windows 密码修改（NTPWEdit）', '%SystemDrive%\\TOOLS\\NTPWEdit\\ntpwedit.exe', '', '清除或修改本地账户密码'),
    (('Programs',), '硬件检测\\CPU-Z 硬件信息', '%SystemDrive%\\TOOLS\\CPU-Z\\cpuz_x32.exe', '', '查看处理器、主板、内存'),
    (('Programs',), '硬件检测\\内存测试（MemTest）', '%SystemDrive%\\TOOLS\\MemTest\\memtest.exe', '', '检测内存错误。要测的大小请手动填（如 100）：PE 没有页面文件，默认的“全部未用内存”会申请失败'),
    (('Programs',), '硬件检测\\桌面硬件信息', '%SystemDrive%\\TOOLS\\DesktopInfo\\DesktopInfo.exe', '', '在桌面右上角显示计算机名、处理器、内存、磁盘和网络'),
    (('Programs',), '文件管理\\Explorer++ 文件管理器', '%SystemDrive%\\TOOLS\\Explorer++\\Explorer++.exe', '', '多标签文件管理器'),
    (('Programs',), '记事本', '%SystemRoot%\\notepad.exe', '', ''),
    (('Programs',), '注册表编辑器', '%SystemRoot%\\regedit.exe', '', ''),
    (('Programs',), '任务管理器', '%SystemRoot%\\system32\\taskmgr.exe', '', ''),
]


# 外壳组件的自注册：DLL 里内嵌一份名为 REGINST 的 INF，安装时由 advpack 按节套用。PE 没经过这一步
REGINST = (('shell32.dll', ('RegDll', 'RegDllNT', 'RegDllNTServer')), ('browseui.dll', ('InstallBrowseUIShell',)),
           ('shdocvw.dll', ('InstallControls', 'InstallBrowser', 'InstallOnlyShell', 'InstallXP')))


def apply_reginst(hv):
    n = 0
    for dll, names in REGINST:
        raw = run([SEVEN_ZIP, 'e', '-so', os.path.join(X, dll), '.rsrc/REGINST/REGINST'])
        secs = inf_sections(raw.decode('utf-16') if raw[:2] == b'\xff\xfe' else raw.decode('gbk', 'replace')); st = inf_strings(secs)
        st |= {'_sys_mod_path': dll, '10': '%SystemRoot%', '25': '%SystemRoot%', '11': '%SystemRoot%\\System32'}   # 目录编号同 advpack
        for name in names:
            body = {k.strip().lower(): [x.strip() for x in v.split(',')] for k, v in (l.split('=', 1) for l in secs.get(name.lower(), []) if '=' in l)}
            for s in body.get('delreg', []):                                           # advpack 的顺序：先删后加；带“!”的是回滚用的，跳过
                if s and not s.startswith('!'): hv.delreg(secs.get(s.lower(), []), st)
            for s in body.get('addreg', []):
                if s and not s.startswith('!'): n += hv.addreg(secs.get(s.lower(), []), st)
    say(f'外壳组件自注册 {n} 个值')


# 用 ATL 注册脚本（资源类型 REGISTRY，.rgs 格式）自注册的 COM 组件：网络配置引擎、网络连接管理器
RGS_DLLS = ('netcfgx.dll', 'netman.dll')


def apply_rgs(hv):
    """解析 .rgs：根键 { [NoRemove|ForceRemove|Delete] 名称 [= 类型 值] [{ ... }] | val 名称 = 类型 值 }"""
    n = 0
    for dll in RGS_DLLS:
        tmp = os.path.join(WORK, 'rgs', dll); wipe(tmp); os.makedirs(tmp)
        run([SEVEN_ZIP, 'x', '-y', '-o' + tmp, os.path.join(X, dll), '.rsrc/REGISTRY/*'])
        for root, _, fs in os.walk(tmp):
            for f in fs:
                raw = open(os.path.join(root, f), 'rb').read()
                text = raw.decode('utf-16') if raw[:2] == b'\xff\xfe' else raw.decode('gbk', 'replace')
                toks = re.findall(r"'(?:[^']|'')*'|\{[0-9A-Fa-f-]{36}\}|[{}=]|[^\s{}=']+", text.replace('%MODULE%', dll)); i = 0   # GUID 名字自带大括号

                def val():
                    nonlocal i
                    typ, v = toks[i + 1].lower(), toks[i + 2]; i += 3
                    v = v[1:-1].replace("''", "'") if v.startswith("'") else v
                    if typ == 'd': return DWORD, int(v, 0)
                    if typ == 'b': return BINARY, bytes.fromhex(v)
                    return SZ, v

                def block(key):
                    nonlocal i, n
                    while i < len(toks) and toks[i] != '}':
                        w = toks[i]
                        if w.lower() == 'val':
                            name = toks[i + 1].strip("'"); i += 2; typ, v = val(); target = key
                            h, k = hv.route('HKLM', target) if target else (None, None)
                            if h: h.set(k, name, typ, v); n += 1
                            continue
                        if w.lower() in ('noremove', 'forceremove'): i += 1; w = toks[i]
                        elif w.lower() == 'delete': i += 2; continue
                        name = w.strip("'"); i += 1; sub = key + '\\' + name if key else name
                        if i < len(toks) and toks[i] == '=':
                            typ, v = val(); h, k = hv.route('HKLM', sub)
                            if h: h.set(k, '', typ, v); n += 1
                        else:
                            h, k = hv.route('HKLM', sub)
                            if h and k: h.create(k)
                        if i < len(toks) and toks[i] == '{': i += 1; block(sub); i += 1

                while i < len(toks):
                    r = toks[i].upper(); i += 2                                       # 根键和后面的“{”
                    block({'HKCR': 'SOFTWARE\\Classes', 'HKEY_CLASSES_ROOT': 'SOFTWARE\\Classes', 'HKLM': '', 'HKEY_LOCAL_MACHINE': ''}.get(r, None) or '')
                    i += 1
    say(f'ATL 组件注册 {n} 个值')


def file_version(path):
    """返回 (主.次.构建.修订, FileVersion 字符串)，取自版本资源"""
    b = open(path, 'rb').read(); i = b.find(b'\xbd\x04\xef\xfe')
    ms, ls = struct.unpack_from('<II', b, i + 8)
    s, j = '', b.rfind('FileVersion\0'.encode('utf-16le'))                     # 版本资源在文件末尾，前面可能还有同名的普通字符串
    if j > 0:
        k = j + 24
        while b[k:k + 2] == b'\0\0': k += 2                                       # 跳过 4 字节对齐的填充
        s = b[k:k + 200].decode('utf-16le', 'replace').split('\0')[0]
    return (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF), s


def build_hives(s32, cmdline, txt, paths=(), user_reg=()):
    hd = os.path.join(WORK, 'hives'); wipe(hd); os.makedirs(hd)
    shutil.copy2(os.path.join(X, 'SETUPREG.HIV'), os.path.join(hd, 'SYSTEM'))
    hv = Hives(Hive(os.path.join(hd, 'SYSTEM')), Hive.new(os.path.join(hd, 'SOFTWARE')), Hive.new(os.path.join(hd, 'DEFAULT')))
    total = 0
    for inf, secnames in (('HIVESYS.INF', ('addreg', 'addreg.fresh')), ('HIVEDEF.INF', ('addreg',)), ('HIVESFT.INF', ('addreg',)), ('HIVECLS.INF', ('addreg',)),
                          ('DMREG.INF', ('dm.addreg',))):
        isecs = inf_sections(rd(os.path.join(X, inf))); strings = inf_strings(isecs)
        for s in ('delregfirst',): hv.delreg(isecs.get(s, []), strings)
        for s in secnames: total += hv.addreg(isecs.get(s, []), strings)
        hv.delreg(isecs.get('delreg', []), strings)
    say(f'注册表模板写入 {total} 个值' + (f'，跳过 {len(hv.bad)} 行无法解析的：' + ' | '.join(hv.bad[:5]) if hv.bad else ''))
    apply_reginst(hv)
    apply_rgs(hv)
    sysh = hv.system
    boot_drivers(sysh, txt)
    # 服务组顺序：模板换成了完整系统的顺序，里面没有 setupdd.sys 所在的“drivers”组，它会被挪到最后初始化，
    # 光盘就认不出来（STOP 0x7B）。PE 模式下它必须最先初始化，所以放回最前面
    k = 'ControlSet001\\Control\\ServiceGroupOrder'; order = [x for x in sysh.values(k)['List'][1].decode('utf-16le').split('\0') if x]
    sysh.set(k, 'List', MULTI, ['drivers'] + [x for x in order if x.lower() != 'drivers'])
    # PE：winlogon 以“安装中”模式运行 CmdLine 指定的程序，程序退出后重启。SetupType 必须是 1（完整安装）：
    # 只有这样 lsass 才会在内存里新建 SAM 和安全策略数据库；设成 2 时它去读空数据库，报“参数无效”后系统重启
    sysh.set('Setup', 'SystemSetupInProgress', DWORD, 1); sysh.set('Setup', 'SetupType', DWORD, 1); sysh.set('Setup', 'CmdLine', SZ, cmdline)
    sysh.set('Setup', 'OsLoaderPath', SZ, '\\')
    # 服务账户：PE 里只有 SYSTEM 能用，NetworkService / LocalService 登录不了，模板里的这类服务一律改成 LocalSystem
    for s in sysh.subkeys('ControlSet001\\Services'):
        v = sysh.values('ControlSet001\\Services\\' + s).get('ObjectName')
        if v and v[1].decode('utf-16le', 'replace').rstrip('\0').upper().startswith('NT AUTHORITY'):
            sysh.set('ControlSet001\\Services\\' + s, 'ObjectName', SZ, 'LocalSystem')
    # 安装模式下 services.exe 只启动 Setup\AllowStart 里列出的服务
    # 网络服务也要列进去：INetCfg 装完组件会立即启动它们，不在列表里就报“拒绝访问”，组件安装随之失败
    for s in ('vds', 'dmserver', 'dmadmin', 'Tcpip', 'NetBT', 'Smb', 'LmHosts', 'Dhcp', 'Dnscache', 'Nla', 'IPSec', 'PolicyAgent', 'Atmarpc',
              'LanmanWorkstation', 'MRxSmb', 'Rdbss', 'Mup', 'NetBIOS', 'Browser', 'LanmanServer', 'Srv', 'NtLmSsp', 'Messenger', 'Alerter',
              'Netlogon', 'RpcLocator', 'Netman'):
        sysh.create('Setup\\AllowStart\\' + s)
    # 安装盘模板给 mountmgr 设了 NoAutoMount=1（文本安装阶段自己分配盘符），PE 里这样硬盘上已有的分区开机都没有盘符
    sysh.set('ControlSet001\\Services\\mountmgr', 'NoAutoMount', DWORD, 0)
    # 内存盘驱动（src\nt5\jyramdsk.c）：内核开机加载（Start = 1），建 B: 盘；临时目录放在上面，jypeinit 开机时建 B:\TEMP
    k = 'ControlSet001\\Services\\jyramdsk'
    for n, v in (('Type', 1), ('Start', 1), ('ErrorControl', 0)): sysh.set(k, n, DWORD, v)
    sysh.set(k, 'ImagePath', EXPAND, 'system32\\DRIVERS\\jyramdsk.sys'); sysh.set(k, 'DisplayName', SZ, 'JYPE RAM Disk')
    for n in ('TEMP', 'TMP'):
        sysh.set('ControlSet001\\Control\\Session Manager\\Environment', n, EXPAND, 'B:\\TEMP'); hv.default.set('Environment', n, EXPAND, 'B:\\TEMP')
    # 产品类型报成工作站（WinNT）：PartitionMagic 8 等老工具在服务器版上拒绝运行（ntdll!RtlGetNtProductType）
    sysh.set('ControlSet001\\Control\\ProductOptions', 'ProductType', SZ, 'WinNT')
    # 系统级错误（“驱动器中没有软盘，请插入”之类）不弹框，按取消处理，只记日志。Ghost32 扫描驱动器碰到空软驱会一直弹这个框，
    # 带软驱的老电脑都会遇到；按进程设 SetErrorMode 不行，explorer 启动程序时会给新进程恢复默认。程序加载失败等应用程序错误照常提示（已实测）
    sysh.set('ControlSet001\\Control\\Windows', 'ErrorMode', DWORD, 1)
    k = 'ControlSet001\\Control\\Session Manager\\Environment'
    sysh.set(k, 'Path', EXPAND, ';'.join([sysh.values(k)['Path'][1].decode('utf-16le').rstrip('\0')] + list(paths)))
    # 区域设置：默认代码页、语言、区域本来由文本安装阶段按 TXTSETUP 的 [nls] 段写入，PE 没经过这一步
    nls = {k.strip().lower(): [x.strip() for x in v.split(',')] for k, v in (l.split('=', 1) for l in txt.get('nls', []) if '=' in l)}
    c = 'ControlSet001\\Control\\Nls\\'
    for name, key in (('ACP', 'ansicodepage'), ('OEMCP', 'oemcodepage'), ('MACCP', 'maccodepage')): sysh.set(c + 'CodePage', name, SZ, nls[key][1])
    sysh.set(c + 'Language', 'Default', SZ, nls['unicodecasetable'][1]); sysh.set(c + 'Locale', '', SZ, nls['defaultlayout'][0])
    # 默认区域所属的语言组也要标为“已安装”（图形安装阶段按 INTL.INF 做的），否则 IsValidLocale 认为中文没装，
    # 静态链接 C 运行库的程序（diskpart 等）停在 C 区域，中文一律输出不了。只套用语言组和控制台两类注册项，不装输入法
    intl = inf_sections(rd(os.path.join(X, 'INTL.INF'))); istr = inf_strings(intl)
    loc = {k.strip().lower(): v for k, v in (l.split('=', 1) for l in intl.get('locales', []) if '=' in l)}
    group = inf_fields(loc[nls['defaultlayout'][0].lower()], istr)[2]
    regs = [x.strip() for l in intl.get(f'lg_install_{group}', []) if l.lower().startswith('addreg') for x in l.split('=', 1)[1].split(',')]
    regs = [r for r in regs if r.lower().startswith(('nls.lgreg.install.', 'console.lgreg.install.'))]
    for r in regs: hv.addreg(intl.get(r.lower(), []), istr)
    say(f'语言组 {group}：' + ' '.join(regs))
    for key, name, typ, val in user_reg: hv.default.set(key, name, typ, val)
    # 用户配置目录：PE 里没有登录用户，USERPROFILE 指向光盘上的 \\PROFILE；按 HKCU 登记的（中文）文件夹名建好桌面、开始菜单等目录
    sysh.set(k, 'USERPROFILE', EXPAND, '%SystemDrive%\\PROFILE')
    # 用户配置清单：图形安装阶段才会建，PE 里只有一个指向不存在目录的 ProfilesDirectory。没有 SYSTEM 账户（S-1-5-18）这一项时，
    # 用户配置相关的函数一律返回“找不到文件”，Microsoft 网络客户端因此装不上（实测）。全部指到光盘上的 \\PROFILE
    pl = 'Microsoft\\Windows NT\\CurrentVersion\\ProfileList'
    hv.software.set(pl, 'ProfilesDirectory', EXPAND, '%SystemDrive%\\PROFILE')
    hv.software.set(pl, 'AllUsersProfile', SZ, 'All Users'); hv.software.set(pl, 'DefaultUserProfile', SZ, 'Default User')
    hv.software.set(pl + '\\S-1-5-18', 'ProfileImagePath', EXPAND, '%SystemDrive%\\PROFILE')
    hv.software.set(pl + '\\S-1-5-18', 'Flags', DWORD, 12); hv.software.set(pl + '\\S-1-5-18', 'State', DWORD, 0)
    hv.software.set(pl + '\\S-1-5-18', 'Sid', BINARY, bytes.fromhex('010100000000000512000000'))
    os.makedirs(os.path.join(os.path.dirname(os.path.dirname(s32)), 'PROFILE', 'Default User'), exist_ok=True)
    # explorer 以 SYSTEM 身份运行，展开 %USERPROFILE% 用的是 SYSTEM 账户的配置目录，不认这个环境变量，所以外壳文件夹直接写成光盘上的路径
    usfk = 'Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\User Shell Folders'; usf = hv.default.values(usfk)
    for n, (typ, b) in list(usf.items()):
        v = b.decode('utf-16le').rstrip('\0')
        if v.startswith('%USERPROFILE%'): hv.default.set(usfk, n, EXPAND, v.replace('%USERPROFILE%', '%SystemDrive%\\PROFILE', 1))
    for name in ('Desktop', 'Programs', 'Startup', 'Personal', 'Favorites', 'SendTo', 'Templates'):
        sub = usf[name][1].decode('utf-16le').rstrip('\0').replace('%USERPROFILE%\\', '')
        os.makedirs(os.path.join(os.path.dirname(os.path.dirname(s32)), 'PROFILE', sub), exist_ok=True)
    # 所有用户的外壳文件夹（开始菜单会把它和用户自己的合并显示）：注册表里没有登记时 explorer 会到只读光盘上去建，建不了，
    # “所有程序”就打不开。按用户文件夹的名字在 \\PROFILE\\All Users 下建一套
    cusf = 'Microsoft\\Windows\\CurrentVersion\\Explorer\\User Shell Folders'
    for common, user in (('Common Desktop', 'Desktop'), ('Common Start Menu', 'Start Menu'), ('Common Programs', 'Programs'), ('Common Startup', 'Startup'),
                         ('Common Documents', 'Personal'), ('Common Templates', 'Templates'), ('Common AppData', 'AppData'), ('Common Favorites', 'Favorites')):
        sub = usf[user][1].decode('utf-16le').rstrip('\0').replace('%USERPROFILE%\\', '')
        hv.software.set(cusf, common, EXPAND, '%SystemDrive%\\PROFILE\\All Users\\' + sub)
        os.makedirs(os.path.join(os.path.dirname(os.path.dirname(s32)), 'PROFILE', 'All Users', sub), exist_ok=True)
    # 网络提供程序的硬件顺序：模板只建了空键，网络客户端安装时读不到 ProviderOrder 就报“找不到文件”并整体回滚
    sysh.set('ControlSet001\\Control\\NetworkProvider\\HwOrder', 'ProviderOrder', SZ, 'LanmanWorkstation')
    # 网卡类：类安装程序 netcfgx 负责给新网卡建网络配置实例（来自 netclass.inf 的 ClassInstall32，PE 没经过安装）
    nc = 'ControlSet001\\Control\\Class\\{4D36E972-E325-11CE-BFC1-08002BE10318}'
    for n, v in (('', '网络适配器'), ('Class', 'Net'), ('Icon', '-5'), ('Installer32', 'NetCfgx.dll,NetClassInstaller'), ('EnumPropPages32', 'NetCfgx.dll,NetPropPageProvider')):
        sysh.set(nc, n, SZ, v)
    # 驱动签名：未签名或签名无法校验时不弹窗（PE 里装网卡驱动，没人点确认）
    for k2 in ('Microsoft\\Driver Signing', 'Microsoft\\Non-Driver Signing'): hv.software.set(k2, 'Policy', BINARY, b'\0')
    hv.software.set('Microsoft\\Windows\\CurrentVersion\\Setup', 'SourcePath', SZ, 'X:\\')
    # 关机对话框不要“关闭事件跟踪程序”（服务器版默认要求填关机原因）
    for n in ('ShutdownReasonOn', 'ShutdownReasonUI'): hv.software.set('Policies\\Microsoft\\Windows NT\\Reliability', n, DWORD, 0)
    hv.default.set('Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\Explorer', 'StartMenuLogOff', DWORD, 1)    # PE 里没有“注销”
    # explorer 首次登录会自动打开开始菜单（直到 StartButtonBalloonTip 变成 2）；光盘上的注册表不保存，每次开机都算首次登录，
    # 开机后键盘输入会落进开始菜单，按到“关机(U)”再回车就真关机了
    hv.default.set('Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced', 'StartButtonBalloonTip', DWORD, 2)
    # StartMenuInit 小于 2 时 explorer 先做开始菜单迁移，迁移会删掉上面这个值，所以也要预先设好
    hv.default.set('Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced', 'StartMenuInit', DWORD, 2)
    hv.default.set('Software\\Microsoft\\Windows\\CurrentVersion\\Applets\\Tour', 'RunCount', DWORD, 0)   # 工作站模式下 explorer 会弹“漫游 Windows XP”
    hv.software.set('Microsoft\\Windows\\CurrentVersion\\Run', 'DesktopInfo', SZ, 'X:\\TOOLS\\DesktopInfo\\DesktopInfo.exe')   # 桌面右上角的硬件信息，和 Win11 版一样开机自动显示
    # 桌面上隐藏 Internet Explorer（镜像里没有 IE）和网上邻居（还没有网络）
    for menu in ('NewStartPanel', 'ClassicStartMenu'):
        for clsid in ('{871C5380-42A0-1069-A2EA-08002B30309D}', '{208D2C60-3AEA-1069-A2D7-08002B30309D}'):
            hv.default.set('Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\HideDesktopIcons\\' + menu, clsid, DWORD, 1)
    from lnk import make_lnk
    folder = {n: os.path.join(os.path.dirname(os.path.dirname(s32)), 'PROFILE', usf[n][1].decode('utf-16le').rstrip('\0').replace('%USERPROFILE%\\', ''))
              for n in ('Desktop', 'Programs')}
    made = 0
    for where, name, target, args, desc, *wd in SHORTCUTS:                  # 名称里的“\\”是开始菜单里的子文件夹；第 6 项是工作目录（默认 X:\\）
        absolute = target.replace('%SystemRoot%', 'X:\\I386').replace('%SystemDrive%', 'X:')
        if target.startswith('%SystemDrive%\\TOOLS\\') and not os.path.exists(os.path.join(os.path.dirname(os.path.dirname(s32)), target[14:])): continue   # 用户自备的工具没带
        made += 1
        for w in where:
            path = os.path.join(folder[w], name + '.lnk'); os.makedirs(os.path.dirname(path), exist_ok=True)
            make_lnk(path, target, absolute, args, wd[0] if wd else '%SystemDrive%\\', desc)
    say(f'快捷方式 {made} 个')
    # 系统版本：图形安装阶段写入，tasklist 等工具靠它判断系统版本（缺了会报“远程系统必须运行 Windows 2000 或更高版本”）
    (v1, v2, build, _), fv = file_version(os.path.join(X, 'ntoskrnl.exe'))
    sp = [n.rsplit('.SP', 1)[1] for n in os.listdir(CD) if re.match(r'WIN51.*\.SP\d+$', n, re.I)]
    k = 'Microsoft\\Windows NT\\CurrentVersion'
    hv.software.set(k, 'CurrentVersion', SZ, f'{v1}.{v2}'); hv.software.set(k, 'CurrentBuildNumber', SZ, str(build))
    if sp: hv.software.set(k, 'CSDVersion', SZ, f'Service Pack {sp[0]}')
    m = re.search(r'\((.+)\)', fv)
    if m: hv.software.set(k, 'BuildLab', SZ, f'{build}.{m[1]}')
    # LSA 通知包：模板里的 RASSFM、KDCSVC 是远程访问和域控用的，PE 用不上，只留安全配置引擎的
    sysh.set('ControlSet001\\Control\\Lsa', 'Notification Packages', MULTI, ['scecli'])
    for h, name in ((hv.system, 'SETUPREG.HIV'), (hv.software, 'CONFIG\\SOFTWARE'), (hv.default, 'CONFIG\\DEFAULT')):
        h.save(ver=NT5); shutil.copy2(h.path, os.path.join(s32, name))
    for name in ('SAM', 'SECURITY'):                                              # 内核要求文件存在；内容由 lsass 开机时新建
        h = Hive.new(os.path.join(hd, name)); h.save(ver=NT5); shutil.copy2(h.path, os.path.join(s32, 'CONFIG', name))


def compile_nt5(name, sources, libs=(), gui=False, incl=()):
    """编译给 2003 用的程序，并检查导入函数和指令集（初代奔腾能跑），不通过就中止"""
    from nt5check import check
    out = os.path.join(WORK, 'bin', name + '.exe'); os.makedirs(os.path.dirname(out), exist_ok=True)
    src = [P('src', 'nt5', s) for s in sources] + [P('src', 'nt5', 'nt5rt.cpp')]
    run([os.path.join(TOOLCHAIN, 'i686-w64-mingw32-clang++')] + NT5_FLAGS + (['-mwindows'] if gui else []) + [x for d in incl for x in ('-I', d)] + ['-o', out] + src + ['-l' + l for l in libs])
    bad = check(out)
    if bad: raise SystemExit(f'{name}.exe 不能在 2003 / 老 CPU 上运行：{bad}')
    return out


def compile_driver(name, source):
    """编译给 2003 用的内核驱动（传统驱动，入口 DriverEntry），检查导入函数和指令集，并写入 PE 校验和"""
    from nt5check import check
    out = os.path.join(WORK, 'bin', name + '.sys'); os.makedirs(os.path.dirname(out), exist_ok=True)
    run([os.path.join(TOOLCHAIN, 'i686-w64-mingw32-clang'), '-march=i586', '-O2', '-s', '-ffreestanding', '-nostdlib', '-fno-asynchronous-unwind-tables',
         '-Wno-pragma-pack', '-I', os.path.join(os.path.dirname(TOOLCHAIN), 'include', 'ddk'),
         '-Wl,--subsystem,native:5.0,--entry,_DriverEntry@8,--image-base,0x10000,--major-os-version,5,--minor-os-version,0,--dynamicbase',
         '-o', out, P('src', 'nt5', source), '-lntoskrnl'])
    bad = check(out)
    if bad: raise SystemExit(f'{name}.sys 不能在 2003 / 老 CPU 上运行：{bad}')
    d = bytearray(open(out, 'rb').read()); co = struct.unpack_from('<I', d, 0x3c)[0] + 24 + 64
    struct.pack_into('<I', d, co, 0); s = 0
    for i in range(0, len(d) - len(d) % 2, 2): s += d[i] | d[i + 1] << 8; s = (s & 0xffff) + (s >> 16)
    struct.pack_into('<I', d, co, ((s & 0xffff) + (s >> 16)) + len(d)); open(out, 'wb').write(d)
    return out


def _unpack(pkg, sha, name):
    """解开下载包（只解压，不运行），返回解压目录"""
    src = os.path.join(CACHE, name)
    if not os.path.exists(src):
        if hashlib.sha256(open(pkg, 'rb').read()).hexdigest() != sha: raise SystemExit(f'{pkg} 的 SHA-256 不对')
        run([SEVEN_ZIP, 'x', pkg, '-o' + src, '-y'])
    return src


def add_tools(cd, s32):
    """第三方工具放在光盘 \\TOOLS 下，返回要加进 Path 的目录。每个程序导入的函数 2003 都必须有（build\\nt5check.py），
    它们静态导入、PE 里还没有的系统 DLL 按依赖关系补进 SYSTEM32"""
    from nt5check import check
    from pe import import_symbols
    tools = os.path.join(cd, 'TOOLS')
    src = _unpack(*SEVEN_ZIP_PKG, '7zip')
    dst = os.path.join(tools, '7-Zip'); os.makedirs(os.path.join(dst, 'Lang'))
    for n in ('7z.exe', '7z.dll', '7zFM.exe', '7zG.exe', 'License.txt'): shutil.copy2(os.path.join(src, n), dst)
    shutil.copy2(os.path.join(src, 'Lang', 'zh-cn.txt'), os.path.join(dst, 'Lang'))   # 7-Zip 按系统语言自动选用
    src = _unpack(*CPUZ_PKG, 'cpuz195')
    dst = os.path.join(tools, 'CPU-Z'); os.makedirs(dst)
    shutil.copy2(os.path.join(src, 'cpuz_x32.exe'), dst)
    ini = open(os.path.join(src, 'cpuz.ini'), 'rb').read()                          # 关掉联网检查更新
    ini = ini.decode('utf-16') if ini[:2] == b'\xff\xfe' else ini.decode('latin1')
    open(os.path.join(dst, 'cpuz.ini'), 'w', encoding='latin1', newline='').write(re.sub(r'(?m)^CheckUpdates=1', 'CheckUpdates=0', ini))
    # 下面三样是用户自备的（PartitionMagic 零售光盘、Ghost 11.5 压缩包、NTBOOTautofix），公开仓库里没有：有就带上，没有就跳过
    got = ['7-Zip 26.06', 'CPU-Z 1.95']
    src = os.path.join(CACHE, 'pm')
    if os.path.exists(os.path.join(src, 'PMagicNT.exe')) or os.path.exists(PM_ISO[0]):
        if not os.path.exists(os.path.join(src, 'PMagicNT.exe')):
            iso, sha = PM_ISO
            if hashlib.sha256(open(iso, 'rb').read()).hexdigest() != sha: raise SystemExit(f'{iso} 的 SHA-256 不对')
            tmp = os.path.join(CACHE, 'pm_src'); run([SEVEN_ZIP, 'x', iso, '-o' + tmp, '-y', 'ENGLISH\\Setup\\PMagic.cab', 'ENGLISH\\Setup\\Patch.cab'])
            for cab in ('PMagic.cab', 'Patch.cab'): run([SEVEN_ZIP, 'x', os.path.join(tmp, 'ENGLISH', 'Setup', cab), '-o' + src, '-y'])   # Patch.cab 里是配置文件 PQPB.RTC，缺了报 #1874
        dst = os.path.join(tools, 'PartitionMagic'); os.makedirs(dst)
        for n in PM_FILES: shutil.copy2(os.path.join(src, n), dst)
        got.append('PartitionMagic 8.01')
    else: say(f'没有 {PM_ISO[0]}，不带 PartitionMagic')
    if os.path.exists(os.path.join(CACHE, 'ghost115')) or os.path.exists(GHOST_ZIP[0]):
        src = _unpack(*GHOST_ZIP, 'ghost115')
        dst = os.path.join(tools, 'Ghost'); os.makedirs(dst)
        for n in ('Ghost32.exe', 'Ghostexp.exe'): shutil.copy2(os.path.join(src, n), dst)
        got.append('Ghost 11.5.1')
    else: say(f'没有 {GHOST_ZIP[0]}，不带 Ghost')
    pkg, sha = NTBOOT_EXE
    if os.path.exists(pkg):
        if hashlib.sha256(open(pkg, 'rb').read()).hexdigest() != sha: raise SystemExit(f'{pkg} 的 SHA-256 不对')
        dst = os.path.join(tools, 'NTBOOTautofix'); os.makedirs(dst); shutil.copy2(pkg, dst)
        got.append('NTBOOTautofix 2.5.7.1')
    else: say(f'没有 {pkg}，不带 NTBOOTautofix')
    for name, (pkg, sha) in NT5_TOOLS.items():
        src = _unpack(pkg, sha, 'nt5_' + name); dst = os.path.join(tools, name); os.makedirs(dst)
        if name == 'TestDisk':                                                 # 程序和运行库（cygwin、Qt）；说明文档不要
            src = os.path.join(src, 'testdisk-7.0')
            for n in os.listdir(src):
                if n.lower().endswith(('.exe', '.dll')) or n.upper() == 'COPYING.TXT': shutil.copy2(os.path.join(src, n), dst)
                elif n == '63': shutil.copytree(os.path.join(src, n), os.path.join(dst, n))   # cygwin 的终端定义（terminfo），缺了 TestDisk 不能运行
        elif name == 'CrystalDiskInfo':                                         # 只要 32 位程序和它用到的资源：默认主题、简中和英文、图表页、x86 的 DLL
            shutil.copy2(os.path.join(src, 'DiskInfo32.exe'), dst); shutil.copytree(os.path.join(src, 'License'), os.path.join(dst, 'License'))
            r = os.path.join(src, 'CdiResource'); d = os.path.join(dst, 'CdiResource')
            shutil.copytree(os.path.join(r, 'dialog'), os.path.join(d, 'dialog'))
            shutil.copytree(os.path.join(r, 'themes', 'Default'), os.path.join(d, 'themes', 'Default'))
            os.makedirs(os.path.join(d, 'language')); os.makedirs(os.path.join(d, 'dll'))
            for n in ('English.lang', 'Simplified Chinese.lang'): shutil.copy2(os.path.join(r, 'language', n), os.path.join(d, 'language'))
            for n in os.listdir(os.path.join(r, 'dll')):
                # JMicron USB 硬盘盒的 DLL（JM*）标着子系统 6.0（Vista），2003 不能加载，不带
                if n.lower().endswith('x86.dll') and not n.upper().startswith('JM'): shutil.copy2(os.path.join(r, 'dll', n), os.path.join(d, 'dll'))
            # PE 里没有 WMI：默认靠 WMI 找硬盘，一块都找不到。关掉后直接按 PhysicalDriveN 发 ATA 命令（键名取自程序本身，值的写法照它自己存的格式）
            open(os.path.join(dst, 'DiskInfo.ini'), 'w', encoding='ascii', newline='\r\n').write('[Setting]\nUseWMI="0"\nAdvancedDiskSearch="1"\nLanguage="Simplified Chinese"\n')
        else:
            keep = {'DesktopInfo': ['DesktopInfo.exe'], 'NTPWEdit': ['ntpwedit.exe', 'COPYING.txt', 'GPL.txt'], 'MemTest': ['memtest.exe'],
                    'Explorer++': ['Explorer++.exe']}[name]
            for n in os.listdir(src):
                if n in keep: shutil.copy2(os.path.join(src, n), dst)
    ini = open(P('config', 'nt5', 'desktopinfo.ini'), encoding='ascii').read().replace('\n', '\r\n')    # 只能是 ASCII，原因见文件开头
    open(os.path.join(tools, 'DesktopInfo', 'desktopinfo.ini'), 'w', encoding='ascii', newline='').write(ini)
    bins = [os.path.join(r, n) for r, _, fs in os.walk(tools) for n in fs if n.lower().endswith(('.exe', '.dll', '.ocx'))]
    bad = {os.path.relpath(f, tools): b for f in bins for b in [check(f, insn=False)] if b}
    local = {os.path.basename(f).lower() for f in bins}
    bad = {k: [x for x in v if not any(f'2003 没有 {l}' == x for l in local)] for k, v in bad.items()}
    bad = {k: v for k, v in bad.items() if v}
    if bad: raise SystemExit(f'这些工具在 2003 上缺函数：{bad}')
    seeds = {d for f in bins for d in import_symbols(f)} - local
    need, miss = closure(sorted(seeds), X, {})
    if miss: raise SystemExit(f'工具依赖的这些 DLL 2003 光盘上没有：{sorted(miss)}')
    have = {n.lower() for n in os.listdir(s32)}; extra = sorted(n for n in need if n.lower() not in have)
    for n in extra: shutil.copy2(os.path.join(X, n), s32)
    got += ['DesktopInfo 2.11', 'TestDisk 7.0', 'NTPWEdit 0.7', 'MemTest 7.0', 'Explorer++ 1.3.5', 'CrystalDiskInfo 9.9.5']
    say(f'工具：{"、".join(got)}，补系统 DLL {len(extra)} 个：{" ".join(extra)}')
    # 返回：加进 Path 的目录，以及要写进用户配置（HKCU，PE 里就是 DEFAULT）的设置
    return ['%SystemDrive%\\TOOLS\\7-Zip', '%SystemDrive%\\TOOLS\\Ghost'], [('Software\\7-Zip', 'Lang', SZ, 'zh-cn')]


def _patch(buf, off, old, new):
    old, new = bytes.fromhex(old), bytes.fromhex(new)
    if bytes(buf[off:off + len(old)]) != old: raise SystemExit(f'引导代码 {off:#x} 处和预期的不一样')
    buf[off:off + len(new)] = new


def boot_code():
    """U 盘引导代码，取自 2003 光盘，按特征查找，不写死偏移：
    MBR 引导代码（setupdd.sys 里文本安装程序写硬盘用的那份，前 440 字节）；FAT32 卷引导代码（ufat.dll 里 format 写的那份，
    三个扇区依次是引导扇区、FSInfo、第二段代码；第二段代码按 NT 的规矩放在卷内第 12 扇区，由引导扇区读入）。
    返回 (MBR 440 字节, 引导扇区, 第 12 扇区)。原版有两个毛病，在代码里空着的字节处打补丁，原有指令不挪位置：
    1. 读盘时只要扇区号在 BIOS 报告的 CHS 范围内就用 CHS：MBR 按分区表里的 CHS 值、卷引导代码按 BPB 里的磁头数换算。
       这些值是格式化时按当时的磁盘几何写的，U 盘换一台电脑，BIOS 报告的磁头数常常不一样（QEMU 实测 16 和 255 对不上，
       MBR 报 Error loading operating system，卷引导报 Disk error）。改成 BIOS 支持扩展读盘（LBA）就一律用 LBA，
       不支持时才退回原来的 CHS 读法（原版不支持 LBA 时直接报错）
    2. 卷引导代码用 BPB 里记录的驱动器号（通常 0x80）读盘。改成先把 BIOS 传进来的 DL 存进 BPB，后面的代码和 NTLDR 都读这一项，
       U 盘被 BIOS 当成别的驱动器号时也能启动（Windows 7 以后的引导代码也是用 DL）"""
    sd = open(os.path.join(X, 'setupdd.sys'), 'rb').read(); uf = open(os.path.join(X, 'ufat.dll'), 'rb').read()
    mbr = [sd[i:i + 512] for i in range(0, len(sd) - 511) if sd[i:i + 7] == bytes.fromhex('33c08ed0bc007c') and sd[i + 510:i + 512] == b'\x55\xaa'
           and b'Invalid partition table' in sd[i:i + 512]]
    f32 = [uf[i:i + 1536] for i in range(0, len(uf) - 1535, 0x200) if uf[i + 3:i + 11] == b'MSWIN4.1' and uf[i + 0x52:i + 0x5a] == b'FAT32   '
           and uf[i + 0x200:i + 0x204] == b'RRaA' and uf[i + 0x5fe:i + 0x600] == b'\x55\xaa' and uf[i + 0x5a:i + 0x5c] == b'\x33\xc9']   # 另一份开头先搬家，是 NEC PC-98 用的
    if len(mbr) != 1 or len(f32) != 1: raise SystemExit(f'没找到唯一的引导代码：MBR {len(mbr)} 份，FAT32 {len(f32)} 份')
    m = bytearray(mbr[0][:440]); s0 = bytearray(f32[0][:512]); s2 = f32[0][1024:]
    # MBR：0x9B 起是读引导扇区的子程序。0xBE 处比较起点是否超出 CHS 范围，改成直接跳到 0xE6 的 LBA 读法；
    # LBA 读法发现 BIOS 不支持扩展读盘时原本跳到 0x129 报错，改成跳到空白处 0x17E：popa 后转 0xCA 的 CHS 读法
    _patch(m, 0xbe, '39560a', 'eb2690')
    _patch(m, 0x129, '61f9', 'eb53')
    _patch(m, 0x17c, '00' * 57, '0000' + '61e948ff' + '00' * 51)
    # 卷引导扇区：0x6B mov dl,[bp+40] → mov [bp+40],dl；0xE0 起是读扇区子程序，0xE6 处“在 CHS 范围内就走 CHS”的跳转去掉；
    # 不支持扩展读盘时的三处跳转（原本到 0x129 报错）改到空白处 0x180：弹出已压栈的磁盘地址包，恢复寄存器后转 0x134 的 CHS 读法
    _patch(s0, 0x5a, '33c98ed1bcf47b8ec18ed9bd007c884e028a5640', '33c98ed1bcf47b8ec18ed9bd007c884e02885640')
    _patch(s0, 0xe6, '0f824a00', '90909090')
    _patch(s0, 0x109, '0f821c00', '0f827300')
    _patch(s0, 0x111, '0f851400', '0f856b00')
    _patch(s0, 0x118, '0f840d00', '0f846400')
    _patch(s0, 0x17b, '00' * 49, '00' * 5 + '6658' * 4 + '6661' + '6660' + 'e9a5ff' + '00' * 29)
    if b'\x66\x83\xc0\x0c' not in s0: raise SystemExit('FAT32 引导代码和预期的不一样')
    return bytes(m), bytes(s0), s2


USB_README = """JYPE 2003 U 盘启动（内存模式）

开机时把整个系统（JYPE2003.ISO）读进内存运行，启动完成后可以拔掉 U 盘。
给没有光驱、只能从 USB 启动的老电脑用。

制作
1. 把 U 盘格式化成 FAT32。U 盘要有分区表（在 Windows 里正常格式化的一般都有）。
2. 以管理员身份打开命令提示符，在这个文件夹里运行：
       jyusb.exe U盘的盘符:
   例如 jyusb.exe F:。看清楚显示的目标磁盘无误后输入 Y。
   它会复制 NTLDR、NTDETECT.COM、BOOTFONT.BIN、JYPE2003.ISO，写 WINNT.SIF，
   写入引导代码，并把这个分区设为活动分区。U 盘上原有的其他文件不动。
   Windows XP 到 Windows 11 都能运行，也可以在 JYPE 2003 光盘版里运行。

使用
- 开机进 BIOS 的启动菜单，选 USB-HDD（有的主板写作 USB Hard Disk 或直接显示 U 盘型号）。
- 内存至少 {ram} MB（整个光盘镜像要读进内存，另需约 100 MB 给系统；光盘启动不受此限制）。
- 启动后 U 盘会分到一个盘符，可以照常读写。

限制
- 只支持传统 BIOS 启动，不支持 UEFI。
- U 盘是 GPT 分区表或没有分区表时，jyusb 会提示，要先用磁盘管理或 diskpart 重新分区。
- BIOS 只有 USB-ZIP、USB-FDD 启动方式的电脑没有测试过。
"""


def ramdisk_loader():
    """内存模式用的加载器：2003 的 SETUPLDR.BIN 改一个字节。U 盘模式和光盘内存模式共用"""
    # 改一个字节：WINNT.SIF 里有 /rdpath 时，加载器把“交给内核前关闭 PXE 网络启动栈”的标志置 1，
    # 不管 ISO 是从网络还是本地盘读的；而 SETUPLDR.BIN 的实模式部分没有 PXE 接口（服务表第 15 项是 0），本地内存盘启动必定跳到空地址卡死
    # （QEMU 里读寄存器和栈确认）。原代码 if (从网络启动 || 内存盘启动) 关PXE()，把后一个条件的 je 改成 jmp，只在真正从网络启动时才关
    ldr = bytearray(open(os.path.join(X, 'SETUPLDR.BIN'), 'rb').read())
    pat = bytes.fromhex('381d04383400' '7508' '381dfc8a3400' '7405' 'e8')
    if ldr.count(pat) != 1: raise SystemExit('SETUPLDR.BIN 和预期的不一样，没找到要改的地方')
    ldr[ldr.find(pat) + 14] = 0xEB
    # 实模式部分会校验内嵌的加载器（从 MZ 起到文件末尾的 PE 映像）的 PE 校验和，不对就报 NTLDR is corrupt，重算
    mz = ldr.find(b'MZ', 0x1000); co = mz + struct.unpack_from('<I', ldr, mz + 0x3c)[0] + 0x58
    struct.pack_into('<I', ldr, co, 0); s = 0
    for i in range(mz, len(ldr) - 1, 2): s += ldr[i] | ldr[i + 1] << 8; s = (s & 0xffff) + (s >> 16)
    struct.pack_into('<I', ldr, co, ((s & 0xffff) + (s >> 16)) + len(ldr) - mz)
    return bytes(ldr)


def make_usb(iso, s32):
    """U 盘内存模式要用的文件，放在 out\\2003\\usb：jyusb.exe 把它们复制到 FAT32 的 U 盘上并写好引导代码。
    启动时 U 盘上的 NTLDR（就是 2003 的 SETUPLDR.BIN）按 WINNT.SIF 把整个 ISO 经 BIOS 读进内存，
    再由 ramdisk.sys 把这块内存当成光盘（/rdexportascd），之后的启动过程和光盘一模一样，U 盘可以拔掉。
    NT5 内核本身不能从 USB 启动，这是老电脑用 U 盘启动它的唯一办法"""
    usb = os.path.join(OUT, 'usb'); wipe(usb); os.makedirs(usb)
    mbr, s0, s2 = boot_code()
    h = os.path.join(WORK, 'bin', 'bootcode.h')
    with open(h, 'w') as f:
        f.write('// build_2003.py 生成：引导代码取自 2003 光盘（见 boot_code()）\n')
        for n, b in (('MBR_CODE', mbr), ('FAT32_S0', s0), ('FAT32_S12', s2)):
            f.write(f'static const unsigned char {n}[{len(b)}] = {{' + ','.join(str(x) for x in b) + '};\n')
    shutil.copy2(compile_nt5('jyusb', ['jyusb.cpp'], incl=[os.path.dirname(h)]), usb)
    open(os.path.join(usb, 'NTLDR'), 'wb').write(ramdisk_loader())
    for n in ('NTDETECT.COM', 'BOOTFONT.BIN'): shutil.copy2(os.path.join(X, n), usb)
    # BootPath 是内存盘（也就是 ISO）里的系统文件目录，加载器到这里找内核。/rdpath 是 ISO 在 U 盘上的位置，必须写完整的 ARC 路径：
    # 只写文件名时加载器当成网络启动（PXE 从 TFTP 下载），交给内核前要调 PXE 接口关网卡，U 盘启动没有这个接口，跳到空地址卡死。
    # rdisk(0) 是 BIOS 的 0x80 号盘，从 U 盘启动时就是 U 盘；partition(1) 是第一个分区，jyusb 按 U 盘实际的分区位置改写
    open(os.path.join(usb, 'WINNT.SIF'), 'wb').write(('[SetupData]\r\nBootDevice = "ramdisk(0)"\r\nBootPath = "\\I386\\SYSTEM32\\"\r\n'
        'OsLoadOptions = "/fastdetect /minint /rdexportascd /rdpath=multi(0)disk(0)rdisk(0)partition(1)\\JYPE2003.ISO"\r\n').encode('ascii'))
    shutil.copy2(iso, os.path.join(usb, 'JYPE2003.ISO'))
    ram = (os.path.getsize(iso) // 1048576 + 100 + 63) // 64 * 64                     # 与 jyusb.cpp 的建议值算法相同
    open(os.path.join(usb, '使用说明.txt'), 'w', encoding='utf-8-sig', newline='\r\n').write(USB_README.replace('{ram}', str(ram)))
    say(f'U 盘文件 {usb}')


# 光盘的传统 BIOS 启动菜单（2026-12-14）：ISOLINUX（SYSLINUX 6.03，kernel.org，GPL，SHA-256 与官方一致）。
# 默认项接力启动 2003 原来的光盘引导扇区；DOS 项用 MEMDISK 把用户提供的 Ghost.iso 里的 DOS 启动软盘读进内存启动
SYSLINUX_PKG = (P('cache', 'dl', 'syslinux', 'syslinux-6.03.tar.xz'), '26d3986d2bea109d5dc0e4f8c4822a459276cf021125e8c9f23c3cca5d8c850e')
SYSLINUX_FILES = {'core/isolinux.bin': 'ISOLINUX.BIN', 'com32/elflink/ldlinux/ldlinux.c32': 'LDLINUX.C32', 'com32/menu/menu.c32': 'MENU.C32',
                  'com32/libutil/libutil.c32': 'LIBUTIL.C32', 'com32/lib/libcom32.c32': 'LIBCOM32.C32', 'com32/chain/chain.c32': 'CHAIN.C32',
                  'com32/modules/reboot.c32': 'REBOOT.C32', 'com32/modules/poweroff.c32': 'POWEROFF.C32', 'memdisk/memdisk': 'MEMDISK'}
# 用户提供的 DOS 版 Ghost 启动盘（Win98 的 DOS 7.1 + Ghost 11.5.1 DOS 版，2.88 MB 软盘镜像）。用户自己的授权，不能放进公开 Release
GHOST_DOS_ISO = (P('Ghost.iso'), '143615ed50844eb577d5f48f3d79dceab031f59ff08c35ba8cc3c5ce712c70c1')
ISOLINUX_CFG = """UI menu.c32
PROMPT 0
TIMEOUT 80
MENU TITLE JYPE 2003 - Boot Menu
MENU AUTOBOOT Starting JYPE 2003 PE in # second{,s}...
DEFAULT pe

LABEL pe
  MENU LABEL ^1. JYPE 2003 PE{ram}
  BOOT /ISOLINUX/ETFSBOOT.BIN

LABEL ghost
  MENU LABEL ^2. DOS Ghost 11.5 (exit Ghost for a DOS prompt)
  KERNEL /ISOLINUX/MEMDISK
  INITRD /ISOLINUX/DOSGHOST.IMG
  APPEND floppy

LABEL hd
  MENU LABEL ^3. Boot from first hard disk
  COM32 /ISOLINUX/CHAIN.C32
  APPEND hd0

LABEL reboot
  MENU LABEL ^4. Reboot
  COM32 /ISOLINUX/REBOOT.C32

LABEL off
  MENU LABEL ^5. Power off
  COM32 /ISOLINUX/POWEROFF.C32
"""


def fat12_replace(img, name83, data):
    """改写 FAT12 软盘镜像根目录里一个文件的内容（新内容不能超过它原来占的第一个簇）"""
    b = bytearray(img); bps, spc, rsv, nfat, nroot = struct.unpack_from('<HBHBH', b, 11); fatsz = struct.unpack_from('<H', b, 22)[0]
    root = (rsv + nfat * fatsz) * bps; data0 = root + nroot * 32
    for i in range(nroot):
        e = root + i * 32
        if b[e:e + 11] == name83:
            clus = struct.unpack_from('<H', b, e + 26)[0]
            if len(data) > spc * bps: raise SystemExit(f'{name83} 新内容超过一个簇')
            o = data0 + (clus - 2) * spc * bps; b[o:o + spc * bps] = data.ljust(spc * bps, b'\0'); struct.pack_into('<I', b, e + 28, len(data))
            return bytes(b)
    raise SystemExit(f'软盘镜像里没有 {name83}')


def add_boot_menu(root, ram=False):
    """在光盘目录 root 里放 \\ISOLINUX（启动菜单），返回给 write_iso 的 boot_file"""
    src = _unpack(*SYSLINUX_PKG, 'syslinux')
    tarf = os.path.join(src, 'syslinux-6.03.tar')
    base = os.path.join(src, 'syslinux-6.03', 'bios')
    if not os.path.exists(base): run([SEVEN_ZIP, 'x', tarf, '-o' + src, '-y'])
    d = os.path.join(root, 'ISOLINUX'); wipe(d); os.makedirs(d)
    for s, n in SYSLINUX_FILES.items(): shutil.copy2(os.path.join(base, *s.split('/')), os.path.join(d, n))
    shutil.copy2(os.path.join(CD, '[BOOT]', 'Boot-NoEmul.img'), os.path.join(d, 'ETFSBOOT.BIN'))   # 菜单里用 BOOT 关键字接力（6.03 的 KERNEL 不按 .bin 扩展名识别，会当成 Linux 内核报 Invalid argument）
    flp = os.path.join(CACHE, 'ghostdos', '[BOOT]', 'Boot-2.88M.img')
    cfg = ISOLINUX_CFG.replace('{ram}', ' (load into RAM, needs 320 MB)' if ram else '')
    if not os.path.exists(flp) and not os.path.exists(GHOST_DOS_ISO[0]):   # 用户自备的 DOS 启动盘没有：菜单里不放 DOS Ghost
        say(f'没有 {GHOST_DOS_ISO[0]}，启动菜单不带 DOS Ghost')
        cfg = re.sub(r'LABEL ghost\n(  .*\n)+\n', '', cfg)
        for k in (3, 4, 5): cfg = cfg.replace(f'^{k}. ', f'^{k - 1}. ')       # 编号接上
        open(os.path.join(d, 'ISOLINUX.CFG'), 'w', encoding='ascii', newline='\n').write(cfg)
        return 'ISOLINUX/ISOLINUX.BIN'
    if not os.path.exists(flp):
        iso, sha = GHOST_DOS_ISO
        if hashlib.sha256(open(iso, 'rb').read()).hexdigest() != sha: raise SystemExit(f'{iso} 的 SHA-256 不对')
        run([SEVEN_ZIP, 'x', iso, '-o' + os.path.join(CACHE, 'ghostdos'), '-y'])
    # 原来的 AUTOEXEC 在 Ghost 退出后直接关机；改成留在 DOS 命令行
    auto = b'@ECHO OFF\r\nMOUSE.COM\r\nGHOST.EXE\r\nECHO.\r\nECHO Type GHOST to start Ghost again. Press Ctrl+Alt+Del to restart.\r\n'
    open(os.path.join(d, 'DOSGHOST.IMG'), 'wb').write(fat12_replace(open(flp, 'rb').read(), b'AUTOEXECBAT', auto))
    open(os.path.join(d, 'ISOLINUX.CFG'), 'w', encoding='ascii', newline='\n').write(cfg)
    return 'ISOLINUX/ISOLINUX.BIN'


def make_cdram(iso):
    """光盘内存版 JYPE_2003_RAM.iso：开机把整个系统读进内存，进桌面后可以取出光盘，换老系统安装盘、驱动盘等（只有一个光驱时用）。
    光盘上只有引导文件和完整的 JYPE2003.ISO；加载方式和 U 盘模式相同（WINNT.SIF 的 /rdpath，加载器同样要打补丁）。
    /rdpath 只写文件名：加载器在路径里找不到“)”时，就在启动设备上打开这个文件。光盘的 ARC 名是 multi(0)disk(0)cdrom(N)，
    N 是 BIOS 给光驱的编号，各电脑不同，没法写死"""
    from isowriter import write_iso
    src = os.path.join(WORK, 'cdram'); wipe(src); i386 = os.path.join(src, 'I386'); os.makedirs(i386)
    open(os.path.join(i386, 'SETUPLDR.BIN'), 'wb').write(ramdisk_loader())          # 光盘引导扇区固定加载 \I386\SETUPLDR.BIN
    for n in ('NTDETECT.COM', 'BOOTFONT.BIN'): shutil.copy2(os.path.join(X, n), i386)
    # WINNT.SIF 放在光盘根目录：不是网络启动时，加载器在启动设备的根目录找它（不是 \\I386）
    open(os.path.join(src, 'WINNT.SIF'), 'wb').write(('[SetupData]\r\nBootDevice = "ramdisk(0)"\r\nBootPath = "\\I386\\SYSTEM32\\"\r\n'
        'OsLoadOptions = "/fastdetect /minint /rdexportascd /rdpath=\\JYPE2003.ISO"\r\n').encode('ascii'))
    shutil.copy2(iso, os.path.join(src, 'JYPE2003.ISO'))
    boot = os.path.join(CD, '[BOOT]', 'Boot-NoEmul.img'); out = os.path.join(OUT, 'JYPE_2003_RAM.iso')
    say(f'光盘内存版 {out}  {write_iso(src, out, label="JYPE2003RAM", pad=150, boot_file=add_boot_menu(src, ram=True)) / 1048576:.1f} MB')


def make_iso(cd):
    """用自己的 ISO 生成器：2003 的引导扇区要求 ISO9660 文件名不带“;1”"""
    from isowriter import write_iso
    boot = os.path.join(CD, '[BOOT]', 'Boot-NoEmul.img'); os.makedirs(OUT, exist_ok=True); iso = os.path.join(OUT, 'JYPE_2003.iso')
    say(f'ISO {iso}  {write_iso(cd, iso, label="JYPE2003", pad=150, boot_file=add_boot_menu(cd)) / 1048576:.1f} MB')
    return iso


def main():
    a = argparse.ArgumentParser(); a.add_argument('--source', default=SOURCE); a.add_argument('--cmdline', default='jypeinit.exe', help='调试时可改成 cmd.exe'); a = a.parse_args()
    prepare(a.source)
    t, secs, files = txtsetup()
    cd, i386, s32 = build_tree(t, secs, files)
    shutil.copy2(compile_nt5('jypeinit', ['jypeinit.cpp'], ['ntdll'], gui=True), s32)
    shutil.copy2(compile_nt5('jynet', ['jynet.cpp'], ['setupapi', 'ole32', 'uuid']), s32)
    # 系统的 tasklist / taskkill 靠 WMI 取进程信息，PE 里没有 WMI，换成自己写的（同一份源码，按文件名区分）
    for n in ('tasklist', 'taskkill'): shutil.copy2(compile_nt5(n, ['jytask.cpp'], ['ntdll']), s32)
    shutil.copy2(compile_driver('jyramdsk', 'jyramdsk.c'), os.path.join(s32, 'DRIVERS'))     # 内存盘 B:，放临时文件
    paths, user_reg = add_tools(cd, s32)
    build_hives(s32, a.cmdline, secs, paths, user_reg)
    iso = make_iso(cd); make_usb(iso, s32); make_cdram(iso)


if __name__ == '__main__':
    main()
