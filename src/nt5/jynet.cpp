// JYPE 2003 网络配置：开机时由 jypeinit 在后台运行，也可以手动运行（加 /v 显示过程）。
//   1. 给还没装驱动的网卡按 %SystemRoot%\INF 里的 INF 安装驱动（不复制文件：驱动早已在光盘上，光盘也写不了）
//   2. 用网络配置接口 INetCfg 装 TCP/IP、NetBIOS 接口、Microsoft 网络客户端和文件共享服务，绑定到网卡
// 正常系统里这些由图形安装阶段完成，PE 没经过那一步。编译规则见 nt5rt.cpp。
#include <initguid.h>
#include <windows.h>
#include <setupapi.h>
#include <cfgmgr32.h>
#include <devguid.h>
#include <netcfgx.h>
#include <ntsecapi.h>
#include <stdio.h>
#include <locale.h>

static bool verbose;
static const wchar_t *trace_id;                                              // /trace:组件ID
static void log(const wchar_t *fmt, ...) {
    if (!verbose) return;
    va_list a; va_start(a, fmt); vwprintf(fmt, a); va_end(a);
}

// ---------------------------------------------------------------- /trace：排查用
// 在本进程内挂钩几个 API（INetCfg 和 setupapi 都在本进程里运行），凡是“找不到”类的失败都打印出来。
// 2003 的系统函数开头是 5 字节热补丁序言 8B FF 55 8B EC，直接改成 JMP，跳板执行这 5 字节后跳回
static bool tracing;
static void *hook(const char *dll, const char *name, void *repl) {
    BYTE *f = (BYTE *)GetProcAddress(GetModuleHandleA(dll), name);
    static const BYTE pro[5] = {0x8B, 0xFF, 0x55, 0x8B, 0xEC};
    if (!f || (memcmp(f, pro, 5) && f[0] != 0xB8)) { wprintf(L"  无法挂钩 %hs\n", name); return 0; }   // B8 = ntdll 系统调用存根的 mov eax, 编号
    BYTE *tr = (BYTE *)VirtualAlloc(0, 16, MEM_COMMIT, PAGE_EXECUTE_READWRITE);
    memcpy(tr, f, 5); tr[5] = 0xE9; *(DWORD *)(tr + 6) = (DWORD)(f + 5) - (DWORD)(tr + 10);
    DWORD old; VirtualProtect(f, 5, PAGE_EXECUTE_READWRITE, &old);
    f[0] = 0xE9; *(DWORD *)(f + 1) = (DWORD)repl - (DWORD)(f + 5);
    VirtualProtect(f, 5, old, &old);
    return tr;
}
static bool notfound(DWORD e) { return e == 2 || e == 3 || e == 126 || e == 1060; }
typedef LONG (WINAPI *RegOpenKeyExW_t)(HKEY, LPCWSTR, DWORD, REGSAM, PHKEY);
typedef LONG (WINAPI *RegQueryValueExW_t)(HKEY, LPCWSTR, LPDWORD, LPDWORD, LPBYTE, LPDWORD);
typedef HANDLE (WINAPI *CreateFileW_t)(LPCWSTR, DWORD, DWORD, LPSECURITY_ATTRIBUTES, DWORD, DWORD, HANDLE);
typedef DWORD (WINAPI *GetFileAttributesW_t)(LPCWSTR);
typedef HMODULE (WINAPI *LoadLibraryExW_t)(LPCWSTR, HANDLE, DWORD);
typedef SC_HANDLE (WINAPI *OpenServiceW_t)(SC_HANDLE, LPCWSTR, DWORD);
static RegOpenKeyExW_t o_RegOpenKeyExW; static RegQueryValueExW_t o_RegQueryValueExW; static CreateFileW_t o_CreateFileW;
static GetFileAttributesW_t o_GetFileAttributesW; static LoadLibraryExW_t o_LoadLibraryExW; static OpenServiceW_t o_OpenServiceW;
static LONG WINAPI h_RegOpenKeyExW(HKEY k, LPCWSTR s, DWORD o, REGSAM m, PHKEY r) {
    LONG e = o_RegOpenKeyExW(k, s, o, m, r);
    if (tracing && notfound(e)) wprintf(L"  [跟踪] RegOpenKeyEx(%p, %ls) = %ld\n", k, s ? s : L"", e);
    return e;
}
static LONG WINAPI h_RegQueryValueExW(HKEY k, LPCWSTR v, LPDWORD r, LPDWORD t, LPBYTE d, LPDWORD n) {
    LONG e = o_RegQueryValueExW(k, v, r, t, d, n);
    if (tracing && notfound(e)) wprintf(L"  [跟踪] RegQueryValueEx(%p, %ls) = %ld\n", k, v ? v : L"(默认)", e);
    return e;
}
static HANDLE WINAPI h_CreateFileW(LPCWSTR p, DWORD a, DWORD s, LPSECURITY_ATTRIBUTES sa, DWORD c, DWORD f, HANDLE t) {
    HANDLE h = o_CreateFileW(p, a, s, sa, c, f, t); DWORD e = GetLastError();
    if (tracing && h == INVALID_HANDLE_VALUE) wprintf(L"  [跟踪] CreateFile(%ls) = %lu\n", p, e);
    SetLastError(e); return h;
}
static DWORD WINAPI h_GetFileAttributesW(LPCWSTR p) {
    DWORD r = o_GetFileAttributesW(p), e = GetLastError();
    if (tracing && r == INVALID_FILE_ATTRIBUTES) wprintf(L"  [跟踪] GetFileAttributes(%ls) = %lu\n", p, e);
    SetLastError(e); return r;
}
static HMODULE WINAPI h_LoadLibraryExW(LPCWSTR p, HANDLE f, DWORD fl) {
    HMODULE m = o_LoadLibraryExW(p, f, fl); DWORD e = GetLastError();
    if (tracing && !m) wprintf(L"  [跟踪] LoadLibraryEx(%ls) = %lu\n", p, e);
    SetLastError(e); return m;
}
static SC_HANDLE WINAPI h_OpenServiceW(SC_HANDLE s, LPCWSTR n, DWORD a) {
    SC_HANDLE r = o_OpenServiceW(s, n, a); DWORD e = GetLastError();
    if (tracing && !r) wprintf(L"  [跟踪] OpenService(%ls) = %lu\n", n, e);
    SetLastError(e); return r;
}
// ntdll 层：所有注册表和文件访问最终都经过这里
struct USTR { USHORT len, max; wchar_t *buf; };
struct OATTR { ULONG len; HANDLE root; USTR *name; ULONG attr; void *sd, *qos; };
typedef LONG (NTAPI *NtOpenKey_t)(HANDLE *, ACCESS_MASK, OATTR *);
typedef LONG (NTAPI *NtQueryValueKey_t)(HANDLE, USTR *, int, void *, ULONG, ULONG *);
typedef LONG (NTAPI *NtCreateFile_t)(HANDLE *, ACCESS_MASK, OATTR *, void *, LARGE_INTEGER *, ULONG, ULONG, ULONG, ULONG, void *, ULONG);
typedef LONG (NTAPI *NtOpenFile_t)(HANDLE *, ACCESS_MASK, OATTR *, void *, ULONG, ULONG);
typedef LONG (NTAPI *NtQueryAttributesFile_t)(OATTR *, void *);
static NtOpenKey_t o_NtOpenKey; static NtQueryValueKey_t o_NtQueryValueKey; static NtCreateFile_t o_NtCreateFile;
static NtOpenFile_t o_NtOpenFile; static NtQueryAttributesFile_t o_NtQueryAttributesFile;
static bool nt_missing(LONG s) { return s == (LONG)0xC0000034 || s == (LONG)0xC000003A || s == (LONG)0xC000000F; }
static void nt_log(const wchar_t *api, OATTR *oa, LONG s) {
    if (tracing && nt_missing(s) && oa && oa->name) wprintf(L"  [nt] %ls(%p\\%.*ls) = %08lX\n", api, oa->root, oa->name->len / 2, oa->name->buf, s);
}
static LONG NTAPI h_NtOpenKey(HANDLE *h, ACCESS_MASK a, OATTR *oa) { LONG s = o_NtOpenKey(h, a, oa); nt_log(L"NtOpenKey", oa, s); return s; }
static LONG NTAPI h_NtQueryValueKey(HANDLE k, USTR *v, int c, void *b, ULONG l, ULONG *r) {
    LONG s = o_NtQueryValueKey(k, v, c, b, l, r);
    if (tracing && nt_missing(s) && v) wprintf(L"  [nt] NtQueryValueKey(%p, %.*ls) = %08lX\n", k, v->len / 2, v->buf, s);
    return s;
}
static LONG NTAPI h_NtCreateFile(HANDLE *h, ACCESS_MASK a, OATTR *oa, void *io, LARGE_INTEGER *al, ULONG fa, ULONG sh, ULONG cd, ULONG co, void *ea, ULONG el) {
    LONG s = o_NtCreateFile(h, a, oa, io, al, fa, sh, cd, co, ea, el); nt_log(L"NtCreateFile", oa, s); return s;
}
static LONG NTAPI h_NtOpenFile(HANDLE *h, ACCESS_MASK a, OATTR *oa, void *io, ULONG sh, ULONG op) { LONG s = o_NtOpenFile(h, a, oa, io, sh, op); nt_log(L"NtOpenFile", oa, s); return s; }
static LONG NTAPI h_NtQueryAttributesFile(OATTR *oa, void *i) { LONG s = o_NtQueryAttributesFile(oa, i); nt_log(L"NtQueryAttributesFile", oa, s); return s; }

