// 用 7z.dll 解析 ext2/3/4、HFS+、APFS 分区，得到只读目录树和随机读取的文件流。
#pragma once
#include "disk.h"
#include <objidl.h>
#include <algorithm>
#include <list>
#include <map>
#include <unordered_map>
typedef UINT32 U32;

// ------------------------------------------------------------ 7-Zip 接口（只声明用到的）
#define Z7_IID(n, g, s) static const GUID n = { 0x23170F69, 0x40C1, 0x278A, { 0, 0, 0, g, 0, s, 0, 0 } }
Z7_IID(IID_ZProgress, 0, 5); Z7_IID(IID_ZInSeq, 3, 1); Z7_IID(IID_ZOutSeq, 3, 2); Z7_IID(IID_ZIn, 3, 3);
Z7_IID(IID_ZOpenCb, 6, 0x10); Z7_IID(IID_ZExtractCb, 6, 0x20); Z7_IID(IID_ZGetStream, 6, 0x40); Z7_IID(IID_ZArchive, 6, 0x60);
struct ZInSeq : IUnknown { virtual HRESULT WINAPI Read(void *, U32, U32 *) = 0; };
struct ZIn : ZInSeq { virtual HRESULT WINAPI Seek(INT64, U32, UINT64 *) = 0; };
struct ZOutSeq : IUnknown { virtual HRESULT WINAPI Write(const void *, U32, U32 *) = 0; };
struct ZOpenCb : IUnknown { virtual HRESULT WINAPI SetTotal(const UINT64 *, const UINT64 *) = 0; virtual HRESULT WINAPI SetCompleted(const UINT64 *, const UINT64 *) = 0; };
struct ZExtractCb : IUnknown {
    virtual HRESULT WINAPI SetTotal(UINT64) = 0; virtual HRESULT WINAPI SetCompleted(const UINT64 *) = 0;
    virtual HRESULT WINAPI GetStream(U32, ZOutSeq **, INT32) = 0; virtual HRESULT WINAPI PrepareOperation(INT32) = 0; virtual HRESULT WINAPI SetOperationResult(INT32) = 0;
};
struct ZArchive : IUnknown {
    virtual HRESULT WINAPI Open(ZIn *, const UINT64 *, ZOpenCb *) = 0; virtual HRESULT WINAPI Close() = 0; virtual HRESULT WINAPI GetNumberOfItems(U32 *) = 0;
    virtual HRESULT WINAPI GetProperty(U32, PROPID, PROPVARIANT *) = 0; virtual HRESULT WINAPI Extract(const U32 *, U32, INT32, ZExtractCb *) = 0;
    virtual HRESULT WINAPI GetArchiveProperty(PROPID, PROPVARIANT *) = 0;
    virtual HRESULT WINAPI GetNumberOfProperties(U32 *) = 0; virtual HRESULT WINAPI GetPropertyInfo(U32, BSTR *, PROPID *, VARTYPE *) = 0;
    virtual HRESULT WINAPI GetNumberOfArchiveProperties(U32 *) = 0; virtual HRESULT WINAPI GetArchivePropertyInfo(U32, BSTR *, PROPID *, VARTYPE *) = 0;
};
struct ZGetStream : IUnknown { virtual HRESULT WINAPI GetStream(U32, ZInSeq **) = 0; };
enum { zPath = 3, zIsDir = 6, zSize = 7, zCTime = 10, zATime = 11, zMTime = 12, zPosix = 53, zSymLink = 54, zFree = 57, zVolName = 59, zIsAlt = 63, zIsAux = 64 };

template <class T> struct Ref { T *p = nullptr; Ref() {} ~Ref() { if (p) p->Release(); } Ref(const Ref &) = delete; T *operator->() { return p; } operator bool() const { return p; } };

