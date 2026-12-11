// 磁盘与分区识别。只读，不写盘。
#pragma once
#define WIN32_LEAN_AND_MEAN
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#include <windows.h>
#include <winioctl.h>
#include <string>
#include <vector>
#include <cstdio>
#include <cstdarg>
#include <cstring>
using std::wstring;
using std::vector;
typedef unsigned long long u64;

static void Log(const wchar_t *fmt, ...) {
    wchar_t b[2048]; va_list a; va_start(a, fmt); _vsnwprintf(b, 2047, fmt, a); va_end(a); b[2047] = 0;
    SYSTEMTIME t; GetLocalTime(&t);
    wchar_t l[2200]; _snwprintf(l, 2199, L"%02d:%02d:%02d.%03d  %ls\r\n", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds, b); l[2199] = 0;
    char u[6600]; int n = WideCharToMultiByte(CP_UTF8, 0, l, -1, u, sizeof u, 0, 0) - 1;
    HANDLE f = CreateFileW(L"X:\\JYPE\\jype.log", FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_ALWAYS, 0, 0);
    if (f != INVALID_HANDLE_VALUE) { DWORD w; WriteFile(f, u, n, &w, 0); CloseHandle(f); }
}

// 会改动磁盘或系统的功能只允许在 PE 里运行
static bool InsidePE() {
    wchar_t w[MAX_PATH] = L""; GetSystemWindowsDirectoryW(w, MAX_PATH); HKEY k;
    if (towupper(w[0]) != L'X') return false;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Control\\MiniNT", 0, KEY_READ, &k)) return false;
    RegCloseKey(k); return true;
}

static wstring SizeText(u64 n) {
    wchar_t b[64]; double g = n / 1073741824.0;
    if (g >= 1024) _snwprintf(b, 63, L"%.2f TB", g / 1024); else if (g >= 10) _snwprintf(b, 63, L"%.0f GB", g);
    else if (g >= 1) _snwprintf(b, 63, L"%.1f GB", g); else _snwprintf(b, 63, L"%.0f MB", n / 1048576.0);
    b[63] = 0; return b;
}

// 从磁盘任意偏移读取（自动按扇区对齐）
class RawDisk {
    HANDLE h = INVALID_HANDLE_VALUE; DWORD sec = 512;
public:
    u64 size = 0;
    RawDisk() {}
    ~RawDisk() { if (h != INVALID_HANDLE_VALUE) CloseHandle(h); }
    RawDisk(const RawDisk &) = delete;
    HANDLE handle() const { return h; }
    bool open(const wstring &p) {
        h = CreateFileW(p.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_EXISTING, 0, 0); if (h == INVALID_HANDLE_VALUE) return false;
        GET_LENGTH_INFORMATION l; DISK_GEOMETRY_EX g; DWORD n; LARGE_INTEGER f;
        if (DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, 0, 0, &l, sizeof l, &n, 0)) size = l.Length.QuadPart; else if (GetFileSizeEx(h, &f)) size = f.QuadPart;
        if (DeviceIoControl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, 0, 0, &g, sizeof g, &n, 0) && g.Geometry.BytesPerSector) sec = g.Geometry.BytesPerSector;
        return true;
    }
    bool read(u64 off, void *buf, DWORD len) {
        u64 a = off / sec * sec, e = (off + len + sec - 1) / sec * sec; DWORD n = 0;
        BYTE *t = (BYTE *)VirtualAlloc(0, (SIZE_T)(e - a), MEM_COMMIT, PAGE_READWRITE); if (!t) return false;
        LARGE_INTEGER p; p.QuadPart = (LONGLONG)a; bool ok = SetFilePointerEx(h, p, 0, FILE_BEGIN) && ReadFile(h, t, (DWORD)(e - a), &n, 0) && n >= off - a + len;
        if (ok) memcpy(buf, t + (off - a), len);
        VirtualFree(t, 0, MEM_RELEASE); return ok;
    }
};

struct Part { int number = 0; u64 off = 0, size = 0; wstring fs, label, note; };   // fs 为空表示 Windows 自己认得或无法识别
enum DiskState { DS_USED, DS_NEW, DS_EMPTY, DS_RAWDATA, DS_EMPTYDATA };
struct Disk {
    int number = -1; u64 size = 0; wstring model, serial; int bus = 0; bool removable = false, readonly = false, sysBoot = false;
    DWORD style = PARTITION_STYLE_RAW; int parts = 0; DiskState state = DS_USED; vector<Part> part; wstring whole;   // whole：没有分区表、整盘就是一个文件系统
};

