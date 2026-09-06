"""
Read-only continuous poller for the EndTurnButton state field.

Locates the live gladius::gui::world::EndTurnButton object the same way
find_endturnbutton.py does (vtable scan, clustering), then continuously
reads the confirmed state field at object_base + 0x468 and prints every
time it changes, with a timestamp and a label if the value is one we've
already identified:

    2 -> End Turn (ready)
    6 -> Order Units
    9 -> Skip Unit

Any other value is printed as "(unrecognized state)" - useful for
discovering more of the 9 possible NextTask states over time.

This tool ONLY opens the process with PROCESS_QUERY_INFORMATION |
PROCESS_VM_READ and calls VirtualQueryEx / ReadProcessMemory. It never
suspends the process, writes memory, sets breakpoints, injects code, or
sends input. Purely observational - play normally while this runs.

Press Ctrl+C to stop.

Usage:
    python poll_endturn_state.py
"""

import ctypes
from ctypes import wintypes
import struct
import sys
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---- constants ----
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
MAX_PATH = 260

STATE_FIELD_OFFSET = 0x468
END_TURN_VALUE = 2
POLL_INTERVAL_SECONDS = 0.25

# Phase 5 pointer chain (module-relative static anchor → EndTurnButton).
# Re-verified live 2026-09-05 session 2. Walk these in order from module_base:
#   [module_base + 0xBD98E8] -> p1
#   [p1 + 0x1A8] -> p2
#   [p2 + 0x1D8] -> p3
#   [p3 + 0x0]   -> EndTurnButton
CHAIN_ANCHOR_RVA = 0xBD98E8
CHAIN_OFFSETS = [0x1A8, 0x1D8, 0x0]

STATE_NAMES = {
    2: "End Turn (ready)",
    6: "Order Units",
    7: "Please Wait",
    9: "Skip Unit",
}


# ---- structures (same as find_endturnbutton.py) ----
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


class MODULEENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", ctypes.c_char * 256),
        ("szExePath", ctypes.c_char * MAX_PATH),
    ]


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


# ---- function signatures ----
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.Process32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
kernel32.Process32First.restype = wintypes.BOOL
kernel32.Process32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
kernel32.Process32Next.restype = wintypes.BOOL
kernel32.Module32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32)]
kernel32.Module32First.restype = wintypes.BOOL
kernel32.Module32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32)]
kernel32.Module32Next.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.VirtualQueryEx.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    ctypes.POINTER(MEMORY_BASIC_INFORMATION),
    ctypes.c_size_t,
]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t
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


VTABLE_RVAS = {
    "Blueprintable": 0x664B38,
    "Updatable": 0x664C68,
    "Renderable": 0x664C88,
    "ComponentListener": 0x664CC0,
    "BuildingGroupListener": 0x664D60,
    "PlayerListener": 0x664DB8,
    "SelectionControllerListener": 0x664E38,
    "UnitListener": 0x664E98,
    "WorldListener": 0x664F38,
}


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


def find_module_base(pid: int, module_name: str):
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, pid)
    if not snap or snap == -1:
        raise OSError(f"CreateToolhelp32Snapshot(SNAPMODULE) failed, error {ctypes.get_last_error()}")
    try:
        entry = MODULEENTRY32()
        entry.dwSize = ctypes.sizeof(MODULEENTRY32)
        base = None
        ok = kernel32.Module32First(snap, ctypes.byref(entry))
        while ok:
            if entry.szModule.decode(errors="ignore").lower() == module_name.lower():
                base = entry.modBaseAddr
                break
            ok = kernel32.Module32Next(snap, ctypes.byref(entry))
        return base
    finally:
        kernel32.CloseHandle(snap)


def find_needle_offsets(buf: bytes, needle: bytes):
    offsets = []
    start = 0
    while True:
        idx = buf.find(needle, start)
        if idx == -1:
            break
        offsets.append(idx)
        start = idx + 1
    return offsets