static void start_trace() {
    o_NtOpenKey = (NtOpenKey_t)hook("ntdll.dll", "NtOpenKey", (void *)h_NtOpenKey);
    o_NtQueryValueKey = (NtQueryValueKey_t)hook("ntdll.dll", "NtQueryValueKey", (void *)h_NtQueryValueKey);
    o_NtCreateFile = (NtCreateFile_t)hook("ntdll.dll", "NtCreateFile", (void *)h_NtCreateFile);
    o_NtOpenFile = (NtOpenFile_t)hook("ntdll.dll", "NtOpenFile", (void *)h_NtOpenFile);
    o_NtQueryAttributesFile = (NtQueryAttributesFile_t)hook("ntdll.dll", "NtQueryAttributesFile", (void *)h_NtQueryAttributesFile);
    if (o_NtOpenKey) return;                                                 // ntdll 层挂上了就不用 Win32 层
    LoadLibraryW(L"advapi32.dll");
    o_RegOpenKeyExW = (RegOpenKeyExW_t)hook("advapi32.dll", "RegOpenKeyExW", (void *)h_RegOpenKeyExW);
    o_RegQueryValueExW = (RegQueryValueExW_t)hook("advapi32.dll", "RegQueryValueExW", (void *)h_RegQueryValueExW);
    o_OpenServiceW = (OpenServiceW_t)hook("advapi32.dll", "OpenServiceW", (void *)h_OpenServiceW);
    o_CreateFileW = (CreateFileW_t)hook("kernel32.dll", "CreateFileW", (void *)h_CreateFileW);
    o_GetFileAttributesW = (GetFileAttributesW_t)hook("kernel32.dll", "GetFileAttributesW", (void *)h_GetFileAttributesW);
    o_LoadLibraryExW = (LoadLibraryExW_t)hook("kernel32.dll", "LoadLibraryExW", (void *)h_LoadLibraryExW);
}

