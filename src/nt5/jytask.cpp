// JYPE 2003 的 tasklist / taskkill：系统自带的这两个程序通过 WMI 取进程信息，PE 里没有 WMI，
// 一运行就报“远程系统必须运行 Windows 2000 或更高版本”。这里用 NtQuerySystemInformation 重写常用的部分。
// 同一份源码编译两次，按程序文件名决定当 tasklist 还是 taskkill。编译规则见 nt5rt.cpp。
//
//   tasklist [/fi "imagename eq 名称"] [/fi "pid eq 编号"] [/fo csv] [/nh]
//   taskkill {/pid 编号 | /im 名称}... [/f] [/t]     名称可用 * 结尾通配；不加 /f 时先请窗口自己关闭
#include <windows.h>

extern "C" LONG NTAPI NtQuerySystemInformation(int cls, void *buf, ULONG len, ULONG *ret);

// SYSTEM_PROCESS_INFORMATION（NT5 x86）里用到的字段
struct Proc { const wchar_t *name; DWORD pid, parent, session; SIZE_T ws; };
static Proc procs[2048]; static int nprocs;
static wchar_t names[2048][64];

static void out(const wchar_t *s) {                                          // 控制台直接写 Unicode；重定向（如 | find）时按 OEM 代码页输出
    HANDLE h = GetStdHandle(STD_OUTPUT_HANDLE); DWORD n;
    if (WriteConsoleW(h, s, lstrlenW(s), &n, 0)) return;
    char buf[2048]; int len = WideCharToMultiByte(CP_OEMCP, 0, s, -1, buf, sizeof buf, 0, 0);
    if (len > 1) WriteFile(h, buf, len - 1, &n, 0);
}
static void outf(const wchar_t *fmt, ...) {
    wchar_t buf[1024]; va_list a; va_start(a, fmt); wvsprintfW(buf, fmt, a); va_end(a); out(buf);
}

static bool snapshot() {
    static BYTE *buf; ULONG size = 256 * 1024, ret;
    for (;;) {
        if (buf) VirtualFree(buf, 0, MEM_RELEASE);
        buf = (BYTE *)VirtualAlloc(0, size, MEM_COMMIT, PAGE_READWRITE);
        if (!buf) return false;
        LONG st = NtQuerySystemInformation(5, buf, size, &ret);               // 5 = SystemProcessInformation
        if (st == (LONG)0xC0000004) { size *= 2; continue; }                  // 缓冲区不够
        if (st < 0) return false;
        break;
    }
    nprocs = 0;
    for (BYTE *p = buf; nprocs < 2048; ) {
        Proc &x = procs[nprocs];
        USHORT len = *(USHORT *)(p + 0x38); const wchar_t *s = *(const wchar_t **)(p + 0x3C);
        x.pid = *(DWORD *)(p + 0x44); x.parent = *(DWORD *)(p + 0x48); x.session = *(DWORD *)(p + 0x50); x.ws = *(SIZE_T *)(p + 0x68);
        if (s && len) { lstrcpynW(names[nprocs], s, len / 2 + 1 < 64 ? len / 2 + 1 : 64); }
        else lstrcpyW(names[nprocs], x.pid ? L"System" : L"System Idle Process");
        x.name = names[nprocs]; nprocs++;
        DWORD next = *(DWORD *)p; if (!next) break; p += next;
    }
    return true;
}

static bool name_match(const wchar_t *name, const wchar_t *pat) {            // 不分大小写，* 只支持放在末尾
    int n = lstrlenW(pat);
    if (n && pat[n - 1] == L'*') return CompareStringW(LOCALE_INVARIANT, NORM_IGNORECASE, name, lstrlenW(name) < n - 1 ? lstrlenW(name) : n - 1, pat, n - 1) == CSTR_EQUAL;
    return !lstrcmpiW(name, pat);
}

