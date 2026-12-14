// JYPE 2003 内存盘驱动：开机时在内存里建一个 FAT16 盘，挂成 B:，用作临时目录（TEMP）。
// 光盘模式下系统盘只读，没有它很多程序（解压、安装程序）因为写不了临时文件而失败。
//
// 传统（非 PnP）驱动，Start = 1 由内核在开机时加载。大小取物理内存的 1/8，最多 64 MB；内存不到 96 MB 时只给 4 MB；
// 4 MB 是下限：再小簇数就不到 4085，Windows 会把它当 FAT12 读，数据就乱了；
// 服务键下 Parameters\SizeMB 可指定大小。内存取自分页池（PE 没有页面文件，分页池不会被换出），
// 分配失败就减半重试。B: 不经过挂载管理器，直接建 DOS 设备名，不会和硬盘分区的盘符冲突。
//
// 编译（build_2003.py 的 compile_driver）：i686-w64-mingw32-clang -march=i586 -O2 -ffreestanding -nostdlib
//   -Wl,--subsystem,native:5.0,--entry,_DriverEntry@8,--image-base,0x10000 -lntoskrnl
#include <ntddk.h>
#include <ntdddisk.h>

#define SECTOR 512
#define SPT 32                   // 假想的几何参数：每道 32 扇区、2 个磁头，总扇区数取 64 的整数倍
#define HEADS 2
#define TAG 'dRyJ'

NTSYSAPI NTSTATUS NTAPI ZwQuerySystemInformation(ULONG cls, PVOID buf, ULONG len, PULONG ret);

static UCHAR *disk;
static ULONG sectors;            // 总扇区数

static NTSTATUS done(PIRP irp, NTSTATUS st, ULONG_PTR info) {
    irp->IoStatus.Status = st; irp->IoStatus.Information = info;
    IoCompleteRequest(irp, IO_NO_INCREMENT);
    return st;
}

static NTSTATUS NTAPI DispatchSuccess(PDEVICE_OBJECT dev, PIRP irp) { (void)dev; return done(irp, STATUS_SUCCESS, 0); }

static NTSTATUS NTAPI DispatchReadWrite(PDEVICE_OBJECT dev, PIRP irp) {
    (void)dev;
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(irp);
    ULONG len = s->Parameters.Read.Length;                         // Read 和 Write 的参数布局相同
    LONGLONG off = s->Parameters.Read.ByteOffset.QuadPart;
    LONGLONG size = (LONGLONG)sectors * SECTOR;
    if (off < 0 || (off & (SECTOR - 1)) || (len & (SECTOR - 1)) || off + len > size) return done(irp, STATUS_INVALID_PARAMETER, 0);
    if (!len) return done(irp, STATUS_SUCCESS, 0);
    UCHAR *buf = (UCHAR *)MmGetSystemAddressForMdlSafe(irp->MdlAddress, NormalPagePriority);
    if (!buf) return done(irp, STATUS_INSUFFICIENT_RESOURCES, 0);
    if (s->MajorFunction == IRP_MJ_READ) RtlCopyMemory(buf, disk + off, len);
    else RtlCopyMemory(disk + off, buf, len);
    return done(irp, STATUS_SUCCESS, len);
}

