// JYPE 2003 启动程序：winlogon 在“安装模式”下运行的 CmdLine。它一退出，winlogon 就重启电脑，所以要一直运行。
//   1. 按实际 CPU 补上 PROCESSOR_* 等环境变量（正常系统由登录流程写入，PE 里没有）
//   2. 在内存盘 B: 上建临时目录；去掉内存光盘的重复盘符，后台给新出现的卷分配盘符；后台运行 jynet 配置网络
//   3. 启动 explorer 作为桌面；explorer 退出就重新启动，短时间内连续失败则改开命令提示符
// 编译规则见 nt5rt.cpp。
#include <windows.h>
#include <winioctl.h>
#include <dbt.h>

static void set_env(HKEY env, const wchar_t *name, const wchar_t *value) {
    SetEnvironmentVariableW(name, value);                                    // 子进程继承
    if (env) RegSetValueExW(env, name, 0, REG_SZ, (const BYTE *)value, (lstrlenW(value) + 1) * 2);   // explorer 刷新环境时读这里
}

static void cpu_env() {
    HKEY env = 0, cpu = 0;
    RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment", 0, KEY_SET_VALUE, &env);
    SYSTEM_INFO si; GetSystemInfo(&si);
    wchar_t buf[256], id[128] = L"x86", vendor[64] = L""; DWORD n;
    if (!RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0", 0, KEY_READ, &cpu)) {
        n = sizeof id; RegQueryValueExW(cpu, L"Identifier", 0, 0, (BYTE *)id, &n);          // 例如“x86 Family 6 Model 8 Stepping 3”
        n = sizeof vendor; RegQueryValueExW(cpu, L"VendorIdentifier", 0, 0, (BYTE *)vendor, &n);
        RegCloseKey(cpu);
    }
    set_env(env, L"OS", L"Windows_NT");
    set_env(env, L"PROCESSOR_ARCHITECTURE", L"x86");
    if (vendor[0]) wsprintfW(buf, L"%s, %s", id, vendor); else lstrcpyW(buf, id);
    set_env(env, L"PROCESSOR_IDENTIFIER", buf);
    wsprintfW(buf, L"%u", si.wProcessorLevel); set_env(env, L"PROCESSOR_LEVEL", buf);
    wsprintfW(buf, L"%04x", si.wProcessorRevision); set_env(env, L"PROCESSOR_REVISION", buf);
    wsprintfW(buf, L"%lu", si.dwNumberOfProcessors); set_env(env, L"NUMBER_OF_PROCESSORS", buf);
    if (env) RegCloseKey(env);
}

static HANDLE launch(const wchar_t *cmdline, bool console, bool hidden = false) {
    wchar_t cmd[MAX_PATH * 2]; ExpandEnvironmentStringsW(cmdline, cmd, MAX_PATH * 2);
    STARTUPINFOW si; PROCESS_INFORMATION pi; ZeroMemory(&si, sizeof si); si.cb = sizeof si;
    if (!CreateProcessW(0, cmd, 0, 0, FALSE, hidden ? CREATE_NO_WINDOW : console ? CREATE_NEW_CONSOLE : 0, 0, 0, &si, &pi)) return 0;
    CloseHandle(pi.hThread); return pi.hProcess;
}

// 关机 / 重启：winlogon 处于安装模式，开始菜单里的“关机”调用 ExitWindowsEx 不起作用（实测既不关机也不发 WM_ENDSESSION）。
// 但关机对话框按“确定”时会把选择写进 HKCU\...\Explorer 的“Shutdown Setting”（2 关机，4 重新启动），这里监视这个值，出现就自己执行
extern "C" LONG NTAPI NtShutdownSystem(int action);                         // 1 = 重启，2 = 关机断电
extern "C" LONG NTAPI RtlAdjustPrivilege(ULONG priv, BOOLEAN enable, BOOLEAN thread, BOOLEAN *old);
static const wchar_t *EXPLORER_KEY = L"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer";

