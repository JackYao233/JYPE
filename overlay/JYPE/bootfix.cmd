@echo off
setlocal enabledelayedexpansion
title JYPE UEFI 引导修复
set MODE_ARG=%~1
set W=%~2
set CHOICE=%~3
echo ============================================================
echo   JYPE UEFI 引导修复
echo   为已安装的 Windows 重建 EFI 启动文件和启动菜单
echo ============================================================
echo.
set N=0
for %%d in (C D E F G H I J K L M N O P Q R S T U V W Y Z) do if exist %%d:\Windows\System32\winload.efi (
  set /a N+=1
  echo   %%d:\Windows
  if not defined FIRST set FIRST=%%d
)
if %N%==0 (echo 没有找到 Windows。请先在 DiskGenius 里给系统分区分配盘符。& goto end)
echo.
if not defined W (set W=!FIRST!& set /p W=请输入系统所在盘符 [!FIRST!]：)
set W=%W:~0,1%
if not exist %W%:\Windows\System32\winload.efi (echo %W%: 上没有 Windows。& goto end)

echo.
echo 选择启动文件的签名：
echo   A. 自动判断（推荐），按本机固件信任的证书选择
echo   1. Windows UEFI CA 2023   新证书，已吊销 2011 的机器必须用这个
echo   2. Windows PCA 2011       没有更新过 Secure Boot 证书的旧机器用这个
echo.
if not defined CHOICE (set CHOICE=A& set /p CHOICE=请选择 [A]：)
set SIG=auto
if "%CHOICE%"=="1" set SIG=2023
if "%CHOICE%"=="2" set SIG=2011

rem 找出系统盘所在磁盘上的 EFI 分区，临时挂到一个空闲盘符
(echo select volume %W%& echo detail volume) > "%TEMP%\bf1.txt"
set DISK=
for /f "tokens=2,3" %%a in ('diskpart /s "%TEMP%\bf1.txt" ^| findstr /r /c:"^\* "') do if not defined DISK set DISK=%%b
if not defined DISK (echo 无法确定 %W%: 所在的磁盘。& goto end)
(echo select disk %DISK%& echo list partition) > "%TEMP%\bf2.txt"
set PART=
for /f "tokens=2,3" %%a in ('diskpart /s "%TEMP%\bf2.txt" ^| findstr /i /c:"系统" /c:"System"') do if not defined PART set PART=%%a
if not defined PART (echo 磁盘 %DISK% 上没有 EFI 系统分区。如果是 MBR 磁盘，请改用“引导修复 ^(传统^)”。& goto end)
set S=
for %%d in (S R Q P O N M L K J I H G F E) do if not defined S if not exist %%d:\ set S=%%d
(echo select disk %DISK%& echo select partition %PART%& echo assign letter=%S%) > "%TEMP%\bf3.txt"
diskpart /s "%TEMP%\bf3.txt" >nul

echo.
echo   系统：%W%:\Windows    EFI 分区：磁盘 %DISK% 分区 %PART%    签名：%SIG%
if /i not "%MODE_ARG%"=="/auto" (
  set /p GO=按回车开始写入，输入 N 取消：
  if /i "!GO!"=="N" goto clean
)
call X:\JYPE\bootfiles.cmd %W% %S% %SIG%
if errorlevel 1 (echo 写入失败。) else (echo 引导修复完成。)

:clean
(echo select disk %DISK%& echo select partition %PART%& echo remove letter=%S%) > "%TEMP%\bf4.txt"
diskpart /s "%TEMP%\bf4.txt" >nul
:end
echo.
if /i not "%MODE_ARG%"=="/auto" pause
