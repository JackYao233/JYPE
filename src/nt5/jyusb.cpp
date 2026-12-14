// jyusb：把 FAT32 格式的 U 盘做成 JYPE 2003 启动盘（U 盘内存模式）。编译规则见 nt5rt.cpp，引导代码 bootcode.h 由 build_2003.py 生成。
//
//   jyusb 盘符: [/y] [/any]
//
// 只做三件事，U 盘上原有的文件不动：
//  1. 从 jyusb.exe 所在目录复制 NTLDR、NTDETECT.COM、BOOTFONT.BIN、JYPE2003.ISO 到 U 盘根目录，按分区位置写 WINNT.SIF
//  2. 卷引导代码换成 2003 的 FAT32 引导代码（第 0 扇区和它的备份、第 12 扇区），卷参数（BPB）保留
//  3. MBR 引导代码换成 2003 的，U 盘所在分区设为活动分区；分区表和磁盘签名保留
// U 盘必须有 MBR 分区表，并且是主分区（WINNT.SIF 里要写 ISO 所在分区的 ARC 路径）
// /y 不再询问；/any 允许非 USB 的磁盘（读卡器、虚拟机里测试用）。32 位程序，2003/XP 和 Windows 7～11 都能运行
#include <windows.h>
#include <winioctl.h>
#include "bootcode.h"

static void out(const wchar_t *s) {                                          // 控制台直接写 Unicode；重定向时按 OEM 代码页输出
    HANDLE h = GetStdHandle(STD_OUTPUT_HANDLE); DWORD n;
    if (WriteConsoleW(h, s, lstrlenW(s), &n, 0)) return;
    char buf[2048]; int len = WideCharToMultiByte(CP_OEMCP, 0, s, -1, buf, sizeof buf, 0, 0);
    if (len > 1) WriteFile(h, buf, len - 1, &n, 0);
}
static void outf(const wchar_t *fmt, ...) {
    wchar_t buf[1024]; va_list a; va_start(a, fmt); wvsprintfW(buf, fmt, a); va_end(a); out(buf);
}
static int fail(const wchar_t *fmt, ...) {
    wchar_t buf[1024]; va_list a; va_start(a, fmt); wvsprintfW(buf, fmt, a); va_end(a);
    out(L"\r\n错误："); out(buf); out(L"\r\n"); return 1;
}

static const wchar_t *FILES[] = {L"NTLDR", L"NTDETECT.COM", L"BOOTFONT.BIN", L"JYPE2003.ISO"};
static BYTE *sec;                                                              // 扇区缓冲区（按页对齐，直接读写磁盘要求对齐）

static bool io(HANDLE h, ULONGLONG lba, bool write) {
    LARGE_INTEGER o; o.QuadPart = (LONGLONG)(lba << 9); DWORD n;
    if (!SetFilePointerEx(h, o, 0, FILE_BEGIN)) return false;
    return write ? WriteFile(h, sec, 512, &n, 0) && n == 512 : ReadFile(h, sec, 512, &n, 0) && n == 512;
}
static bool write_sector(HANDLE h, ULONGLONG lba, const BYTE *data) {        // 写入后读回核对
    CopyMemory(sec, data, 512);
    if (!io(h, lba, true)) return false;
    ZeroMemory(sec, 512);
    return io(h, lba, false) && !memcmp(sec, data, 512);
}

static wchar_t up(wchar_t c) { return c >= L'a' && c <= L'z' ? c - 32 : c; }

static DWORD CALLBACK progress(LARGE_INTEGER total, LARGE_INTEGER done, LARGE_INTEGER, LARGE_INTEGER, DWORD, DWORD, HANDLE, HANDLE, LPVOID name) {
    static int last = -1; DWORD t = (DWORD)(total.QuadPart >> 10), d = (DWORD)(done.QuadPart >> 10);
    int pct = t ? MulDiv(d, 100, t) : 100;
    if (pct != last) { last = pct; outf(L"\r  复制 %s  %d%%", (const wchar_t *)name, pct); if (pct == 100) last = -1; }
    return PROGRESS_CONTINUE;
}

static ULONGLONG file_size(const wchar_t *path) {
    WIN32_FILE_ATTRIBUTE_DATA a;
    if (!GetFileAttributesExW(path, GetFileExInfoStandard, &a)) return 0;
    return (ULONGLONG)a.nFileSizeHigh << 32 | a.nFileSizeLow;
}