KNOWN_MEMBER_OFFSETS = {
    0x000: "Blueprintable",
    0x010: "Updatable",
    0x018: "Renderable",
    0x040: "ComponentListener",
    0x300: "BuildingGroupListener",
    0x348: "PlayerListener",
    0x390: "SelectionControllerListener",
    0x3D8: "UnitListener",
    0x420: "WorldListener",
}
# Reverse map: vtable name -> its known byte offset within the EndTurnButton object.
VTABLE_MEMBER_OFFSET = {name: off for off, name in KNOWN_MEMBER_OFFSETS.items()}
MIN_EXACT_OFFSET_MATCHES = 8  # out of 9; tolerates one flaky read


def verify_candidate_layout(hProcess, candidate_base, absolute_vtables):
    matches = 0
    for rel_off, name in KNOWN_MEMBER_OFFSETS.items():
        value = read_u64(hProcess, candidate_base + rel_off)
        if value == absolute_vtables.get(name):
            matches += 1
    return matches


def locate_endturnbutton(hProcess, base):
    """Scan committed private memory for the EndTurnButton object.

    Searches for a single vtable needle (WorldListener, at object offset +0x420).
    All 9 vtables were measured to have exactly 1 hit per session, so any one
    suffices. Scanning 1 pattern instead of 9 cuts pattern-search time by ~9x
    (measured: 82.6s -> ~10s). For each hit, back-calculates the candidate object
    base and verifies all nine vtable slots at their known offsets. No clustering.
    """
    targets = {name: base + rva for name, rva in VTABLE_RVAS.items()}

    NEEDLE_NAME = "WorldListener"
    NEEDLE_OFFSET = VTABLE_MEMBER_OFFSET[NEEDLE_NAME]  # 0x420
    needle_bytes = struct.pack("<Q", targets[NEEDLE_NAME])

    hits = []

    addr = 0
    mbi = MEMORY_BASIC_INFORMATION()
    USER_SPACE_CEILING = 0x00007FFFFFFFFFFF

    print("Scanning for the live EndTurnButton object...")
    t0 = time.time()
    t_read = 0.0
    t_search = 0.0

    while addr < USER_SPACE_CEILING:
        result = kernel32.VirtualQueryEx(
            hProcess, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
        if result == 0:
            break

        region_base = mbi.BaseAddress if mbi.BaseAddress else addr
        region_size = mbi.RegionSize if mbi.RegionSize else 0x1000
        readable = (
            mbi.State == MEM_COMMIT
            and mbi.Type == MEM_PRIVATE
            and mbi.Protect != PAGE_NOACCESS
            and not (mbi.Protect & PAGE_GUARD)
        )

        if readable and region_size > 0:
            CHUNK = 8 * 1024 * 1024
            offset = 0
            while offset < region_size:
                chunk_size = min(CHUNK, region_size - offset)
                buf = ctypes.create_string_buffer(chunk_size)
                bytes_read = ctypes.c_size_t(0)

                t_r = time.time()
                ok = kernel32.ReadProcessMemory(
                    hProcess,
                    ctypes.c_void_p(region_base + offset),
                    buf,
                    chunk_size,
                    ctypes.byref(bytes_read),
                )
                t_read += time.time() - t_r

                if ok and bytes_read.value > 0:
                    data = buf.raw[: bytes_read.value]
                    t_s = time.time()
                    for off in find_needle_offsets(data, needle_bytes):
                        hits.append(region_base + offset + off)
                    t_search += time.time() - t_s

                offset += chunk_size

        addr = region_base + region_size

    t_total = time.time() - t0
    print(f"Scan done in {t_total:.1f}s  "
          f"(reads: {t_read:.1f}s  search: {t_search:.1f}s)  "
          f"{NEEDLE_NAME} hits: {len(hits)}")

    for hit_addr in hits:
        candidate_base = hit_addr - NEEDLE_OFFSET
        if candidate_base < 0:
            continue
        matches = verify_candidate_layout(hProcess, candidate_base, targets)
        if matches >= MIN_EXACT_OFFSET_MATCHES:
            print(f"Found object base 0x{candidate_base:016X} ({matches}/9 known offsets verified exactly)")
            return candidate_base

    print("No candidate reached the required match threshold.")
    return None


def read_u64(hProcess, address):
    buf = ctypes.create_string_buffer(8)
    bytes_read = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, 8, ctypes.byref(bytes_read))
    if not ok or bytes_read.value != 8:
        return None
    return struct.unpack("<Q", buf.raw)[0]


