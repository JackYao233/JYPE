// JYPE 启动程序。winpeshl.ini 只启动它；它退出后 PE 会重启，所以主流程最后常驻守护桌面。
//   jypeinit.exe            PE 启动流程
//   jypeinit.exe /drivers   重新扫描驱动（插入新硬件或新 U 盘后用）
//   jypeinit.exe /install <install.wim>   打开 WinNTSetup 并填好安装源
//   jypeinit.exe /firmware  用退出码返回 Secure Boot 状态，见 Firmware()
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <objidl.h>
#include <gdiplus.h>
#include <setupapi.h>
#include <cfgmgr32.h>
#include <shlobj.h>
#include <string>
#include <vector>
#include <set>
#include <map>
#include <algorithm>
#include <cstdarg>
#include <cstdio>
using std::wstring;
using std::vector;

static const wchar_t *BASE = L"X:\\JYPE";
static const wchar_t *LOGFILE = L"X:\\JYPE\\jype.log";
static const wchar_t *JYDISK = L"X:\\Tools\\JYDisk\\jydisk.exe";
// 有本机架构的版本就用它，否则用 x64 版：ARM64 的 PE 靠系统自带的模拟运行 x64 程序
static const wchar_t *WinNTSetup() {
#if defined(_M_ARM64) || defined(__aarch64__)
    static const wchar_t *n = L"X:\\Tools\\WinNTSetup\\WinNTSetup_arm64.exe"; if (GetFileAttributesW(n) != INVALID_FILE_ATTRIBUTES) return n;
#endif
    return L"X:\\Tools\\WinNTSetup\\WinNTSetup_x64.exe";
}
static const wchar_t *WALLPAPER = L"X:\\Windows\\Web\\Wallpaper\\Windows\\img0.jpg";

// ---------------------------------------------------------------- 基础
static void Log(const wchar_t *fmt, ...) {
    wchar_t b[2048]; va_list a; va_start(a, fmt); _vsnwprintf(b, 2047, fmt, a); va_end(a); b[2047] = 0;
    SYSTEMTIME t; GetLocalTime(&t);
    wchar_t l[2200]; _snwprintf(l, 2199, L"%02d:%02d:%02d.%03d  %ls\r\n", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds, b); l[2199] = 0;
    char u[6600]; int n = WideCharToMultiByte(CP_UTF8, 0, l, -1, u, sizeof u, 0, 0) - 1;
    HANDLE f = CreateFileW(LOGFILE, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, OPEN_ALWAYS, 0, 0);
    if (f != INVALID_HANDLE_VALUE) { DWORD w; WriteFile(f, u, n, &w, 0); CloseHandle(f); }
}

static bool Exists(const wstring &p) { return GetFileAttributesW(p.c_str()) != INVALID_FILE_ATTRIBUTES; }
static wstring Upper(wstring s) { if (!s.empty()) CharUpperBuffW(&s[0], (DWORD)s.size()); return s; }
static wstring Trim(const wstring &s) {
    size_t a = s.find_first_not_of(L" \t\r\n\""), b = s.find_last_not_of(L" \t\r\n\"");
    return a == wstring::npos ? L"" : s.substr(a, b - a + 1);
}
static wstring Expand(const wstring &s) {
    wchar_t b[4096]; DWORD n = ExpandEnvironmentStringsW(s.c_str(), b, 4096); return n && n < 4096 ? b : s;
}

// 返回退出码；超时返回 STILL_ACTIVE，启动失败返回 -1
static DWORD Run(wstring cmd, DWORD wait, WORD show = SW_HIDE, HANDLE *proc = nullptr) {
    STARTUPINFOW si = { sizeof si }; PROCESS_INFORMATION pi = {};
    si.dwFlags = STARTF_USESHOWWINDOW; si.wShowWindow = show;
    cmd = Expand(cmd); cmd.push_back(0);
    if (!CreateProcessW(0, &cmd[0], 0, 0, FALSE, show == SW_HIDE ? CREATE_NO_WINDOW : CREATE_NEW_CONSOLE, 0, 0, &si, &pi)) {
        Log(L"启动失败 %lu: %ls", GetLastError(), cmd.c_str()); return (DWORD)-1;
    }
    CloseHandle(pi.hThread);
    DWORD rc = STILL_ACTIVE;
    if (wait && WaitForSingleObject(pi.hProcess, wait) == WAIT_OBJECT_0) GetExitCodeProcess(pi.hProcess, &rc);
    if (proc) *proc = pi.hProcess; else CloseHandle(pi.hProcess);
    return rc;
}