// ---------------------------------------------------------------- 网卡驱动
static int install_nics() {
    HDEVINFO set = SetupDiGetClassDevsW(0, 0, 0, DIGCF_ALLCLASSES | DIGCF_PRESENT);
    if (set == INVALID_HANDLE_VALUE) return 0;
    int installed = 0; SP_DEVINFO_DATA d; d.cbSize = sizeof d;
    for (DWORD i = 0; SetupDiEnumDeviceInfo(set, i, &d); i++) {
        ULONG status = 0, problem = 0;
        if (CM_Get_DevNode_Status(&status, &problem, d.DevInst, 0) != CR_SUCCESS) continue;
        if (!(status & DN_HAS_PROBLEM) || (problem != CM_PROB_NOT_CONFIGURED && problem != CM_PROB_FAILED_INSTALL && problem != CM_PROB_REINSTALL)) continue;
        wchar_t hwid[512] = L""; SetupDiGetDeviceRegistryPropertyW(set, &d, SPDRP_HARDWAREID, 0, (BYTE *)hwid, sizeof hwid, 0);
        SP_DEVINSTALL_PARAMS_W p; p.cbSize = sizeof p; SetupDiGetDeviceInstallParamsW(set, &d, &p);
        p.Flags |= DI_NOFILECOPY | DI_QUIETINSTALL; SetupDiSetDeviceInstallParamsW(set, &d, &p);
        if (!SetupDiBuildDriverInfoList(set, &d, SPDIT_COMPATDRIVER) || !SetupDiCallClassInstaller(DIF_SELECTBESTCOMPATDRV, set, &d)) {
            log(L"  无驱动: %ls\n", hwid); continue;
        }
        if (!IsEqualGUID(d.ClassGuid, GUID_DEVCLASS_NET)) { log(L"  跳过非网卡: %ls\n", hwid); continue; }
        SP_DRVINFO_DATA_W drv; drv.cbSize = sizeof drv; SetupDiGetSelectedDriverW(set, &d, &drv);
        BOOL ok = SetupDiCallClassInstaller(DIF_ALLOW_INSTALL, set, &d) || GetLastError() == ERROR_DI_DO_DEFAULT;
        ok = ok && SetupDiCallClassInstaller(DIF_REGISTER_COINSTALLERS, set, &d);
        ok = ok && SetupDiCallClassInstaller(DIF_INSTALLINTERFACES, set, &d);
        ok = ok && SetupDiCallClassInstaller(DIF_INSTALLDEVICE, set, &d);
        log(L"  网卡 %ls: %ls %ls (%lu)\n", drv.Description, hwid, ok ? L"已安装" : L"失败", ok ? 0 : GetLastError());
        installed += ok;
    }
    SetupDiDestroyDeviceInfoList(set);
    return installed;
}

