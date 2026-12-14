"""在一次性 VMware 虚拟机里启动 ISO，并通过本机 VNC 截图/输入。

只用虚拟磁盘，不直通任何实体磁盘。虚拟机固件的 Secure Boot 变量按测试场景设置：
  new : db 只有 Windows UEFI CA 2023，dbx 吊销 Microsoft Windows Production PCA 2011
  old : 只信任 Microsoft Windows Production PCA 2011，不认 2023（没更新过证书的旧机器）
  off : 关闭 Secure Boot
"""
import argparse, os, shutil, socket, struct, subprocess, sys, time, zlib

VMW = r'C:\Program Files (x86)\VMware\VMware Workstation'
VMRUN = os.path.join(VMW, 'vmrun.exe')
VDISK = os.path.join(VMW, 'vmware-vdiskmanager.exe')


def blank_floppy(path):
    b = bytearray(1474560)                                   # 2.88 MB 以下用 FAT12 即可
    b[0:62] = (b'\xeb\x3c\x90MSDOS5.0' + struct.pack('<HBHBHHBHHHII', 512, 1, 1, 2, 224, 2880, 0xf0, 9, 18, 2, 0, 0)
               + b'\0\0\x29\x31\x41\x59\x50' + b'JYPE       FAT12   ')
    b[510:512] = b'\x55\xaa'
    b[512:515] = b[512 * 10:512 * 10 + 3] = b'\xf0\xff\xff'
    open(path, 'wb').write(b)


