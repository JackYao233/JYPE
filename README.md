# JYPE

一个用来安装定制版 Windows 的 PE，直接替换安装盘里的 `sources\boot.wim`，有 x64 和 ARM64 两个版本。以 Windows 11 26300 自带的 WinRE 为基底构建，支持 Windows UEFI CA 2023 签名的新 Secure Boot。

另有一个给老电脑用的 [2003 版](docs/2003.md)，以 Windows Server 2003 为基底，只能自己构建。

| 新硬盘自动初始化 | 安装源和分区自动填好 | 只读打开 Linux、macOS 分区 |
|---|---|---|
| ![初始化新硬盘](docs/images/new-disk.png) | ![WinNTSetup](docs/images/winntsetup.png) | ![Linux 和 macOS 分区](docs/images/linux-macos.png) |

## 功能

- **直达安装**：启动后自动打开 WinNTSetup，并填好安装盘里的 `install.wim`、`.esd` 或分卷 `.swm`。
- **新硬盘初始化**：发现没有分区的内置硬盘时，询问是否自动分区和格式化。
- **新 Secure Boot**：PE 用 CA 2023 签名的启动文件启动。系统装完后，按本机固件写入 2023 或 2011 版启动文件。
- **Linux 和 macOS 分区**：只读打开 ext2/3/4、Btrfs、HFS+ 和 APFS。
- **桌面硬件信息**：桌面右上角显示处理器、内存、硬盘、网络和启动模式。
- **硬盘和网络驱动**：Intel VMD / VROC、AMD RAID，以及常见的有线网卡和 Wi-Fi，按硬件 ID 加载。
- **自动扩展**：在 U 盘的 `\JYPE` 目录里放驱动、工具或启动脚本，不用重新构建。
- **构建方便**：不需要管理员权限，不挂载镜像，也不改动本机系统。

## 下载和使用

> [!WARNING]
> 初始化硬盘和安装系统都会清除数据。操作前请备份，并核对硬盘型号和容量。

在 [Releases](../../releases) 下载对应的镜像：x64 电脑用 `boot.wim`，ARM64 电脑用 `boot-arm64.wim`（下载后改名为 `boot.wim`）。替换 Windows 安装 U 盘里的 `sources\boot.wim`，并先备份原文件。`install.wim` 由你的安装盘提供，架构要与 PE 一致。

