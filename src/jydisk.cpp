// JYPE 磁盘助手
//   jydisk.exe /check    检测新硬盘，有则弹窗询问是否初始化（开机时由 jypeinit 调用）
//   jydisk.exe /init     同上，没有新硬盘时给出提示（开始菜单入口）
//   jydisk.exe /mount    挂载 Linux / macOS 分区（只读）
//   jydisk.exe /mountall 挂载全部可识别的分区，不显示界面，退出码 = 失败数量
//   jydisk.exe /scan     退出码 = 可挂载的 Linux / macOS 分区数量
//   jydisk.exe /serve <磁盘号> <分区号> <盘符>    后台提供一个只读盘符（由 /mount 启动）
//   jydisk.exe --list <输出文件> | --ls <镜像或磁盘> <偏移> <大小> <类型> <输出文件> [导出路径 目标文件]    自检，只读
#include "sevenfs.h"
#include <shellapi.h>
#include <commctrl.h>
#include <sddl.h>
#undef WIN32_NO_STATUS
#include <winfsp/winfsp.h>
#if defined(_M_ARM64) || defined(__aarch64__)
#define WINFSP_DLL L"winfsp-a64.dll"
#else
#define WINFSP_DLL L"winfsp-x64.dll"
#endif

static const wchar_t *TOOLS = L"X:\\Tools\\JYDisk";
static const wchar_t *REG = L"SOFTWARE\\JYPE";
static const wchar_t *REGM = L"SOFTWARE\\JYPE\\Mounts";

static bool HasArg(const wchar_t *a) { return __argc > 1 && !_wcsicmp(__wargv[1], a); }
static wstring SelfPath() { wchar_t p[MAX_PATH]; GetModuleFileNameW(0, p, MAX_PATH); return p; }
static void RegSet(const wchar_t *key, const wstring &name, const wstring &val) { RegSetKeyValueW(HKEY_LOCAL_MACHINE, key, name.c_str(), REG_SZ, val.c_str(), (DWORD)(val.size() + 1) * 2); }
static wstring RegGet(const wchar_t *key, const wstring &name) { wchar_t b[512]; DWORD n = sizeof b; return RegGetValueW(HKEY_LOCAL_MACHINE, key, name.c_str(), RRF_RT_REG_SZ, 0, b, &n) ? L"" : b; }
static wchar_t FreeLetter(const wchar_t *prefer) { DWORD m = GetLogicalDrives(); for (const wchar_t *p = prefer; *p; p++) if (!(m >> (*p - L'A') & 1)) return *p; return 0; }
static bool WriteUtf8(const wstring &path, const wstring &s) {
    std::string u(s.size() * 3 + 1, 0); int n = WideCharToMultiByte(CP_UTF8, 0, s.c_str(), (int)s.size(), &u[0], (int)u.size(), 0, 0);
    HANDLE f = CreateFileW(path.c_str(), GENERIC_WRITE, 0, 0, CREATE_ALWAYS, 0, 0); if (f == INVALID_HANDLE_VALUE) return false; DWORD w; WriteFile(f, u.data(), n, &w, 0); CloseHandle(f); return true;
}

// ================================================================ 只读盘符（WinFsp）
// WinFsp 至少用 2 个线程分发请求，而 7z 的对象和块缓存都不能并发访问，所以打开、读取、关闭必须串行
static CRITICAL_SECTION g_lock; struct Guard { Guard() { EnterCriticalSection(&g_lock); } ~Guard() { LeaveCriticalSection(&g_lock); } };
static SevenFs g_fs; static PSECURITY_DESCRIPTOR g_sd; static ULONG g_sdSize; static wstring g_label;