#define Z_UNKNOWN(T, ...) LONG rc = 1; ULONG WINAPI AddRef() override { return InterlockedIncrement(&rc); } \
    ULONG WINAPI Release() override { LONG r = InterlockedDecrement(&rc); if (!r) delete this; return r; } \
    HRESULT WINAPI QueryInterface(REFIID i, void **o) override { for (const GUID &g : { IID_IUnknown, __VA_ARGS__ }) if (i == g) { *o = static_cast<T *>(this); AddRef(); return S_OK; } *o = 0; return E_NOINTERFACE; }

// 分区窗口 + 块缓存
struct PartStream : ZIn {
    Z_UNKNOWN(ZIn, IID_ZInSeq, IID_ZIn)
    virtual ~PartStream() {}
    RawDisk d; u64 base = 0, size = 0, pos = 0; static const DWORD B = 262144;
    struct Blk { u64 n; vector<BYTE> b; }; std::list<Blk> lru; std::unordered_map<u64, std::list<Blk>::iterator> idx;
    HRESULT WINAPI Read(void *buf, U32 n, U32 *done) override {
        U32 t = 0;
        while (n && pos < size) {
            u64 k = pos / B; auto it = idx.find(k);
            if (it == idx.end()) {
                Blk b; b.n = k; b.b.resize((size_t)std::min<u64>(B, size - k * B)); if (!d.read(base + k * B, b.b.data(), (DWORD)b.b.size())) { if (done) *done = t; return HRESULT_FROM_WIN32(GetLastError() ? GetLastError() : ERROR_READ_FAULT); }
                lru.push_front(std::move(b)); idx[k] = lru.begin(); if (lru.size() > 256) { idx.erase(lru.back().n); lru.pop_back(); }
            } else if (it->second != lru.begin()) lru.splice(lru.begin(), lru, it->second);
            auto &b = lru.front().b; size_t o = (size_t)(pos - k * B); U32 c = (U32)std::min<size_t>(n, b.size() - o); memcpy((BYTE *)buf + t, &b[o], c); t += c; n -= c; pos += c;
        }
        if (done) *done = t; return S_OK;
    }
    HRESULT WINAPI Seek(INT64 o, U32 w, UINT64 *np) override { INT64 p = w == 0 ? o : w == 1 ? (INT64)pos + o : (INT64)size + o; if (p < 0) return HRESULT_FROM_WIN32(ERROR_NEGATIVE_SEEK); pos = p; if (np) *np = pos; return S_OK; }
};
struct OpenCb : ZOpenCb {
    Z_UNKNOWN(ZOpenCb, IID_ZOpenCb)
    virtual ~OpenCb() {}
    HRESULT WINAPI SetTotal(const UINT64 *, const UINT64 *) override { return S_OK; } HRESULT WINAPI SetCompleted(const UINT64 *, const UINT64 *) override { return S_OK; }
};
struct MemOut : ZOutSeq {
    Z_UNKNOWN(ZOutSeq, IID_ZOutSeq)
    virtual ~MemOut() {}
    vector<BYTE> *v; MemOut(vector<BYTE> *p) : v(p) {}
    HRESULT WINAPI Write(const void *b, U32 n, U32 *d) override { v->insert(v->end(), (const BYTE *)b, (const BYTE *)b + n); if (d) *d = n; return S_OK; }
};
struct ExtractCb : ZExtractCb {
    Z_UNKNOWN(ZExtractCb, IID_ZProgress, IID_ZExtractCb)
    virtual ~ExtractCb() {}
    vector<BYTE> *v; INT32 result = -1; ExtractCb(vector<BYTE> *p) : v(p) {}
    HRESULT WINAPI SetTotal(UINT64) override { return S_OK; } HRESULT WINAPI SetCompleted(const UINT64 *) override { return S_OK; }
    HRESULT WINAPI GetStream(U32, ZOutSeq **o, INT32 m) override { *o = m ? nullptr : new MemOut(v); return S_OK; }
    HRESULT WINAPI PrepareOperation(INT32) override { return S_OK; } HRESULT WINAPI SetOperationResult(INT32 r) override { result = r; return S_OK; }
};