def read_u32(hProcess, address):
    buf = ctypes.create_string_buffer(4)
    bytes_read = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, 4, ctypes.byref(bytes_read))
    if not ok or bytes_read.value != 4:
        return None
    return struct.unpack("<I", buf.raw)[0]


def locate_endturnbutton_fast(hProcess, module_base):
    """Walk the static pointer chain to find EndTurnButton in microseconds.
    Returns object base address, or None if the chain is broken (game not in
    a battle, or chain offsets changed after a game update)."""
    ptr = module_base + CHAIN_ANCHOR_RVA
    for offset in CHAIN_OFFSETS:
        val = read_u64(hProcess, ptr)
        if val is None or val == 0:
            return None
        ptr = val + offset
    endturn = read_u64(hProcess, ptr)
    if endturn is None or endturn == 0:
        return None
    # Quick sanity check: the value at EndTurnButton + STATE_FIELD_OFFSET should
    # be a small integer (0-15), not zero or a pointer-sized garbage value.
    state = read_u32(hProcess, endturn + STATE_FIELD_OFFSET)
    if state is None or state > 0xFF:
        return None
    return endturn


def main():
    pid = find_pid_by_name("Gladius.exe")
    if pid is None:
        print("Could not find a running Gladius.exe process.")
        sys.exit(1)
    print(f"Found Gladius.exe, PID {pid}.")

    base = find_module_base(pid, "Gladius.exe")
    if base is None:
        print("Could not resolve module base.")
        sys.exit(1)

    hProcess = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not hProcess:
        print(f"OpenProcess failed (WinError {ctypes.get_last_error()}).")
        sys.exit(1)

    # Try the fast pointer chain first (instantaneous).
    object_base = locate_endturnbutton_fast(hProcess, base)
    if object_base is not None:
        print(f"Found EndTurnButton via pointer chain: 0x{object_base:016X}")
    else:
        # Fall back to the slow vtable scan (~90s) if the chain is broken.
        print("Fast chain unavailable (not in battle?). Falling back to vtable scan...")
        object_base = locate_endturnbutton(hProcess, base)
    if object_base is None:
        print("Could not locate the EndTurnButton object. Is a game currently loaded?")
        kernel32.CloseHandle(hProcess)
        sys.exit(1)

    field_address = object_base + STATE_FIELD_OFFSET
    print(f"\nPolling +0x{STATE_FIELD_OFFSET:X} at 0x{field_address:016X} every {POLL_INTERVAL_SECONDS}s.")
    print("Play normally. Press Ctrl+C to stop.\n")

    last_value = None
    try:
        while True:
            value = read_u32(hProcess, field_address)
            if value is None:
                print("ReadProcessMemory failed - process may have exited or object address is no longer valid.")
                break
            if value != last_value:
                label = STATE_NAMES.get(value, "(unrecognized state)")
                marker = "  <-- END TURN READY" if value == END_TURN_VALUE else ""
                timestamp = time.strftime("%H:%M:%S")
                print(f"[{timestamp}] state = {value:<3} {label}{marker}")
                last_value = value
            time.sleep(POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        kernel32.CloseHandle(hProcess)


if __name__ == "__main__":
    main()