static wstring ReadText(const wstring &p) {
    HANDLE f = CreateFileW(p.c_str(), GENERIC_READ, FILE_SHARE_READ, 0, OPEN_EXISTING, 0, 0);
    if (f == INVALID_HANDLE_VALUE) return L"";
    DWORD n = GetFileSize(f, 0), r = 0; std::string b(n, 0);
    if (n) ReadFile(f, &b[0], n, &r, 0);
    CloseHandle(f);
    if (n >= 2 && (BYTE)b[0] == 0xFF && (BYTE)b[1] == 0xFE) return wstring((const wchar_t *)(b.data() + 2), (n - 2) / 2);
    size_t o = n >= 3 && !memcmp(b.data(), "\xEF\xBB\xBF", 3) ? 3 : 0;
    int m = MultiByteToWideChar(CP_UTF8, 0, b.data() + o, (int)(n - o), 0, 0);
    wstring s(m, 0); if (m) MultiByteToWideChar(CP_UTF8, 0, b.data() + o, (int)(n - o), &s[0], m);
    return s;
}

static vector<wstring> Split(const wstring &s, wchar_t c) {
    vector<wstring> v; size_t a = 0, b;
    while ((b = s.find(c, a)) != wstring::npos) { v.push_back(s.substr(a, b - a)); a = b + 1; }
    v.push_back(s.substr(a)); return v;
}

struct Image { wstring path, name, id; unsigned   /* name 给人看，id 是 WIM 的 NAME 字段 */ count = 0; bool boot = false; };

static wstring XmlText(const wstring &x, const wchar_t *tag) {
    wstring a = wstring(L"<") + tag + L">", b = wstring(L"</") + tag + L">"; size_t i = x.find(a); if (i == wstring::npos) return L"";
    size_t j = x.find(b, i); return j == wstring::npos ? L"" : x.substr(i + a.size(), j - i - a.size());
}

static bool ReadImage(const wstring &path, Image &im) {        // 直接读 WIM/ESD/SWM 头里的 XML，不解压
    HANDLE f = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, 0, OPEN_EXISTING, 0, 0); if (f == INVALID_HANDLE_VALUE) return false;
    BYTE h[208]; DWORD n = 0; ReadFile(f, h, sizeof h, &n, 0); bool ok = false;
    if (n == sizeof h && !memcmp(h, "MSWIM\0\0", 8)) {
        ULONGLONG size, off; memcpy(&size, h + 72, 8); memcpy(&off, h + 80, 8); size &= 0x00FFFFFFFFFFFFFFull; memcpy(&im.count, h + 44, 4);
        if (size > 2 && size < (16u << 20)) {
            wstring x((size_t)size / 2, 0); LARGE_INTEGER p; p.QuadPart = (LONGLONG)off;
            if (SetFilePointerEx(f, p, 0, FILE_BEGIN) && ReadFile(f, &x[0], (DWORD)size, &n, 0)) { im.id = XmlText(x, L"NAME"); im.name = XmlText(x, L"DISPLAYNAME"); if (im.name.empty()) im.name = im.id; }
        }
        im.path = path; if (im.name.empty()) im.name = L"Windows"; ok = true;
    }
    CloseHandle(f); return ok;
}

// PE 从哪个盘启动。U 盘 / 硬盘启动时注册表里有盘符；光盘启动时没有，改为找 sources\\boot.wim 是 JYPE 的盘
static wchar_t BootDrive() {
    static wchar_t cached = 0; if (cached) return cached;
    wchar_t src[64] = L""; DWORD n = sizeof src; DWORD m = GetLogicalDrives();
    RegGetValueW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Control", L"PEBootRamdiskSourceDrive", RRF_RT_REG_SZ, 0, src, &n);
    wchar_t s = towupper(src[0]); if (s >= L'A' && s <= L'Z' && (m >> (s - L'A') & 1)) return cached = s;
    for (wchar_t c = L'C'; c <= L'Z'; c++) { Image im; if (c != L'X' && (m >> (c - L'A') & 1) && ReadImage(wstring(1, c) + L":\\sources\\boot.wim", im) && (im.id == L"JYPE" || im.name == L"JYPE")) return cached = c; }
    return 0;
}

// 除 X: 外的所有卷，PE 启动介质排在最前
static vector<wstring> Volumes() {
    vector<wstring> v; DWORD m = GetLogicalDrives();
    auto add = [&](wchar_t c) { if (c != L'X' && (m >> (c - L'A') & 1)) { m &= ~(1u << (c - L'A')); v.push_back(wstring(1, c) + L":"); } };
    if (wchar_t s = BootDrive()) add(s);
    for (wchar_t c = L'A'; c <= L'Z'; c++) add(c);
    return v;
}

// ---------------------------------------------------------------- 启动画面
static HWND g_splash; static wstring g_status; static Gdiplus::Image *g_img; static CRITICAL_SECTION g_cs;