static void Info(U32 id, FSP_FSCTL_FILE_INFO *i) {
    const Node &n = g_fs.nodes[id]; memset(i, 0, sizeof *i); auto t = [](const FILETIME &f) { return (UINT64)f.dwHighDateTime << 32 | f.dwLowDateTime; };
    i->FileAttributes = n.dir ? FILE_ATTRIBUTE_DIRECTORY : FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_ARCHIVE;
    i->FileSize = n.dir ? 0 : n.size; i->AllocationSize = (i->FileSize + 4095) / 4096 * 4096; i->CreationTime = t(n.ct); i->LastAccessTime = t(n.at); i->LastWriteTime = i->ChangeTime = t(n.mt); i->IndexNumber = id + 1;
}
static NTSTATUS FsVolume(FSP_FILE_SYSTEM *, FSP_FSCTL_VOLUME_INFO *v) { v->TotalSize = g_fs.total; v->FreeSize = g_fs.freeSpace; size_t n = std::min<size_t>(g_label.size(), 31); memcpy(v->VolumeLabel, g_label.c_str(), n * 2); v->VolumeLabelLength = (UINT16)(n * 2); return STATUS_SUCCESS; }
static NTSTATUS FsSecByName(FSP_FILE_SYSTEM *, PWSTR name, PUINT32 attr, PSECURITY_DESCRIPTOR sd, SIZE_T *sz) {
    U32 id = g_fs.find(name); if (id == ~0u) return STATUS_OBJECT_NAME_NOT_FOUND;
    if (attr) *attr = g_fs.nodes[id].dir ? FILE_ATTRIBUTE_DIRECTORY : FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_ARCHIVE;
    if (sz) { if (g_sdSize > *sz) { *sz = g_sdSize; return STATUS_BUFFER_OVERFLOW; } *sz = g_sdSize; if (sd) memcpy(sd, g_sd, g_sdSize); }
    return STATUS_SUCCESS;
}
static NTSTATUS FsOpen(FSP_FILE_SYSTEM *, PWSTR name, UINT32, UINT32, PVOID *ctx, FSP_FSCTL_FILE_INFO *i) {
    U32 id = g_fs.find(name); if (id == ~0u) return STATUS_OBJECT_NAME_NOT_FOUND;
    Guard lock; auto f = new SevenFs::File; if (!g_fs.openFile(id, *f)) { delete f; return STATUS_FILE_CORRUPT_ERROR; }
    *ctx = f; Info(id, i); return STATUS_SUCCESS;
}
static NTSTATUS FsDenyCreate(FSP_FILE_SYSTEM *, PWSTR, UINT32, UINT32, UINT32, PSECURITY_DESCRIPTOR, UINT64, PVOID *, FSP_FSCTL_FILE_INFO *) { return STATUS_MEDIA_WRITE_PROTECTED; }
static NTSTATUS FsDenyOverwrite(FSP_FILE_SYSTEM *, PVOID, UINT32, BOOLEAN, UINT64, FSP_FSCTL_FILE_INFO *) { return STATUS_MEDIA_WRITE_PROTECTED; }
static VOID FsClose(FSP_FILE_SYSTEM *, PVOID c) { Guard lock; delete (SevenFs::File *)c; }
static NTSTATUS FsRead(FSP_FILE_SYSTEM *, PVOID c, PVOID buf, UINT64 off, ULONG len, PULONG done) {
    auto f = (SevenFs::File *)c; if (off >= g_fs.nodes[f->node].size) return STATUS_END_OF_FILE;
    Guard lock; U32 n = 0; if (!g_fs.readFile(*f, off, buf, len, &n)) return STATUS_IO_DEVICE_ERROR; *done = n; return n ? STATUS_SUCCESS : STATUS_END_OF_FILE;
}
static NTSTATUS FsInfo(FSP_FILE_SYSTEM *, PVOID c, FSP_FSCTL_FILE_INFO *i) { Info(((SevenFs::File *)c)->node, i); return STATUS_SUCCESS; }
static NTSTATUS FsSec(FSP_FILE_SYSTEM *, PVOID, PSECURITY_DESCRIPTOR sd, SIZE_T *sz) { if (g_sdSize > *sz) { *sz = g_sdSize; return STATUS_BUFFER_OVERFLOW; } *sz = g_sdSize; if (sd) memcpy(sd, g_sd, g_sdSize); return STATUS_SUCCESS; }
static bool AddDir(U32 id, const wstring &name, PVOID buf, ULONG len, PULONG done) {
    union { UINT8 b[sizeof(FSP_FSCTL_DIR_INFO) + 512 * 2]; FSP_FSCTL_DIR_INFO d; } u; size_t n = std::min<size_t>(name.size(), 255);
    memset(&u.d, 0, sizeof u.d); u.d.Size = (UINT16)(sizeof(FSP_FSCTL_DIR_INFO) + n * 2); Info(id, &u.d.FileInfo); memcpy(u.d.FileNameBuf, name.c_str(), n * 2); return FspFileSystemAddDirInfo(&u.d, buf, len, done);
}
static NTSTATUS FsDir(FSP_FILE_SYSTEM *, PVOID c, PWSTR, PWSTR marker, PVOID buf, ULONG len, PULONG done) {
    U32 id = ((SevenFs::File *)c)->node; const Node &n = g_fs.nodes[id]; size_t i = 0;
    if (id) { if (!marker && !AddDir(id, L".", buf, len, done)) return STATUS_SUCCESS; if ((!marker || !wcscmp(marker, L".")) && !AddDir(n.parent, L"..", buf, len, done)) return STATUS_SUCCESS; }
    if (marker && wcscmp(marker, L".") && wcscmp(marker, L"..")) { wstring m = marker; i = std::upper_bound(n.kids.begin(), n.kids.end(), m, [](const wstring &a, U32 b) { return NameCmp(a, g_fs.nodes[b].name) < 0; }) - n.kids.begin(); }
    for (; i < n.kids.size(); i++) if (!AddDir(n.kids[i], g_fs.nodes[n.kids[i]].name, buf, len, done)) return STATUS_SUCCESS;
    FspFileSystemAddDirInfo(0, buf, len, done); return STATUS_SUCCESS;
}

static wstring EventName(int disk, int part) { return L"Global\\JYDISK_" + std::to_wstring(disk) + L"_" + std::to_wstring(part); }

static int Serve(int disk, int part, wchar_t letter) {
    wstring key = std::to_wstring(disk) + L"." + std::to_wstring(part); auto fail = [&](const wstring &e) { RegSet(REGM, key, L"!" + e); Log(L"挂载 %ls 失败：%ls", key.c_str(), e.c_str()); return 1; };
    Disk k; Part p; bool ok = ReadDiskInfo(disk, k, false); if (ok) { ok = false; for (auto &x : k.part) if (x.number == part) { p = x; ok = true; } } if (!ok) return fail(L"找不到分区");
    InitializeCriticalSection(&g_lock); DWORD t0 = GetTickCount(); if (!g_fs.open(L"X:\\Tools\\7-Zip\\7z.dll", L"\\\\.\\PhysicalDrive" + std::to_wstring(disk), p.off, p.size, p.fs)) return fail(g_fs.error);
    g_label = !p.label.empty() ? p.label : !g_fs.label.empty() ? g_fs.label : p.fs;
    ConvertStringSecurityDescriptorToSecurityDescriptorW(L"O:BAG:BAD:P(A;;FA;;;WD)", SDDL_REVISION_1, &g_sd, &g_sdSize);
    if (auto reg = (HRESULT(WINAPI *)())GetProcAddress(GetModuleHandleW(WINFSP_DLL), "DllRegisterServer")) { HRESULT hr = reg(); if (hr) Log(L"注册 WinFsp 返回 0x%lX", hr); }
    static FSP_FILE_SYSTEM_INTERFACE f = {}; f.GetVolumeInfo = FsVolume; f.GetSecurityByName = FsSecByName; f.Create = FsDenyCreate; f.Open = FsOpen; f.Overwrite = FsDenyOverwrite; f.Close = FsClose; f.Read = FsRead; f.GetFileInfo = FsInfo; f.GetSecurity = FsSec; f.ReadDirectory = FsDir;
    FSP_FSCTL_VOLUME_PARAMS v = {}; v.Version = sizeof v; v.SectorSize = 512; v.SectorsPerAllocationUnit = 8; v.MaxComponentLength = 255; v.VolumeSerialNumber = GetTickCount(); v.FileInfoTimeout = INFINITE;
    v.CasePreservedNames = 1; v.UnicodeOnDisk = 1; v.PersistentAcls = 0; v.ReadOnlyVolume = 1; v.PostCleanupWhenModifiedOnly = 1; v.UmFileContextIsUserContext2 = 1; wcscpy(v.FileSystemName, p.fs.c_str());
    FSP_FILE_SYSTEM *fs = 0; NTSTATUS st = FspFileSystemCreate((PWSTR)L"" FSP_FSCTL_DISK_DEVICE_NAME, &v, &f, &fs); wchar_t mp[] = L"?:"; mp[0] = letter; wchar_t e[64];
    if (st < 0) { _snwprintf(e, 63, L"WinFsp 驱动不可用（0x%08lX）", st); return fail(e); }
    if ((st = FspFileSystemSetMountPoint(fs, mp)) < 0) { _snwprintf(e, 63, L"无法分配盘符（0x%08lX）", st); return fail(e); }
    if ((st = FspFileSystemStartDispatcher(fs, 1)) < 0) { _snwprintf(e, 63, L"启动失败（0x%08lX）", st); return fail(e); }
    HANDLE stop = CreateEventW(0, TRUE, FALSE, EventName(disk, part).c_str());
    RegSet(REGM, key, wstring(1, letter) + L"|" + std::to_wstring(GetCurrentProcessId())); Log(L"已挂载 磁盘 %d 分区 %d（%ls，%u 项，%lu ms）-> %lc:", disk, part, p.fs.c_str(), (unsigned)g_fs.nodes.size() - 1, GetTickCount() - t0, letter);
    WaitForSingleObject(stop, INFINITE); FspFileSystemRemoveMountPoint(fs); FspFileSystemStopDispatcher(fs); FspFileSystemDelete(fs); RegDeleteKeyValueW(HKEY_LOCAL_MACHINE, REGM, key.c_str()); Log(L"已卸载 %lc:", letter); return 0;
}