// ---------------------------------------------------------------- 协议、客户端、服务
static HRESULT install_components() {
    INetCfg *nc = 0; INetCfgLock *lock = 0; wchar_t *holder = 0;
    HRESULT hr = CoCreateInstance(CLSID_CNetCfg, 0, CLSCTX_INPROC_SERVER, IID_INetCfg, (void **)&nc);
    log(L"  INetCfg: %08lX\n", hr); if (FAILED(hr)) return hr;
    hr = nc->QueryInterface(IID_INetCfgLock, (void **)&lock);
    if (SUCCEEDED(hr)) hr = lock->AcquireWriteLock(10000, L"JYPE", &holder);
    log(L"  写锁: %08lX\n", hr);
    if (hr == S_OK) hr = nc->Initialize(0);
    log(L"  Initialize: %08lX\n", hr);
    if (SUCCEEDED(hr)) {
        static const struct { const GUID *cls; const wchar_t *id; } comps[] = {
            {&GUID_DEVCLASS_NETTRANS, L"MS_TCPIP"}, {&GUID_DEVCLASS_NETSERVICE, L"MS_NETBIOS"},   // 客户端要用 NetBIOS 接口，得先装
            {&GUID_DEVCLASS_NETCLIENT, L"MS_MSCLIENT"}, {&GUID_DEVCLASS_NETSERVICE, L"MS_SERVER"}};
        bool changed = false;
        for (auto &c : comps) {
            INetCfgComponent *comp = 0;
            if (nc->FindComponent(c.id, &comp) == S_OK) { log(L"  %ls: 已有\n", c.id); comp->Release(); continue; }
            INetCfgClassSetup *setup = 0; HRESULT h = nc->QueryNetCfgClass(c.cls, IID_INetCfgClassSetup, (void **)&setup);
            tracing = trace_id && !lstrcmpiW(trace_id, c.id);
            if (SUCCEEDED(h)) {
                OBO_TOKEN obo; ZeroMemory(&obo, sizeof obo); obo.Type = OBO_USER;
                h = setup->Install(c.id, &obo, 0, 0, 0, 0, &comp); setup->Release();
                if (SUCCEEDED(h)) { changed = true; if (comp) comp->Release(); h = nc->Apply(); }   // 逐个提交：后面的组件要读前面组件写好的绑定（如 Netbios\\Linkage）
            }
            tracing = false; log(L"  安装 %ls: %08lX\n", c.id, h);
        }
        HRESULT h = changed ? nc->Apply() : S_OK; log(L"  Apply: %08lX\n", h);
        nc->Uninitialize();
    }
    if (lock) { lock->ReleaseWriteLock(); lock->Release(); }
    if (holder) CoTaskMemFree(holder);
    nc->Release();
    return hr;
}