static wstring Utf8(const char *p, size_t max) {
    size_t n = 0; while (n < max && p[n]) n++;
    wchar_t b[512]; int m = MultiByteToWideChar(CP_UTF8, 0, p, (int)n, b, 511); b[m < 0 ? 0 : m] = 0; wstring s = b;
    while (!s.empty() && s.back() == L' ') s.pop_back();
    return s;
}

// 识别 Windows 不认得的文件系统。返回类型名，note 说明不能直接读取的原因
static wstring Identify(RawDisk &d, u64 off, u64 size, wstring &label, wstring &note) {
    vector<BYTE> b(0x11000); if (size < b.size() || !d.read(off, b.data(), (DWORD)b.size())) return L"";
    auto at = [&](size_t o, const char *s, size_t n) { return !memcmp(&b[o], s, n); };
    if (b[1080] == 0x53 && b[1081] == 0xEF) {
        DWORD compat = *(DWORD *)&b[1024 + 92], incompat = *(DWORD *)&b[1024 + 96]; label = Utf8((char *)&b[1024 + 120], 16);
        if (incompat & 0x10000) note = L"部分目录启用了加密";
        return incompat & (0x40 | 0x80 | 0x200) ? L"ext4" : compat & 4 ? L"ext3" : L"ext2";
    }
    if (at(0x10040, "_BHRfS_M", 8)) { label = Utf8((char *)&b[0x1012B], 256); return L"btrfs"; }
    if (at(1024, "H+", 2) || at(1024, "HX", 2)) return L"HFS+";
    if (at(32, "NXSB", 4)) return L"APFS";
    if (at(0, "XFSB", 4)) { label = Utf8((char *)&b[108], 12); note = L"暂不支持读取"; return L"XFS"; }
    if (at(0, "LUKS\xBA\xBE", 6)) { note = L"已加密"; return L"LUKS"; }
    if (at(512, "LABELONE", 8) || at(1024, "LABELONE", 8) || at(0, "LABELONE", 8)) { note = L"请用 DiskGenius 打开"; return L"LVM2"; }
    if (at(4086, "SWAPSPACE2", 10)) { note = L"交换分区"; return L"swap"; }
    if (at(4096, "\xFC\x4E\x2B\xA9", 4) || at(0, "\xFC\x4E\x2B\xA9", 4)) { note = L"软件 RAID 成员"; return L"mdraid"; }
    if (at(1024, "\x10\x20\xF5\xF2", 4)) { note = L"暂不支持读取"; return L"F2FS"; }
    if (at(0x10034, "ReIsEr", 6)) { note = L"暂不支持读取"; return L"ReiserFS"; }
    return L"";
}

static bool IsMountable(const wstring &fs) { return fs == L"ext2" || fs == L"ext3" || fs == L"ext4" || fs == L"HFS+" || fs == L"APFS" || fs == L"btrfs"; }

// 检查磁盘有没有内容：开头 8 MB 全读（分区通常从 1 MB 开始），结尾 1 MB，中间均匀抽 256 处，最多 6 秒
static bool HasData(RawDisk &d, bool skipTable) {
    const DWORD N = 65536; vector<BYTE> b(1u << 20); DWORD t0 = GetTickCount();
    auto dirty = [&](u64 off, DWORD n) { if (off + n > d.size || !d.read(off, b.data(), n)) return false; for (DWORD i = 0; i < n; i += 8) if (*(u64 *)&b[i]) return true; return false; };
    for (u64 i = skipTable ? 1 : 0; i < 8; i++) if (dirty(i << 20, 1u << 20)) return true;
    if (d.size > (16u << 20) && dirty((d.size - (2u << 20)) / N * N, (1u << 20) - N)) return true;       // 最后 1 MB 可能是 GPT 备份表，不看
    for (int i = 1; i <= 256 && GetTickCount() - t0 < 6000; i++) if (dirty(d.size / 257 * i / N * N, N)) return true;
    return false;
}