// ================================================================ 窗口公共部分
static HFONT g_font; static int g_dpi = 96;
static int S(int v) { return MulDiv(v, g_dpi, 96); }
static HWND Ctl(HWND p, const wchar_t *cls, const wchar_t *text, DWORD style, int x, int y, int w, int h, int id, DWORD ex = 0) { HWND c = CreateWindowExW(ex, cls, text, WS_CHILD | WS_VISIBLE | style, S(x), S(y), S(w), S(h), p, (HMENU)(INT_PTR)id, GetModuleHandleW(0), 0); SendMessageW(c, WM_SETFONT, (WPARAM)g_font, TRUE); return c; }
static HWND MakeWindow(const wchar_t *cls, const wchar_t *title, WNDPROC proc, int w, int h) {
    INITCOMMONCONTROLSEX ic = { sizeof ic, ICC_LISTVIEW_CLASSES | ICC_STANDARD_CLASSES }; InitCommonControlsEx(&ic); g_dpi = GetDpiForSystem();
    g_font = CreateFontW(-S(13), 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Microsoft YaHei");
    WNDCLASSW c = {}; c.lpfnWndProc = proc; c.hInstance = GetModuleHandleW(0); c.lpszClassName = cls; c.hCursor = LoadCursor(0, IDC_ARROW); c.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1); c.hIcon = ExtractIconW(c.hInstance, L"X:\\Windows\\System32\\imageres.dll", 31); RegisterClassW(&c);
    RECT r = { 0, 0, S(w), S(h) }; DWORD st = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX; AdjustWindowRect(&r, st, FALSE); int W = r.right - r.left, H = r.bottom - r.top;
    return CreateWindowExW(WS_EX_CONTROLPARENT, cls, title, st, (GetSystemMetrics(SM_CXSCREEN) - W) / 2, (GetSystemMetrics(SM_CYSCREEN) - H) / 2, W, H, 0, 0, c.hInstance, 0);
}
static HWND MakeList(HWND p, int x, int y, int w, int h, int id, DWORD ex, std::initializer_list<std::pair<const wchar_t *, int>> cols) {
    HWND l = Ctl(p, WC_LISTVIEWW, L"", LVS_REPORT | LVS_SINGLESEL | LVS_SHOWSELALWAYS | WS_TABSTOP, x, y, w, h, id, WS_EX_CLIENTEDGE); ListView_SetExtendedListViewStyle(l, LVS_EX_FULLROWSELECT | ex); int i = 0;
    for (auto &c : cols) { LVCOLUMNW v = {}; v.mask = LVCF_TEXT | LVCF_WIDTH | LVCF_SUBITEM; v.pszText = (LPWSTR)c.first; v.cx = S(c.second); v.iSubItem = i; SendMessageW(l, LVM_INSERTCOLUMNW, i++, (LPARAM)&v); } return l;
}
static void SetCell(HWND l, int row, int col, const wstring &t) { LVITEMW v = {}; v.mask = LVIF_TEXT; v.iItem = row; v.iSubItem = col; v.pszText = (LPWSTR)t.c_str(); SendMessageW(l, col ? LVM_SETITEMW : LVM_INSERTITEMW, 0, (LPARAM)&v); }
static void SetText(HWND l, int row, int col, const wstring &t) { LVITEMW v = {}; v.iSubItem = col; v.pszText = (LPWSTR)t.c_str(); SendMessageW(l, LVM_SETITEMTEXTW, row, (LPARAM)&v); }
static void Pump(HWND w) { MSG m; while (GetMessageW(&m, 0, 0, 0) > 0) if (!IsDialogMessageW(w, &m)) { TranslateMessage(&m); DispatchMessageW(&m); } }

// ================================================================ 新硬盘初始化
enum { ID_LIST = 100, ID_SYS, ID_SIZE, ID_OK, ID_SKIP, ID_MSG, ID_OPEN, ID_UNMOUNT, ID_REFRESH };
static vector<Disk> g_new; static HWND g_win, g_list, g_sys, g_size, g_msg; static bool g_uefi, g_busy; static int g_result;

static const wchar_t *StateText(DiskState s) { return s == DS_NEW ? L"全新，未初始化" : s == DS_EMPTY ? L"空盘，没有分区" : s == DS_RAWDATA ? L"没有分区表，但有残留数据" : s == DS_EMPTYDATA ? L"没有分区，但有残留数据" : L""; }
static bool Blank(const Disk &d) { return d.state == DS_NEW || d.state == DS_EMPTY; }

