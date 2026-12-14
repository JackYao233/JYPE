"""离线注册表读写，基于系统自带的 offreg.dll。不挂载 hive，所以不需要管理员权限。"""
import ctypes, os, re, struct
from ctypes import wintypes as w

_o = ctypes.WinDLL(os.path.join(os.environ['SystemRoot'], 'System32', 'offreg.dll'))
H, PH, DW, PDW, LP = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), w.DWORD, ctypes.POINTER(w.DWORD), w.LPCWSTR
for _n, _a in {
    'OROpenHive': [LP, PH], 'ORSaveHive': [H, LP, DW, DW], 'ORCloseHive': [H], 'ORCreateHive': [PH],
    'OROpenKey': [H, LP, PH], 'ORCreateKey': [H, LP, LP, DW, H, PH, PDW], 'ORCloseKey': [H],
    'ORDeleteKey': [H, LP], 'ORDeleteValue': [H, LP],
    'ORSetValue': [H, LP, DW, ctypes.c_char_p, DW],
    'OREnumKey': [H, DW, w.LPWSTR, PDW, w.LPWSTR, PDW, H],
    'OREnumValue': [H, DW, w.LPWSTR, PDW, PDW, ctypes.c_void_p, PDW],
}.items():
    f = getattr(_o, _n); f.argtypes = _a; f.restype = DW

SZ, EXPAND, BINARY, DWORD, MULTI, QWORD = 1, 2, 3, 4, 7, 11


class Hive:
    def __init__(self, path):
        self.path, self.h = path, H()
        self._ck(_o.OROpenHive(path, ctypes.byref(self.h)), path)

    @staticmethod
    def _ck(rc, what=''):
        if rc:
            raise OSError(rc, f'offreg 错误 {rc}: {what}')

    @classmethod
    def new(cls, path):
        """新建空 hive，save() 时写到 path。"""
        self = cls.__new__(cls); self.path, self.h = path, H()
        self._ck(_o.ORCreateHive(ctypes.byref(self.h)), path)
        return self

    def save(self, path=None, ver=(10, 0)):
        """ver 是目标系统版本，2003 用 (5, 2)，写出的是 NT5 认得的 1.5 格式"""
        path = path or self.path
        tmp = path + '.new'
        if os.path.exists(tmp):
            os.remove(tmp)
        self._ck(_o.ORSaveHive(self.h, tmp, ver[0], ver[1]), tmp)
        _o.ORCloseHive(self.h)
        os.replace(tmp, path)

    def _open(self, key):
        k = H()
        return k if _o.OROpenKey(self.h, key, ctypes.byref(k)) == 0 else None

    def exists(self, key):
        k = self._open(key)
        if k: _o.ORCloseKey(k)
        return bool(k)

    def create(self, key):
        k = H()
        rc = _o.ORCreateKey(self.h, key, None, 0, None, ctypes.byref(k), None)
        if rc == 2 and '\\' in key:                     # offreg 不会自动建父键
            _o.ORCloseKey(self.create(key.rsplit('\\', 1)[0]))
            rc = _o.ORCreateKey(self.h, key, None, 0, None, ctypes.byref(k), None)
        self._ck(rc, key)
        return k

    def subkeys(self, key):
        k = self._open(key)
        if not k: return []
        out, i = [], 0
        while True:
            b, n = ctypes.create_unicode_buffer(512), DW(512)
            if _o.OREnumKey(k, i, b, ctypes.byref(n), None, None, None): break
            out.append(b.value); i += 1
        _o.ORCloseKey(k)
        return out

    def values(self, key):
        """{名称: (类型, 原始字节)}"""
        k = self._open(key)
        if not k: return {}
        out, i = {}, 0
        while True:
            b, n, t, sz = ctypes.create_unicode_buffer(1024), DW(1024), DW(), DW(0)
            rc = _o.OREnumValue(k, i, b, ctypes.byref(n), ctypes.byref(t), None, ctypes.byref(sz))
            if rc not in (0, 234): break
            n = DW(1024); d = ctypes.create_string_buffer(sz.value or 1)
            self._ck(_o.OREnumValue(k, i, b, ctypes.byref(n), ctypes.byref(t), d, ctypes.byref(sz)), key)
            out[b.value] = (t.value, d.raw[:sz.value]); i += 1
        _o.ORCloseKey(k)
        return out

    def get(self, key, name=''):
        v = self.values(key).get(name)
        if not v: return None
        t, d = v
        if t in (SZ, EXPAND): return d.decode('utf-16le', 'replace').split('\0')[0]
        if t == DWORD: return struct.unpack('<I', d)[0]
        return d

    def set(self, key, name, typ, data):
        if isinstance(data, str): data = (data + '\0').encode('utf-16le')
        elif isinstance(data, int): data = struct.pack('<I' if typ == DWORD else '<Q', data)
        elif isinstance(data, list): data = ('\0'.join(data) + '\0\0').encode('utf-16le')
        k = self.create(key)
        self._ck(_o.ORSetValue(k, name, typ, data, len(data)), f'{key}\\{name}')
        _o.ORCloseKey(k)

    def delete_key(self, key):
        for s in self.subkeys(key):
            self.delete_key(key + '\\' + s)
        _o.ORDeleteKey(self.h, key)

    def delete_value(self, key, name):
        k = self._open(key)
        if k:
            _o.ORDeleteValue(k, name); _o.ORCloseKey(k)

    def copy_from(self, src, key):
        """把 src 中的整棵 key 合并进来。"""
        _o.ORCloseKey(self.create(key))
        for n, (t, d) in src.values(key).items():
            self.set(key, n, t, d)
        for s in src.subkeys(key):
            self.copy_from(src, key + '\\' + s)


def apply_reg(text, hives):
    """应用 .reg 文本。hives: {'HKEY_LOCAL_MACHINE\\SOFTWARE': Hive, ...}，返回写入的值数量。"""
    text = re.sub(r'\\\r?\n\s*', '', text)
    hive = key = None
    n = 0
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln[0] == ';' or ln.startswith('Windows Registry'):
            continue
        if ln[0] == '[':
            full, dele = ln[1:-1], ln[1] == '-'
            full = full.lstrip('-')
            for root, hv in hives.items():
                if full.upper() == root.upper() or full.upper().startswith(root.upper() + '\\'):
                    hive, key = hv, full[len(root) + 1:]
                    break
            else:
                raise ValueError('未知的注册表根：' + full)
            if dele: hive.delete_key(key)
            else: _o.ORCloseKey(hive.create(key))
            continue
        m = re.match(r'(@|"(?:[^"\\]|\\.)*")\s*=\s*(.*)$', ln)
        if not m: raise ValueError('无法解析：' + ln)
        un = lambda s: re.sub(r'\\(.)', r'\1', s)
        name = '' if m[1] == '@' else un(m[1][1:-1])
        v = m[2]
        if v == '-': hive.delete_value(key, name)
        elif v[0] == '"': hive.set(key, name, SZ, un(v[1:-1]))
        elif v.startswith('dword:'): hive.set(key, name, DWORD, int(v[6:], 16))
        elif v.startswith('expand:'): hive.set(key, name, EXPAND, un(v[8:-1]))
        elif v.startswith('hex'):
            t = re.match(r'hex(?:\((\w+)\))?:(.*)', v)
            hive.set(key, name, int(t[1], 16) if t[1] else BINARY, bytes.fromhex(t[2].replace(',', ' ')))
        else: raise ValueError('无法解析的值：' + ln)
        n += 1
    return n
