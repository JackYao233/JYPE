"""检查 32 位程序能否在 JYPE 2003（Windows Server 2003 SP2，老 CPU）上运行。

  python build\\nt5check.py 文件...          全部检查：子系统版本、导入函数、指令集
  python build\\nt5check.py --imports 文件... 只查子系统版本和导入函数（第三方程序用：它们常按 CPU 能力分派 SSE 代码，静态扫描会误报）

导入函数对照的是 cache\\2003\\x（2003 光盘展开后的全部文件），指令集要求初代奔腾能跑：不能有 SSE、MMX、CMOV、FCOMI。
"""
import os, re, struct, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'build'))
from pe import import_symbols, export_names

SRC = os.path.join(ROOT, 'cache', '2003', 'x')
OBJDUMP = os.path.join(ROOT, 'cache', 'tc', 'llvm-mingw-20261202-msvcrt-x86_64', 'bin', 'llvm-objdump.exe')
NEW_INSN = re.compile(r'%x?mm\d|\b(ldmxcsr|stmxcsr|fxsave|fxrstor|emms|movaps|movups|movdq\w*|cvt\w*s[sd]2\w*|sqrts[sd]|adds[sd]|muls[sd]|divs[sd]|'
                      r'subs[sd]|pxor|lfence|mfence|sfence|prefetch\w*|cmov\w+|fcmov\w+|fu?comip?)\b')
_exports = {}


def check(path, insn=True):
    """返回问题列表，空表示通过"""
    d = open(path, 'rb').read(); pe = struct.unpack_from('<I', d, 0x3c)[0]; o = pe + 24; bad = []
    if struct.unpack_from('<H', d, pe + 4)[0] != 0x14c: return ['不是 32 位 x86 程序']
    if struct.unpack_from('<HH', d, o + 48) > (5, 2): bad.append('子系统版本 %d.%d 高于 5.2，2003 会拒绝运行' % struct.unpack_from('<HH', d, o + 48))
    for dll, fns in import_symbols(path).items():
        if dll not in _exports:
            p = os.path.join(SRC, dll); _exports[dll] = export_names(p) if os.path.exists(p) else None
        if _exports[dll] is None: bad.append(f'2003 没有 {dll}')
        elif fns - _exports[dll]: bad.append(f'{dll} 里没有 ' + ' '.join(sorted(fns - _exports[dll])[:8]))
    if insn:
        asm = subprocess.run([OBJDUMP, '-d', '--no-show-raw-insn', path], capture_output=True, text=True, errors='replace').stdout
        hits = [l.strip() for l in asm.splitlines() if NEW_INSN.search(l)]
        if hits: bad.append(f'{len(hits)} 条老 CPU 不支持的指令，例如 {hits[0]}')
    return bad


if __name__ == '__main__':
    args = sys.argv[1:]; insn = '--imports' not in args; failed = 0
    for f in (x for x in args if x != '--imports'):
        bad = check(f, insn); failed += bool(bad)
        print(f'{"通过" if not bad else "不通过"}  {f}' + ''.join(f'\n    {b}' for b in bad))
    sys.exit(1 if failed else 0)
