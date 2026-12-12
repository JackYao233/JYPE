@echo off
rem 给已部署的 Windows 写入 EFI 启动文件
rem   bootfiles.cmd <系统盘符> <EFI 分区盘符> <auto|2023|2011>
rem auto：固件信任 Windows UEFI CA 2023 就用 2023 版，否则用 2011 版
setlocal enabledelayedexpansion
set W=%~1
set S=%~2
set K=%~3
set W=%W:~0,1%
set S=%S:~0,1%
start "" /wait X:\JYPE\jypeinit.exe /firmware
set FW=%errorlevel%
rem 看注册表而不是环境变量：本脚本可能由模拟运行的 x64 程序启动，那时环境变量会显示 AMD64
set BOOTEFI=bootx64.efi
reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v PROCESSOR_ARCHITECTURE | findstr /i "ARM64" >nul && set BOOTEFI=bootaa64.efi
set /a UEFI=FW ^& 1, DB23=FW ^& 4
if "%K%"=="auto" (set K=2011& if not %DB23%==0 set K=2023)
echo 固件状态 %FW%，使用 %K% 版启动文件，系统 %W%:，EFI 分区 %S%:

if "%K%"=="2011" (
  bcdboot %W%:\Windows /s %S%: /f UEFI /l zh-CN
  exit /b !errorlevel!
)

rem 2023：系统自带 EX 文件时先按微软的方式写入，字体和语言资源会一起更新
set HAVE=0
if exist %W%:\Windows\Boot\EFI_EX\bootmgfw_EX.efi set HAVE=1
if %HAVE%==1 (bcdboot %W%:\Windows /s %S%: /f UEFI /l zh-CN /bootex) else (bcdboot %W%:\Windows /s %S%: /f UEFI /l zh-CN)
if errorlevel 1 exit /b 1

rem PE 自带的启动管理器安全版本号更高时换成它：本机能用它启动 PE，就能用它启动系统
set NEW=X:\Windows\Boot\EFI_EX\bootmgfw_EX.efi
start "" /wait X:\JYPE\jypeinit.exe /svn %NEW%
set VN=%errorlevel%
start "" /wait X:\JYPE\jypeinit.exe /svn %S%:\EFI\Microsoft\Boot\bootmgfw.efi
set VO=%errorlevel%
echo 安全版本号：系统自带 %VO%，PE 自带 %VN%
if %HAVE%==1 if %VO% geq %VN% exit /b 0
attrib -r -h -s %S%:\EFI\Microsoft\Boot\bootmgfw.efi >nul
attrib -r -h -s %S%:\EFI\Boot\%BOOTEFI% >nul 2>nul
copy /y %NEW% %S%:\EFI\Microsoft\Boot\bootmgfw.efi >nul || exit /b 1
if not exist %S%:\EFI\Boot md %S%:\EFI\Boot
copy /y %NEW% %S%:\EFI\Boot\%BOOTEFI% >nul || exit /b 1
for %%l in (zh-CN en-US) do if exist %S%:\EFI\Microsoft\Boot\%%l copy /y X:\Windows\Boot\EFI_EX\%%l\bootmgfw_EX.efi.mui %S%:\EFI\Microsoft\Boot\%%l\bootmgfw.efi.mui >nul
echo 已换用 PE 自带的启动管理器（CA 2023，SVN %VN%）
exit /b 0