// ---------------------------------------------------------------- 网络客户端的后备安装
// INetCfg 装 MS_MSCLIENT 在 PE 里总是失败（错误 2，原因未查明）。改为直接执行 INF 的服务节，再照 NetBT 导出的设备
// 写工作站服务的 Linkage\\Bind（工作站服务启动时按这个列表挂接传输层），外加 SMB 直连设备 \\Device\\NetbiosSmb
static void install_client_fallback() {
    SC_HANDLE scm = OpenSCManagerW(0, 0, SC_MANAGER_CONNECT);
    SC_HANDLE s = scm ? OpenServiceW(scm, L"LanmanWorkstation", SERVICE_QUERY_STATUS) : 0;
    if (s) { CloseServiceHandle(s); CloseServiceHandle(scm); return; }       // 已经有了
    if (scm) CloseServiceHandle(scm);
    wchar_t inf[MAX_PATH]; ExpandEnvironmentStringsW(L"%SystemRoot%\\INF\\netmscli.inf", inf, MAX_PATH);
    HINF h = SetupOpenInfFileW(inf, 0, INF_STYLE_WIN4, 0);
    BOOL ok = h != INVALID_HANDLE_VALUE && SetupInstallServicesFromInfSectionW(h, L"MSClient.ndi.Services", 0);
    log(L"  客户端服务（后备方式）: %ls (%lu)\n", ok ? L"已安装" : L"失败", ok ? 0 : GetLastError());
    if (h != INVALID_HANDLE_VALUE) SetupCloseInfFile(h);
    wchar_t exp[4096] = L""; DWORD n = sizeof exp - 64; HKEY k;
    if (!RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Services\\NetBT\\Linkage", 0, KEY_READ, &k)) {
        RegQueryValueExW(k, L"Export", 0, 0, (BYTE *)exp, &n); RegCloseKey(k);
    }
    wchar_t *end = exp; while (*end) end += lstrlenW(end) + 1;              // 多字符串末尾，追加 NetbiosSmb
    lstrcpyW(end, L"\\Device\\NetbiosSmb"); end += lstrlenW(end) + 1; *end++ = 0;
    if (!RegCreateKeyExW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Services\\LanmanWorkstation\\Linkage", 0, 0, 0, KEY_SET_VALUE, 0, &k, 0)) {
        RegSetValueExW(k, L"Bind", 0, REG_MULTI_SZ, (BYTE *)exp, (DWORD)((end - exp) * 2)); RegCloseKey(k);
    }
}

// ---------------------------------------------------------------- 启动服务
// 正常系统重启后由服务管理器自动启动，PE 里配置是刚装上的，要手动启动（依赖的驱动会被一并启动）
static void start_services() {
    static const wchar_t *names[] = {L"Dhcp", L"Dnscache", L"LmHosts", L"LanmanWorkstation", L"LanmanServer", L"Browser"};
    SC_HANDLE scm = OpenSCManagerW(0, 0, SC_MANAGER_CONNECT);
    if (!scm) return;
    for (auto n : names) {
        SC_HANDLE s = OpenServiceW(scm, n, SERVICE_START | SERVICE_QUERY_STATUS | SERVICE_CHANGE_CONFIG);
        if (!s) { log(L"  %ls: 没有这个服务\n", n); continue; }
        ChangeServiceConfigW(s, SERVICE_NO_CHANGE, SERVICE_NO_CHANGE, SERVICE_NO_CHANGE, 0, 0, 0, 0, L"LocalSystem", L"", 0);   // 保险：INetCfg 装的服务也改成 LocalSystem
        BOOL ok = StartServiceW(s, 0, 0); DWORD e = ok ? 0 : GetLastError();
        log(L"  %ls: %ls (%lu)\n", n, ok || e == ERROR_SERVICE_ALREADY_RUNNING ? L"已启动" : L"失败", e);
        CloseServiceHandle(s);
    }
    CloseServiceHandle(scm);
}