static int DiskOfVolume(wchar_t letter) {
    wchar_t p[] = L"\\\\.\\?:"; p[4] = letter; HANDLE h = CreateFileW(p, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_EXISTING, 0, 0); if (h == INVALID_HANDLE_VALUE) return -1;
    STORAGE_DEVICE_NUMBER n; DWORD r; bool ok = DeviceIoControl(h, IOCTL_STORAGE_GET_DEVICE_NUMBER, 0, 0, &n, sizeof n, &r, 0) && n.DeviceType == FILE_DEVICE_DISK; CloseHandle(h); return ok ? (int)n.DeviceNumber : -1;
}

static bool ReadDiskInfo(int number, Disk &k, bool deep) {
    RawDisk d; if (!d.open(L"\\\\.\\PhysicalDrive" + std::to_wstring(number)) || !d.size) return false;
    k = Disk(); k.number = number; k.size = d.size; DWORD n;
    STORAGE_PROPERTY_QUERY q = { StorageDeviceProperty, PropertyStandardQuery }; vector<BYTE> b(65536);
    if (DeviceIoControl(d.handle(), IOCTL_STORAGE_QUERY_PROPERTY, &q, sizeof q, b.data(), 4096, &n, 0)) {
        auto s = (STORAGE_DEVICE_DESCRIPTOR *)b.data(); k.bus = s->BusType; k.removable = s->RemovableMedia;
        auto str = [&](DWORD o) { wstring r = o ? Utf8((char *)b.data() + o, 256) : L""; while (!r.empty() && r[0] == L' ') r.erase(0, 1); return r; };
        wstring v = str(s->VendorIdOffset), p = str(s->ProductIdOffset); k.model = v.empty() || p.find(v) == 0 ? p : v + L" " + p; k.serial = str(s->SerialNumberOffset);
    }
    if (k.model.empty()) k.model = L"未知型号";
    k.readonly = !DeviceIoControl(d.handle(), IOCTL_DISK_IS_WRITABLE, 0, 0, 0, 0, &n, 0) && GetLastError() == ERROR_WRITE_PROTECT;
    auto l = (DRIVE_LAYOUT_INFORMATION_EX *)b.data(); bool known = DeviceIoControl(d.handle(), IOCTL_DISK_GET_DRIVE_LAYOUT_EX, 0, 0, b.data(), (DWORD)b.size(), &n, 0);
    k.style = known ? l->PartitionStyle : (DWORD)PARTITION_STYLE_RAW;
    static const GUID MSR = { 0xE3C9E316, 0x0B5C, 0x4DB8, { 0x81, 0x7D, 0xF9, 0x2D, 0xF0, 0x02, 0x15, 0xAE } };
    if (known && k.style != PARTITION_STYLE_RAW) for (DWORD i = 0; i < l->PartitionCount; i++) {
        auto &e = l->PartitionEntry[i]; if (!e.PartitionLength.QuadPart) continue;
        if (k.style == PARTITION_STYLE_MBR && (e.Mbr.PartitionType == 0 || e.Mbr.PartitionType == 5 || e.Mbr.PartitionType == 15)) continue;
        if (k.style == PARTITION_STYLE_GPT && e.Gpt.PartitionType == MSR) continue;      // 只有保留分区也算没有分区
        Part p; p.number = e.PartitionNumber; p.off = e.StartingOffset.QuadPart; p.size = e.PartitionLength.QuadPart; p.fs = Identify(d, p.off, p.size, p.label, p.note);
        k.part.push_back(p); k.parts++;
    }
    if (!k.parts) {
        if (k.style == PARTITION_STYLE_MBR) { BYTE z[512]; bool any = !d.read(0, z, 512); for (int i = 0; i < 512 && !any; i++) any = z[i]; if (!any) k.style = PARTITION_STYLE_RAW; }   // 全新磁盘有时被报告成空的 MBR
        Part p; p.size = d.size; p.fs = Identify(d, 0, d.size, p.label, p.note);
        if (!p.fs.empty()) { k.whole = p.fs; k.part.push_back(p); k.state = DS_USED; }
        else if (deep) { bool data = HasData(d, k.style != PARTITION_STYLE_RAW); k.state = k.style == PARTITION_STYLE_RAW ? (data ? DS_RAWDATA : DS_NEW) : (data ? DS_EMPTYDATA : DS_EMPTY); }
    }
    return true;
}

static vector<Disk> ListDisks(bool deep) {
    vector<Disk> r; for (int i = 0; i < 64; i++) { Disk k; if (ReadDiskInfo(i, k, deep)) r.push_back(k); }
    return r;
}