int wmain(int argc, wchar_t **argv) {
    bool yes = false, any = false; wchar_t letter = 0;
    for (int i = 1; i < argc; i++) {
        if (!lstrcmpiW(argv[i], L"/y")) yes = true;
        else if (!lstrcmpiW(argv[i], L"/any")) any = true;
        else if (argv[i][0] && argv[i][1] == L':' && !argv[i][2]) letter = up(argv[i][0]);
        else letter = 0, argc = 0;
    }
    if (letter < L'A' || letter > L'Z') {
        out(L"把 FAT32 格式的 U 盘做成 JYPE 2003 启动盘（整个系统读进内存运行，启动后可拔掉 U 盘）。\r\n"
            L"U 盘上原有的文件不动，只复制启动文件、写引导代码、把分区设为活动分区。\r\n\r\n"
            L"  jyusb 盘符: [/y] [/any]\r\n\r\n"
            L"  /y    不询问，直接写\r\n"
            L"  /any  允许不是 USB 的磁盘（如读卡器）\r\n\r\n"
            L"U 盘要先格式化成 FAT32；要以管理员身份运行。\r\n");
        return 1;
    }
    sec = (BYTE *)VirtualAlloc(0, 4096, MEM_COMMIT, PAGE_READWRITE);

    // 源文件：jyusb.exe 所在目录
    wchar_t src[MAX_PATH], path[MAX_PATH], dst[MAX_PATH]; GetModuleFileNameW(0, src, MAX_PATH);
    for (int i = lstrlenW(src); i > 0; i--) if (src[i - 1] == L'\\') { src[i] = 0; break; }
    ULONGLONG need = 0;
    for (const wchar_t *f : FILES) {
        lstrcpyW(path, src); lstrcatW(path, f);
        if (GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES) return fail(L"jyusb.exe 所在目录里没有 %s", f);
        need += file_size(path);
    }
    wchar_t root[4] = {letter, L':', L'\\', 0}, win[MAX_PATH], fs[16];
    bool same = up(src[0]) == letter && !lstrcmpiW(src + 1, L":\\");          // 就在这个 U 盘的根目录里运行：文件已经在了，不用复制
    UINT type = GetDriveTypeW(root);
    if (type != DRIVE_REMOVABLE && type != DRIVE_FIXED) return fail(L"%c: 不是磁盘", letter);
    GetWindowsDirectoryW(win, MAX_PATH);
    if (up(win[0]) == letter) return fail(L"%c: 是系统盘", letter);
    if (!GetVolumeInformationW(root, 0, 0, 0, 0, 0, fs, 16)) return fail(L"读不到 %c: 的信息（错误 %lu）", letter, GetLastError());
    if (lstrcmpiW(fs, L"FAT32")) return fail(L"%c: 的文件系统是 %s，要先格式化成 FAT32", letter, fs);

    // 卷和它所在的磁盘
    wchar_t vname[8] = L"\\\\.\\A:"; vname[4] = letter;
    HANDLE vol = CreateFileW(vname, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_EXISTING, 0, 0);
    if (vol == INVALID_HANDLE_VALUE) return fail(L"打不开 %c:（错误 %lu）。要以管理员身份运行", letter, GetLastError());
    STORAGE_DEVICE_NUMBER dn; PARTITION_INFORMATION_EX pi; DWORD n;
    if (!DeviceIoControl(vol, IOCTL_STORAGE_GET_DEVICE_NUMBER, 0, 0, &dn, sizeof dn, &n, 0) || dn.DeviceType != FILE_DEVICE_DISK)
        return fail(L"%c: 不在磁盘上", letter);
    if (!DeviceIoControl(vol, IOCTL_DISK_GET_PARTITION_INFO_EX, 0, 0, &pi, sizeof pi, &n, 0)) return fail(L"读不到 %c: 的分区信息（错误 %lu）", letter, GetLastError());
    if (pi.PartitionStyle != PARTITION_STYLE_MBR) return fail(L"U 盘是 GPT 分区表，老电脑认不了。要先转成 MBR 再格式化");
    ULONGLONG off = (ULONGLONG)pi.StartingOffset.QuadPart >> 9;
    wchar_t dname[32]; wsprintfW(dname, L"\\\\.\\PhysicalDrive%lu", dn.DeviceNumber);
    HANDLE disk = CreateFileW(dname, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_EXISTING, 0, 0);
    if (disk == INVALID_HANDLE_VALUE) return fail(L"打不开磁盘 %lu（错误 %lu）", dn.DeviceNumber, GetLastError());
    BYTE desc[1024] = {}; STORAGE_PROPERTY_QUERY q = {}; q.PropertyId = StorageDeviceProperty; q.QueryType = PropertyStandardQuery;
    STORAGE_DEVICE_DESCRIPTOR *dd = (STORAGE_DEVICE_DESCRIPTOR *)desc;
    if (!DeviceIoControl(disk, IOCTL_STORAGE_QUERY_PROPERTY, &q, sizeof q, desc, sizeof desc, &n, 0)) dd->BusType = BusTypeUnknown;
    wchar_t model[128] = L"";
    DWORD ids[2] = {dd->VendorIdOffset, dd->ProductIdOffset};
    for (DWORD o : ids)
        if (o && o < sizeof desc) { wchar_t w[64]; MultiByteToWideChar(CP_ACP, 0, (char *)desc + o, -1, w, 64); lstrcatW(model, w); lstrcatW(model, L" "); }
    GET_LENGTH_INFORMATION len = {};
    DeviceIoControl(disk, IOCTL_DISK_GET_LENGTH_INFO, 0, 0, &len, sizeof len, &n, 0);
    if (dd->BusType != BusTypeUsb && !any) return fail(L"%c: 所在的磁盘 %s不是 USB 设备。确定要写的话加 /any", letter, model);

    // 检查卷引导扇区：FAT32、每扇区 512 字节、保留扇区放得下第 12 扇区
    if (!io(vol, 0, false)) return fail(L"读不了 %c: 的引导扇区（错误 %lu）", letter, GetLastError());
    BYTE vbr[512]; CopyMemory(vbr, sec, 512);
    WORD bps = *(WORD *)(vbr + 11), rsv = *(WORD *)(vbr + 14), bk = *(WORD *)(vbr + 0x32);
    if (vbr[510] != 0x55 || vbr[511] != 0xAA || bps != 512 || memcmp(vbr + 0x52, "FAT32   ", 8))
        return fail(L"%c: 的引导扇区不是标准的 FAT32（每扇区 %u 字节）", letter, bps);
    if (rsv < 13) return fail(L"%c: 的保留扇区只有 %u 个，放不下引导代码。用 Windows 重新格式化成 FAT32", letter, rsv);

    // 检查 MBR：U 盘的分区必须是主分区
    // ARC 路径里的分区号：加载器先按分区表顺序数主分区（跳过空项和扩展分区），再数逻辑分区
    BYTE mbr[512]; int slot = -1, arc = 0;
    if (!off) return fail(L"%c: 所在的 U 盘没有分区表。用磁盘管理或 diskpart 给它建一个主分区，格式化成 FAT32 后再运行", letter);
    if (!io(disk, 0, false)) return fail(L"读不了磁盘 %lu 的 MBR（错误 %lu）", dn.DeviceNumber, GetLastError());
    CopyMemory(mbr, sec, 512);
    if (mbr[510] != 0x55 || mbr[511] != 0xAA) return fail(L"磁盘 %lu 的 MBR 无效", dn.DeviceNumber);
    for (int i = 0; i < 4 && slot < 0; i++) {
        BYTE t = mbr[0x1BE + 16 * i + 4];
        if (!t || t == 0x05 || t == 0x0F || t == 0x85) continue;
        arc++;
        if (*(DWORD *)(mbr + 0x1BE + 16 * i + 8) == (DWORD)off) slot = i;
    }
    if (slot < 0) return fail(L"%c: 不是主分区（老电脑只能从主分区启动）", letter);

    outf(L"目标：%c:  %s%lu MB，第 %d 个分区\r\n", letter, model, (DWORD)((ULONGLONG)len.Length.QuadPart >> 20), arc);
    outf(L"将复制 %lu MB 启动文件到 %c:\\，写入引导代码，并把这个分区设为活动分区。U 盘上原有的其他文件不动。\r\n", (DWORD)(need >> 20), letter);
    if (!yes) {
        out(L"继续吗？(Y/N) "); wchar_t c[16] = {}; DWORD r = 0;
        if (!ReadConsoleW(GetStdHandle(STD_INPUT_HANDLE), c, 16, &r, 0)) { char a[16] = {}; ReadFile(GetStdHandle(STD_INPUT_HANDLE), a, 15, &r, 0); c[0] = a[0]; }
        if (up(c[0]) != L'Y') { out(L"没有做任何修改。\r\n"); return 1; }
    }

    // 1. 复制文件（先算空间：同名文件会被覆盖，它们占的空间算可用）
    if (!same) {
        ULARGE_INTEGER freeb; GetDiskFreeSpaceExW(root, &freeb, 0, 0); ULONGLONG avail = freeb.QuadPart;
        for (const wchar_t *f : FILES) { lstrcpyW(dst, root); lstrcatW(dst, f); avail += file_size(dst); }
        if (avail < need + (1 << 20)) return fail(L"%c: 空间不够：要 %lu MB，只有 %lu MB", letter, (DWORD)(need >> 20), (DWORD)(avail >> 20));
        for (const wchar_t *f : FILES) {
            lstrcpyW(path, src); lstrcatW(path, f); lstrcpyW(dst, root); lstrcatW(dst, f);
            SetFileAttributesW(dst, FILE_ATTRIBUTE_NORMAL);
            if (!CopyFileExW(path, dst, progress, (LPVOID)f, 0, 0)) return fail(L"复制 %s 失败（错误 %lu）", f, GetLastError());
            out(L"\r\n");
        }
    }
    // WINNT.SIF：/rdpath 必须是完整的 ARC 路径（只写文件名时加载器当成网络启动）。rdisk(0) 是 BIOS 的 0x80 号盘，从 U 盘启动时就是 U 盘
    {
        char sif[512]; wsprintfA(sif, "[SetupData]\r\nBootDevice = \"ramdisk(0)\"\r\nBootPath = \"\\I386\\SYSTEM32\\\"\r\n"
            "OsLoadOptions = \"/fastdetect /minint /rdexportascd /rdpath=multi(0)disk(0)rdisk(0)partition(%d)\\JYPE2003.ISO\"\r\n", arc);
        lstrcpyW(dst, root); lstrcatW(dst, L"WINNT.SIF"); SetFileAttributesW(dst, FILE_ATTRIBUTE_NORMAL);
        HANDLE f = CreateFileW(dst, GENERIC_WRITE, 0, 0, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, 0);
        if (f == INVALID_HANDLE_VALUE || !WriteFile(f, sif, lstrlenA(sif), &n, 0)) return fail(L"写 WINNT.SIF 失败（错误 %lu）", GetLastError());
        CloseHandle(f);
    }

    // 2. 卷引导代码：锁住卷再写（Windows Vista 起，卷挂载着时不让写文件系统占用的扇区），写完卸载，让系统重新读
    for (int i = 0; i < 20 && !DeviceIoControl(vol, FSCTL_LOCK_VOLUME, 0, 0, 0, 0, &n, 0); i++) Sleep(250);
    BYTE s0[512]; CopyMemory(s0, FAT32_S0, 512);
    CopyMemory(s0 + 3, vbr + 3, 0x5A - 3);                                     // 保留卷参数（BPB）
    *(DWORD *)(s0 + 0x1C) = (DWORD)off;                                         // 隐藏扇区数 = 分区起点，引导代码靠它算绝对扇区号
    if (!write_sector(vol, 12, FAT32_S12)) return fail(L"写 %c: 第 12 扇区失败（错误 %lu）。关掉正在使用 U 盘的程序后重试", letter, GetLastError());
    if (bk && bk < rsv && bk != 12 && !write_sector(vol, bk, s0)) return fail(L"写 %c: 的备份引导扇区失败（错误 %lu）", letter, GetLastError());
    if (!write_sector(vol, 0, s0)) return fail(L"写 %c: 的引导扇区失败（错误 %lu）", letter, GetLastError());
    DeviceIoControl(vol, FSCTL_DISMOUNT_VOLUME, 0, 0, 0, 0, &n, 0);
    CloseHandle(vol);
    out(L"已写入卷引导代码\r\n");

    // 3. MBR：换引导代码，设活动分区。磁盘签名（440～445 字节）和分区表不动
    CopyMemory(mbr, MBR_CODE, 440);
    for (int i = 0; i < 4; i++) mbr[0x1BE + 16 * i] = i == slot ? 0x80 : 0;
    if (!write_sector(disk, 0, mbr)) return fail(L"写 MBR 失败（错误 %lu）", GetLastError());
    out(L"已写入 MBR 引导代码，分区已设为活动分区\r\n");
    CloseHandle(disk);
    // 整个 ISO 读进内存后还要留 100 MB 左右给系统，按 64 MB 取整。实测：ISO 135 MB 时 192 MB 不够（services.exe 报内存不足）；
    // ISO 153 MB 时 256 MB 能进桌面并打开 Ghost 和 PartitionMagic
    outf(L"\r\n完成。用这个 U 盘启动老电脑时，在 BIOS 里选 USB-HDD 启动；内存至少要 %lu MB。\r\n", ((DWORD)(need >> 20) + 100 + 63) / 64 * 64);
    return 0;
}
