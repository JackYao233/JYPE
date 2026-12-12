"""用 QEMU 软件模拟一台 ARM64 电脑启动 ISO，通过本机 VNC 截图和输入。只用新建的虚拟磁盘。

x64 电脑上是纯软件模拟，比真机慢几十倍，只适合确认能不能启动、程序能不能打开。
QEMU 路径用环境变量 JYPE_QEMU 指定，默认 cache\\tc\\qemu。截图和输入的步骤写法与 vmtest.py 相同：
  python build\\vmtest_arm.py start --iso out\\JYPE_ARM64.iso
  python build\\vmtest_arm.py do shot:1.png key:enter
  python build\\vmtest_arm.py stop
虚拟机里有一个 1.44 MB 的 U 盘，宿主机对应 out.img，用来带出日志。
"""
import argparse, os, shutil, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vmtest import Vnc, blank_floppy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QEMU = os.environ.get('JYPE_QEMU', os.path.join(ROOT, 'cache', 'tc', 'qemu'))


def add_file(img, path):
    """往 blank_floppy 生成的 FAT12 镜像根目录里放一个文件（8.3 文件名），用来把测试脚本带进虚拟机。"""
    b = bytearray(open(img, 'rb').read()); data = open(path, 'rb').read(); n, e = os.path.splitext(os.path.basename(path).upper()); fat, root, first = 512, 512 * 19, 512 * 33
    get = lambda c: (b[fat + c * 3 // 2] | b[fat + c * 3 // 2 + 1] << 8) >> (4 if c & 1 else 0) & 0xfff
    def put(c, v):
        for f in (fat, 512 * 10):
            o = f + c * 3 // 2; w = b[o] | b[o + 1] << 8; w = (w & 0x000f | v << 4) if c & 1 else (w & 0xf000 | v); b[o], b[o + 1] = w & 255, w >> 8
    need = max(1, -(-len(data) // 512)); cl = [c for c in range(2, 2849) if not get(c)][:need]
    if len(cl) < need: sys.exit('模拟 U 盘放不下 ' + path)
    for i, c in enumerate(cl): put(c, cl[i + 1] if i + 1 < need else 0xfff); b[first + (c - 2) * 512:first + (c - 1) * 512] = data[i * 512:(i + 1) * 512].ljust(512, b'\0')
    s = next(o for o in range(root, first, 32) if b[o] in (0, 0xe5)); b[s:s + 32] = n[:8].ljust(8).encode() + e[1:4].ljust(3).encode() + b'\x20' + bytes(14) + cl[0].to_bytes(2, 'little') + len(data).to_bytes(4, 'little')
    open(img, 'wb').write(b)


def stop(d):
    f = os.path.join(d, 'qemu.pid')
    if not os.path.exists(f): return
    pid = open(f).read().strip()
    # 只结束自己启动的那个进程：核对 PID 对应的确实是 QEMU
    if 'qemu-system-aarch64' in subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'], capture_output=True, text=True).stdout:
        subprocess.run(['taskkill', '/PID', pid, '/F'], capture_output=True); time.sleep(1)
    os.remove(f)


def start(a):
    stop(a.dir)
    if not a.keep and os.path.isdir(a.dir): shutil.rmtree(a.dir)
    os.makedirs(a.dir, exist_ok=True); p = lambda n: os.path.join(a.dir, n); share = os.path.join(QEMU, 'share')
    if not os.path.exists(p('disk.qcow2')): subprocess.run([os.path.join(QEMU, 'qemu-img.exe'), 'create', '-q', '-f', 'qcow2', p('disk.qcow2'), a.size], check=True)
    if not os.path.exists(p('vars.fd')): shutil.copy(os.path.join(share, 'edk2-aarch64-vars.fd'), p('vars.fd'))
    blank_floppy(p('out.img'))
    for f in a.file: add_file(p('out.img'), f)
    c = [os.path.join(QEMU, 'qemu-system-aarch64.exe'), '-L', share, '-M', 'virt', '-cpu', a.cpu, '-accel', 'tcg,thread=multi,tb-size=2048', '-smp', str(a.smp), '-m', str(a.mem),
         '-drive', 'if=pflash,format=raw,readonly=on,file=' + os.path.join(share, 'edk2-aarch64-code.fd'), '-drive', 'if=pflash,format=raw,file=' + p('vars.fd'),
         '-device', 'ramfb', '-device', 'qemu-xhci,id=x', '-device', 'usb-kbd,bus=x.0', '-device', 'usb-tablet,bus=x.0',
         '-drive', f'if=none,id=cd,format=raw,media=cdrom,readonly=on,file={os.path.abspath(a.iso)}', '-device', 'usb-storage,bus=x.0,drive=cd,bootindex=' + ('2' if a.hdd else '0'),
         '-drive', f'if=none,id=log,format=raw,file={p("out.img")}', '-device', 'usb-storage,bus=x.0,drive=log,removable=on',
         '-drive', f'if=none,id=hd,format=qcow2,file={p("disk.qcow2")}', '-device', 'nvme,serial=JYPE0001,drive=hd,bootindex=1']
    for i, e in enumerate(a.extra):
        n = p(f'extra{i}' + os.path.splitext(e)[1]); shutil.copy(e, n)
        c += ['-drive', f'if=none,id=e{i},file={n}', '-device', f'nvme,serial=JYPEX{i:03},drive=e{i}']
    c += (['-netdev', 'user,id=n', '-device', f'{a.nic},netdev=n' + (',bus=x.0' if a.nic == 'usb-net' else '')] if a.nic != 'none' else ['-nic', 'none']) + ['-display', 'none', '-vnc', f'127.0.0.1:{a.port - 5900}', '-serial', 'file:' + p('serial.log'), '-monitor', 'none']
    err = open(p('qemu.log'), 'w'); r = subprocess.Popen(c, stdout=err, stderr=err, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    open(p('qemu.pid'), 'w').write(str(r.pid)); time.sleep(4)
    if r.poll() is not None: sys.exit('QEMU 启动失败：\n' + open(p('qemu.log')).read())
    print('QEMU 进程', r.pid)


def main():
    q = argparse.ArgumentParser(); q.add_argument('cmd', choices=['start', 'stop', 'do'])
    q.add_argument('--dir', default=os.path.join(os.environ['TEMP'], 'jype-arm')); q.add_argument('--iso'); q.add_argument('--port', type=int, default=5985)
    q.add_argument('--mem', type=int, default=4096); q.add_argument('--smp', type=int, default=8); q.add_argument('--size', default='64G'); q.add_argument('--cpu', default='cortex-a76')
    q.add_argument('--nic', default='usb-net', help='usb-net、vmxnet3、virtio-net-pci、none'); q.add_argument('--extra', action='append', default=[]); q.add_argument('--file', action='append', default=[], help='放进模拟 U 盘的文件'); q.add_argument('--keep', action='store_true', help='沿用上次的虚拟磁盘'); q.add_argument('--hdd', action='store_true', help='优先从硬盘启动')
    q.add_argument('steps', nargs='*'); a = q.parse_args()
    if a.cmd == 'start': start(a)
    elif a.cmd == 'stop': stop(a.dir)
    else:
        v = Vnc(a.port)
        for s in a.steps:
            k, _, x = s.partition(':')
            if k == 'wait': time.sleep(float(x))
            elif k == 'type': v.type(x)
            elif k == 'key': v.key(x)
            elif k == 'shot': print(x, v.shot(x))
            else: v.click(*[int(i) for i in x.split(',')], button=3 if k == 'rclick' else 1, n=2 if k == 'dbl' else 1)
            time.sleep(.3)


if __name__ == '__main__':
    main()