// ------------------------------------------------------------ 目录树
struct Node { wstring name; U32 parent = 0, item = ~0u; bool dir = false; u64 size = 0; FILETIME mt = {}, ct = {}, at = {}; std::string text; bool isText = false; vector<U32> kids; };

static int NameCmp(const wstring &a, const wstring &b) { return CompareStringOrdinal(a.c_str(), (int)a.size(), b.c_str(), (int)b.size(), TRUE) - CSTR_EQUAL; }
// Windows 不允许的字符换成全角，避免文件打不开
static wstring SafeName(wstring s) {
    static const wchar_t *bad = L"\\/:*?\"<>|", *good = L"＼／：＊？＂＜＞｜";
    for (auto &c : s) { if (c < 32) c = L'_'; else if (const wchar_t *p = wcschr(bad, c)) c = good[p - bad]; }
    if (!s.empty() && (s.back() == L' ' || s.back() == L'.')) s.back() = s.back() == L'.' ? L'．' : L'　';
    return s.empty() ? L"_" : s;
}

class SevenFs {
    HMODULE dll = 0; Ref<ZArchive> ar; Ref<ZGetStream> gs; PartStream *in = nullptr; std::unordered_map<wstring, U32> dirs; std::unordered_map<U32, wstring> links;
    static wstring Str(const PROPVARIANT &v) { return v.vt == VT_BSTR && v.bstrVal ? v.bstrVal : L""; }
    static u64 Num(const PROPVARIANT &v) { return v.vt == VT_UI8 ? v.uhVal.QuadPart : v.vt == VT_UI4 ? v.ulVal : v.vt == VT_I8 ? (u64)v.hVal.QuadPart : 0; }
    U32 dirOf(const wstring &path) {
        auto it = dirs.find(path); if (it != dirs.end()) return it->second;
        size_t p = path.rfind(L'\\'); U32 up = p == wstring::npos ? 0 : dirOf(path.substr(0, p));
        Node n; n.name = SafeName(p == wstring::npos ? path : path.substr(p + 1)); n.parent = up; n.dir = true; U32 id = (U32)nodes.size(); nodes.push_back(std::move(n)); nodes[up].kids.push_back(id); return dirs[path] = id;
    }
    U32 walk(U32 cur, const wstring &target, int depth) {          // 解析符号链接，返回节点号或 ~0
        if (depth > 16 || target.empty()) return ~0u; if (target[0] == L'/') cur = 0;
        size_t i = 0;
        while (i < target.size()) {
            size_t j = target.find(L'/', i); if (j == wstring::npos) j = target.size(); wstring s = target.substr(i, j - i); i = j + 1;
            if (s.empty() || s == L".") continue; if (s == L"..") { cur = nodes[cur].parent; continue; }
            U32 k = child(cur, SafeName(s)); if (k == ~0u) return ~0u;
            auto l = links.find(k); if (l != links.end()) { k = walk(nodes[k].parent, l->second, depth + 1); if (k == ~0u) return ~0u; }
            cur = k;
        }
        return cur;
    }
public:
    vector<Node> nodes; u64 total = 0, freeSpace = 0; wstring label, error;
    U32 child(U32 d, const wstring &name) const {
        auto &k = nodes[d].kids; auto it = std::lower_bound(k.begin(), k.end(), name, [&](U32 a, const wstring &n) { return NameCmp(nodes[a].name, n) < 0; });
        return it != k.end() && !NameCmp(nodes[*it].name, name) ? *it : ~0u;
    }
    U32 find(const wchar_t *path) const {
        U32 cur = 0; wstring p = path; size_t i = 0;
        while (i < p.size()) { size_t j = p.find(L'\\', i); if (j == wstring::npos) j = p.size(); if (j > i) { if (!nodes[cur].dir) return ~0u; cur = child(cur, p.substr(i, j - i)); if (cur == ~0u) return cur; } i = j + 1; }
        return cur;
    }
    bool open(const wstring &sevenZip, const wstring &disk, u64 off, u64 size, const wstring &fs) {
        dll = LoadLibraryW(sevenZip.c_str()); if (!dll) { error = L"加载 7z.dll 失败"; return false; }
        auto create = (HRESULT(WINAPI *)(const GUID *, const GUID *, void **))GetProcAddress(dll, "CreateObject");
        GUID cls = { 0x23170F69, 0x40C1, 0x278A, { 0x10, 0, 0, 1, 0x10, (BYTE)(fs == L"APFS" ? 0xC3 : fs == L"HFS+" ? 0xE3 : 0xC7), 0, 0 } };
        if (!create || create(&cls, &IID_ZArchive, (void **)&ar.p) || !ar) { error = L"这个 7z.dll 不支持 " + fs; return false; }
        in = new PartStream; if (!in->d.open(disk)) { error = L"打不开磁盘"; return false; }
        in->base = off; in->size = size ? size : in->d.size - off; total = in->size;
        OpenCb *cb = new OpenCb; UINT64 max = 1 << 20; HRESULT hr = ar->Open(in, &max, cb); cb->Release();
        if (hr != S_OK) { wchar_t b[96]; _snwprintf(b, 95, L"无法解析文件系统（0x%08lX），可能已损坏或加密", hr); error = b; return false; }
        ar->QueryInterface(IID_ZGetStream, (void **)&gs.p);
        PROPVARIANT v; auto prop = [&](U32 i, PROPID id) -> PROPVARIANT & { PropVariantInit(&v); ar->GetProperty(i, id, &v); return v; };
        auto aprop = [&](PROPID id) -> PROPVARIANT & { PropVariantInit(&v); ar->GetArchiveProperty(id, &v); return v; };
        label = Str(aprop(zVolName)); PropVariantClear(&v); freeSpace = Num(aprop(zFree)); PropVariantClear(&v);
        U32 count = 0; ar->GetNumberOfItems(&count); nodes.reserve(count + 16); Node root; root.dir = true; nodes.push_back(root); dirs[L""] = 0;
        for (U32 i = 0; i < count; i++) {
            bool skip = prop(i, zIsAlt).vt == VT_BOOL && v.boolVal; PropVariantClear(&v); if (skip) continue;
            skip = prop(i, zIsAux).vt == VT_BOOL && v.boolVal; PropVariantClear(&v); if (skip) continue;
            wstring path = Str(prop(i, zPath)); PropVariantClear(&v); if (path.empty()) continue;
            if (fs[0] == L'e' && (path.compare(0, 5, L"[SYS]") == 0 || path.compare(0, 9, L"[UNKNOWN]") == 0)) continue;       // 7-Zip 自己加的内部条目（日志、孤立节点）
            bool dir = prop(i, zIsDir).vt == VT_BOOL && v.boolVal; PropVariantClear(&v); U32 id, mode = (U32)Num(prop(i, zPosix)); PropVariantClear(&v);
            wstring l = Str(prop(i, zSymLink)); PropVariantClear(&v); if (!l.empty() || (mode & 0170000) == 0120000) dir = false;     // 7-Zip 会把指向目录的链接也报成目录
            if (dir) id = dirOf(path);
            else {
                U32 type = mode & 0170000; if (type && type != 0100000 && type != 0120000) continue;            // 设备、管道、套接字
                size_t p = path.rfind(L'\\'); U32 up = p == wstring::npos ? 0 : dirOf(path.substr(0, p));
                Node n; n.name = SafeName(p == wstring::npos ? path : path.substr(p + 1)); n.parent = up; id = (U32)nodes.size(); nodes.push_back(std::move(n)); nodes[up].kids.push_back(id);
                nodes[id].size = Num(prop(i, zSize)); PropVariantClear(&v); nodes[id].item = i;
                if (l.empty() && type == 0120000 && nodes[id].size < 4096) { vector<BYTE> b; if (extract(i, b)) l = Utf8((char *)b.data(), b.size()); }
                if (!l.empty()) links[id] = l;
            }
            Node &n = nodes[id];
            if (prop(i, zMTime).vt == VT_FILETIME) n.mt = v.filetime; PropVariantClear(&v); if (prop(i, zCTime).vt == VT_FILETIME) n.ct = v.filetime; PropVariantClear(&v); if (prop(i, zATime).vt == VT_FILETIME) n.at = v.filetime; PropVariantClear(&v);
            for (FILETIME *f : { &n.ct, &n.at }) if (!f->dwHighDateTime) *f = n.mt;
        }
        dirs.clear();
        auto sortKids = [&](Node &d) {                             // 排序；只有大小写不同的重名文件加后缀区分
            std::stable_sort(d.kids.begin(), d.kids.end(), [&](U32 a, U32 b) { return NameCmp(nodes[a].name, nodes[b].name) < 0; });
            bool again = false; for (size_t i = 1, c = 1; i < d.kids.size(); i++) if (!NameCmp(nodes[d.kids[i]].name, nodes[d.kids[i - 1]].name)) { nodes[d.kids[i]].name += L"~" + std::to_wstring(++c); again = true; } else c = 1;
            if (again) std::stable_sort(d.kids.begin(), d.kids.end(), [&](U32 a, U32 b) { return NameCmp(nodes[a].name, nodes[b].name) < 0; });
        };
        for (auto &n : nodes) if (n.dir) sortKids(n);
        // 指向文件的链接显示为目标文件；指向目录或失效的链接显示为写着目标路径的小文本，避免递归复制时死循环
        for (auto &l : links) {
            U32 t = walk(nodes[l.first].parent, l.second, 0); Node &n = nodes[l.first];
            if (t != ~0u && !nodes[t].dir && !links.count(t)) { n.size = nodes[t].size; n.item = nodes[t].item; }
            else { char u[2048]; int m = WideCharToMultiByte(CP_UTF8, 0, l.second.c_str(), -1, u, sizeof u, 0, 0); n.text = std::string("symlink -> ") + (m ? u : "") + "\r\n"; n.isText = true; n.size = n.text.size(); }
        }
        return true;
    }
    bool extract(U32 item, vector<BYTE> &out) { ExtractCb *c = new ExtractCb(&out); HRESULT hr = ar->Extract(&item, 1, 0, c); bool ok = hr == S_OK && c->result == 0; c->Release(); return ok; }

