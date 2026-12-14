// JYPE 2003 程序共用的运行时补丁。所有给 2003 PE 编译的程序都要链接这个文件。
//
// 编译器：llvm-mingw 的 msvcrt 版（cache\tc\llvm-mingw-20261202-msvcrt-x86_64），链接系统自带的 msvcrt.dll。
// 参数（缺一不可）：
//   i686-w64-mingw32-clang++ -march=i586 -O2 -s -municode -D__USE_MINGW_ANSI_STDIO=0
//     -fno-exceptions -fno-rtti -fno-asynchronous-unwind-tables -nostdlib++
//     -Wl,--disable-runtime-pseudo-reloc,--major-os-version,5,--minor-os-version,0,--major-subsystem-version,5,--minor-subsystem-version,0
//   -march=i586                    初代奔腾起都能跑：不产生 CMOV、MMX、SSE
//   -D__USE_MINGW_ANSI_STDIO=0     printf 走系统 msvcrt；mingw 自带的格式化代码是按奔腾 4 编译的，含 SSE2
//   -nostdlib++、不用异常和 RTTI     预编译的 libc++ 既含 SSE2，又调用 Vista 才有的 SRW 锁等 API，不能用 std::
//   子系统版本 5.0                  默认是 6.0，2003 会拒绝运行
// 图形界面程序加 -mwindows，但入口仍写 wmain，不要写 wWinMain：mingw 用来转调 wWinMain 的 wmain 也含 CMOV。
// 编好后用 build\nt5check.py 检查，要求：导入的函数 2003 都有，SSE/MMX/CMOV 指令为 0。
//
// 这个文件替换 mingw 启动代码里两处会用到新指令的函数：
// 1. 伪重定位处理函数含 CMOV（奔腾 Pro 起才有）。链接参数 --disable-runtime-pseudo-reloc 保证程序里没有伪重定位，换成空函数
// 2. _fpreset 会无条件执行 ldmxcsr（SSE 指令），奔腾 II、奔腾 MMX、K6、早期 Athlon 上一启动就崩溃
//    （QEMU 模拟初代奔腾实测：退出码 0xC000001D 非法指令）。换成只重置 x87：fninit 后控制字设为 0x27F
//    （53 位精度、就近舍入、屏蔽全部异常），与 msvcrt 的默认值相同
extern "C" void _pei386_runtime_relocator(void) {}
extern "C" void _fpreset(void) {
    unsigned short cw = 0x27F;
    __asm__ __volatile__("fninit\n\tfldcw %0" : : "m"(cw));
}
