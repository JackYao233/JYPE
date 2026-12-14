"""生成 Windows 快捷方式（.lnk，MS-SHLLINK 格式），供 2003 PE 构建时写进光盘的开始菜单和桌面。

只写 LinkInfo（本地完整路径）和环境变量块（%SystemRoot% 形式的路径），不写 ItemID 列表：
资源管理器打开快捷方式时优先展开环境变量块里的路径，光盘上的文件因此总能找到。
"""
import struct

CLSID_SHELLLINK = bytes.fromhex('0114020000000000c000000000000046')
HAS_LINK_INFO, HAS_NAME, HAS_WORKING_DIR, HAS_ARGUMENTS, IS_UNICODE, HAS_EXP_STRING = 0x2, 0x4, 0x10, 0x20, 0x80, 0x200


def _sdata(s): return struct.pack('<H', len(s)) + s.encode('utf-16-le')


def make_lnk(path, target, abs_target, args='', workdir='', desc=''):
    """target：可含 %SystemRoot% 等环境变量；abs_target：展开后的完整路径（如 X:\\I386\\notepad.exe）"""
    flags = HAS_LINK_INFO | IS_UNICODE | HAS_EXP_STRING | (HAS_NAME if desc else 0) | (HAS_WORKING_DIR if workdir else 0) | (HAS_ARGUMENTS if args else 0)
    head = struct.pack('<I16sIIQQQIiIHHII', 0x4C, CLSID_SHELLLINK, flags, 0x20, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0)
    vol = struct.pack('<IIII', 0x11, 5, 0, 0x10) + b'\0'                     # 卷信息：光驱、序列号 0、无卷标
    base = abs_target.encode('gbk') + b'\0'
    off_vol = 0x1C; off_base = off_vol + len(vol); off_suffix = off_base + len(base)
    info = vol + base + b'\0'
    info = struct.pack('<IIIIIII', 0x1C + len(info), 0x1C, 1, off_vol, off_base, 0, off_suffix) + info
    data = b''.join(_sdata(s) for s in (desc, workdir, args) if s)
    t = target.encode('gbk')[:259]; tw = target.encode('utf-16-le')[:518]
    env = struct.pack('<II', 0x314, 0xA0000001) + t + bytes(260 - len(t)) + tw + bytes(520 - len(tw))
    open(path, 'wb').write(head + info + data + env + struct.pack('<I', 0))
