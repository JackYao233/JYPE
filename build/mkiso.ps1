# 用 Windows 自带的 IMAPI2 生成可启动 ISO（UEFI + BIOS），不依赖 ADK / oscdimg，也不需要管理员。
param(
    [Parameter(Mandatory)][string]$Source,      # 介质目录
    [Parameter(Mandatory)][string]$Output,      # 输出 ISO
    [string]$EfiBoot,                           # efisys_noprompt_EX.bin（CA 2023 签名）
    [string]$BiosBoot,                          # etfsboot.com，可省略
    [string]$Label = 'JYPE',
    [int]$FileSystems = 7                       # 1 = ISO9660，2 = Joliet，4 = UDF
)
$ErrorActionPreference = 'Stop'

if (-not ('JyIso' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
public static class JyIso {
    // PowerShell 会把 COM 对象包成 PSObject，IMAPI2 只接受 IDispatch 数组
    public static void SetBoot(object fs, object[] options) {
        object[] a = Array.ConvertAll(options, o => (object)new DispatchWrapper(o));
        fs.GetType().InvokeMember("BootImageOptionsArray", System.Reflection.BindingFlags.SetProperty, null, fs, new object[] { a });
    }
    public static void Save(object stream, string path, int blockSize, long blocks) {
        IStream s = (IStream)stream;
        byte[] buf = new byte[blockSize * 512];
        IntPtr read = Marshal.AllocHGlobal(4);
        try {
            using (FileStream f = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20)) {
                long left = (long)blockSize * blocks;
                while (left > 0) {
                    s.Read(buf, (int)Math.Min(left, buf.Length), read);
                    int n = Marshal.ReadInt32(read);
                    if (n <= 0) throw new IOException("ISO stream ended early");
                    f.Write(buf, 0, n); left -= n;
                }
            }
        } finally { Marshal.FreeHGlobal(read); }
    }
}
'@
}

function New-BootOption([string]$File, [int]$Platform) {
    $o = New-Object -ComObject IMAPI2FS.BootOptions
    $s = New-Object -ComObject ADODB.Stream
    $s.Type = 1                    # binary
    $s.Open()
    $s.LoadFromFile($File)
    $o.AssignBootImage($s)
    $o.PlatformId = $Platform      # 0 = BIOS，0xEF = UEFI
    $o.Emulation = 0               # no emulation
    $o.Manufacturer = 'JYPE'
    return $o
}

$fs = New-Object -ComObject IMAPI2FS.MsftFileSystemImage
$fs.FileSystemsToCreate = $FileSystems
$fs.UDFRevision = 0x102
$fs.FreeMediaBlocks = 0            # 不限制容量
$fs.VolumeName = $Label

$boot = @()
if ($BiosBoot) { $boot += New-BootOption $BiosBoot 0 }
if ($EfiBoot)  { $boot += New-BootOption $EfiBoot 0xEF }
if ($boot.Count) { [JyIso]::SetBoot($fs, [object[]]@($boot | ForEach-Object { $_.PSObject.BaseObject })) }

$fs.Root.AddTree($Source, $false)
$r = $fs.CreateResultImage()
[JyIso]::Save($r.ImageStream, $Output, $r.BlockSize, $r.TotalBlocks)
'{0}  {1:N1} MB' -f $Output, ((Get-Item $Output).Length / 1MB)
