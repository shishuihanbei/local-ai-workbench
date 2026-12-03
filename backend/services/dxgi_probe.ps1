# DXGI memory probe (works on Windows PowerShell 5.1 and PowerShell 7)
# Reads every adapter's LUID, dedicated/shared memory and WDDM LOCAL / NON_LOCAL budget.
# Design: no compiled binary, no admin rights, no registry writes; failure returns JSON, never throws.
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File dxgi_probe.ps1
#   powershell ... -File dxgi_probe.ps1 -IncludeSoftware   # keep Microsoft Basic Render Driver

param([switch]$IncludeSoftware)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# DXGI exists on Windows only; on other OS return a structured "unavailable" record.
if ($env:OS -ne "Windows_NT") {
    '{"schema_version":1,"telemetry":"unavailable","adapters":[],"error":"dxgi probe is Windows-only"}'
    exit 1
}

$src = @'
using System;
using System.Runtime.InteropServices;

public static class DxgiProbe
{
    [StructLayout(LayoutKind.Sequential)] public struct LUID { public uint LowPart; public int HighPart; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct DXGI_ADAPTER_DESC1
    {
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string Description;
        public uint VendorId; public uint DeviceId; public uint SubSysId; public uint Revision;
        public UIntPtr DedicatedVideoMemory; public UIntPtr DedicatedSystemMemory; public UIntPtr SharedSystemMemory;
        public LUID AdapterLuid; public uint Flags;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct DXGI_QUERY_VIDEO_MEMORY_INFO
    {
        public ulong Budget; public ulong CurrentUsage;
        public ulong AvailableForReservation; public ulong CurrentReservation;
    }

    [ComImport, Guid("29038f61-3839-4626-91fd-086879011a05"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDXGIAdapter1
    {
        void SetPrivateData(); void SetPrivateDataInterface(); void GetPrivateData();
        void GetParent(); void EnumOutputs(); void GetDesc(out object desc);
        void CheckInterfaceSupport(); void GetDesc1(out DXGI_ADAPTER_DESC1 desc);
    }

    [ComImport, Guid("770aae78-f26f-4dba-a829-253c83d1b387"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDXGIFactory1
    {
        void SetPrivateData(); void SetPrivateDataInterface(); void GetPrivateData();
        void GetParent(); void EnumAdapters(); void MakeWindowAssociation();
        void GetWindowAssociation(); void CreateSwapChain(); void CreateSoftwareAdapter();
        [PreserveSig] int EnumAdapters1(uint index, out IntPtr adapter);
        [PreserveSig] int IsCurrent();
    }

    [DllImport("dxgi.dll", ExactSpelling = true)]
    static extern int CreateDXGIFactory1(ref Guid riid, out IntPtr factory);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    delegate int QueryVideoMemoryInfoFn(IntPtr self, uint nodeIndex, int group, out DXGI_QUERY_VIDEO_MEMORY_INFO info);

    const uint VENDOR_MICROSOFT = 5140;   // Microsoft Basic Render Driver: software rasterizer, not a GPU

    static string JsonEscape(string s)
    {
        var sb = new System.Text.StringBuilder();
        foreach (char c in (s ?? ""))
        {
            switch (c)
            {
                case '\\': sb.Append("\\\\"); break;
                case '"': sb.Append("\\\""); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20 || c > 127) sb.Append("\\u" + ((int)c).ToString("X4"));
                    else sb.Append(c);
                    break;
            }
        }
        return sb.ToString();
    }

    public static string Run(bool includeSoftware)
    {
        var iidFactory = new Guid("770aae78-f26f-4dba-a829-253c83d1b387");
        IntPtr factoryPtr;
        int hr = CreateDXGIFactory1(ref iidFactory, out factoryPtr);
        if (hr != 0) throw new Exception("CreateDXGIFactory1 hr=0x" + hr.ToString("X8"));
        var factory = (IDXGIFactory1)Marshal.GetObjectForIUnknown(factoryPtr);

        var sb = new System.Text.StringBuilder();
        sb.Append("{\"schema_version\":1,\"telemetry\":\"dxgi\",\"adapters\":[");
        bool first = true;
        var iidAdapter3 = new Guid("3c8d99d1-4fbf-4181-a82c-af66bf7bd24e");

        for (uint i = 0; ; i++)
        {
            IntPtr pAdapter;
            if (factory.EnumAdapters1(i, out pAdapter) != 0) break;
            DXGI_ADAPTER_DESC1 d;
            ((IDXGIAdapter1)Marshal.GetObjectForIUnknown(pAdapter)).GetDesc1(out d);

            bool software = d.VendorId == VENDOR_MICROSOFT || d.Flags == 2; // 2 = DXGI_ADAPTER_FLAG_SOFTWARE
            if (software && !includeSoftware) { Marshal.Release(pAdapter); continue; }

            ulong localBudget = 0, localUsage = 0, nonLocalBudget = 0, nonLocalUsage = 0;
            bool hasBudget = false;
            IntPtr p3;
            if (Marshal.QueryInterface(pAdapter, ref iidAdapter3, out p3) == 0)
            {
                IntPtr vt = Marshal.ReadIntPtr(p3);
                IntPtr fn = Marshal.ReadIntPtr(vt, 14 * IntPtr.Size);   // IDXGIAdapter3::QueryVideoMemoryInfo
                var q = (QueryVideoMemoryInfoFn)Marshal.GetDelegateForFunctionPointer(fn, typeof(QueryVideoMemoryInfoFn));
                DXGI_QUERY_VIDEO_MEMORY_INFO a, b;
                if (q(p3, 0, 0, out a) == 0) { localBudget = a.Budget; localUsage = a.CurrentUsage; hasBudget = true; }
                if (q(p3, 0, 1, out b) == 0) { nonLocalBudget = b.Budget; nonLocalUsage = b.CurrentUsage; }
                Marshal.Release(p3);
            }

            if (!first) sb.Append(",");
            first = false;
            sb.Append("{");
            sb.Append("\"index\":" + i + ",");
            sb.Append("\"name\":\"" + JsonEscape(d.Description) + "\",");
            sb.Append("\"vendor_id\":" + d.VendorId + ",");
            sb.Append("\"device_id\":" + d.DeviceId + ",");
            sb.Append("\"software\":" + (software ? "true" : "false") + ",");
            sb.Append("\"luid\":\"" + d.AdapterLuid.HighPart.ToString("X8") + ":" + d.AdapterLuid.LowPart.ToString("X8") + "\",");
            sb.Append("\"dedicated_video_mb\":" + (d.DedicatedVideoMemory.ToUInt64() / 1048576) + ",");
            sb.Append("\"shared_system_mb\":" + (d.SharedSystemMemory.ToUInt64() / 1048576) + ",");
            sb.Append("\"local_budget_mb\":" + (localBudget / 1048576) + ",");
            sb.Append("\"local_used_mb\":" + (localUsage / 1048576) + ",");
            sb.Append("\"non_local_budget_mb\":" + (nonLocalBudget / 1048576) + ",");
            sb.Append("\"non_local_used_mb\":" + (nonLocalUsage / 1048576) + ",");
            sb.Append("\"confidence\":\"" + (hasBudget ? "measured" : "estimate") + "\"");
            sb.Append("}");
            Marshal.Release(pAdapter);
        }
        sb.Append("]}");
        Marshal.Release(factoryPtr);
        return sb.ToString();
    }
}
'@

try {
    Add-Type -TypeDefinition $src -Language CSharp -ErrorAction Stop
    $json = [DxgiProbe]::Run([bool]$IncludeSoftware)
    $json
} catch {
    # Any failure returns a structured record: the caller degrades to estimate / unavailable.
    $msg = [string]$_.Exception.Message
    $msg = ($msg -replace '"', "'") -replace "`r|`n", " "
    '{"schema_version":1,"telemetry":"unavailable","adapters":[],"error":"' + $msg + '"}'
    exit 1
}
