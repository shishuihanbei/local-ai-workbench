"""DXGI 显存预算探针（独立进程运行）。

WDDM 下显卡的「预算」并不是显存总量：系统会按当前负载、其它进程占用动态分配。
Windows 只通过 IDXGIAdapter3::QueryVideoMemoryInfo 暴露这一组数字，Python 没有现成绑定，
所以这里用 ctypes 直接调 COM。

放在独立进程里跑的原因：vtable 调错会直接把进程打崩。父进程用超时 + 退出码兜底，
探针崩了只损失一组数字，不会拖垮工作台。

输出一行 JSON：
  {"ok": true, "adapters": [{"index":0, "name":"...", "vendor_id":4318, "luid":123,
    "budget":..., "usage":..., "available":..., "reservation":...,
    "dedicated_video":..., "shared_system":...}]}
失败时 {"ok": false, "error": "..."}。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import sys
from ctypes import POINTER, Structure, byref, c_void_p, c_uint, c_ulonglong, c_wchar

HRESULT = ctypes.c_long
S_OK = 0

IID_IDXGIFACTORY1 = "{770AAE78-F26F-4DBA-A829-253C83D1B387}"
IID_IDXGIADAPTER3 = "{645967A4-1392-4310-A798-8053CE3E93FD}"


class GUID(Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class LUID(Structure):
    _fields_ = [("LowPart", wt.DWORD), ("HighPart", ctypes.c_long)]


class DXGI_ADAPTER_DESC1(Structure):
    _fields_ = [
        ("Description", c_wchar * 128),
        ("VendorId", ctypes.c_uint),
        ("DeviceId", ctypes.c_uint),
        ("SubSysId", ctypes.c_uint),
        ("Revision", ctypes.c_uint),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", LUID),
        ("Flags", ctypes.c_uint),
    ]


class DXGI_QUERY_VIDEO_MEMORY_INFO(Structure):
    _fields_ = [
        ("Budget", c_ulonglong),
        ("CurrentUsage", c_ulonglong),
        ("AvailableForReservation", c_ulonglong),
        ("CurrentReservation", c_ulonglong),
    ]


def _guid(text: str) -> GUID:
    g = GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), byref(g))
    return g


def _vtbl_call(ptr: c_void_p, index: int, restype, *argtypes):
    """取 COM 对象 vtable 的第 index 个函数。"""
    vtable = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
    addr = vtable[index]
    return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(addr)


def probe() -> dict:
    dxgi = ctypes.WinDLL("dxgi")
    dxgi.CreateDXGIFactory1.argtypes = [POINTER(GUID), POINTER(c_void_p)]
    dxgi.CreateDXGIFactory1.restype = HRESULT

    factory = c_void_p()
    iid_factory = _guid(IID_IDXGIFACTORY1)
    hr = dxgi.CreateDXGIFactory1(byref(iid_factory), byref(factory))
    if hr != S_OK or not factory:
        return {"ok": False, "error": f"CreateDXGIFactory1 failed 0x{hr & 0xFFFFFFFF:08X}"}

    enum_adapters1 = _vtbl_call(factory, 12, HRESULT, c_uint, POINTER(c_void_p))
    adapters = []
    iid_adapter3 = _guid(IID_IDXGIADAPTER3)
    for index in range(8):
        adapter = c_void_p()
        if enum_adapters1(factory, index, byref(adapter)) != S_OK or not adapter:
            break
        get_desc1 = _vtbl_call(adapter, 10, HRESULT, POINTER(DXGI_ADAPTER_DESC1))
        desc = DXGI_ADAPTER_DESC1()
        if get_desc1(adapter, byref(desc)) != S_OK:
            continue
        # IUnknown::QueryInterface = vtable[0]
        query_interface = _vtbl_call(adapter, 0, HRESULT, POINTER(GUID), POINTER(c_void_p))
        adapter3 = c_void_p()
        if query_interface(adapter, byref(iid_adapter3), byref(adapter3)) != S_OK or not adapter3:
            adapters.append({
                "index": index, "name": desc.Description, "vendor_id": desc.VendorId,
                "luid": (desc.AdapterLuid.HighPart << 32) | desc.AdapterLuid.LowPart,
                "dedicated_video": desc.DedicatedVideoMemory,
                "shared_system": desc.SharedSystemMemory,
                "budget": None, "usage": None, "available": None, "reservation": None,
                "status": "adapter3_unavailable",
            })
            continue
        query_memory = _vtbl_call(adapter3, 16, HRESULT, c_uint, ctypes.c_int,
                                  POINTER(DXGI_QUERY_VIDEO_MEMORY_INFO))
        info = DXGI_QUERY_VIDEO_MEMORY_INFO()
        # 0 = DXGI_MEMORY_SEGMENT_GROUP_LOCAL，即本地（显存）预算
        if query_memory(adapter3, 0, 0, byref(info)) == S_OK:
            status, budget, usage, avail, resv = (
                "ok", info.Budget, info.CurrentUsage,
                info.AvailableForReservation, info.CurrentReservation)
        else:
            status, budget, usage, avail, resv = "query_failed", None, None, None, None
        adapters.append({
            "index": index, "name": desc.Description, "vendor_id": desc.VendorId,
            "luid": (desc.AdapterLuid.HighPart << 32) | desc.AdapterLuid.LowPart,
            "dedicated_video": desc.DedicatedVideoMemory,
            "shared_system": desc.SharedSystemMemory,
            "budget": budget, "usage": usage, "available": avail, "reservation": resv,
            "status": status,
        })
    return {"ok": True, "adapters": adapters}


def main() -> int:
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    except Exception:
        pass
    try:
        result = probe()
    except Exception as exc:  # 探针只允许失败，不允许把父进程带崩
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
