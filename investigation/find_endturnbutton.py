"""
Gladius EndTurnButton locator - read-only proof of concept.

Purpose: locate a live gladius::gui::world::EndTurnButton object inside a
running Gladius.exe process by scanning committed memory for its known
vtable pointers.

The vtable RVAs below were resolved statically from the matching
Gladius.pdb (build GUID 8E35E172-FF8D-4A49-8EE4-FC21612FE0DF, age 3).
If the game updates, these will need to be regenerated from a fresh PDB
dump - they are specific to this exact build.

This tool ONLY:
  - opens the process with PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
  - enumerates its memory regions (VirtualQueryEx)
  - reads memory (ReadProcessMemory)

It never suspends the process, sets breakpoints, writes memory, injects
code, or sends input. Safe to run while playing normally.

This should normally work fine unelevated, since it's just reading a
same-privilege process's memory - if OpenProcess fails, that's worth
diagnosing from the printed WinError code rather than reaching for
Administrator by default. Nothing in this tool needs elevation.

Usage:
    python find_endturnbutton.py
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


# ---- structures ----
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


# ---- known vtable RVAs ----
# gladius::gui::world::EndTurnButton has 9 vtables due to multiple
# interface inheritance. "Blueprintable" has the lowest RVA of the 9,
# which is our best guess for the primary (offset-0) vtable, but the
# scan below checks for all 9 regardless and clusters nearby hits.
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
        raise OSError(f"CreateToolhelp32Snapshot(SNAPPROCESS) failed, error {ctypes.get_last_error()}")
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
        raise OSError(f"CreateToolhelp32Snapshot(SNAPMODULE) failed for pid {pid}, error {ctypes.get_last_error()}")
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


def read_u64(hProcess, address):
    buf = ctypes.create_string_buffer(8)
    bytes_read = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, 8, ctypes.byref(bytes_read))
    if not ok or bytes_read.value != 8:
        return None
    return struct.unpack("<Q", buf.raw)[0]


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


def verify_candidate_layout(hProcess, candidate_base, absolute_vtables):
    """Strict structural check: read the 9 known member offsets directly
    (established empirically in Phase 4) and count how many hold exactly
    the expected vtable address. Used here as an annotation alongside
    every candidate cluster - this script's job is to show a human all
    plausible candidates, not to silently decide between them."""
    matches = 0
    for rel_off, name in KNOWN_MEMBER_OFFSETS.items():
        value = read_u64(hProcess, candidate_base + rel_off)
        if value == absolute_vtables.get(name):
            matches += 1
    return matches


def main():
    proc_name = "Gladius.exe"
    print(f"Looking for {proc_name} ...")
    pid = find_pid_by_name(proc_name)
    if pid is None:
        print(f"Could not find a running process named {proc_name}. Is the game running?")
        sys.exit(1)
    print(f"Found PID {pid}.")

    base = find_module_base(pid, proc_name)
    if base is None:
        print("Could not resolve module base address.")
        sys.exit(1)
    print(f"Gladius.exe module base: 0x{base:016X}")

    targets = {name: base + rva for name, rva in VTABLE_RVAS.items()}
    print("\nTarget vtable addresses for this run:")
    for name, addr in targets.items():
        print(f"  {name:30s} 0x{addr:016X}")
    needle_by_bytes = {struct.pack("<Q", addr): name for name, addr in targets.items()}

    PROCESS_ACCESS = PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
    hProcess = kernel32.OpenProcess(PROCESS_ACCESS, False, pid)
    if not hProcess:
        err = ctypes.get_last_error()
        print(f"\nOpenProcess failed (WinError {err}).")
        sys.exit(1)

    print("\nScanning committed private memory for vtable pointers (read-only, game keeps running)...")
    all_hits = []  # (address, name)
    addr = 0
    mbi = MEMORY_BASIC_INFORMATION()
    total_bytes_scanned = 0
    regions_scanned = 0
    t0 = time.time()

    USER_SPACE_CEILING = 0x00007FFFFFFFFFFF

    while addr < USER_SPACE_CEILING:
        result = kernel32.VirtualQueryEx(hProcess, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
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
            CHUNK = 8 * 1024 * 1024  # smaller chunks keep this from hogging CPU/memory bandwidth
            offset = 0
            while offset < region_size:
                chunk_size = min(CHUNK, region_size - offset)
                buf = ctypes.create_string_buffer(chunk_size)
                bytes_read = ctypes.c_size_t(0)
                ok = kernel32.ReadProcessMemory(
                    hProcess,
                    ctypes.c_void_p(region_base + offset),
                    buf,
                    chunk_size,
                    ctypes.byref(bytes_read),
                )
                if ok and bytes_read.value > 0:
                    data = buf.raw[: bytes_read.value]
                    total_bytes_scanned += len(data)
                    for needle, name in needle_by_bytes.items():
                        for off in find_needle_offsets(data, needle):
                            all_hits.append((region_base + offset + off, name))
                offset += chunk_size
            regions_scanned += 1

        addr = region_base + region_size

    elapsed = time.time() - t0

    print(
        f"\nScanned {regions_scanned} private committed regions, "
        f"{total_bytes_scanned / (1024 * 1024):.1f} MB, in {elapsed:.1f}s."
    )
    print(f"Total raw vtable-pointer hits: {len(all_hits)}")

    if not all_hits:
        print(
            "\nNo hits found. Possible reasons:\n"
            "  - the WorldHUD / EndTurnButton isn't loaded right now (are you in an active game?)\n"
            "  - the object lives in a memory region type other than MEM_PRIVATE\n"
            "    (tell me and we'll widen the filter)\n"
        )
        kernel32.CloseHandle(hProcess)
        return

    all_hits.sort(key=lambda h: h[0])

    CLUSTER_WINDOW = 2048  # bytes
    clusters = []
    current = [all_hits[0]]
    for hit in all_hits[1:]:
        if hit[0] - current[-1][0] <= CLUSTER_WINDOW:
            current.append(hit)
        else:
            clusters.append(current)
            current = [hit]
    clusters.append(current)

    print("\nCandidate object clusters (2+ distinct vtables found nearby):")
    found_any = False
    for cluster in clusters:
        distinct = {name for _, name in cluster}
        if len(distinct) >= 2:
            found_any = True
            cluster_base = cluster[0][0]
            exact_matches = verify_candidate_layout(hProcess, cluster_base, targets)
            verdict = " <-- matches all 9 known offsets exactly" if exact_matches == 9 else (
                f" <-- only {exact_matches}/9 known offsets match exactly, likely NOT the real object"
            )
            print(
                f"\n  Candidate object base ~ 0x{cluster_base:016X}  "
                f"({len(distinct)}/9 vtables nearby, {exact_matches}/9 exact-offset matches){verdict}"
            )
            for address, name in cluster:
                print(f"    +0x{address - cluster_base:04X}  0x{address:016X}  vtable-for-{name}")

    if not found_any:
        print("  (none - only isolated single-vtable hits found; see raw hit count above)")

    kernel32.CloseHandle(hProcess)


if __name__ == "__main__":
    main()
