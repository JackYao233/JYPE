# 需要自行准备的组件

仓库里不包含下面这些文件。“版本”是构建 261210 时实际使用的版本，其他版本没有测试过。

目录名和主程序文件名必须与表里一致，因为 `config\shortcuts.txt` 和 `src\` 里写的是这些路径。缺少某个工具时构建不会报错，只是 PE 里没有对应的图标。标 **必需** 的不能缺。

## 构建工具：`build\bin\`

| 文件 | 版本 | 来源 |
|---|---|---|
| `wimlib-imagex.exe`、`libwim-15.dll` **必需** | 1.13.3-BETA1 | <https://wimlib.net> |

## PE 里的工具：`tools\`

`tools\` 对应 PE 里的 `X:\Tools`。不需要的文件由 `config\jype.toml` 的 `exclude` 排除。

| 目录和主程序 | 版本 | 来源 |
|---|---|---|
| `WinXShell\WinXShell.exe` **必需**：桌面外壳 | 20.20.10.10 | 外壳部分的源码：<https://github.com/slorelee/PExplorer> |
| `WinNTSetup\WinNTSetup_x64.exe` **必需**：系统安装 | 5.4.2 | 作者 JFX 在 [MSFN 论坛](https://msfn.org/board/topic/149612-winntsetup-v53/)的主题 |
| `Explorer++\Explorer++.exe` **必需**：文件管理器 | 1.3.5.531 | <https://github.com/derceg/explorerplusplus> |
| `7-Zip\`（`7zFM.exe`、`7z.dll` 等）**必需**：读取 ext、HFS+、APFS 也靠它 | 25.01 | <https://7-zip.org> |
| `JYDisk\`（见下文）**必需** | | |
| `PENetwork\PENetwork.exe`：网络和 Wi-Fi | 0.59.B12 | <https://www.penetworkmanager.de> |
| `DiskGenius\DiskGenius.exe`：分区和数据恢复 | 5.4.1 | <https://www.diskgenius.cn> |
| `Dism++\Dism++x64.exe` | 10.1.1001.10 | <https://github.com/Chuyu-Team/Dism-Multi-language> |
| `CrystalDiskInfo\DiskInfo64S.exe` | 8.17.7 | <https://crystalmark.info> |
| `CrystalDiskMark\DiskMark64S.exe` | 8.0.4 | <https://crystalmark.info> |
| `wimlib\`：PE 里的命令行工具 | 1.13.3-BETA1 | <https://wimlib.net> |
| `Misc\CPUZ.exe` | 1.94.8 | <https://www.cpuid.com/softwares/cpu-z.html> |
| `Misc\MemTest.exe` | 1.0 | <https://www.techpowerup.com/memtest64/> |
| `Misc\PWEdit.exe`（NTPWEdit，改名） | 0.7 | <http://cdslow.org.ru/en/ntpwedit/> |
| `Misc\BOOTICE.exe` | 2016.06.17 | 作者 Pauly |
| `Misc\NTBOOTautofix.exe` | | |
| `Ghost\Ghost64.exe`、`GhostExp64.exe` | 12.0.0.11331 | Broadcom 的商业软件，需要自己的授权 |

### 要改的配置

**WinXShell**：不改的话，桌面上的“此电脑”打不开，壁纸也不会按分辨率适配。

| 文件 | 键 | 改成 |
|---|---|---|
| `WinXShell.jcfg` | `3rd_filename` | `X:\\Tools\\Explorer++\\Explorer++.exe` |
| `WinXShell.jcfg` | `::WP` | `X:\\JYPE\\wallpaper.jpg` |
| `WinXShell.zh-CN.jcfg` | `::第3方文件管理器` | `X:\\Tools\\Explorer++\\Explorer++.exe` |
| `WinXShell.zh-CN.jcfg` | `::桌面壁纸` | `X:\\JYPE\\wallpaper.jpg` |

**PENetwork**：在 `PENetwork.ini` 的 `[PENetwork]` 段修改，让它打开后直接显示主窗口。

```ini
UseProfileSelect=No
UseProfileCountdown=No
UseStartCountdown=No
Debug=No
ShowMain=Yes
StartToTray=No
```

**公开分发镜像之前**，请清理工具自己留下的记录。例如 `Dism++\Config\Config.ini` 的 `[Dism++\ImageFiles]` 和 `[Dism++\MountPaths]` 会保存最近打开过的文件路径，里面可能有用户名。

### `tools\JYDisk\`

| 文件 | 来自 |
|---|---|
| `winfsp-x64.dll`、`winfsp-x64.sys` | [winfsp-2.2.26323.msi](https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi) |
| `btrfs.sys` | [btrfs-1.10.zip](https://github.com/maharmstone/btrfs/releases/download/v1.10/btrfs-1.10.zip) |

不用安装，在下载目录里用 7-Zip 解出来再改名：

```powershell
& 'C:\Program Files\7-Zip\7z.exe' e winfsp-2.2.26323.msi FILE.winfsp_x64.dll.x64 winfsp_x64.sys
& 'C:\Program Files\7-Zip\7z.exe' e btrfs-1.10.zip amd64\btrfs.sys
Rename-Item FILE.winfsp_x64.dll.x64 winfsp-x64.dll
Rename-Item winfsp_x64.sys winfsp-x64.sys
```

SHA-256：

```text
91d033a687cfa43504c2a8d399e241929f754856668842ded8815fad2e3b00d7  winfsp-x64.dll
1b4a44a8f84578fee2a0968b0489d470707d758dd44580661f6c3466854bb1d1  winfsp-x64.sys
3c46f0f82726e374cec3d2e36defd2c672c68903895a510a29762f6f93866797  btrfs.sys
```

`jydisk.exe` 由构建脚本编译后放进去。

## 驱动：`drivers\`

每个驱动一个子目录，放解压后的 INF、SYS 和 CAT，目录名随意。启动时按硬件 ID 匹配，只加载本机需要的。

| 目录 | 去向 |
|---|---|
| `drivers\storage\` | 进 WIM，最先加载 |
| `drivers\net\` | 进 WIM |
| `drivers\external\` | 放到 U 盘的 `\JYPE\Drivers`，适合体积大的驱动 |

硬盘驱动来自 [Microsoft Update Catalog](https://www.catalog.update.microsoft.com)，文件名里 `_` 后面的部分就是 SHA-1：

| 驱动 | 版本 | 下载 |
|---|---|---|
| Intel VMD | 20.3.1.1005 | [cab](https://catalog.s.download.windowsupdate.com/d/msdownload/update/driver/drvs/2026/08/f7164f72-55db-4668-ac5e-d7a0f0024f0b_d0ca1d2f3181a11dae75981683c041a85c4a2d50.cab) |
| Intel VMD（Panther Lake） | 21.1.0.1006 | [cab](https://catalog.s.download.windowsupdate.com/c/msdownload/update/driver/drvs/2026/07/8ae95234-3c07-4618-9038-721a3ac0d30f_eb04251de2d1587ce3e71d17a25b8de6691e3f74.cab) |
| Intel VROC | 9.4.0.10037 | [cab](https://catalog.s.download.windowsupdate.com/d/msdownload/update/driver/drvs/2026/10/637466b9-a59f-4377-ac2b-a8841b8764fe_1082c8d6f7c5e5c9b5c95d1225195a10bd10dc23.cab) |
| AMD RAID（rcraid） | 9.5.0.201 | [cab](https://catalog.s.download.windowsupdate.com/d/msdownload/update/driver/drvs/2026/10/ebb6775d-9435-4b83-8a39-0b90bb9d526d_85ef3c41ee7f9a60238ba65390f353dee72c776c.cab) |
| AMD RAID（rcbottom） | 9.5.0.201 | [cab](https://catalog.s.download.windowsupdate.com/d/msdownload/update/driver/drvs/2026/10/8a763013-c7cf-4ac7-bd90-2d3bd5401119_b1ab6c458fdac75171e0dfcbfc409435a3558e62.cab) |

解压到各自的子目录，例如：

```powershell
& 'C:\Program Files\7-Zip\7z.exe' x 下载的文件.cab -odrivers\storage\intel-vmd-20.3.1.1005
```

网卡驱动分两部分：

- **系统自带的**：列在 `config\jype.toml` 的 `inbox`，构建时自动从 `install.wim` 提取，不用准备。
- **Intel Wi-Fi 新驱动**：23.160.0.4 放在 `drivers\net\`，支持 AX200、AX201、AX211 和 9000 系列；24.90.0.3 放在 `drivers\external\`，支持更新的型号。可以从 Intel 官网或 Microsoft Update Catalog 获取。

## 开源组件的许可

| 组件 | 许可 | 来源 |
|---|---|---|
| WinFsp 2.2 | GPL-3.0（附 FLOSS 例外） | <https://github.com/winfsp/winfsp> |
| WinBtrfs 1.10 | LGPL-3.0 | <https://github.com/maharmstone/btrfs> |
| 7-Zip 25.01 | LGPL-2.1，部分代码为 BSD 或有 unRAR 限制 | <https://7-zip.org> |
| wimlib 1.13.3 | GPL-3.0 或 LGPL-3.0 | <https://wimlib.net> |
| Explorer++ | GPL-3.0 | <https://github.com/derceg/explorerplusplus> |
| WinXShell（外壳部分） | LGPL-2.1 | <https://github.com/slorelee/PExplorer> |

其余工具是免费软件或商业软件，分发构建好的镜像之前，请先确认它们各自的条款。