static NTSTATUS NTAPI DispatchIoctl(PDEVICE_OBJECT dev, PIRP irp) {
    (void)dev;
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(irp);
    ULONG outlen = s->Parameters.DeviceIoControl.OutputBufferLength;
    PVOID out = irp->AssociatedIrp.SystemBuffer;
    LONGLONG size = (LONGLONG)sectors * SECTOR;
    switch (s->Parameters.DeviceIoControl.IoControlCode) {
    case IOCTL_DISK_GET_DRIVE_GEOMETRY: {
        if (outlen < sizeof(DISK_GEOMETRY)) return done(irp, STATUS_BUFFER_TOO_SMALL, 0);
        DISK_GEOMETRY *g = (DISK_GEOMETRY *)out;
        g->Cylinders.QuadPart = sectors / (SPT * HEADS); g->MediaType = FixedMedia;
        g->TracksPerCylinder = HEADS; g->SectorsPerTrack = SPT; g->BytesPerSector = SECTOR;
        return done(irp, STATUS_SUCCESS, sizeof(DISK_GEOMETRY));
    }
    case IOCTL_DISK_GET_PARTITION_INFO: {
        if (outlen < sizeof(PARTITION_INFORMATION)) return done(irp, STATUS_BUFFER_TOO_SMALL, 0);
        PARTITION_INFORMATION *p = (PARTITION_INFORMATION *)out; RtlZeroMemory(p, sizeof *p);
        p->PartitionLength.QuadPart = size; p->PartitionNumber = 1; p->PartitionType = PARTITION_FAT_16;
        p->RecognizedPartition = TRUE;
        return done(irp, STATUS_SUCCESS, sizeof(PARTITION_INFORMATION));
    }
    case IOCTL_DISK_GET_PARTITION_INFO_EX: {
        if (outlen < sizeof(PARTITION_INFORMATION_EX)) return done(irp, STATUS_BUFFER_TOO_SMALL, 0);
        PARTITION_INFORMATION_EX *p = (PARTITION_INFORMATION_EX *)out; RtlZeroMemory(p, sizeof *p);
        p->PartitionStyle = PARTITION_STYLE_MBR; p->PartitionLength.QuadPart = size; p->PartitionNumber = 1;
        p->Mbr.PartitionType = PARTITION_FAT_16; p->Mbr.RecognizedPartition = TRUE;
        return done(irp, STATUS_SUCCESS, sizeof(PARTITION_INFORMATION_EX));
    }
    case IOCTL_DISK_GET_LENGTH_INFO: {
        if (outlen < sizeof(GET_LENGTH_INFORMATION)) return done(irp, STATUS_BUFFER_TOO_SMALL, 0);
        ((GET_LENGTH_INFORMATION *)out)->Length.QuadPart = size;
        return done(irp, STATUS_SUCCESS, sizeof(GET_LENGTH_INFORMATION));
    }
    case IOCTL_DISK_CHECK_VERIFY: case IOCTL_STORAGE_CHECK_VERIFY: case IOCTL_STORAGE_CHECK_VERIFY2:
    case IOCTL_DISK_IS_WRITABLE: case IOCTL_DISK_VERIFY: case IOCTL_DISK_SET_PARTITION_INFO:
    case IOCTL_DISK_MEDIA_REMOVAL: case IOCTL_STORAGE_MEDIA_REMOVAL:
        return done(irp, STATUS_SUCCESS, 0);
    }
    return done(irp, STATUS_INVALID_DEVICE_REQUEST, 0);
}

static void put16(UCHAR *p, ULONG v) { p[0] = (UCHAR)v; p[1] = (UCHAR)(v >> 8); }
static void put32(UCHAR *p, ULONG v) { put16(p, v); put16(p + 2, v >> 16); }

// 格式化成 FAT16：1 个保留扇区、2 份 FAT、512 个根目录项。每簇扇区数让簇数落在 FAT16 的范围（4085～65524）
static void format(void) {
    ULONG spc = 1, rootsec = 512 * 32 / SECTOR;
    while (sectors / spc > 65000) spc *= 2;
    ULONG fatsz = ((sectors / spc + 2) * 2 + SECTOR - 1) / SECTOR;
    RtlZeroMemory(disk, (1 + 2 * fatsz + rootsec) * SECTOR);          // 分页池新分配的内存不保证是零
    UCHAR *b = disk;
    b[0] = 0xEB; b[1] = 0x3C; b[2] = 0x90; RtlCopyMemory(b + 3, "MSDOS5.0", 8);
    put16(b + 11, SECTOR); b[13] = (UCHAR)spc; put16(b + 14, 1); b[16] = 2; put16(b + 17, 512);
    put16(b + 19, sectors < 65536 ? sectors : 0); b[21] = 0xF8; put16(b + 22, fatsz);
    put16(b + 24, SPT); put16(b + 26, HEADS); put32(b + 28, 0); put32(b + 32, sectors < 65536 ? 0 : sectors);
    b[36] = 0x80; b[38] = 0x29; put32(b + 39, 0x4A595244);
    RtlCopyMemory(b + 43, "RAMDISK    ", 11); RtlCopyMemory(b + 54, "FAT16   ", 8);
    b[510] = 0x55; b[511] = 0xAA;
    for (int i = 0; i < 2; i++) {                                        // FAT 开头两项：介质描述符、结束标记
        UCHAR *f = disk + (1 + i * fatsz) * SECTOR; f[0] = 0xF8; f[1] = 0xFF; f[2] = 0xFF; f[3] = 0xFF;
    }
    UCHAR *root = disk + (1 + 2 * fatsz) * SECTOR;                      // 根目录第一项：卷标
    RtlCopyMemory(root, "RAMDISK    ", 11); root[11] = 0x08;
}