    // 打开的文件：优先用随机读取流；透明压缩的文件没有这种流，整个解到内存
    struct File { U32 node; ZIn *s = nullptr; vector<BYTE> mem; bool useMem = false; ~File() { if (s) s->Release(); } };
    bool openFile(U32 id, File &f) {
        f.node = id; Node &n = nodes[id]; if (n.dir) return true;
        if (n.isText) { f.mem.assign(n.text.begin(), n.text.end()); f.useMem = true; return true; }
        ZInSeq *q = nullptr; if (gs && gs->GetStream(n.item, &q) == S_OK && q) { q->QueryInterface(IID_ZIn, (void **)&f.s); q->Release(); if (f.s) return true; }
        if (n.size > (512u << 20)) return false; f.mem.reserve((size_t)n.size); f.useMem = true; return extract(n.item, f.mem);
    }
    bool readFile(File &f, u64 off, void *buf, U32 n, U32 *done) {
        *done = 0;
        if (f.useMem) { if (off >= f.mem.size()) return true; *done = (U32)std::min<u64>(n, f.mem.size() - off); memcpy(buf, &f.mem[(size_t)off], *done); return true; }
        if (f.s->Seek((INT64)off, 0, nullptr)) return false;
        while (n) { U32 k = 0; HRESULT hr = f.s->Read((BYTE *)buf + *done, n, &k); if (hr != S_OK) return false; if (!k) break; *done += k; n -= k; }
        return true;
    }
};