def make_vm(d, iso, mode, port, mem, certs, disk='nvme', fw='efi', iso2=None, order='cdrom,hdd', extra=(), size='64GB', guest='windows11-64', nic='e1000e', cpus=4, hdimg=None, emptyfloppy=False):
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)
    if hdimg:                                              # 用现成的原始磁盘镜像（复制一份）当硬盘，如 fat32img.py 生成的 U 盘镜像
        shutil.copy(hdimg, os.path.join(d, 'disk-flat.img')); n = os.path.getsize(hdimg) // 512
        open(os.path.join(d, 'disk.vmdk'), 'w').write(f'# Disk DescriptorFile\nversion=1\nCID=fffffffe\nparentCID=ffffffff\ncreateType="monolithicFlat"\n'
            f'RW {n} FLAT "disk-flat.img" 0\nddb.adapterType = "ide"\nddb.geometry.cylinders = "{min(n // 1008, 16383)}"\n'
            f'ddb.geometry.heads = "16"\nddb.geometry.sectors = "63"\nddb.virtualHWVersion = "21"\n')
    elif disk != 'none':
        adapter = 'lsilogic' if disk in ('lsisas1068', 'pvscsi', 'lsilogic', 'buslogic') else 'ide'
        subprocess.run([VDISK, '-c', '-s', size, '-a', adapter, '-t', '0',
                        os.path.join(d, 'disk.vmdk')], check=True, stdout=subprocess.DEVNULL)
    v = {
        '.encoding': 'UTF-8', 'config.version': '8', 'virtualHW.version': '21',
        'displayName': 'JYPE-test', 'guestOS': guest, 'firmware': fw,
        'memsize': str(mem), 'numvcpus': str(cpus), 'cpuid.coresPerSocket': str(cpus),
        'pciBridge0.present': 'TRUE', 'pciBridge4.present': 'TRUE',
        'pciBridge4.virtualDev': 'pcieRootPort', 'pciBridge4.functions': '8',
        'sata0.present': 'TRUE',
        'usb.present': 'TRUE', 'ehci.present': 'TRUE', 'usb_xhci.present': 'TRUE',
        'ethernet0.present': 'TRUE', 'ethernet0.virtualDev': nic,
        'ethernet0.connectionType': 'nat', 'ethernet0.addressType': 'generated',
        'svga.autodetect': 'FALSE', 'svga.vramSize': '134217728',
        'RemoteDisplay.vnc.enabled': 'TRUE', 'RemoteDisplay.vnc.ip': '127.0.0.1',
        'RemoteDisplay.vnc.port': str(port),
        'bios.bootOrder': order, 'bios.bootDelay': '500',
        'floppy0.present': 'TRUE', 'floppy0.fileType': 'file', 'floppy0.fileName': 'out.img', 'floppy0.startConnected': 'TRUE',   # 虚拟机写 A:\\，宿主机读 out.img
        'msg.autoAnswer': 'TRUE', 'tools.syncTime': 'FALSE',
        'isolation.tools.hgfs.disable': 'TRUE', 'answer.msg.uuid.altered': 'I Copied It',
    }
    if emptyfloppy: v['floppy0.startConnected'] = 'FALSE'   # 有软驱、没放软盘：老电脑常见，程序扫描 A: 时会碰到
    if not guest.startswith('windows'):                    # 老系统（2003 / XP）没有 xHCI 驱动：触控板挂到 USB 1.1 控制器上，否则鼠标不动
        v |= {'usb_xhci.present': 'FALSE', 'mouse.vusb.enable': 'TRUE', 'mouse.vusb.useBasicMouse': 'FALSE'}
    if disk == 'ide':                                      # 老电脑：光驱也在 IDE 上，2003 / XP 不认识 AHCI
        v |= {'ide1:0.present': 'TRUE', 'ide1:0.deviceType': 'cdrom-image', 'ide1:0.fileName': iso}
    else:
        v |= {'sata0:1.present': 'TRUE', 'sata0:1.deviceType': 'cdrom-image', 'sata0:1.fileName': iso}
    if iso2:                                               # IDE 模式下第二张光盘也挂 IDE（副通道从盘），老系统看不到 SATA
        c = 'ide1:1' if disk == 'ide' else 'sata0:2'
        v |= {f'{c}.present': 'TRUE', f'{c}.deviceType': 'cdrom-image', f'{c}.fileName': iso2}
    for i, e in enumerate(extra):                      # 附加测试盘：复制一份再挂，不改原件
        n = f'extra{i}.vmdk'; shutil.copy(e, os.path.join(d, n))
        v |= {f'sata0:{i + 3}.present': 'TRUE', f'sata0:{i + 3}.fileName': n}
    if disk == 'nvme':
        v |= {'nvme0.present': 'TRUE', 'nvme0:0.present': 'TRUE', 'nvme0:0.fileName': 'disk.vmdk'}
    elif disk == 'sata':
        v |= {'sata0:0.present': 'TRUE', 'sata0:0.fileName': 'disk.vmdk'}
    elif disk == 'ide':                                    # 老电脑：IDE 硬盘
        v |= {'ide0:0.present': 'TRUE', 'ide0:0.fileName': 'disk.vmdk'}
    elif disk != 'none':
        v |= {'scsi0.present': 'TRUE', 'scsi0.virtualDev': disk,
              'scsi0:0.present': 'TRUE', 'scsi0:0.fileName': 'disk.vmdk'}
    if fw == 'efi' and mode != 'off':
        v['uefi.secureBoot.enabled'] = 'TRUE'
        for n in ('ca2023.der', 'pca2011.der'):
            shutil.copy(os.path.join(certs, n), d)
        if mode == 'new':
            v |= {'uefi.secureBoot.dbDefault.file0': 'ca2023.der',
                  'uefi.secureBoot.dbxDefault.file0': 'pca2011.der'}
        elif mode == 'old':
            # VMware 固件自带的 db 已包含 2023 证书，放进 dbx 才能模拟“不认 2023”的旧机器
            v |= {'uefi.secureBoot.dbDefault.file0': 'pca2011.der', 'uefi.secureBoot.dbxDefault.file0': 'ca2023.der'}
    blank_floppy(os.path.join(d, 'out.img'))
    vmx = os.path.join(d, 'jype.vmx')
    with open(vmx, 'w', encoding='utf-8', newline='\r\n') as f:
        f.writelines(f'{k} = "{x}"\n' for k, x in v.items())
    return vmx