// 等比铺满整个屏幕，多出来的部分从左边和上边裁掉，保证右下角的标志完整
static void DrawCover(Gdiplus::Graphics &g, Gdiplus::Image *im, Gdiplus::REAL W, Gdiplus::REAL H) {
    Gdiplus::REAL iw = (Gdiplus::REAL)im->GetWidth(), ih = (Gdiplus::REAL)im->GetHeight(), k = std::max(W / iw, H / ih);
    g.SetInterpolationMode(Gdiplus::InterpolationModeHighQualityBicubic);
    g.DrawImage(im, W - iw * k, H - ih * k, iw * k, ih * k);
}

// 桌面外壳只会拉伸壁纸，所以按当前分辨率生成一张刚好合适的
static void MakeWallpaper() {
    const wchar_t *out = L"X:\\JYPE\\wallpaper.jpg"; int W = GetSystemMetrics(SM_CXSCREEN), H = GetSystemMetrics(SM_CYSCREEN); bool ok = false;
    if (g_img && g_img->GetLastStatus() == Gdiplus::Ok) {
        Gdiplus::Bitmap b(W, H, PixelFormat24bppRGB); { Gdiplus::Graphics g(&b); DrawCover(g, g_img, (Gdiplus::REAL)W, (Gdiplus::REAL)H); }
        CLSID jpg; CLSIDFromString(L"{557CF401-1A04-11D3-9A73-0000F81EF32E}", &jpg); ULONG q = 95;
        Gdiplus::EncoderParameters p; p.Count = 1; p.Parameter[0].Guid = Gdiplus::EncoderQuality; p.Parameter[0].Type = Gdiplus::EncoderParameterValueTypeLong; p.Parameter[0].NumberOfValues = 1; p.Parameter[0].Value = &q;
        ok = b.Save(out, &jpg, &p) == Gdiplus::Ok;
    }
    if (!ok) CopyFileW(WALLPAPER, out, FALSE);
    Log(L"壁纸 %dx%d %ls", W, H, ok ? L"已适配" : L"使用原图");
}

static LRESULT CALLBACK SplashProc(HWND h, UINT m, WPARAM w, LPARAM l) {
    if (m == WM_ERASEBKGND) return 1;
    if (m == WM_CLOSE) { DestroyWindow(h); return 0; }
    if (m == WM_DESTROY) { PostQuitMessage(0); return 0; }
    if (m == WM_PAINT) {
        PAINTSTRUCT ps; HDC dc = BeginPaint(h, &ps); RECT r; GetClientRect(h, &r);
        HDC md = CreateCompatibleDC(dc); HBITMAP bm = CreateCompatibleBitmap(dc, r.right, r.bottom); HGDIOBJ ob = SelectObject(md, bm);
        {
            using namespace Gdiplus; Graphics g(md); REAL W = (REAL)r.right, H = (REAL)r.bottom;
            g.Clear(Color(255, 20, 24, 32));
            if (g_img && g_img->GetLastStatus() == Ok) {
                DrawCover(g, g_img, W, H);
            }
            SolidBrush bar(Color(170, 0, 0, 0)), txt(Color(255, 255, 255, 255));
            g.FillRectangle(&bar, 0.f, H - 56, W, 56.f);
            g.SetTextRenderingHint(TextRenderingHintAntiAliasGridFit);
            Font f(L"Microsoft YaHei", 18, FontStyleRegular, UnitPixel);
            StringFormat sf; sf.SetLineAlignment(StringAlignmentCenter);
            EnterCriticalSection(&g_cs); wstring s = L"JYPE    " + g_status; LeaveCriticalSection(&g_cs);
            g.DrawString(s.c_str(), -1, &f, RectF(28, H - 56, W - 56, 56), &sf, &txt);
        }
        BitBlt(dc, 0, 0, r.right, r.bottom, md, 0, 0, SRCCOPY);
        SelectObject(md, ob); DeleteObject(bm); DeleteDC(md); EndPaint(h, &ps); return 0;
    }
    return DefWindowProcW(h, m, w, l);
}

static DWORD WINAPI SplashThread(void *ready) {
    ULONG_PTR tok; Gdiplus::GdiplusStartupInput in; Gdiplus::GdiplusStartup(&tok, &in, 0);
    g_img = Gdiplus::Image::FromFile(WALLPAPER);
    WNDCLASSW c = {}; c.lpfnWndProc = SplashProc; c.hInstance = GetModuleHandleW(0); c.lpszClassName = L"JYPESplash"; c.hCursor = LoadCursor(0, IDC_ARROW);
    RegisterClassW(&c);
    g_splash = CreateWindowExW(WS_EX_TOOLWINDOW, c.lpszClassName, L"JYPE", WS_POPUP | WS_VISIBLE, 0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN), 0, 0, c.hInstance, 0);
    UpdateWindow(g_splash); MakeWallpaper(); SetEvent((HANDLE)ready);
    MSG m; while (GetMessageW(&m, 0, 0, 0) > 0) { TranslateMessage(&m); DispatchMessageW(&m); }
    delete g_img; g_img = nullptr; Gdiplus::GdiplusShutdown(tok); return 0;
}