static void power(bool reboot) {
    BOOLEAN old; LONG st = RtlAdjustPrivilege(19, TRUE, FALSE, &old);       // SeShutdownPrivilege
    if (st >= 0) st = NtShutdownSystem(reboot ? 1 : 2);                      // 内核会先把各磁盘的缓存写回
    wchar_t msg[96]; wsprintfW(msg, L"%s失败，状态码 0x%08lX", reboot ? L"重新启动" : L"关机", st);
    MessageBoxW(0, msg, L"JYPE", MB_ICONERROR | MB_SYSTEMMODAL);              // 走到这里说明没成功
}

static HANDLE g_shell;                                                      // 当前的 explorer 进程
static void check_shutdown(HKEY k) {
    DWORD choice = 0, n = sizeof choice;
    if (RegQueryValueExW(k, L"Shutdown Setting", 0, 0, (BYTE *)&choice, &n)) return;
    if ((choice == 2 || choice == 4 || choice == 0x10 || choice == 0x40) && g_shell) TerminateProcess(g_shell, 0);   // 抢在它弹出“无权关闭”之前
    if (choice == 4) power(true);
    if (choice == 2 || choice == 0x10 || choice == 0x40) power(false);       // 待机、休眠在 PE 里都当关机
    RegDeleteValueW(k, L"Shutdown Setting");                                 // 其他选择（注销）忽略
}

static HKEY g_explorer_key;
static LRESULT CALLBACK wndproc(HWND w, UINT m, WPARAM wp, LPARAM lp) {
    if (m == WM_QUERYENDSESSION) return TRUE;
    if (m == WM_ENDSESSION && wp) check_shutdown(g_explorer_key);            // 安装模式下系统把关机当成注销来通知，不能按 lp 区分
    return DefWindowProcW(w, m, wp, lp);
}