**只替换 `boot.wim`，不一定能通过新的 Secure Boot。** 这取决于安装盘上的 `efi\boot\bootx64.efi` 由哪张证书签名。老安装盘里的这个文件是 2011 签名，在已经吊销 2011 证书的机器上无法启动。要连启动文件一起换，请[从源码构建](#从源码构建)，再用 `make_disc.py` 生成安装盘。

启动后的流程：

1. 进入 PE 桌面。有未分区的内置硬盘时，询问是否初始化。
2. 自动打开 WinNTSetup，安装源已经填好。刚初始化过硬盘的话，引导分区和系统分区也会填好；否则自己选择。
3. 安装完成后自动补写启动文件，记录在 `X:\JYPE\afterinstall.log`。

用 Dism++、Ghost 等其他方式部署时不会自动补写，装完请运行桌面上的“引导修复 (UEFI)”。

### 初始化新硬盘

| 启动方式 | 建立的分区 |
|---|---|
| UEFI | GPT：EFI 300 MB、保留分区 16 MB、系统分区 |
| 传统 BIOS | MBR：一个活动主分区 |

可以选择系统分区的大小，剩余空间作数据分区。手动入口是桌面上的“初始化新硬盘”，开始菜单的“磁盘工具”里也有。

- U 盘、启动盘和已有分区的硬盘不会列出来。整块盘就是一个 Linux、macOS、LUKS 或 LVM 卷的，也不会列出来。
- 没有分区但有残留数据的硬盘默认不勾选，勾选时会再次确认。
- 判断是否空盘靠抽样读取，不是全盘扫描。盘上只剩零星数据时，可能被当成空盘。

### 打开 Linux 和 macOS 分区

发现这类分区时，桌面会出现“Linux、macOS 分区”图标。挂载后分配普通盘符，**全部只读**。

| 文件系统 | 支持情况 |
|---|---|
| ext2 / ext3 / ext4 | 只读挂载。需要写入或格式化时用 DiskGenius |
| Btrfs | 只读挂载，重启前不能卸载 |
| HFS+、APFS | 只读挂载。不支持加密的卷，包括 FileVault，以及带 T2 或 Apple 芯片的 Mac 内置硬盘 |
| XFS、F2FS、ReiserFS、LUKS、LVM2、swap | 只识别类型，不能挂载 |

- 指向文件的软链接显示为目标文件，指向目录的软链接显示为写着目标路径的小文件。
- Windows 不允许的字符显示成全角；只有大小写不同的重名文件，后一个加 `~2`。
- 脚本里可以用 `X:\Tools\JYDisk\jydisk.exe /mountall` 一次挂载全部。

### 在 U 盘上扩展

PE 启动时扫描每个盘的 `\JYPE` 目录，启动盘优先：

| 路径 | 作用 |
|---|---|
| `\JYPE\Drivers\` | 附加驱动，放解压后的 INF 目录。只加载本机需要的 |
| `\JYPE\Tools\` | 外置工具，桌面上会出现“外置工具”入口 |
| `\JYPE\Startup.cmd` | 启动后自动运行，有 5 秒确认框。它会接管流程，不再检查新硬盘和打开 WinNTSetup |

`Startup.cmd` 里可以用 `%JYPE_ROOT%` 取得所在的 `\JYPE` 目录：

```bat
@echo off
start "" "%JYPE_ROOT%\Installer\Setup.exe"
```

## 启动菜单和 UEFI 工具

用 `make_disc.py` 生成的安装盘和纯 PE 的 ISO（x64 版），开机先显示 5 秒 Windows 启动管理器菜单，然后进 PE。菜单是英文的。

- **内存测试**：在菜单里按 Tab 切到“Tools”，选 **Windows Memory Diagnostic**。这是 Windows 自带、微软签名的程序，开着 Secure Boot 也能用。测完会自动重启，结果在 PE 里看不到，但测试中发现错误会直接显示在屏幕上。
- **UEFI Shell**：没有微软签名，**只能关掉 Secure Boot 后使用**。开机进主板自己的启动菜单，选“从文件启动”（Boot from a file），或 AMI 主板的“Launch EFI Shell from filesystem device”：
  - U 盘：根目录的 `shellx64.efi`，ARM64 版是 `shellaa64.efi`；
  - 光盘：选卷标为 `EFISECTOR` 的卷，里面的 `SHELLX64.EFI`，ARM64 版是 `SHELLA64.EFI`。
- ARM64 安装盘没有内存诊断，所以 ARM64 版不显示这个菜单。

Windows 启动管理器只能启动微软签名的程序，所以 UEFI Shell 不在这个菜单里。

## Secure Boot

构建后 `out\usb` 里有两个启动文件：

| 文件 | 签名 | 适用 |
|---|---|---|
| `efi\boot\bootx64.efi`（默认） | Windows UEFI CA 2023 | 信任新证书的机器，包括已经吊销 2011 证书的 |
| `efi\boot\bootx64_ca2011.efi` | Microsoft Windows Production PCA 2011 | 固件里还没有 2023 证书的旧机器。改名为 `bootx64.efi` 覆盖默认文件 |

不确定机器属于哪种时，先用默认的，提示签名或安全启动错误再换另一个。

## ARM64 版

适用于骁龙等 ARM64 电脑，以及苹果芯片 Mac 上的虚拟机。界面和功能与 x64 版相同，只能安装 ARM64 的 Windows，只支持 UEFI 启动。

- **工具怎么运行**：7-Zip、CPU-Z、wimlib、启动程序和磁盘工具是 ARM64 原生版；其余工具是 x64 版，靠 Windows 自带的模拟运行，启动会慢一些。
- **没有的工具**：传统 BIOS 引导修复，ARM64 上用不到。
- **网卡**：ARM64 的 Windows 没有自带 Wi-Fi 驱动。内置的只有 Realtek、ASIX 的 USB / 2.5G 有线网卡和 USB 网络共享。其他网卡把 ARM64 驱动放进 U 盘的 `\JYPE\Drivers`。安装系统本身不需要网络。
- **启动文件**：`efi\boot\bootaa64.efi` 是 2023 签名，`bootaa64_ca2011.efi` 是备用的 2011 签名。

## 老电脑版（2003）

给奔腾 4 及更老、只有传统 BIOS 的电脑用，以 Windows Server 2003 R2 SP2 为基底，可以刻成光盘或做成 U 盘，有 DOS 版 Ghost 启动菜单、网络、TestDisk 等工具。初代奔腾、128 MB 内存就能运行。里面有 Windows Server 2003 和需要自备授权的软件，**本项目不发布它的镜像**，构建方法和限制见 [docs/2003.md](docs/2003.md)。

## 从源码构建

本仓库只有源码和配置，**不包含** Windows 文件、第三方工具和驱动，需要自己准备。

### 环境

- Windows 10 或 11 x64，Python 3.12 或更新版本，不需要安装其他 Python 包
- [7-Zip](https://7-zip.org)
- UCRT 版的 MinGW-w64，例如 [WinLibs](https://winlibs.com) 的 UCRT 版（测试用 GCC 15.2）
- Windows 11 x64 **简体中文** ISO，里面要有 `sources\install.wim`（测试用 26300.9457）
- 约 15 GB 剩余空间；生成安装盘时，另需安装盘 ISO 大小的 2.1 倍

### 步骤

1. 编辑 `config\jype.toml` 的 `[source]`，填写 ISO、`g++.exe` 和 `7z.exe` 的路径。
2. 按 [docs/components.md](docs/components.md) 把 wimlib、工具和驱动放到指定目录。
3. 构建：

   ```powershell
   python build\build.py
   ```

   第一次会从 ISO 提取文件，时间较长。调试时加 `--fast` 跳过最大压缩。
4. 做成安装盘，原 ISO 不会改动：

   ```powershell
   python build\make_disc.py "D:\原安装盘.iso"
   ```

   加 `--noprompt` 可以去掉“按任意键从光盘启动”。已经做好的安装 U 盘，把 `out\usb` 里的**内容**复制到根目录，覆盖同名文件即可。

| 产物 | 用途 |
|---|---|
| `out\boot.wim` | PE 镜像 |
| `out\JYPE_x64.iso`、`out\JYPE_ARM64.iso` | 不带系统镜像的纯 PE，测试或维护用 |
| `out\usb\` | 要覆盖到安装盘上的全部文件 |
| `out\<原名>_JYPE.iso` | `make_disc.py` 生成的安装盘 |

### 构建 ARM64 版

在 x64 电脑上就能构建，另外需要：

- Windows 11 **Arm64** 简体中文 ISO，微软官网的 [Arm64 下载页](https://www.microsoft.com/software-download/windows11arm64)提供（测试用 26300.9457）
- [llvm-mingw](https://github.com/mstorsjo/llvm-mingw/releases) 的 `ucrt-x86_64` 版（测试用 20261202）

在 `config\jype.arm64.toml` 里填好路径，按 [components.md](docs/components.md#arm64-版) 准备 `tools-arm64\`，然后：

```powershell
python build\build.py --arch arm64
python build\make_disc.py "D:\ARM64安装盘.iso" --arch arm64
```

产物在 `out\arm64\`，纯 PE 的 ISO 是 `out\JYPE_ARM64.iso`，不会影响 x64 版。`tools\` 里的通用工具两个版本共用。

`build\vmtest_arm.py` 用 QEMU 在 x64 电脑上模拟 ARM64 电脑启动 ISO。它是纯软件模拟，比真机慢很多，只适合检查能不能启动。

### 自定义

| 想改什么 | 改哪里 |
|---|---|
| 基底 ISO、内置网卡驱动、工具里排除的文件 | `config\jype.toml`，ARM64 版是 `config\jype.arm64.toml` |
| 从 WinRE 里删掉的文件 | `config\remove.txt` |
| 从完整 Windows 补进来的文件 | `config\add_from_windows.txt`，ARM64 版另加 `add_from_windows.arm64.txt` |
| 32 位程序支持 | `config\wow64.txt`，清空即去掉 |
| 桌面、开始菜单和开机自动运行的程序 | `config\shortcuts.txt`，位置里带 `A` 的会自动运行 |
| 注册表 | `config\registry.reg` |
| 壁纸 | `overlay\Windows\Web\Wallpaper\Windows\img0.jpg` |
| 启动流程、磁盘功能 | `src\jypeinit.cpp`、`src\jydisk.cpp` |

改过 `remove.txt` 或 `add_from_windows.txt` 之后，运行依赖检查，列出缺失的 DLL 和函数：

```powershell
python build\depcheck.py
```

### 在虚拟机里测试

`build\vmtest.py` 会新建一次性的 VMware Workstation 虚拟机，只使用新建的虚拟磁盘：

```powershell
python build\vmtest.py start --iso out\JYPE_x64.iso --mode new
python build\vmtest.py shot --out shot.png
python build\vmtest.py stop
```

`--mode new` 模拟已吊销 2011 证书的固件，`--mode old` 模拟不认 2023 证书的固件，`--mode off` 关闭 Secure Boot。

> [!CAUTION]
> `jypeinit.exe` 和 `jydisk.exe` 是给 PE 用的，会加载驱动、改写磁盘。程序会检查自己是否在 PE 里运行，但仍然不要在日常使用的系统里直接运行，请用虚拟机测试。

## 目录结构

```text
build\      构建、制盘、依赖检查和虚拟机测试脚本；build_2003.py 等是 2003 版的
config\     构建配置：精简列表、补充文件、注册表、快捷方式；nt5\ 是 2003 版的
docs\       第三方组件清单和截图
drivers\    第三方驱动（自行准备）
overlay\    直接覆盖到镜像里的文件：引导脚本、壁纸
src\        jypeinit（启动流程）和 jydisk（磁盘初始化、外部分区）的源码；nt5\ 是 2003 版的
tools\      第三方工具（自行准备）
tools-arm64\、drivers-arm64\   ARM64 版专用的工具和驱动（自行准备）
```

`cache\`、`work\` 和 `out\` 在构建时自动生成，已经写进 `.gitignore`。

## 测试情况

目前只在虚拟机里测试过（x64 版用 VMware Workstation，ARM64 版用 QEMU），**还没有在实体机上验证**。

- 已测试：UEFI（信任新证书或只信任旧证书）和传统 BIOS 启动；NVMe、SATA、LSI、PVSCSI 硬盘；2 GB 内存；从空硬盘到装好系统并启动的完整流程；各类外部分区的文件内容校验。
- ARM64 版：在 QEMU 模拟的 ARM64 电脑里测试过启动、硬盘初始化、各个工具、HFS+ / APFS / Btrfs 挂载。从空硬盘安装 Windows 11 能完成并从硬盘启动，但模拟器太慢，只等到首次设置之前的“准备就绪”。网卡和 Secure Boot 没有测试。
- 未测试：Intel VMD / VROC、AMD RAID 和 Wi-Fi 驱动在真实硬件上的表现。
- 没有内置 MediaTek Wi-Fi 和 Realtek 8852 系列驱动，需要时放进 `\JYPE\Drivers`。
- 启动菜单、Windows 内存诊断和 UEFI Shell：在 VMware 里测试过（Secure Boot 开和关），ARM64 版的 UEFI Shell 只核对了文件，没有实际启动。
- 2003 版：见 [docs/2003.md](docs/2003.md#已知限制)。

## 排查问题

- **启动和驱动加载**：看 `X:\JYPE\jype.log`，也可以从“开始菜单 → 系统工具 → JYPE 启动日志”打开。没有驱动的设备都列在里面。
- **认不到硬盘或网卡**：把对应的 INF 目录放进 U 盘的 `\JYPE\Drivers`，再运行“重新扫描驱动”。
- **装好的系统无法启动**：先看 `X:\JYPE\afterinstall.log`，再运行“引导修复 (UEFI)”。

## 许可

本仓库自己编写的代码以 [GPL-3.0](LICENSE) 发布。

`jydisk` 使用了 WinFsp：WinFsp - Windows File System Proxy, Copyright (C) Bill Zissimopoulos，<https://github.com/winfsp/winfsp>。`src\winfsp` 里的头文件和导入库来自该项目，其中 `fsctl.h` 为了能用 GCC 编译做过修改，许可见 [src/winfsp/License.txt](src/winfsp/License.txt)。

Windows、第三方工具和驱动的版权归各自的权利人所有，不在本仓库的许可范围内，使用和分发时请遵守它们各自的条款。完整清单见 [docs/components.md](docs/components.md)。本项目与微软没有关联。