static void Status(const wchar_t *s) {
    Log(L"[%ls]", s);
    EnterCriticalSection(&g_cs); g_status = s; LeaveCriticalSection(&g_cs);
    if (g_splash) InvalidateRect(g_splash, 0, FALSE);
}

// ---------------------------------------------------------------- 驱动匹配
struct Inf { wstring path; std::set<wstring> ids; unsigned long long ver = 0; };

static unsigned long long InfVersion(const wstring &t) {   // DriverVer=mm/dd/yyyy,a.b.c.d -> 日期优先
    wstring u = Upper(t); size_t p = u.find(L"DRIVERVER"); if (p == wstring::npos) return 0;
    int mo = 0, d = 0, y = 0; swscanf(u.c_str() + u.find(L'=', p) + 1, L" %d/%d/%d", &mo, &d, &y);
    return y * 10000ull + mo * 100 + d;
}

static void LoadInf(const wstring &path, vector<Inf> &out) {
    Inf f; f.path = path; wstring t = ReadText(path); f.ver = InfVersion(t);
    auto rows = Split(t, L'\n');
    std::map<wstring, wstring> str;                  // [Strings]：有的 INF 把硬件 ID 写成 %变量%（例如 AMD rcraid）
    for (auto &ln : rows) {
        size_t e = ln.find(L'='), q = ln.find(L'"'); if (e == wstring::npos || q == wstring::npos || q < e) continue;
        size_t z = ln.find(L'"', q + 1); if (z != wstring::npos) str.emplace(Upper(Trim(ln.substr(0, e))), ln.substr(q + 1, z - q - 1));
    }
    for (auto &ln : rows) {
        wstring s = ln.substr(0, ln.find(L';')); size_t e = s.find(L'='); if (e == wstring::npos) continue;
        auto v = Split(s.substr(e + 1), L',');
        for (size_t i = 1; i < v.size(); i++) { wstring id = Upper(Trim(v[i]));
            if (id.size() > 2 && id[0] == L'%' && id.back() == L'%') { auto it = str.find(id.substr(1, id.size() - 2)); if (it != str.end()) id = Upper(it->second); }
            if (id.find(L'\\') != wstring::npos || id.compare(0, 1, L"{") == 0) f.ids.insert(id); }
    }
    if (!f.ids.empty()) out.push_back(f);
}

static void ScanInf(const wstring &dir, vector<Inf> &out, int depth = 0) {
    WIN32_FIND_DATAW d; HANDLE h = FindFirstFileW((dir + L"\\*").c_str(), &d); if (h == INVALID_HANDLE_VALUE) return;
    do {
        wstring n = d.cFileName; if (n == L"." || n == L"..") continue;
        if (d.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) { if (depth < 6) ScanInf(dir + L"\\" + n, out, depth + 1); }
        else if (n.size() > 4 && Upper(n.substr(n.size() - 4)) == L".INF") LoadInf(dir + L"\\" + n, out);
    } while (FindNextFileW(h, &d));
    FindClose(h);
}

struct Dev { wstring name; vector<wstring> ids; ULONG problem; };

static vector<Dev> DevicesWithoutDriver() {
    vector<Dev> r; HDEVINFO s = SetupDiGetClassDevsW(0, 0, 0, DIGCF_ALLCLASSES | DIGCF_PRESENT); if (s == INVALID_HANDLE_VALUE) return r;
    SP_DEVINFO_DATA d = { sizeof d };
    for (DWORD i = 0; SetupDiEnumDeviceInfo(s, i, &d); i++) {
        ULONG st = 0, pr = 0; if (CM_Get_DevNode_Status(&st, &pr, d.DevInst, 0) != CR_SUCCESS) continue;
        if (!(st & DN_HAS_PROBLEM) || pr == CM_PROB_DISABLED) continue;
        Dev v; v.problem = pr; wchar_t b[8192]; DWORD n;
        for (DWORD prop : { SPDRP_HARDWAREID, SPDRP_COMPATIBLEIDS })
            if (SetupDiGetDeviceRegistryPropertyW(s, &d, prop, 0, (BYTE *)b, sizeof b - 4, &n)) { b[n / 2] = 0; for (wchar_t *p = b; *p; p += wcslen(p) + 1) v.ids.push_back(Upper(p)); }
        if (SetupDiGetDeviceRegistryPropertyW(s, &d, SPDRP_DEVICEDESC, 0, (BYTE *)b, sizeof b, 0)) v.name = b;
        if (!v.ids.empty()) r.push_back(v);
    }
    SetupDiDestroyDeviceInfoList(s); return r;
}