class Vnc:
    """最小 RFB 客户端：Raw 编码取帧、键盘、鼠标。"""

    def __init__(self, port):
        self.port = port
        self.s = socket.create_connection(('127.0.0.1', port), 10)
        self.s.settimeout(6)
        self.rd(12); self.s.sendall(b'RFB 003.008\n')
        n = self.rd(1)[0]; t = self.rd(n)
        if 1 not in t:
            raise RuntimeError(f'VNC 认证方式 {list(t)}')
        self.s.sendall(b'\x01')
        if struct.unpack('>I', self.rd(4))[0]:
            raise RuntimeError('VNC 握手失败')
        self.s.sendall(b'\x01')
        self.w, self.h = struct.unpack('>HH', self.rd(4)); self.rd(16)
        self.rd(struct.unpack('>I', self.rd(4))[0])
        self.s.sendall(struct.pack('>BxxxBBBBHHHBBBxxx', 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        self.s.sendall(struct.pack('>BxHii', 2, 2, 0, -223))   # Raw + DesktopSize

    def rd(self, n):
        b = bytearray()
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise EOFError('VNC 断开')
            b += c
        return bytes(b)

    def frame(self):
        while True:
            buf = bytearray(self.w * self.h * 4); got = 0; resized = False
            self.s.sendall(struct.pack('>BBHHHH', 3, 0, 0, 0, self.w, self.h))
            while got < self.w * self.h and not resized:
                t = self.rd(1)[0]
                if t == 2:
                    continue
                if t == 3:
                    self.rd(3); self.rd(struct.unpack('>I', self.rd(4))[0]); continue
                if t == 1:
                    self.rd(3); self.rd(6 * struct.unpack('>H', self.rd(2))[0]); continue
                for _ in range(struct.unpack('>xH', self.rd(3))[0]):
                    x, y, w, h, e = struct.unpack('>HHHHi', self.rd(12))
                    if e == -223:
                        self.w, self.h, resized = w, h, True; continue
                    data = self.rd(w * h * 4)
                    for r in range(h):
                        o = ((y + r) * self.w + x) * 4
                        buf[o:o + w * 4] = data[r * w * 4:(r + 1) * w * 4]
                    got += w * h
            if not resized:
                return buf

    def shot(self, path):
        for _ in range(4):
            try:
                b = self.frame(); break
            except (TimeoutError, EOFError):       # 画面长时间不变时 VMware 偶尔不回包，重连即可
                self.s.close(); self.__init__(self.port)
        rgb = bytearray(self.w * self.h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = b[2::4], b[1::4], b[0::4]
        row = self.w * 3
        raw = b''.join(b'\0' + rgb[i * row:(i + 1) * row] for i in range(self.h))
        ch = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d))
        with open(path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', self.w, self.h, 8, 2, 0, 0, 0))
                    + ch(b'IDAT', zlib.compress(raw, 6)) + ch(b'IEND', b''))
        return self.w, self.h

    KEYS = {'enter': 0xff0d, 'esc': 0xff1b, 'tab': 0xff09, 'win': 0xffeb, 'alt': 0xffe9, 'ctrl': 0xffe3,
            'shift': 0xffe1, 'up': 0xff52, 'down': 0xff54, 'left': 0xff51, 'right': 0xff53, 'del': 0xffff,
            'bs': 0xff08, 'f1': 0xffbe, 'f2': 0xffbf, 'f4': 0xffc1, 'f10': 0xffc7, 'space': 0x20, 'home': 0xff50, 'end': 0xff57}
    SHIFT = '~!@#$%^&*()_+{}|:"<>?ABCDEFGHIJKLMNOPQRSTUVWXYZ'

    def _k(self, c, down):
        self.s.sendall(struct.pack('>BBxxI', 4, down, c)); time.sleep(0.012)

    def key(self, combo):
        ks = [self.KEYS.get(k, ord(k[0])) for k in combo.split('+')]
        for k in ks: self._k(k, 1)
        for k in reversed(ks): self._k(k, 0)

    def type(self, text):
        for c in text:
            if c in self.SHIFT: self._k(0xffe1, 1)
            self._k(ord(c), 1); self._k(ord(c), 0)
            if c in self.SHIFT: self._k(0xffe1, 0)

    def click(self, x, y, button=1, n=1):
        self.s.sendall(struct.pack('>BBHH', 5, 0, x, y)); time.sleep(.1)
        for _ in range(n):
            self.s.sendall(struct.pack('>BBHH', 5, 1 << (button - 1), x, y)); time.sleep(.06)
            self.s.sendall(struct.pack('>BBHH', 5, 0, x, y)); time.sleep(.08)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('cmd', choices=['start', 'stop', 'shot', 'do'])
    p.add_argument('--dir', default=os.path.join(os.environ['TEMP'], 'jype-vm'))
    p.add_argument('--iso'); p.add_argument('--mode', default='new', choices=['new', 'old', 'off'])
    p.add_argument('--port', type=int, default=5995); p.add_argument('--mem', type=int, default=4096)
    p.add_argument('--disk', default='nvme', choices=['nvme', 'sata', 'ide', 'lsisas1068', 'lsilogic', 'buslogic', 'pvscsi', 'none'])
    p.add_argument('--guest', default='windows11-64', help='老系统用 winnetenterprise（2003）或 winxppro'); p.add_argument('--nic', default='e1000e', help='e1000、vlance 等'); p.add_argument('--cpus', type=int, default=4)
    p.add_argument('--fw', default='efi', choices=['efi', 'bios'])
    p.add_argument('--iso2'); p.add_argument('--order', default='cdrom,hdd')
    p.add_argument('--extra', action='append', default=[]); p.add_argument('--hdimg', help='原始磁盘镜像，当硬盘用'); p.add_argument('--size', default='64GB'); p.add_argument('--emptyfloppy', action='store_true')
    p.add_argument('--certs', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'certs')); p.add_argument('--out', default='shot.png')
    p.add_argument('steps', nargs='*', help='do: type:文本 key:ctrl+esc click:x,y dbl:x,y rclick:x,y wait:秒 shot:文件')
    a = p.parse_intermixed_args()                                 # 允许 do 后面再写 --port 等选项
    vmx = os.path.join(a.dir, 'jype.vmx')
    if a.cmd == 'start':
        if os.path.exists(vmx):
            subprocess.run([VMRUN, '-T', 'ws', 'stop', vmx, 'hard'], capture_output=True)
            time.sleep(1)
        make_vm(a.dir, os.path.abspath(a.iso), a.mode, a.port, a.mem, a.certs, a.disk, a.fw, a.iso2 and os.path.abspath(a.iso2), a.order, a.extra, a.size, a.guest, a.nic, a.cpus, a.hdimg and os.path.abspath(a.hdimg), a.emptyfloppy)
        subprocess.run([VMRUN, '-T', 'ws', 'start', vmx, 'nogui'], check=True)
    elif a.cmd == 'stop':
        subprocess.run([VMRUN, '-T', 'ws', 'stop', vmx, 'hard'], check=True)
    elif a.cmd == 'shot':
        print(a.out, Vnc(a.port).shot(a.out))
    else:
        v = Vnc(a.port)
        for s in a.steps:
            k, _, x = s.partition(':')
            if k == 'wait': time.sleep(float(x))
            elif k == 'type': v.type(x)
            elif k == 'key': v.key(x)
            elif k == 'shot': print(x, v.shot(x))
            else:
                c = [int(i) for i in x.split(',')]
                v.click(*c, button=3 if k == 'rclick' else 1, n=2 if k == 'dbl' else 1)
            time.sleep(.15)


if __name__ == '__main__':
    main()