static void thousands(SIZE_T kb, wchar_t *o) {                                // 12345 → 12,345
    wchar_t t[32]; wsprintfW(t, L"%lu", (DWORD)kb); int n = lstrlenW(t), j = 0;
    for (int i = 0; i < n; i++) { if (i && (n - i) % 3 == 0) o[j++] = L','; o[j++] = t[i]; }
    o[j] = 0;
}

static int tasklist(int argc, wchar_t **argv) {
    const wchar_t *fname = 0; DWORD fpid = 0; bool csv = false, nh = false, havepid = false;
    for (int i = 1; i < argc; i++) {
        if (!lstrcmpiW(argv[i], L"/fo") && i + 1 < argc) csv = !lstrcmpiW(argv[++i], L"csv");
        else if (!lstrcmpiW(argv[i], L"/nh")) nh = true;
        else if (!lstrcmpiW(argv[i], L"/fi") && i + 1 < argc) {
            wchar_t *f = argv[++i], key[32] = L"", *v;                             // 只认 “imagename eq x” 和 “pid eq n”
            int k = 0; while (*f == L' ') f++;
            while (*f && *f != L' ' && k < 31) key[k++] = *f++;
            key[k] = 0; while (*f == L' ') f++;
            if (CompareStringW(LOCALE_INVARIANT, NORM_IGNORECASE, f, 3, L"eq ", 3) != CSTR_EQUAL) { out(L"错误: 筛选器只支持 eq。\r\n"); return 1; }
            v = f + 3; while (*v == L' ') v++;
            if (!lstrcmpiW(key, L"imagename")) fname = v;
            else if (!lstrcmpiW(key, L"pid")) { fpid = (DWORD)_wtoi(v); havepid = true; }
            else { out(L"错误: 筛选器只支持 IMAGENAME 和 PID。\r\n"); return 1; }
        } else if (!lstrcmpW(argv[i], L"/?")) { out(L"tasklist [/fi \"imagename eq 名称\"] [/fi \"pid eq 编号\"] [/fo csv] [/nh]\r\n"); return 0; }
        else { outf(L"错误: 不支持的参数 %s。用 /? 查看用法。\r\n", argv[i]); return 1; }
    }
    if (!snapshot()) { out(L"错误: 取不到进程列表。\r\n"); return 1; }
    if (!nh) out(csv ? L"\"映像名称\",\"PID\",\"会话#\",\"内存使用\"\r\n"
                     : L"\r\n映像名称                       PID 会话#     内存使用\r\n========================= ====== ===== ============\r\n");
    int shown = 0;
    for (int i = 0; i < nprocs; i++) {
        Proc &p = procs[i];
        if (fname && !name_match(p.name, fname)) continue;
        if (havepid && p.pid != fpid) continue;
        wchar_t mem[32]; thousands(p.ws / 1024, mem);
        if (csv) outf(L"\"%s\",\"%lu\",\"%lu\",\"%s K\"\r\n", p.name, p.pid, p.session, mem);
        else {
            wchar_t nm[26]; lstrcpynW(nm, p.name, 26);
            outf(L"%-25s %6lu %5lu %10s K\r\n", nm, p.pid, p.session, mem);
        }
        shown++;
    }
    if (!shown) out(L"信息: 没有运行的任务匹配指定标准。\r\n");
    return 0;
}

static int windows_closed;
static BOOL CALLBACK close_wnd2(HWND w, LPARAM pid) {
    DWORD p; GetWindowThreadProcessId(w, &p);
    if (p == (DWORD)pid && IsWindowVisible(w)) { PostMessageW(w, WM_CLOSE, 0, 0); windows_closed++; }
    return TRUE;
}