static int MatchDrivers(const vector<Inf> &infs, std::set<wstring> &done) {
    int total = 0;
    for (int pass = 0; pass < 4; pass++) {          // VMD/RAID 控制器装好后会冒出新设备，所以要多扫几遍
        std::set<wstring> todo;
        for (auto &d : DevicesWithoutDriver()) {
            const Inf *best = nullptr; size_t rank = (size_t)-1;
            for (auto &f : infs) for (size_t i = 0; i < d.ids.size() && i <= rank; i++)
                if (f.ids.count(d.ids[i])) { if (i < rank || !best || f.ver > best->ver) { rank = i; best = &f; } break; }
            if (pass == 0) Log(L"无驱动设备（代码 %lu）%ls %ls -> %ls", d.problem, d.ids[0].c_str(), d.name.c_str(), best ? best->path.c_str() : L"没有匹配的驱动");
            if (best && !done.count(best->path)) todo.insert(best->path);
        }
        if (todo.empty()) break;
        for (auto &p : todo) {
            done.insert(p);
            DWORD rc = Run(L"drvload.exe \"" + p + L"\"", 60000);
            if (rc) { Log(L"drvload 返回 0x%lX，改用 pnputil", rc); rc = Run(L"pnputil.exe /add-driver \"" + p + L"\" /install", 90000); }
            Log(L"加载驱动 %ls  结果 0x%lX", p.c_str(), rc); total++;
        }
        Sleep(1500);
    }
    return total;
}

// ---------------------------------------------------------------- 快捷方式
static wstring KnownDir(int csidl) { wchar_t p[MAX_PATH] = L""; SHGetFolderPathW(0, csidl | CSIDL_FLAG_CREATE, 0, 0, p); return p; }

static bool Link(const wstring &lnk, const wstring &target, const wstring &args = L"", const wstring &icon = L"", const wstring &dir = L"") {
    IShellLinkW *l = 0; IPersistFile *f = 0; HRESULT hr = CoCreateInstance(CLSID_ShellLink, 0, CLSCTX_INPROC_SERVER, IID_IShellLinkW, (void **)&l);
    if (FAILED(hr)) return false;
    l->SetPath(target.c_str()); if (!args.empty()) l->SetArguments(args.c_str());
    l->SetWorkingDirectory((dir.empty() ? target.substr(0, target.find_last_of(L'\\')) : dir).c_str());
    if (!icon.empty()) { auto v = Split(icon, L','); l->SetIconLocation(v[0].c_str(), v.size() > 1 ? _wtoi(v[1].c_str()) : 0); }
    SHCreateDirectoryExW(0, lnk.substr(0, lnk.find_last_of(L'\\')).c_str(), 0);
    if (SUCCEEDED(hr = l->QueryInterface(IID_IPersistFile, (void **)&f))) { hr = f->Save(lnk.c_str(), TRUE); f->Release(); }
    l->Release(); return SUCCEEDED(hr);
}

// 每行：位置 | 名称 | 目标 | 参数 | 图标     位置 = D 桌面 / S 开始菜单 / A 桌面出现后自动运行，可以组合
static vector<wstring> g_auto;
static void Shortcuts() {
    wstring desk = KnownDir(CSIDL_DESKTOPDIRECTORY), prog = KnownDir(CSIDL_PROGRAMS); int ok = 0, bad = 0;
    for (auto &ln : Split(ReadText(wstring(BASE) + L"\\shortcuts.txt"), L'\n')) {
        wstring s = Trim(ln); if (s.empty() || s[0] == L'#') continue;
        auto v = Split(s, L'|'); if (v.size() < 3) continue;
        for (auto &x : v) x = Trim(x);
        v.resize(5);
        wstring t = Expand(v[2]);
        if (!Exists(t)) { Log(L"快捷方式目标不存在：%ls", t.c_str()); bad++; continue; }
        wstring leaf = v[1].substr(v[1].find_last_of(L'\\') + 1);
        if (v[0].find(L'D') != wstring::npos) ok += Link(desk + L"\\" + leaf + L".lnk", t, Expand(v[3]), Expand(v[4]));
        if (v[0].find(L'A') != wstring::npos) g_auto.push_back(L"\"" + t + L"\" " + Expand(v[3]));
        if (v[0].find(L'S') != wstring::npos) ok += Link(prog + L"\\" + v[1] + L".lnk", t, Expand(v[3]), Expand(v[4]));
    }
    Log(L"快捷方式 %d 个，目标缺失 %d 个（桌面 %ls）", ok, bad, desk.c_str());
}

