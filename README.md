# JYPE

用于替换 Windows 安装盘 `sources\boot.wim` 的 x64 PE，基于 Windows 11 26300 WinRE。

## 下载

在 [Releases](https://github.com/JackYao233/JYPE/releases) 下载 **build 261210** 的 `boot.wim`。

本仓库用于发布构建产物。Release 仅提供 WIM，不包含完整 ISO、安装源、启动文件包或源码。

## 使用

将下载的 `boot.wim` 替换到 Windows 安装 U 盘的 `sources\boot.wim`。操作前备份原文件；系统安装源 `sources\install.wim`、`.esd` 或分卷 `.swm` 需要由安装盘自行提供。

**只替换 `boot.wim` 不保证通过 Secure Boot。** 启动还取决于安装盘的 `efi\boot\bootx64.efi` 和固件信任的证书。已吊销 2011 证书的机器需要合适的 CA 2023 启动文件；尚未信任 CA 2023 的旧机器需要匹配的 2011 版启动文件。这些启动文件不包含在本次 Release 中。

## 主要功能

- 启动后进入 PE 桌面，自动打开 WinNTSetup，并查找安装盘里的系统安装源。
- 新硬盘初始化：UEFI 使用 GPT，传统 BIOS 使用 MBR；仅列出符合条件的无分区内置硬盘。初始化会写入分区信息，请核对型号和容量。
- 通过 WinNTSetup 安装后，按固件情况补写引导文件。使用其他部署工具时，可运行桌面上的“引导修复 (UEFI)”。
- 支持只读访问 ext2/ext3/ext4、Btrfs、HFS+ 和 APFS。FileVault、T2 或 Apple 芯片设备的加密内置硬盘不支持读取。

## U 盘扩展

PE 启动时扫描各盘的 `\JYPE` 目录，启动盘优先：

| 路径 | 作用 |
|---|---|
| `\JYPE\Drivers\` | 解压后的 INF 驱动，按硬件 ID 加载 |
| `\JYPE\Tools\` | 外置工具入口 |
| `\JYPE\Startup.cmd` | 启动脚本，有 5 秒确认框；存在时接管自动启动流程 |

脚本中可用 `%JYPE_ROOT%` 获取该目录。

## 排查问题

- 启动日志：`X:\JYPE\jype.log`。
- 安装后补写引导日志：`X:\JYPE\afterinstall.log`。
- 未识别硬件时，将对应 INF 驱动放到 U 盘的 `\JYPE\Drivers`，再运行“重新扫描驱动”。
- 未内置 MediaTek Wi-Fi 和 Realtek 8852 系列驱动。

## 开源组件

| 组件 | 许可 | 来源 |
|---|---|---|
| WinFsp 2.2 | GPLv3（附 FLOSS 例外） | https://github.com/winfsp/winfsp |
| WinBtrfs 1.10 | LGPLv3 | https://github.com/maharmstone/btrfs |
| 7-Zip 25.01 | LGPL / BSD | https://7-zip.org |
| wimlib | GPLv3 | https://wimlib.net |