static bool kill_one(const Proc &p, bool force) {
    if (p.pid == 0 || p.pid == 4 || p.pid == GetCurrentProcessId()) { outf(L"错误: 无法终止 PID 为 %lu 的进程 \"%s\"。\r\n", p.pid, p.name); return false; }
    if (!force) {
        windows_closed = 0; EnumWindows(close_wnd2, p.pid);
        if (windows_closed) { outf(L"成功: 已给 PID 为 %lu 的进程 \"%s\" 发送关闭请求。\r\n", p.pid, p.name); return true; }
        outf(L"错误: PID 为 %lu 的进程 \"%s\" 没有窗口，要用 /f 强制终止。\r\n", p.pid, p.name); return false;
    }
    HANDLE h = OpenProcess(PROCESS_TERMINATE, FALSE, p.pid);
    if (!h || !TerminateProcess(h, 1)) {
        outf(L"错误: 无法终止 PID 为 %lu 的进程 \"%s\"（错误 %lu）。\r\n", p.pid, p.name, GetLastError());
        if (h) CloseHandle(h);
        return false;
    }
    CloseHandle(h);
    outf(L"成功: 已终止 PID 为 %lu 的进程 \"%s\"。\r\n", p.pid, p.name);
    return true;
}

static bool chosen[2048];
static void mark_tree(int i) {                                               // /t：连同所有子进程
    chosen[i] = true;
    for (int j = 0; j < nprocs; j++)
        if (!chosen[j] && procs[j].parent == procs[i].pid && procs[j].pid != procs[i].pid) mark_tree(j);
}

static int taskkill(int argc, wchar_t **argv) {
    bool force = false, tree = false, any = false;
    for (int i = 1; i < argc; i++) {
        if (!lstrcmpiW(argv[i], L"/f")) force = true;
        else if (!lstrcmpiW(argv[i], L"/t")) tree = true;
    }
    if (!snapshot()) { out(L"错误: 取不到进程列表。\r\n"); return 1; }
    int rc = 0;
    for (int i = 1; i < argc; i++) {
        bool pid = !lstrcmpiW(argv[i], L"/pid"), im = !lstrcmpiW(argv[i], L"/im");
        if (!lstrcmpiW(argv[i], L"/f") || !lstrcmpiW(argv[i], L"/t")) continue;
        if (!lstrcmpW(argv[i], L"/?")) { out(L"taskkill {/pid 编号 | /im 名称}... [/f] [/t]\r\n名称可用 * 结尾通配；不加 /f 时先请窗口自己关闭。\r\n"); return 0; }
        if ((!pid && !im) || i + 1 >= argc) { outf(L"错误: 不支持的参数 %s。用 /? 查看用法。\r\n", argv[i]); return 1; }
        const wchar_t *v = argv[++i]; bool found = false;
        for (int j = 0; j < nprocs; j++)
            if (pid ? procs[j].pid == (DWORD)_wtoi(v) : name_match(procs[j].name, v)) { found = true; tree ? mark_tree(j) : (void)(chosen[j] = true); }
        if (!found) { outf(L"错误: 没有找到进程 \"%s\"。\r\n", v); rc = 128; }
        any = true;
    }
    if (!any) { out(L"错误: 要用 /pid 或 /im 指定进程。用 /? 查看用法。\r\n"); return 1; }
    if (force) {                                                              // 先杀子进程，免得父进程又把它们拉起来
        for (int pass = 0; pass < 2; pass++)
            for (int j = nprocs - 1; j >= 0; j--) if (chosen[j]) {
                bool leaf = true;
                for (int k = 0; k < nprocs; k++) if (chosen[k] && k != j && procs[k].parent == procs[j].pid) { leaf = false; break; }
                if (pass == 0 && !leaf) continue;
                if (!kill_one(procs[j], true)) rc = 1;
                chosen[j] = false;
            }
    } else
        for (int j = 0; j < nprocs; j++) if (chosen[j] && !kill_one(procs[j], false)) rc = 1;
    return rc;
}

int wmain(int argc, wchar_t **argv) {
    wchar_t self[MAX_PATH]; GetModuleFileNameW(0, self, MAX_PATH);
    wchar_t *base = self; for (wchar_t *p = self; *p; p++) if (*p == L'\\') base = p + 1;
    return CompareStringW(LOCALE_INVARIANT, NORM_IGNORECASE, base, 8, L"taskkill", 8) == CSTR_EQUAL ? taskkill(argc, argv) : tasklist(argc, argv);
}