// 桌面挂件（工具窗口，例如桌面硬件信息）启动得比较慢，会盖住先出现的窗口。等它的窗口出来后放到紧贴桌面的一层；普通程序不处理
static DWORD WINAPI SinkThread(void *proc) {
    struct Find { DWORD pid; HWND h; } f = { GetProcessId(proc), 0 };
    for (int i = 0; i < 300 && !f.h && WaitForSingleObject(proc, 200) == WAIT_TIMEOUT; i++)
        EnumWindows([](HWND h, LPARAM l) -> BOOL { auto f = (Find *)l; DWORD p; GetWindowThreadProcessId(h, &p); if (p != f->pid || !IsWindowVisible(h) || !(GetWindowLongW(h, GWL_EXSTYLE) & WS_EX_TOOLWINDOW)) return TRUE; f->h = h; return FALSE; }, (LPARAM)&f);
    for (int i = 0; f.h && i < 3; i++) {                                         // 有的挂件显示后还会调整一次位置，多放几遍
        HWND desk = FindWindowW(L"Progman", 0), above = desk ? GetWindow(desk, GW_HWNDPREV) : 0;
        if (above && above != f.h) SetWindowPos(f.h, above, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        Sleep(400);
    }
    CloseHandle(proc); return 0;
}

static void AutoRun() {
    vector<HANDLE> v;
    for (auto &c : g_auto) { HANDLE p = 0; Log(L"自动运行 %ls", c.c_str()); if (Run(c, 0, SW_SHOWNORMAL, &p) == (DWORD)-1 || !p) continue; if (HANDLE t = CreateThread(0, 0, SinkThread, p, 0, 0)) v.push_back(t); else CloseHandle(p); }
    if (!v.empty()) WaitForMultipleObjects((DWORD)std::min<size_t>(v.size(), MAXIMUM_WAIT_OBJECTS), v.data(), TRUE, 4000);       // 先让挂件就位，再弹后面的窗口
    for (auto h : v) CloseHandle(h);
}

// ---------------------------------------------------------------- 外置内容：<卷>:\JYPE\{Drivers,Tools,Startup.cmd}
static void ExternalTools() {
    wstring desk = KnownDir(CSIDL_DESKTOPDIRECTORY);
    for (auto &v : Volumes()) {
        wstring t = v + L"\\JYPE\\Tools"; if (!Exists(t)) continue;
        Link(desk + L"\\外置工具 (" + v.substr(0, 1) + L" 盘).lnk", L"X:\\Tools\\Explorer++\\Explorer++.exe", L"\"" + t + L"\"", L"X:\\Windows\\System32\\imageres.dll,3");
        Log(L"外置工具 %ls", t.c_str());
    }
}

// ---------------------------------------------------------------- 安装盘里的系统镜像
static vector<Image> FindImages() {
    vector<Image> r; wchar_t boot = BootDrive(); Log(L"启动盘 %lc:", boot ? boot : L'?');
    for (auto &v : Volumes()) for (const wchar_t *f : { L"install.wim", L"install.esd", L"install.swm" }) {
        Image im; if (!ReadImage(v + L"\\sources\\" + f, im)) continue;
        im.boot = boot == v[0]; Log(L"安装镜像 %ls（%ls，%u 个索引%ls）", im.path.c_str(), im.name.c_str(), im.count, im.boot ? L"，启动盘" : L""); r.push_back(im); break;
    }
    return r;
}

static void InstallLinks(const vector<Image> &v) {
    wstring desk = KnownDir(CSIDL_DESKTOPDIRECTORY);
    for (auto &im : v) {
        wstring n = im.count > 1 ? L"Windows" : im.name; for (auto &c : n) if (wcschr(L"\\/:*?\"<>|", c)) c = L' ';
        Link(desk + L"\\安装 " + n + L" (" + im.path.substr(0, 1) + L" 盘).lnk", L"X:\\JYPE\\jypeinit.exe", L"/install \"" + im.path + L"\"", wstring(WinNTSetup()) + L",0");
    }
}

// 打开 WinNTSetup 并填好安装源。它只会写 2011 签名的引导，所以装完由 afterinstall.cmd 按本机固件补写正确的引导
static int Install(const wstring &path) {
    Image im; if (!ReadImage(path, im)) { MessageBoxW(0, (L"读不到系统镜像：\n" + path).c_str(), L"JYPE", MB_ICONERROR); return 1; }
    wstring c = wstring(WinNTSetup()) + L" NT6 -source:\"" + path + L"\""; if (im.count == 1) c += L" -wimindex:1";
    wchar_t sp[8] = L"", wp[8] = L""; DWORD a = sizeof sp, b = sizeof wp;             // 刚由 jydisk 初始化过的硬盘，直接填好分区
    if (!RegGetValueW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\JYPE", L"SysPart", RRF_RT_REG_SZ, 0, sp, &a) && !RegGetValueW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\JYPE", L"WinPart", RRF_RT_REG_SZ, 0, wp, &b)
        && Exists(wstring(sp) + L":\\") && Exists(wstring(wp) + L":\\")) c += wstring(L" -syspart:") + sp + L": -tempdrive:" + wp + L":";
    c += L" -runafter:X:\\JYPE\\afterinstall.cmd"; Log(L"启动安装：%ls", c.c_str());
    return Run(c, 0, SW_SHOWNORMAL) == (DWORD)-1;
}

