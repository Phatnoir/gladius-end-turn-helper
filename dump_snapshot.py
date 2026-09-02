"""
Read-only memory snapshot tool.

Reads a block of memory from the live Gladius.exe process at a given
address and saves it to a file, so two snapshots (taken at different
points in the game, e.g. "Order Units" vs "End Turn") can be diffed
later with diff_snapshots.py.

Only uses PROCESS_QUERY_INFORMATION | PROCESS_VM_READ and
ReadProcessMemory. Never suspends the process, writes memory, sets
breakpoints, injects anything, or sends input.

Usage:
    python dump_snapshot.py <hex_address> <label> ["description"] [size_hex]

Example:
    python dump_snapshot.py 0x187B4002F10 orderunits3 "Order Units (3)"
    python dump_snapshot.py 0x187B4002F10 endturn "End Turn"

IMPORTANT: the address is only valid for the CURRENT running instance of
Gladius (it's a heap address, not a module-relative one). Do not restart
the game between two snapshots you intend to diff against each other -
re-run find_endturnbutton.py to get a fresh address if you do.
"""

import ctypes
from ctypes import wintypes
import sys
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MAX_PATH = 260

DEFAULT_SIZE = 0x600  # 1536 bytes - covers everything found by the vtable scan plus margin


class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * MAX_PATH),
    ]


kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.Process32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
kernel32.Process32First.restype = wintypes.BOOL
kernel32.Process32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
kernel32.Process32Next.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def find_pid_by_name(name: str):
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == -1:
        raise OSError(f"CreateToolhelp32Snapshot failed, error {ctypes.get_last_error()}")
    try:
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        found = None
        ok = kernel32.Process32First(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.decode(errors="ignore").lower() == name.lower():
                found = entry.th32ProcessID
                break
            ok = kernel32.Process32Next(snap, ctypes.byref(entry))
        return found
    finally:
        kernel32.CloseHandle(snap)


def hex_dump(data: bytes, base_addr: int):
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i : i + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"  +0x{i:04X}  {hex_part:<47}  {ascii_part}")
    return "\n".join(lines)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)

    address = int(sys.argv[1], 16)
    label = sys.argv[2]
    description = sys.argv[3] if len(sys.argv) > 3 else ""
    size = int(sys.argv[4], 16) if len(sys.argv) > 4 else DEFAULT_SIZE

    pid = find_pid_by_name("Gladius.exe")
    if pid is None:
        print("Could not find a running Gladius.exe process.")
        sys.exit(1)

    hProcess = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not hProcess:
        print(f"OpenProcess failed (WinError {ctypes.get_last_error()}). Try running as Administrator.")
        sys.exit(1)

    buf = ctypes.create_string_buffer(size)
    bytes_read = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, size, ctypes.byref(bytes_read))
    kernel32.CloseHandle(hProcess)

    if not ok or bytes_read.value == 0:
        print(f"ReadProcessMemory failed (WinError {ctypes.get_last_error()}).")
        sys.exit(1)

    data = buf.raw[: bytes_read.value]

    bin_path = f"snapshot_{label}.bin"
    txt_path = f"snapshot_{label}.txt"
    with open(bin_path, "wb") as f:
        f.write(data)
    with open(txt_path, "w") as f:
        f.write(f"address = 0x{address:016X}\n")
        f.write(f"size    = {len(data)} (0x{len(data):X})\n")
        f.write(f"label   = {label}\n")
        f.write(f"description = {description}\n")
        f.write(f"captured_at = {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        f.write(hex_dump(data, address))

    print(f"Read {len(data)} bytes from 0x{address:016X}.")
    print(f"Saved to {bin_path} and {txt_path}\n")
    print(hex_dump(data, address))


if __name__ == "__main__":
    main()