// 给开机后才出现的卷登记盘符。开机时已有的分区由装载管理器（mountmgr）登记、分配盘符；开机后才出现的卷（新建的分区、
// U 盘、USB 硬盘，包括开机过程中才枚举出来的启动 U 盘）在安装模式下不注册“已装载设备”接口，装载管理器不知道它们，
// FindFirstVolume 列不出来，也就没有盘符。之前这里直接建盘符链接，但装载管理器的记录里没有这个卷，diskpart 给它指定
// 别人正在用的盘符（例如光驱的 D:）时不会拒绝，结果两个卷同一个盘符、光驱被挡住（实测）。
// 现在改成发 IOCTL_MOUNTMGR_VOLUME_ARRIVAL_NOTIFICATION，让装载管理器自己登记这个卷、按正常规则分配下一个空闲盘符，
// 之后 diskpart 等改盘符都会经过它的冲突检查。通知不成功才退回直接建盘符链接。每秒查一遍，尽量缩短没登记的时间
static HANDLE open_mountmgr() {
    return CreateFileW(L"\\\\.\\MountPointManager", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_EXISTING, 0, 0);
}
static bool known_to_mountmgr(HANDLE mm, const wchar_t *dev) {             // IOCTL_MOUNTMGR_QUERY_POINTS：不认识的设备返回失败
    BYTE in[160] = {}, out[1024]; DWORD n; USHORT l = (USHORT)(lstrlenW(dev) * 2);
    ULONG *p = (ULONG *)in; p[4] = 24; *(USHORT *)(in + 20) = l;            // MOUNTMGR_MOUNT_POINT：DeviceNameOffset、DeviceNameLength
    CopyMemory(in + 24, dev, l);
    return DeviceIoControl(mm, CTL_CODE(0x6D, 2, METHOD_BUFFERED, FILE_ANY_ACCESS), in, 24 + l, out, sizeof out, &n, 0)
           || GetLastError() == ERROR_MORE_DATA;
}
static bool announce(HANDLE mm, const wchar_t *dev) {                       // IOCTL_MOUNTMGR_VOLUME_ARRIVAL_NOTIFICATION（MOUNTMGR_TARGET_NAME）
    BYTE in[160] = {}; DWORD n; USHORT l = (USHORT)(lstrlenW(dev) * 2);
    *(USHORT *)in = l; CopyMemory(in + 2, dev, l);
    return DeviceIoControl(mm, CTL_CODE(0x6D, 11, METHOD_BUFFERED, FILE_READ_ACCESS), in, 2 + l, 0, 0, &n, 0) != FALSE;
}
static wchar_t letter_of(const wchar_t *dev) {
    wchar_t name[3] = L"A:", target[MAX_PATH];
    for (wchar_t c = L'A'; c <= L'Z'; c++) { name[0] = c; if (QueryDosDeviceW(name, target, MAX_PATH) && !lstrcmpiW(target, dev)) return c; }
    return 0;
}
static bool create_point(HANDLE mm, wchar_t letter, const wchar_t *dev) {   // IOCTL_MOUNTMGR_CREATE_POINT（退路）
    wchar_t link[16]; wsprintfW(link, L"\\DosDevices\\%c:", letter);
    BYTE buf[256] = {}; USHORT *in = (USHORT *)buf, ll = (USHORT)(lstrlenW(link) * 2), dl = (USHORT)(lstrlenW(dev) * 2);
    in[0] = 8; in[1] = ll; in[2] = 8 + ll; in[3] = dl;                       // 符号链接名、设备名各自的偏移和长度
    CopyMemory(buf + 8, link, ll); CopyMemory(buf + 8 + ll, dev, dl);
    DWORD n; return DeviceIoControl(mm, CTL_CODE(0x6D, 0, METHOD_BUFFERED, FILE_READ_ACCESS | FILE_WRITE_ACCESS), buf, 8 + ll + dl, 0, 0, &n, 0) != FALSE;
}
static void tell_explorer(wchar_t c) {
    DEV_BROADCAST_VOLUME b = {sizeof b, DBT_DEVTYP_VOLUME, 0, 1UL << (c - L'A'), 0}; DWORD to = BSM_APPLICATIONS;
    BroadcastSystemMessageW(BSF_IGNORECURRENTTASK | BSF_NOHANG | BSF_FORCEIFHUNG, &to, WM_DEVICECHANGE, DBT_DEVICEARRIVAL, (LPARAM)&b);
}
static DWORD WINAPI letter_thread(void *) {
    for (;;) {
        HANDLE mm = open_mountmgr();
        for (int i = 1; mm != INVALID_HANDLE_VALUE && i <= 64; i++) {
            wchar_t dev[48], path[64], root[4] = L"C:\\"; wsprintfW(dev, L"\\Device\\HarddiskVolume%d", i); wsprintfW(path, L"\\\\.\\GLOBALROOT%s", dev);
            HANDLE h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_EXISTING, 0, 0);
            if (h == INVALID_HANDLE_VALUE) continue;
            PARTITION_INFORMATION pi; DWORD n;
            BOOL ok = DeviceIoControl(h, IOCTL_DISK_GET_PARTITION_INFO, 0, 0, &pi, sizeof pi, &n, 0);
            CloseHandle(h);
            if (!ok || !pi.RecognizedPartition || known_to_mountmgr(mm, dev)) continue;
            wchar_t c = 0;
            if (announce(mm, dev) && (c = letter_of(dev)) != 0) { tell_explorer(c); continue; }
            if (letter_of(dev)) continue;
            for (c = L'C'; c <= L'Z'; c++) {
                root[0] = c;
                if (c == L'X' || GetDriveTypeW(root) != DRIVE_NO_ROOT_DIR || !create_point(mm, c, dev)) continue;
                tell_explorer(c); break;
            }
        }
        if (mm != INVALID_HANDLE_VALUE) CloseHandle(mm);
        Sleep(1000);
    }
}