// 固件状态：1 = UEFI，2 = Secure Boot 开启，4 = db 含 CA 2023，8 = dbx 吊销了 PCA 2011。供批处理用 errorlevel 读取
static int Firmware() {
    HANDLE tk; TOKEN_PRIVILEGES tp = { 1 };
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES, &tk)) { LookupPrivilegeValueW(0, SE_SYSTEM_ENVIRONMENT_NAME, &tp.Privileges[0].Luid); tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED; AdjustTokenPrivileges(tk, FALSE, &tp, 0, 0, 0); CloseHandle(tk); }
    vector<char> b(1 << 20); int r = 0;
    auto has = [&](DWORD n, const char *s) { std::string k(s); return std::search(b.begin(), b.begin() + n, k.begin(), k.end()) != b.begin() + n; };
    DWORD n = GetFirmwareEnvironmentVariableW(L"SecureBoot", L"{8be4df61-93ca-11d2-aa0d-00e098032b8c}", b.data(), (DWORD)b.size());
    if (n || GetLastError() != ERROR_INVALID_FUNCTION) r |= 1;
    if (n && b[0] == 1) r |= 2;
    n = GetFirmwareEnvironmentVariableW(L"db", L"{d719b2cb-3d3a-4596-a3bc-dad00e67656f}", b.data(), (DWORD)b.size()); if (n && has(n, "Windows UEFI CA 2023")) r |= 4;
    n = GetFirmwareEnvironmentVariableW(L"dbx", L"{d719b2cb-3d3a-4596-a3bc-dad00e67656f}", b.data(), (DWORD)b.size()); if (n && has(n, "Microsoft Windows Production PCA 2011")) r |= 8;
    return r;
}

// 启动管理器内置的安全版本号（主版本），没有则为 0
static int BootSvn(const wchar_t *f) {
    HMODULE m = LoadLibraryExW(f, 0, LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE); if (!m) return 0;
    HRSRC r = FindResourceW(m, L"BOOTMGRSECURITYVERSIONNUMBER", RT_RCDATA); int v = 0;
    if (r && SizeofResource(m, r) == 4) v = *(DWORD *)LockResource(LoadResource(m, r)) >> 16;
    FreeLibrary(m); return v;
}

typedef int(WINAPI *MBT)(HWND, LPCWSTR, LPCWSTR, UINT, WORD, DWORD);
static bool StartupHook() {                          // 安装器入口：默认 5 秒后运行，可取消
    for (auto &v : Volumes()) {
        wstring s = v + L"\\JYPE\\Startup.cmd"; if (!Exists(s)) continue;
        Log(L"发现启动脚本 %ls", s.c_str());
        auto mb = (MBT)GetProcAddress(GetModuleHandleW(L"user32.dll"), "MessageBoxTimeoutW");
        wstring t = L"即将运行：\n\n" + s + L"\n\n5 秒后自动开始，点“取消”跳过。";
        if (mb && mb(0, t.c_str(), L"JYPE 自动启动", MB_OKCANCEL | MB_ICONINFORMATION | MB_TOPMOST | MB_SETFOREGROUND, 0, 5000) == IDCANCEL) { Log(L"用户取消"); return false; }
        SetEnvironmentVariableW(L"JYPE_ROOT", (v + L"\\JYPE").c_str());
        Run(L"cmd.exe /c \"" + s + L"\"", 0, SW_SHOWNORMAL); return true;      // 只运行第一个，启动介质优先
    }
    return false;
}

static int DriversOnly() {
    vector<Inf> infs; ScanInf(L"X:\\Drivers", infs);
    for (auto &v : Volumes()) ScanInf(v + L"\\JYPE\\Drivers", infs);
    std::set<wstring> done; int n = MatchDrivers(infs, done); size_t left = DevicesWithoutDriver().size();
    wchar_t b[256]; _snwprintf(b, 255, L"加载了 %d 个驱动。\n仍有 %u 个设备没有驱动。\n\n详细记录：%ls", n, (unsigned)left, LOGFILE);
    MessageBoxW(0, b, L"JYPE 驱动扫描", MB_ICONINFORMATION); return 0;
}

// 自检（在任何 Windows 上运行）：列出每个 INF 解析出的硬件 ID 数量和样例，构建时用来确认没有驱动匹配不到
static int SelfTest(const wchar_t *dir, const wchar_t *out) {
    vector<Inf> infs; ScanInf(dir, infs); wstring s;
    for (auto &f : infs) s += f.path + L"|" + std::to_wstring(f.ids.size()) + L"|" + std::to_wstring(f.ver) + L"|" + (f.ids.empty() ? L"" : *f.ids.begin()) + L"\r\n";
    std::string u(s.size() * 3 + 1, 0); int n = WideCharToMultiByte(CP_UTF8, 0, s.c_str(), (int)s.size(), &u[0], (int)u.size(), 0, 0);
    HANDLE f = CreateFileW(out, GENERIC_WRITE, 0, 0, CREATE_ALWAYS, 0, 0); DWORD w; WriteFile(f, u.data(), n, &w, 0); CloseHandle(f); return 0;
}

