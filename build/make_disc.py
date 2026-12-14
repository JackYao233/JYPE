"""把 JYPE 换进现成的 Windows 安装盘，生成新的 ISO。原 ISO 只读，不会改动。

  python build\\make_disc.py <安装盘.iso> [输出.iso] [--noprompt] [--arch arm64]

替换的内容：sources\\boot.wim、UEFI 第一阶段启动文件（换成 CA 2023 签名）、BCD（显示启动菜单，“工具”里有 Windows 内存诊断）、
启动字体，光盘和根目录都加了 UEFI Shell（关掉安全启动后从主板的“从文件启动”运行）。
install.wim、setup.exe 等其余文件原样保留。--noprompt 去掉“按任意键从光盘启动”的提示。
"""
import argparse, os, re, shutil, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import A, ARCHES, P, run, say, wipe, pe_signers, tomllib, efi_boot_image


def label(iso):
    with open(iso, 'rb') as f:
        f.seek(16 * 2048 + 40); s = f.read(32).decode('ascii', 'ignore').strip()
    return re.sub(r'[^\w-]', '_', s) or 'JYPE'


def main():
    a = argparse.ArgumentParser(); a.add_argument('iso'); a.add_argument('out', nargs='?'); a.add_argument('--noprompt', action='store_true'); a.add_argument('--arch', default='x64', choices=list(ARCHES)); a = a.parse_args()
    src = os.path.abspath(a.iso)
    out = os.path.abspath(a.out or P('out', os.path.splitext(os.path.basename(src))[0] + '_JYPE.iso'))
    if os.path.normcase(src) == os.path.normcase(out): sys.exit('输出不能覆盖原 ISO')
    cfg = tomllib.load(open(P('config', A['cfg']), 'rb')); media, tmp = P('out', 'usb'), P('work', 'disc')
    if not os.path.exists(os.path.join(media, 'sources', 'boot.wim')): sys.exit('请先运行 build.py')
    size = os.path.getsize(src)
    for d in {os.path.splitdrive(tmp)[0], os.path.splitdrive(out)[0]}:
        if shutil.disk_usage(d + '\\').free < size * 2.1: sys.exit(f'{d} 剩余空间不足，需要约 {size * 2.1 / 1e9:.0f} GB')

    wipe(tmp); os.makedirs(tmp)
    say(f'解包 {src}（{size / 1e9:.1f} GB）')
    run([cfg['source']['seven_zip'], 'x', src, '-o' + tmp, '-y'])
    if not any(os.path.exists(os.path.join(tmp, 'sources', 'install.' + e)) for e in ('wim', 'esd', 'swm')): sys.exit('这不是 Windows 安装盘：没有 sources\\install.wim / esd / swm')
    if not os.path.exists(os.path.join(tmp, 'efi', 'boot', A['efi'] + '.efi')): sys.exit('安装盘的架构对不上：ARM64 安装盘要加 --arch arm64，x64 安装盘不要加')
    for d, _, fs in os.walk(media):
        for f in fs:
            s = os.path.join(d, f); t = os.path.join(tmp, os.path.relpath(s, media)); os.makedirs(os.path.dirname(t), exist_ok=True)
            if os.path.exists(t): os.chmod(t, 0o666)
            shutil.copy2(s, t)
    if pe_signers(os.path.join(tmp, 'efi', 'boot', A['efi'] + '.efi')) != [b'Windows UEFI CA 2023']: sys.exit(A['efi'] + '.efi 不是 CA 2023 签名，停止')
    say('已替换 boot.wim 和启动文件，正在生成 ISO')
    efi = P('work', 'bootex', 'Windows', 'Boot', 'DVD_EX', 'EFI', 'en-US', 'efisys_noprompt_EX.bin' if a.noprompt else 'efisys_EX.bin')
    efi = efi_boot_image(efi, P('work', 'efisys_disc.bin'), cfg)            # 加 UEFI Shell，同纯 PE 的 ISO
    # install.wim 超过 4 GB，只能用纯 UDF
    r = run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', P('build', 'mkiso.ps1'), '-Source', tmp, '-Output', out, '-FileSystems', '4',
             '-EfiBoot', efi, *(['-BiosBoot', P('cache', 'iso', 'boot', 'etfsboot.com')] if A['bios'] else []), '-Label', label(src)])
    say(r.decode('gbk', 'replace').strip()); wipe(tmp)


if __name__ == '__main__':
    main()