// U 盘内存模式下，内存里的光盘除了 X: 还会被装载管理器另分一个普通盘符（同一个卷，卷序列号相同），把重复的去掉
static void drop_duplicate_letters() {
    DWORD xs, s; wchar_t root[4] = L"A:\\";
    if (!GetVolumeInformationW(L"X:\\", 0, 0, &xs, 0, 0, 0, 0)) return;
    for (wchar_t c = L'C'; c <= L'Z'; c++) {
        root[0] = c;
        if (c != L'X' && GetDriveTypeW(root) == DRIVE_CDROM && GetVolumeInformationW(root, 0, 0, &s, 0, 0, 0, 0) && s == xs)
            DeleteVolumeMountPointW(root);
    }
}

int wmain() {                                                                // GUI 程序也用 wmain，原因见 nt5rt.cpp
    const wchar_t *cl = GetCommandLineW();                                   // jypeinit /reboot、/poweroff：给快捷方式用
    if (wcsstr(cl, L"/reboot")) { power(true); return 1; }
    if (wcsstr(cl, L"/poweroff")) { power(false); return 1; }
    cpu_env();
    drop_duplicate_letters();
    CloseHandle(CreateThread(0, 0, letter_thread, 0, 0, 0));
    CreateDirectoryW(L"B:\\TEMP", 0);                                         // 临时目录：B: 是内存盘（jyramdsk.sys），系统 TEMP / TMP 指向这里
    HANDLE net = launch(L"%SystemRoot%\\system32\\jynet.exe", false, true);   // 网络在后台配置，不耽误进桌面
    if (net) CloseHandle(net);
    HKEY k = 0; RegCreateKeyExW(HKEY_CURRENT_USER, EXPLORER_KEY, 0, 0, 0, KEY_READ | KEY_SET_VALUE | KEY_NOTIFY, 0, &k, 0);
    RegDeleteValueW(k, L"Shutdown Setting");
    HANDLE changed = CreateEventW(0, FALSE, FALSE, 0);
    g_explorer_key = k;
    // 隐藏的顶层窗口：实测没有它时 explorer 的 ExitWindowsEx 会报“无权关闭”，关机对话框的选择也就不会写入
    WNDCLASSW wc; ZeroMemory(&wc, sizeof wc); wc.lpfnWndProc = wndproc; wc.lpszClassName = L"JYPEInit"; RegisterClassW(&wc);
    CreateWindowExW(0, L"JYPEInit", L"JYPE", WS_POPUP, 0, 0, 0, 0, 0, 0, 0, 0);
    int quick = 0;                                                           // 连续“很快就退出”的次数
    for (;;) {
        DWORD t0 = GetTickCount();
        HANDLE h = quick < 3 ? launch(L"%SystemRoot%\\explorer.exe", false) : 0;
        if (!h) {                                                            // 桌面起不来：给一个命令提示符，关掉后再试桌面
            h = launch(L"%SystemRoot%\\system32\\cmd.exe", true); quick = 0;
            if (!h) { Sleep(5000); continue; }
        }
        g_shell = h; HANDLE wait[2] = {h, changed};
        for (;;) {
            RegNotifyChangeKeyValue(k, FALSE, REG_NOTIFY_CHANGE_LAST_SET, changed, TRUE);
            DWORD r = MsgWaitForMultipleObjects(2, wait, FALSE, INFINITE, QS_ALLINPUT);
            if (r == WAIT_OBJECT_0) break;
            if (r == WAIT_OBJECT_0 + 1) check_shutdown(k);
            MSG msg; while (PeekMessageW(&msg, 0, 0, 0, PM_REMOVE)) DispatchMessageW(&msg);
        }
        g_shell = 0; CloseHandle(h); check_shutdown(k);                                  // explorer 可能先于注册表通知退出
        quick = GetTickCount() - t0 < 15000 ? quick + 1 : 0;
        Sleep(1000);
    }
}