// 启动流程会装驱动、建快捷方式、接管桌面，绝不能在普通 Windows 里执行
static bool InsidePE() {
    wchar_t w[MAX_PATH] = L""; GetSystemWindowsDirectoryW(w, MAX_PATH); HKEY k;
    if (towupper(w[0]) != L'X') return false;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SYSTEM\\CurrentControlSet\\Control\\MiniNT", 0, KEY_READ, &k)) return false;
    RegCloseKey(k); return true;
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, LPWSTR args, int) {
    if (__argc == 4 && !wcscmp(__wargv[1], L"--selftest")) return SelfTest(__wargv[2], __wargv[3]);
    if (!InsidePE()) return 2;
    if (__argc == 2 && !wcscmp(__wargv[1], L"/firmware")) return Firmware();
    if (__argc == 3 && !wcscmp(__wargv[1], L"/svn")) return BootSvn(__wargv[2]);
    if (__argc == 3 && !wcscmp(__wargv[1], L"/install")) return Install(__wargv[2]);
    if (__argc > 1 && wcscmp(__wargv[1], L"/drivers")) return 3;
    InitializeCriticalSection(&g_cs); CoInitializeEx(0, COINIT_APARTMENTTHREADED);
    if (wcsstr(args, L"/drivers")) return DriversOnly();

    HANDLE ready = CreateEventW(0, TRUE, FALSE, 0);
    CloseHandle(CreateThread(0, 0, SplashThread, ready, 0, 0)); WaitForSingleObject(ready, 5000);

    Status(L"正在初始化系统与网络…");
    Log(L"wpeinit 返回 %lu", Run(L"wpeinit.exe", 120000));
    Run(L"wpeutil.exe UpdateBootInfo", 15000);

    Status(L"正在匹配硬盘与网卡驱动…");
    vector<Inf> infs; std::set<wstring> done;
    ScanInf(L"X:\\Drivers\\storage", infs); MatchDrivers(infs, done);           // 先让硬盘出来，再扫外置驱动
    ScanInf(L"X:\\Drivers", infs);
    for (auto &v : Volumes()) ScanInf(v + L"\\JYPE\\Drivers", infs);
    Log(L"驱动索引 %u 个 INF", (unsigned)infs.size());
    MatchDrivers(infs, done);
    Run(L"net.exe start wlansvc", 15000);

    Status(L"正在准备桌面…");
    Shortcuts(); ExternalTools(); vector<Image> images = FindImages(); InstallLinks(images);
    DWORD foreign = Run(wstring(JYDISK) + L" /scan", 60000);                        // 有 Linux / macOS 分区才在桌面放图标
    if (foreign > 0 && foreign < 100) Link(KnownDir(CSIDL_DESKTOPDIRECTORY) + L"\\Linux、macOS 分区.lnk", JYDISK, L"/mount", L"X:\\Windows\\System32\\imageres.dll,31");
    int fw = Firmware(); Log(L"固件：%ls，Secure Boot %ls，CA 2023 %ls，PCA 2011 %ls", fw & 1 ? L"UEFI" : L"BIOS", fw & 2 ? L"开" : L"关", fw & 4 ? L"已信任" : L"未信任", fw & 8 ? L"已吊销" : L"未吊销");

    bool first = true;
    for (int fast = 0;;) {                                                       // 桌面退出就重新拉起
        HANDLE p = 0; DWORD t0 = GetTickCount();
        Run(L"X:\\Tools\\WinXShell\\WinXShell.exe -winpe", 0, SW_SHOWNORMAL, &p);
        if (first) { first = false; Sleep(2500); if (g_splash) PostMessageW(g_splash, WM_CLOSE, 0, 0); Log(L"桌面已启动，开机 %.1f 秒", GetTickCount64() / 1000.0); AutoRun();
            // 从安装盘启动时直接打开安装界面（只是填好安装源，选分区和开始都由用户点）；有 Startup.cmd 则让它接管
            if (!StartupHook()) { Run(wstring(JYDISK) + L" /check", INFINITE, SW_SHOWNORMAL); for (auto &im : images) if (im.boot) { Install(im.path); break; } } }
        if (p) { WaitForSingleObject(p, INFINITE); CloseHandle(p); }
        fast = GetTickCount() - t0 < 5000 ? fast + 1 : 0; Log(L"桌面已退出，重新启动");
        if (fast >= 3) { Log(L"桌面连续启动失败，改用命令行"); Run(L"cmd.exe /k title JYPE", INFINITE, SW_SHOWMAXIMIZED); fast = 0; }
    }
}