// 开机时由 jypeinit 很早启动：先等服务管理器自动启动完成、即插即用和 RPC 服务就绪，否则装网卡和 INetCfg 都会悄悄失败
static void wait_ready() {
    HANDLE ev = 0;
    for (int i = 0; i < 120 && !(ev = OpenEventW(SYNCHRONIZE, FALSE, L"SC_AutoStartComplete")); i++) Sleep(1000);
    if (ev) { WaitForSingleObject(ev, 120000); CloseHandle(ev); }
    static const wchar_t *need[] = {L"PlugPlay", L"RpcSs", L"DcomLaunch"};
    for (int i = 0; i < 120; i++) {
        SC_HANDLE scm = OpenSCManagerW(0, 0, SC_MANAGER_CONNECT); int up = 0;
        for (auto n : need) {
            SC_HANDLE s = scm ? OpenServiceW(scm, n, SERVICE_QUERY_STATUS) : 0; SERVICE_STATUS st;
            if (s && QueryServiceStatus(s, &st) && st.dwCurrentState == SERVICE_RUNNING) up++;
            if (s) CloseServiceHandle(s);
        }
        if (scm) CloseServiceHandle(scm);
        if (up == 3) return;
        Sleep(1000);
    }
}

// 加入工作组 WORKGROUP（等服务管理器启动完再做：实测在 jypeinit 里一开机就设，事后查还是空的）：正常系统在安装阶段由安装程序写入 LSA 的主域信息，PE 跳过了这一步，主域名称是空的。
// cygwin 程序（TestDisk、PhotoRec 命令行版）初始化时直接复制这个名称，空指针崩溃（0xC0000005，调试器确认）
static void join_workgroup() {
    LSA_OBJECT_ATTRIBUTES oa; ZeroMemory(&oa, sizeof oa); oa.Length = sizeof oa; LSA_HANDLE h;
    if (LsaOpenPolicy(0, &oa, POLICY_ALL_ACCESS, &h)) return;
    POLICY_PRIMARY_DOMAIN_INFO *cur = 0;
    if (!LsaQueryInformationPolicy(h, PolicyPrimaryDomainInformation, (void **)&cur) && cur && !cur->Name.Length) {
        static wchar_t wg[] = L"WORKGROUP"; POLICY_PRIMARY_DOMAIN_INFO p;
        p.Name.Buffer = wg; p.Name.Length = sizeof wg - 2; p.Name.MaximumLength = sizeof wg; p.Sid = 0;
        LsaSetInformationPolicy(h, PolicyPrimaryDomainInformation, &p);
    }
    if (cur) LsaFreeMemory(cur);
    LsaClose(h);
}

int wmain(int argc, wchar_t **argv) {
    _wsetlocale(LC_ALL, L"");                                                // 否则 msvcrt 停在 C 区域，中文输出不了
    for (int i = 1; i < argc; i++) {
        if (!lstrcmpiW(argv[i], L"/v")) verbose = true;
        if (!_wcsnicmp(argv[i], L"/trace:", 7)) { trace_id = argv[i] + 7; verbose = true; }
    }
    if (trace_id) start_trace();
    wait_ready();
    join_workgroup();
    CoInitializeEx(0, COINIT_APARTMENTTHREADED);
    log(L"网卡驱动:\n"); int n = install_nics(); log(L"新装网卡 %d 块\n", n);
    log(L"网络组件:\n"); install_components();
    install_client_fallback();
    log(L"启动服务:\n"); start_services();
    return 0;
}