static ULONG size_mb(PUNICODE_STRING regpath) {
    ULONG mb = 0, zero = 0;
    RTL_QUERY_REGISTRY_TABLE q[2]; RtlZeroMemory(q, sizeof q);
    q[0].Flags = RTL_QUERY_REGISTRY_DIRECT; q[0].Name = L"SizeMB"; q[0].EntryContext = &mb;
    q[0].DefaultType = REG_DWORD; q[0].DefaultData = &zero; q[0].DefaultLength = sizeof zero;
    WCHAR path[260]; UNICODE_STRING p = { 0, sizeof path, path };
    RtlCopyUnicodeString(&p, regpath); RtlAppendUnicodeToString(&p, L"\\Parameters");
    RtlQueryRegistryValues(RTL_REGISTRY_ABSOLUTE, path, q, 0, 0);
    if (mb) return mb < 4 ? 4 : mb;
    struct { ULONG Reserved, TimerResolution, PageSize, NumberOfPhysicalPages, rest[7]; } bi;   // 长度必须正好是 44 字节，否则调用失败
    if (NT_SUCCESS(ZwQuerySystemInformation(0, &bi, sizeof bi, 0))) {   // 0 = SystemBasicInformation
        mb = (ULONG)((ULONGLONG)bi.NumberOfPhysicalPages * bi.PageSize / 8 / 1048576);
    }
    if (mb < 12) mb = 4;                                                 // 96 MB 以下的机器内存本来就紧（没有页面文件），只给最小的 4 MB
    if (mb > 64) mb = 64;
    return mb;
}

NTSTATUS NTAPI DriverEntry(PDRIVER_OBJECT drv, PUNICODE_STRING regpath) {
    for (ULONG mb = size_mb(regpath); mb >= 4; mb /= 2) {
        disk = (UCHAR *)ExAllocatePoolWithTag(PagedPool, mb * 1048576, TAG);
        if (disk) { sectors = mb * 1048576 / SECTOR; break; }
    }
    if (!disk) return STATUS_INSUFFICIENT_RESOURCES;
    format();

    UNICODE_STRING name, link; PDEVICE_OBJECT dev;
    RtlInitUnicodeString(&name, L"\\Device\\JyRamDisk");
    NTSTATUS st = IoCreateDevice(drv, 0, &name, FILE_DEVICE_DISK, 0, FALSE, &dev);
    if (!NT_SUCCESS(st)) { ExFreePoolWithTag(disk, TAG); return st; }
    dev->Flags |= DO_DIRECT_IO; dev->AlignmentRequirement = FILE_WORD_ALIGNMENT;
    drv->MajorFunction[IRP_MJ_CREATE] = drv->MajorFunction[IRP_MJ_CLOSE] = DispatchSuccess;
    drv->MajorFunction[IRP_MJ_CLEANUP] = drv->MajorFunction[IRP_MJ_FLUSH_BUFFERS] = DispatchSuccess;
    drv->MajorFunction[IRP_MJ_SHUTDOWN] = DispatchSuccess;
    drv->MajorFunction[IRP_MJ_READ] = drv->MajorFunction[IRP_MJ_WRITE] = DispatchReadWrite;
    drv->MajorFunction[IRP_MJ_DEVICE_CONTROL] = DispatchIoctl;
    RtlInitUnicodeString(&link, L"\\DosDevices\\B:");
    IoCreateSymbolicLink(&link, &name);
    dev->Flags &= ~DO_DEVICE_INITIALIZING;
    return STATUS_SUCCESS;
}
