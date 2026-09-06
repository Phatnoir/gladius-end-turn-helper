"""
scan_data_section.py - Enumerate all heap pointers in Gladius.exe's .data section.

Reads the .data section (RVA 0xB5A000, size 0x84730) and finds every 8-byte
aligned value that looks like a heap pointer (prefix 0x00000203). Prints each
as: RVA=0xXXXXXX -> 0xYYYYYYYYYYYYYYYY

This gives us the complete list of static globals pointing into the heap,
which is the starting point for finding a static anchor for EndTurnButton.
"""

import ctypes, struct, sys
from ctypes import wintypes

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x00000002

DATA_SECTION_RVA  = 0x00B5A000
DATA_SECTION_SIZE = 0x00084730
HEAP_PREFIX_LOW   = 0x0000000100000000  # any user-space heap address
HEAP_PREFIX_HIGH  = 0x00007FF000000000  # stop before kernel/module space

class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize",              wintypes.DWORD),
        ("cntUsage",            wintypes.DWORD),
        ("th32ProcessID",       wintypes.DWORD),
        ("th32DefaultHeapID",   ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID",        wintypes.DWORD),
        ("cntThreads",          wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase",      ctypes.c_long),
        ("dwFlags",             wintypes.DWORD),
        ("szExeFile",           ctypes.c_char * 260),
    ]

def find_pid(name):
    snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    e = PROCESSENTRY32()
    e.dwSize = ctypes.sizeof(e)
    ctypes.windll.kernel32.Process32First(snap, ctypes.byref(e))
    while True:
        if e.szExeFile.decode(errors="replace").lower() == name.lower():
            pid = e.th32ProcessID
            ctypes.windll.kernel32.CloseHandle(snap)
            return pid
        if not ctypes.windll.kernel32.Process32Next(snap, ctypes.byref(e)):
            break
    ctypes.windll.kernel32.CloseHandle(snap)
    return None

def get_module_base(hProcess, module_name):
    import ctypes.wintypes as wt
    TH32CS_SNAPMODULE = 0x00000008
    class MODULEENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD),
            ("th32ModuleID", wt.DWORD),
            ("th32ProcessID", wt.DWORD),
            ("GlblcntUsage", wt.DWORD),
            ("ProccntUsage", wt.DWORD),
            ("modBaseAddr", ctypes.POINTER(wt.BYTE)),
            ("modBaseSize", wt.DWORD),
            ("hModule", wt.HMODULE),
            ("szModule", ctypes.c_char * 256),
            ("szExePath", ctypes.c_char * 260),
        ]
    pid = ctypes.windll.kernel32.GetProcessId(hProcess)
    snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, pid)
    me = MODULEENTRY32()
    me.dwSize = ctypes.sizeof(me)
    ctypes.windll.kernel32.Module32First(snap, ctypes.byref(me))
    while True:
        if me.szModule.decode(errors="replace").lower() == module_name.lower():
            base = ctypes.cast(me.modBaseAddr, ctypes.c_void_p).value
            ctypes.windll.kernel32.CloseHandle(snap)
            return base
        if not ctypes.windll.kernel32.Module32Next(snap, ctypes.byref(me)):
            break
    ctypes.windll.kernel32.CloseHandle(snap)
    return None

def read_bytes(hProcess, addr, size):
    buf = ctypes.create_string_buffer(size)
    read = ctypes.c_size_t(0)
    ok = ctypes.windll.kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(addr), buf, size, ctypes.byref(read))
    if not ok or read.value == 0:
        return None
    return buf.raw[:read.value]

def main():
    pid = find_pid("Gladius.exe")
    if pid is None:
        print("Gladius.exe not found")
        sys.exit(1)
    print(f"Found Gladius.exe, PID {pid}")

    hProcess = ctypes.windll.kernel32.OpenProcess(
        PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not hProcess:
        print("OpenProcess failed")
        sys.exit(1)

    module_base = get_module_base(hProcess, "Gladius.exe")
    if module_base is None:
        print("Could not find module base")
        sys.exit(1)
    print(f"Module base: 0x{module_base:016X}")

    data_addr = module_base + DATA_SECTION_RVA
    print(f".data section at 0x{data_addr:016X}, size 0x{DATA_SECTION_SIZE:X}")

    chunk_size = 0x10000  # 64KB at a time
    hits = []
    for offset in range(0, DATA_SECTION_SIZE, chunk_size):
        size = min(chunk_size, DATA_SECTION_SIZE - offset)
        data = read_bytes(hProcess, data_addr + offset, size)
        if data is None:
            continue
        for i in range(0, len(data) - 7, 8):
            val = struct.unpack_from("<Q", data, i)[0]
            if HEAP_PREFIX_LOW <= val < HEAP_PREFIX_HIGH:
                rva = DATA_SECTION_RVA + offset + i
                hits.append((rva, val))

    print(f"\nFound {len(hits)} heap pointers in .data section:\n")
    for rva, val in hits:
        print(f"  RVA=0x{rva:X}  ->  0x{val:016X}")

    ctypes.windll.kernel32.CloseHandle(hProcess)

if __name__ == "__main__":
    main()