static vector<Disk> Candidates() {
    vector<Disk> r; wstring src; { wchar_t b[64] = L""; DWORD n = sizeof b; if (!RegGetValueW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Control", L"PEBootRamdiskSourceDrive", RRF_RT_REG_SZ, 0, b, &n)) src = b; }
    int boot = src.empty() ? -1 : DiskOfVolume(towupper(src[0]));
    for (auto &d : ListDisks(true)) {
        const wchar_t *why = d.state == DS_USED ? (d.whole.empty() ? L"已有分区" : L"整盘已被使用") : d.number == boot ? L"启动盘" : d.removable || d.bus == BusTypeUsb || d.bus == BusType1394 || d.bus == BusTypeSd ? L"可移动磁盘" : d.readonly ? L"只读" : d.size < (8ull << 30) ? L"小于 8 GB" : nullptr;
        Log(L"磁盘 %d %ls %ls 总线 %d：%ls%ls", d.number, d.model.c_str(), SizeText(d.size).c_str(), d.bus, why ? why : StateText(d.state), why ? L"，跳过" : L""); if (!why) r.push_back(d);
    }
    return r;
}

static DWORD RunHidden(const wstring &cmd, const wchar_t *log) {
    SECURITY_ATTRIBUTES sa = { sizeof sa, 0, TRUE }; HANDLE f = CreateFileW(log, FILE_APPEND_DATA, FILE_SHARE_READ, &sa, OPEN_ALWAYS, 0, 0); STARTUPINFOW si = { sizeof si }; si.dwFlags = STARTF_USESTDHANDLES; si.hStdOutput = si.hStdError = f;
    PROCESS_INFORMATION pi; wstring c = cmd; c.push_back(0); DWORD rc = (DWORD)-1; if (CreateProcessW(0, &c[0], 0, 0, TRUE, CREATE_NO_WINDOW, 0, 0, &si, &pi)) { WaitForSingleObject(pi.hProcess, INFINITE); GetExitCodeProcess(pi.hProcess, &rc); CloseHandle(pi.hProcess); CloseHandle(pi.hThread); } CloseHandle(f); return rc;
}

struct Plan { vector<int> disks; int sys = -1; int sizeGB = 0; };            // disks、sys 都是 g_new 的下标
static bool VolumeReady(wchar_t l) { wchar_t r[] = L"?:\\", fs[32] = L""; r[0] = l; return GetVolumeInformationW(r, 0, 0, 0, 0, 0, fs, 32) && fs[0]; }

static wstring Execute(const Plan &p) {                                        // 返回空表示成功，否则是错误说明
    for (int i : p.disks) {                                                     // 动手前重新核对一遍，防止磁盘号变化
        Disk d; const Disk &o = g_new[i]; if (!ReadDiskInfo(o.number, d, true) || d.size != o.size || d.serial != o.serial || d.model != o.model || d.state != o.state) return L"磁盘 " + std::to_wstring(o.number) + L" 的状态发生了变化，已停止，没有写入任何内容。请重新检测。";
    }
    wchar_t sysL = 0, winL = 0;
    for (int i : p.disks) {
        const Disk &d = g_new[i]; wstring s = L"select disk " + std::to_wstring(d.number) + L"\r\nclean\r\n"; vector<wchar_t> made; auto letter = [&](const wchar_t *pref) { wchar_t c = 0; for (; *pref; pref++) { if (GetLogicalDrives() >> (*pref - L'A') & 1) continue; bool used = false; for (wchar_t m : made) used |= m == *pref; if (!used) { c = *pref; break; } } made.push_back(c); return c; };
        auto ntfs = [&](const wstring &label, wchar_t l) { s += L"format quick fs=ntfs label=" + label + L"\r\nassign letter=" + wstring(1, l) + L"\r\n"; };
        if (i == p.sys) {
            wstring sz = p.sizeGB ? L" size=" + std::to_wstring((u64)p.sizeGB * 1024) : L"";
            if (g_uefi) { sysL = letter(L"SRQPONML"); s += L"convert gpt\r\ncreate partition efi size=300\r\nformat quick fs=fat32 label=EFI\r\nassign letter=" + wstring(1, sysL) + L"\r\ncreate partition msr size=16\r\n"; }
            else s += L"convert mbr\r\n";
            s += L"create partition primary" + sz + L"\r\n"; winL = letter(L"CWVUTFGHIJK"); ntfs(L"Windows", winL); if (!g_uefi) { s += L"active\r\n"; sysL = winL; }
            if (p.sizeGB) { s += L"create partition primary\r\n"; ntfs(L"Data", letter(L"EFGHIJKLMN")); }
        } else { s += L"convert gpt\r\ncreate partition primary\r\n"; ntfs(L"Data", letter(L"EFGHIJKLMN")); }
        const wchar_t *f = L"X:\\JYPE\\diskpart.txt"; HANDLE h = CreateFileW(f, GENERIC_WRITE, 0, 0, CREATE_ALWAYS, 0, 0); std::string a(s.begin(), s.end()); DWORD w; WriteFile(h, a.data(), (DWORD)a.size(), &w, 0); CloseHandle(h);
        Log(L"初始化磁盘 %d（%ls %ls）%ls", d.number, d.model.c_str(), SizeText(d.size).c_str(), i == p.sys ? (g_uefi ? L"系统盘 GPT" : L"系统盘 MBR") : L"数据盘"); DWORD rc = RunHidden(wstring(L"diskpart.exe /s ") + f, L"X:\\JYPE\\diskpart.log");
        bool ok = !rc; for (wchar_t m : made) { for (int t = 0; ok && t < 20 && !VolumeReady(m); t++) Sleep(250); ok = ok && VolumeReady(m); }
        if (!ok) { Log(L"diskpart 返回 0x%lX", rc); return L"磁盘 " + std::to_wstring(d.number) + L" 初始化没有完成，请用 DiskGenius 检查。\n\n详细记录：X:\\JYPE\\diskpart.log"; }
    }
    if (winL) { RegSet(REG, L"WinPart", wstring(1, winL)); RegSet(REG, L"SysPart", wstring(1, sysL)); Log(L"初始化完成：引导分区 %lc:，系统分区 %lc:", sysL, winL); }
    return L"";
}

static void RefreshSys() {                                                     // 可选的系统盘 = 已勾选的磁盘
    int keep = (int)SendMessageW(g_sys, CB_GETCURSEL, 0, 0), kv = keep >= 0 ? (int)SendMessageW(g_sys, CB_GETITEMDATA, keep, 0) : -2, sel = 0; SendMessageW(g_sys, CB_RESETCONTENT, 0, 0); int n = 0;
    for (size_t i = 0; i < g_new.size(); i++) if (ListView_GetCheckState(g_list, i)) { wstring t = L"磁盘 " + std::to_wstring(g_new[i].number) + L"（" + SizeText(g_new[i].size) + L"）"; int k = (int)SendMessageW(g_sys, CB_ADDSTRING, 0, (LPARAM)t.c_str()); SendMessageW(g_sys, CB_SETITEMDATA, k, i); if ((int)i == kv) sel = k; n++; }
    if (n) { int k = (int)SendMessageW(g_sys, CB_ADDSTRING, 0, (LPARAM)L"不装系统，只当数据盘"); SendMessageW(g_sys, CB_SETITEMDATA, k, (LPARAM)-1); if (kv == -1) sel = k; SendMessageW(g_sys, CB_SETCURSEL, sel, 0); }
    int s = n ? (int)SendMessageW(g_sys, CB_GETITEMDATA, sel, 0) : -1; LRESULT o = SendMessageW(g_size, CB_GETCURSEL, 0, 0); LRESULT ov = o >= 0 ? SendMessageW(g_size, CB_GETITEMDATA, o, 0) : 0; SendMessageW(g_size, CB_RESETCONTENT, 0, 0);
    if (s >= 0) { SendMessageW(g_size, CB_ADDSTRING, 0, (LPARAM)L"全部空间"); int pick = 0; for (int gb : { 80, 120, 200, 300, 500, 1000 }) if ((u64)(gb + 20) << 30 < g_new[s].size) { wstring t = std::to_wstring(gb) + L" GB，其余作数据分区"; int k = (int)SendMessageW(g_size, CB_ADDSTRING, 0, (LPARAM)t.c_str()); SendMessageW(g_size, CB_SETITEMDATA, k, gb); if (gb == ov) pick = k; } SendMessageW(g_size, CB_SETCURSEL, pick, 0); }
    EnableWindow(g_size, s >= 0); EnableWindow(g_sys, n > 0); EnableWindow(GetDlgItem(g_win, ID_OK), n > 0);
    SetWindowTextW(g_msg, !n ? L"勾选要初始化的硬盘。" : s < 0 ? L"每块硬盘建立一个 NTFS 数据分区。" : g_uefi ? L"将建立：EFI 引导分区 300 MB、保留分区 16 MB、系统分区（GPT）。" : L"将建立：活动主分区（MBR，传统 BIOS 启动）。");
}

static DWORD WINAPI Work(void *a) { Plan *p = (Plan *)a; wstring *e = new wstring(Execute(*p)); delete p; PostMessageW(g_win, WM_APP, 0, (LPARAM)e); return 0; }
static LRESULT CALLBACK InitProc(HWND w, UINT m, WPARAM wp, LPARAM lp) {
    if (m == WM_NOTIFY && ((NMHDR *)lp)->idFrom == ID_LIST && ((NMHDR *)lp)->code == LVN_ITEMCHANGED && IsWindowVisible(w)) {
        auto v = (NMLISTVIEW *)lp; if ((v->uNewState ^ v->uOldState) & LVIS_STATEIMAGEMASK && (size_t)v->iItem < g_new.size()) {
            static bool inside; if (!inside && (v->uNewState & LVIS_STATEIMAGEMASK) == INDEXTOSTATEIMAGEMASK(2) && !Blank(g_new[v->iItem])) {
                inside = true; wstring t = L"磁盘 " + std::to_wstring(g_new[v->iItem].number) + L"（" + g_new[v->iItem].model + L"）没有分区，但上面还有数据，可能是分区表丢失或误删了分区。\n\n初始化之后这些数据就很难恢复了。确定要初始化这块硬盘吗？\n\n想找回数据请选“否”，然后用 DiskGenius 的“搜索分区”。";
                if (MessageBoxW(w, t.c_str(), L"这块硬盘上有数据", MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2) != IDYES) ListView_SetCheckState(g_list, v->iItem, FALSE); inside = false;
            }
            RefreshSys();
        }
        return 0;
    }
    if (m == WM_COMMAND && !g_busy) {
        int id = LOWORD(wp); if (id == ID_SYS && HIWORD(wp) == CBN_SELCHANGE) RefreshSys();
        if (id == ID_SKIP || id == IDCANCEL) { Log(L"跳过硬盘初始化"); DestroyWindow(w); }
        if (id == ID_OK) {
            Plan *p = new Plan; for (size_t i = 0; i < g_new.size(); i++) if (ListView_GetCheckState(g_list, i)) p->disks.push_back((int)i);
            p->sys = (int)SendMessageW(g_sys, CB_GETITEMDATA, SendMessageW(g_sys, CB_GETCURSEL, 0, 0), 0); if (p->sys >= 0) p->sizeGB = (int)SendMessageW(g_size, CB_GETITEMDATA, SendMessageW(g_size, CB_GETCURSEL, 0, 0), 0);
            g_busy = true; for (int c : { ID_LIST, ID_SYS, ID_SIZE, ID_OK, ID_SKIP }) EnableWindow(GetDlgItem(w, c), FALSE); SetWindowTextW(g_msg, L"正在分区和格式化，请稍候…"); CloseHandle(CreateThread(0, 0, Work, p, 0, 0));
        }
    }
    if (m == WM_APP) { wstring *e = (wstring *)lp; g_busy = false; if (!e->empty()) { Log(L"%ls", e->c_str()); MessageBoxW(w, e->c_str(), L"初始化硬盘", MB_ICONERROR); } else g_result = 1; delete e; DestroyWindow(w); return 0; }
    if (m == WM_CTLCOLORSTATIC) { SetBkMode((HDC)wp, TRANSPARENT); return (LRESULT)GetSysColorBrush(COLOR_WINDOW); }
    if (m == WM_CLOSE) { if (!g_busy) DestroyWindow(w); return 0; }
    if (m == WM_DESTROY) { PostQuitMessage(0); return 0; }
    return DefWindowProcW(w, m, wp, lp);
}

static int InitDialog(bool quiet) {                                            // 返回 1 = 已初始化
    g_new = Candidates(); FIRMWARE_TYPE ft = FirmwareTypeUnknown; GetFirmwareType(&ft); g_uefi = ft != FirmwareTypeBios;
    if (g_new.empty()) { if (!quiet) MessageBoxW(0, L"没有发现需要初始化的硬盘。\n\n这里只处理没有分区的内置硬盘。已有分区的硬盘和 U 盘请用 DiskGenius。", L"初始化新硬盘", MB_ICONINFORMATION); return 0; }
    g_win = MakeWindow(L"JYInit", L"发现没有分区的硬盘", InitProc, 620, 330);
    Ctl(g_win, L"STATIC", L"下面的硬盘还没有分区，需要初始化后才能安装系统或存放文件。要现在自动初始化吗？", 0, 16, 14, 590, 20, -1);
    g_list = MakeList(g_win, 16, 42, 588, 140, ID_LIST, LVS_EX_CHECKBOXES, { { L"磁盘", 70 }, { L"型号", 250 }, { L"容量", 80 }, { L"状态", 180 } });
    Ctl(g_win, L"STATIC", L"系统装到：", 0, 16, 198, 70, 20, -1); g_sys = Ctl(g_win, L"COMBOBOX", L"", CBS_DROPDOWNLIST | WS_TABSTOP | WS_VSCROLL, 86, 194, 190, 200, ID_SYS);
    Ctl(g_win, L"STATIC", L"系统分区：", 0, 300, 198, 70, 20, -1); g_size = Ctl(g_win, L"COMBOBOX", L"", CBS_DROPDOWNLIST | WS_TABSTOP | WS_VSCROLL, 370, 194, 234, 220, ID_SIZE);
    g_msg = Ctl(g_win, L"STATIC", L"", 0, 16, 232, 588, 38, ID_MSG);
    Ctl(g_win, L"BUTTON", L"初始化", BS_DEFPUSHBUTTON | WS_TABSTOP, 404, 284, 96, 30, ID_OK); Ctl(g_win, L"BUTTON", L"跳过", WS_TABSTOP, 508, 284, 96, 30, ID_SKIP);
    for (size_t i = 0; i < g_new.size(); i++) { auto &d = g_new[i]; SetCell(g_list, (int)i, 0, L"磁盘 " + std::to_wstring(d.number)); SetCell(g_list, (int)i, 1, d.model); SetCell(g_list, (int)i, 2, SizeText(d.size)); SetCell(g_list, (int)i, 3, StateText(d.state)); ListView_SetCheckState(g_list, i, Blank(d)); }
    RefreshSys(); ShowWindow(g_win, SW_SHOW); SetForegroundWindow(g_win); SetFocus(GetDlgItem(g_win, ID_OK)); Pump(g_win); return g_result;
}

// ================================================================ 挂载 Linux / macOS 分区
struct Row { int disk; Part p; wstring model; }; static vector<Row> g_rows;
static wstring MountedAt(const Row &r) {                                       // 盘符，或以 ! 开头的错误，或空
    if (r.p.fs == L"btrfs") { wchar_t v[] = L"?:\\", fs[32], lb[260]; for (v[0] = L'C'; v[0] <= L'Z'; v[0]++) if (GetVolumeInformationW(v, lb, 260, 0, 0, 0, fs, 32) && !_wcsicmp(fs, L"btrfs") && (r.p.label.empty() || r.p.label == lb)) return wstring(1, v[0]); return L""; }
    wstring s = RegGet(REGM, std::to_wstring(r.disk) + L"." + std::to_wstring(r.p.number)); if (s.empty() || s[0] == L'!') return s;
    size_t b = s.find(L'|'); HANDLE h = OpenProcess(SYNCHRONIZE, FALSE, _wtoi(s.c_str() + b + 1)); bool live = h && WaitForSingleObject(h, 0) == WAIT_TIMEOUT; if (h) CloseHandle(h); return live ? s.substr(0, 1) : L"";
}
static void FillRows() {
    g_rows.clear(); for (auto &d : ListDisks(false)) for (auto &p : d.part) if (!p.fs.empty()) g_rows.push_back({ d.number, p, d.model });
}
static void ShowRows() {
    int sel = ListView_GetNextItem(g_list, -1, LVNI_SELECTED); SendMessageW(g_list, LVM_DELETEALLITEMS, 0, 0);
    for (size_t i = 0; i < g_rows.size(); i++) {
        auto &r = g_rows[i]; wstring m = MountedAt(r); SetCell(g_list, (int)i, 0, L"磁盘 " + std::to_wstring(r.disk) + (r.p.number ? L" 分区 " + std::to_wstring(r.p.number) : L" 整盘")); SetCell(g_list, (int)i, 1, r.p.fs); SetCell(g_list, (int)i, 2, r.p.label); SetCell(g_list, (int)i, 3, SizeText(r.p.size));
        SetCell(g_list, (int)i, 4, !m.empty() && m[0] != L'!' ? L"已挂载到 " + m + L":" : !m.empty() ? m.substr(1) : !r.p.note.empty() ? r.p.note : IsMountable(r.p.fs) ? L"未挂载" : L"不支持");
    }
    if (g_rows.size()) ListView_SetItemState(g_list, sel >= 0 && sel < (int)g_rows.size() ? sel : 0, LVIS_SELECTED | LVIS_FOCUSED, LVIS_SELECTED | LVIS_FOCUSED);
}

static wstring StartBtrfs() {                                                  // WinBtrfs 内核驱动，强制只读
    SC_HANDLE m = OpenSCManagerW(0, 0, SC_MANAGER_ALL_ACCESS); SC_HANDLE s = CreateServiceW(m, L"btrfs", L"WinBtrfs", SERVICE_ALL_ACCESS, SERVICE_FILE_SYSTEM_DRIVER, SERVICE_DEMAND_START, SERVICE_ERROR_NORMAL, (wstring(TOOLS) + L"\\btrfs.sys").c_str(), 0, 0, 0, 0, 0);
    if (!s) s = OpenServiceW(m, L"btrfs", SERVICE_ALL_ACCESS); DWORD ro = 1; RegSetKeyValueW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Services\\btrfs", L"Readonly", REG_DWORD, &ro, 4);
    RegSetKeyValueW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Services\\btrfs", L"NoPNP", REG_DWORD, &ro, 4);      // 直接创建卷；默认方式要装一个没有微软签名的 INF
    DWORD e = !s ? GetLastError() : StartServiceW(s, 0, 0) ? 0 : GetLastError(); if (s) CloseServiceHandle(s); CloseServiceHandle(m); Log(L"启动 WinBtrfs（只读）返回 %lu", e); if (e == ERROR_SERVICE_ALREADY_RUNNING) e = 0;
    return e ? L"Btrfs 驱动加载失败（" + std::to_wstring(e) + L"）" : L"";
}
// 驱动会自动拿走第一个空闲盘符，通常是 C:，换到后面去，把 C: 留给 Windows
static void MoveFromC(wstring &letter) {
    if (letter != L"C") return; wchar_t v[64], to[] = L"?:\\"; to[0] = FreeLetter(L"LKJIHGFENOPQRTUVWYZM"); if (!to[0] || !GetVolumeNameForVolumeMountPointW(L"C:\\", v, 64)) { Log(L"Btrfs 盘符保持 C:（%lu）", GetLastError()); return; }
    if (!DeleteVolumeMountPointW(L"C:\\")) { Log(L"移动 Btrfs 盘符失败 %lu", GetLastError()); return; }
    if (SetVolumeMountPointW(to, v)) letter = wstring(1, to[0]); else { Log(L"移动 Btrfs 盘符失败 %lu，恢复 C:", GetLastError()); SetVolumeMountPointW(L"C:\\", v); }
}
static wstring Mount(const Row &r, wstring &letter) {
    letter = MountedAt(r); if (!letter.empty() && letter[0] != L'!') return L"";
    if (r.p.fs == L"btrfs") { wstring e = StartBtrfs(); if (!e.empty()) return e; for (int i = 0; i < 40; i++) { letter = MountedAt(r); if (!letter.empty()) { MoveFromC(letter); return L""; } Sleep(250); } return L"驱动已加载，但没有出现盘符。可能是多盘 RAID，缺少成员盘。"; }
    wchar_t l = FreeLetter(r.p.fs == L"HFS+" || r.p.fs == L"APFS" ? L"MNOPQRTUVWYZLKJIHGFE" : L"LKJIHGFENOPQRTUVWYZM"); if (!l) return L"没有空闲盘符"; wstring key = std::to_wstring(r.disk) + L"." + std::to_wstring(r.p.number); RegDeleteKeyValueW(HKEY_LOCAL_MACHINE, REGM, key.c_str());
    wstring c = L"\"" + SelfPath() + L"\" /serve " + std::to_wstring(r.disk) + L" " + std::to_wstring(r.p.number) + L" " + wstring(1, l); c.push_back(0); STARTUPINFOW si = { sizeof si }; PROCESS_INFORMATION pi;
    if (!CreateProcessW(0, &c[0], 0, 0, FALSE, CREATE_NO_WINDOW, 0, 0, &si, &pi)) return L"启动失败"; wstring e;
    for (;;) { DWORD w = WaitForSingleObject(pi.hProcess, 200); letter = MountedAt(r); if (!letter.empty() && letter[0] != L'!') break; if (w == WAIT_OBJECT_0) { e = letter.empty() ? L"挂载进程意外退出" : letter.substr(1); break; } MSG m; while (PeekMessageW(&m, 0, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); } }
    CloseHandle(pi.hProcess); CloseHandle(pi.hThread); return e;
}
static void OpenFolder(const wstring &l) { wstring a = L"\"" + l + L":\\\""; ShellExecuteW(0, L"open", L"X:\\Tools\\Explorer++\\Explorer++.exe", a.c_str(), 0, SW_SHOWNORMAL); }

static void DoMount(HWND w) {
    int i = ListView_GetNextItem(g_list, -1, LVNI_SELECTED); if (i < 0 || g_busy) return; Row r = g_rows[i];
    if (!IsMountable(r.p.fs)) { MessageBoxW(w, (r.p.fs + L" 分区：" + (r.p.note.empty() ? L"不支持" : r.p.note) + L"。").c_str(), L"挂载", MB_ICONINFORMATION); return; }
    g_busy = true; SetText(g_list, i, 4, L"正在读取目录，大分区要等一会儿…"); SetCursor(LoadCursor(0, IDC_WAIT)); UpdateWindow(g_list); wstring l, e = Mount(r, l); g_busy = false; ShowRows();
    if (e.empty()) OpenFolder(l); else MessageBoxW(w, e.c_str(), L"挂载失败", MB_ICONERROR);
}
static LRESULT CALLBACK MountProc(HWND w, UINT m, WPARAM wp, LPARAM lp) {
    if (m == WM_NOTIFY && ((NMHDR *)lp)->idFrom == ID_LIST && ((NMHDR *)lp)->code == NM_DBLCLK) { DoMount(w); return 0; }
    if (m == WM_COMMAND && !g_busy) {
        int id = LOWORD(wp); if (id == ID_OK) DoMount(w); if (id == ID_REFRESH) { FillRows(); ShowRows(); } if (id == IDCANCEL) DestroyWindow(w);
        if (id == ID_UNMOUNT) {
            int i = ListView_GetNextItem(g_list, -1, LVNI_SELECTED); if (i < 0) return 0; auto &r = g_rows[i];
            if (r.p.fs == L"btrfs") { MessageBoxW(w, L"Btrfs 由内核驱动提供，是只读挂载，直接关机或重启即可，不需要卸载。", L"卸载", MB_ICONINFORMATION); return 0; }
            HANDLE e = OpenEventW(EVENT_MODIFY_STATE, FALSE, EventName(r.disk, r.p.number).c_str()); if (e) { SetEvent(e); CloseHandle(e); Sleep(800); } ShowRows();
        }
    }
    if (m == WM_CTLCOLORSTATIC) { SetBkMode((HDC)wp, TRANSPARENT); return (LRESULT)GetSysColorBrush(COLOR_WINDOW); }
    if (m == WM_CLOSE) { if (!g_busy) DestroyWindow(w); return 0; }
    if (m == WM_DESTROY) { PostQuitMessage(0); return 0; }
    return DefWindowProcW(w, m, wp, lp);
}
static int MountDialog() {
    FillRows(); g_win = MakeWindow(L"JYMount", L"Linux / macOS 分区", MountProc, 660, 330);
    Ctl(g_win, L"STATIC", L"选中分区后点“挂载”，会分配一个只读盘符，不会改动原来的系统。\n要写入或格式化 ext2/3/4 分区，请用 DiskGenius。", 0, 16, 12, 628, 40, -1);
    g_list = MakeList(g_win, 16, 58, 628, 210, ID_LIST, 0, { { L"位置", 110 }, { L"文件系统", 80 }, { L"卷标", 140 }, { L"大小", 80 }, { L"状态", 210 } });
    Ctl(g_win, L"BUTTON", L"刷新", WS_TABSTOP, 16, 284, 80, 30, ID_REFRESH); Ctl(g_win, L"BUTTON", L"挂载并打开", BS_DEFPUSHBUTTON | WS_TABSTOP, 428, 284, 110, 30, ID_OK); Ctl(g_win, L"BUTTON", L"卸载", WS_TABSTOP, 546, 284, 98, 30, ID_UNMOUNT);
    ShowRows(); ShowWindow(g_win, SW_SHOW); SetForegroundWindow(g_win); if (g_rows.empty()) MessageBoxW(g_win, L"没有发现 Linux 或 macOS 分区。", L"Linux / macOS 分区", MB_ICONINFORMATION); Pump(g_win); return 0;
}

// ================================================================ 自检（只读，可在普通 Windows 上运行）
static int SelfList(const wchar_t *out) {
    wstring s; for (auto &d : ListDisks(true)) { s += L"磁盘 " + std::to_wstring(d.number) + L" " + d.model + L" " + SizeText(d.size) + L" bus=" + std::to_wstring(d.bus) + L" style=" + std::to_wstring(d.style) + L" parts=" + std::to_wstring(d.parts) + L" state=" + std::to_wstring(d.state) + L" whole=" + d.whole + L"\r\n"; for (auto &p : d.part) s += L"   #" + std::to_wstring(p.number) + L" " + std::to_wstring(p.off) + L" " + SizeText(p.size) + L" [" + p.fs + L"] " + p.label + L" " + p.note + L"\r\n"; }
    return WriteUtf8(out, s) ? 0 : 1;
}
static int SelfLs(int c, wchar_t **v) {
    if (c < 7) return 1; DWORD t = GetTickCount(); if (!g_fs.open(InsidePE() ? L"X:\\Tools\\7-Zip\\7z.dll" : (SelfPath().substr(0, SelfPath().rfind(L'\\')) + L"\\7z.dll"), v[2], _wcstoui64(v[3], 0, 10), _wcstoui64(v[4], 0, 10), v[5])) { WriteUtf8(v[6], L"错误：" + g_fs.error + L"\r\n"); return 2; }
    wstring s = L"items=" + std::to_wstring(g_fs.nodes.size()) + L" label=" + g_fs.label + L" ms=" + std::to_wstring(GetTickCount() - t) + L"\r\n"; unsigned stream = 0, mem = 0, bad = 0;
    for (size_t i = 1; i < g_fs.nodes.size(); i++) {
        wstring p; for (U32 k = (U32)i; k; k = g_fs.nodes[k].parent) p = L"\\" + g_fs.nodes[k].name + p; auto &n = g_fs.nodes[i]; if (g_fs.find(p.c_str()) != i) { bad++; s += L"查找失败 " + p + L"\r\n"; }
        s += (n.dir ? L"D " : n.isText ? L"L " : L"F ") + std::to_wstring(n.size) + L" " + p; if (!n.dir) { SevenFs::File f; if (!g_fs.openFile((U32)i, f)) { bad++; s += L"  <打不开>"; } else if (!n.isText) { f.useMem ? mem++ : stream++; if (f.useMem && f.mem.size() != n.size) s += L"  <大小不符 " + std::to_wstring(f.mem.size()) + L">"; } } s += L"\r\n";
    }
    s += L"stream=" + std::to_wstring(stream) + L" mem=" + std::to_wstring(mem) + L" bad=" + std::to_wstring(bad) + L"\r\n"; WriteUtf8(v[6], s);
    if (c == 8) {                                                                    // 导出所有文件：核对内容用
        for (size_t i = 1; i < g_fs.nodes.size(); i++) { auto &n = g_fs.nodes[i]; if (n.dir || n.isText) continue; wstring p; for (U32 k = (U32)i; k; k = g_fs.nodes[k].parent) p = L"\\" + g_fs.nodes[k].name + p; p = L"\\\\?\\" + wstring(v[7]) + p; for (size_t q = wcslen(v[7]) + 5; (q = p.find(L'\\', q)) != wstring::npos; q++) CreateDirectoryW(p.substr(0, q).c_str(), 0);
            SevenFs::File f; if (!g_fs.openFile((U32)i, f)) return 3; HANDLE h = CreateFileW(p.c_str(), GENERIC_WRITE, 0, 0, CREATE_ALWAYS, 0, 0); if (h == INVALID_HANDLE_VALUE) return 5; vector<BYTE> b(1 << 20); for (u64 o = 0; o < n.size;) { U32 m; DWORD w; if (!g_fs.readFile(f, o, b.data(), (U32)b.size(), &m)) return 6; if (!m) break; WriteFile(h, b.data(), m, &w, 0); o += m; } CloseHandle(h); }
        return bad ? 4 : 0;
    }
    if (c >= 9) { U32 id = g_fs.find(v[7]); SevenFs::File f; if (id == ~0u || !g_fs.openFile(id, f)) return 3; HANDLE h = CreateFileW(v[8], GENERIC_WRITE, 0, 0, CREATE_ALWAYS, 0, 0); vector<BYTE> b(1 << 20); for (u64 o = 0;;) { U32 n; DWORD w; if (!g_fs.readFile(f, o, b.data(), (U32)b.size(), &n) || !n) break; WriteFile(h, b.data(), n, &w, 0); o += n; } CloseHandle(h); }
    return bad ? 4 : 0;
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, LPWSTR, int) {
    if (HasArg(L"--list") && __argc == 3) return SelfList(__wargv[2]);
    if (HasArg(L"--ls")) return SelfLs(__argc, __wargv);
    if (!InsidePE()) return 2;
    if (HasArg(L"/scan")) { int n = 0; for (auto &d : ListDisks(false)) for (auto &p : d.part) { if (!p.fs.empty()) Log(L"磁盘 %d 分区 %d：%ls %ls %ls %ls", d.number, p.number, p.fs.c_str(), SizeText(p.size).c_str(), p.label.c_str(), p.note.c_str()); n += IsMountable(p.fs); } return n; }
    if (HasArg(L"/serve") && __argc == 5) return Serve(_wtoi(__wargv[2]), _wtoi(__wargv[3]), towupper(__wargv[4][0]));
    if (HasArg(L"/check")) return InitDialog(true);
    if (HasArg(L"/init")) return InitDialog(false);
    if (HasArg(L"/mount")) return MountDialog();
    if (HasArg(L"/mountall")) { FillRows(); int bad = 0; for (auto &r : g_rows) if (IsMountable(r.p.fs)) { wstring l, e = Mount(r, l); Log(L"/mountall 磁盘 %d 分区 %d %ls -> %ls%ls", r.disk, r.p.number, r.p.fs.c_str(), l.c_str(), e.c_str()); bad += !e.empty(); } return bad; }
    return 3;
}
