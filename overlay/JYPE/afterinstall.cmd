@echo off
rem WinNTSetup 装完系统后自动调用（-runafter）。它通过环境变量给出盘符：_syspart 引导分区，_tempdrive 系统分区
set LOG=X:\JYPE\afterinstall.log
echo ==== %date% %time%  syspart=%_syspart%  tempdrive=%_tempdrive% >> %LOG%
if not defined _tempdrive exit /b
if not defined _syspart exit /b
if not exist %_syspart%\EFI\Microsoft\Boot\bootmgfw.efi (echo 引导分区上没有 EFI 启动文件，按传统 BIOS 处理 >> %LOG%& exit /b)
call X:\JYPE\bootfiles.cmd %_tempdrive% %_syspart% auto >> %LOG% 2>&1
if errorlevel 1 (
  echo 写入失败 >> %LOG%
  start "JYPE" cmd /c "echo 系统已安装，但写入启动文件时出错。& echo 重启前请先运行桌面上的“引导修复 (UEFI)”。& pause"
)
