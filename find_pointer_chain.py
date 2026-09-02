"""
Backward pointer-chain tracer for the EndTurnButton object.

Goal: replace the ~90s full-heap vtable scan (find_endturnbutton.py /
poll_endturn_state.py / auto_end_turn.py all pay this cost every launch)
with a fixed, module-relative pointer chain that can be read in
microseconds instead. That requires finding what *points to* the live
EndTurnButton object, then what points to that, climbing the ownership
chain until we reach something anchored to the module itself (a static
global) instead of the heap (which is re-randomized by ASLR every
launch).

What this script does, given a needle address (an 8-byte value to search
for in memory):
  1. Scans the module's own WRITABLE PE sections (.data/.bss-style -
     identified by the IMAGE_SCN_MEM_WRITE section characteristic, not by
     name, parsed live from the loaded image's own PE headers) for that
     8-byte value. A hit here is a genuine static/global variable - its
     RVA (offset from module base) should reproduce identically on every
     relaunch.
  2. Scans MEM_COMMIT + MEM_PRIVATE heap memory (same technique as
     find_endturnbutton.py) for the same value. A hit here is the
     address of a POINTER FIELD - some other object's member that holds
     a reference to our needle - a candidate intermediate hop, but NOT
     itself stable across relaunches (its own address will differ every
     launch, same as our object's does).

Important: a heap hit's address is where the pointer FIELD lives, not
necessarily "the" base address of the object that owns it - and there
isn't always a single well-defined answer to what "the object base" even
means here. This codebase uses multiple inheritance (EndTurnButton
itself has 9 distinct vtables at 9 different offsets, per Phase 4), so a
pointer into what looks like the middle of an object can be entirely
legitimate - an adjusted pointer to one of that object's OTHER
base-class subobjects. Blindly climbing with the raw field address is
still usually wrong (nothing typically points at an arbitrary non-vtable
field), but there's no single "correct" address to substitute for it
either.

For each heap hit, this script instead runs find_vtable_anchor_
candidates: it scans backward from the field for every qword that looks
like a genuine vtable - checked by dereferencing what it points to and
counting how many of ITS OWN entries point into the module's executable
.text section (much stronger evidence than just "this value falls
somewhere in .rdata", which also holds strings/RTTI/constants - though
still a heuristic, not proof; a weird constant table could in principle
pass too) - and reports every candidate found, nearest first. Each is
something some pointer elsewhere could plausibly target. Which one, if
any, actually leads anywhere is for the next climb-and-relaunch round to
determine
empirically, not something this heuristic can decide up front.

Usage:
    python find_pointer_chain.py
        No argument: locates the live EndTurnButton object first (same
        vtable-cluster scan as find_endturnbutton.py), then searches for
        pointers to it. This is "hop 1."

    python find_pointer_chain.py 0x1A2B3C4D5E6F
        Searches for pointers to the given address instead. Use this to
        climb further hops WITHIN THE SAME running game session, by
        feeding it one of the candidate vtable-anchor addresses printed
        for a heap hit from a previous run (no relaunch needed just to
        climb - only needed to confirm a module-image hit is real and
        not coincidence). If one candidate dead-ends, try another for
        the same field before giving up on that hop.

Every run writes a timestamped `pointer_scan_<label>_<timestamp>.txt`
result file. Run this 2-3 times against SEPARATE relaunches of the game
once you have a promising module-image hit, then compare the files with
diff_pointer_scans.py - only an RVA that reproduces in every relaunch is
a trustworthy static anchor.

Read-only throughout: PROCESS_QUERY_INFORMATION | PROCESS_VM_READ and
ReadProcessMemory only. No writes, no breakpoints, no injection, no
input sent. Same access-rights restrictions as every other script here.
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

IMAGE_SCN_MEM_WRITE = 0x80000000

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


def read_bytes(hProcess, address, size):
    buf = ctypes.create_string_buffer(size)
    bytes_read = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, size, ctypes.byref(bytes_read))
    if not ok or bytes_read.value != size:
        return None
    return buf.raw[: bytes_read.value]


def read_u64(hProcess, address):
    data = read_bytes(hProcess, address, 8)
    if data is None:
        return None
    return struct.unpack("<Q", data)[0]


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
MIN_EXACT_OFFSET_MATCHES = 8  # out of 9; tolerates one flaky read


def verify_candidate_layout(hProcess, candidate_base, absolute_vtables):
    """Strict structural check: read the 9 known member offsets directly
    (established empirically in Phase 4) and count how many hold exactly
    the expected vtable address. Much stronger evidence than 'some
    vtables found somewhere nearby' - this checks the object's actual
    known layout, not just proximity."""
    matches = 0
    for rel_off, name in KNOWN_MEMBER_OFFSETS.items():
        value = read_u64(hProcess, candidate_base + rel_off)
        if value == absolute_vtables.get(name):
            matches += 1
    return matches


def locate_endturnbutton(hProcess, base):
    """Scan committed private memory for the EndTurnButton vtable cluster.
    Returns the object's base address, or None if not found. Same
    technique as find_endturnbutton.py / poll_endturn_state.py."""
    targets = {name: base + rva for name, rva in VTABLE_RVAS.items()}
    needle_by_bytes = {struct.pack("<Q", addr): name for name, addr in targets.items()}

    all_hits = []
    addr = 0
    mbi = MEMORY_BASIC_INFORMATION()
    USER_SPACE_CEILING = 0x00007FFFFFFFFFFF

    print("Scanning for the live EndTurnButton object (one-time, ~1-2 minutes)...")
    t0 = time.time()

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
                data = read_bytes(hProcess, region_base + offset, chunk_size)
                if data:
                    for needle, name in needle_by_bytes.items():
                        for off in find_needle_offsets(data, needle):
                            all_hits.append((region_base + offset + off, name))
                offset += chunk_size

        addr = region_base + region_size

    print(f"Scan done in {time.time() - t0:.1f}s. Raw hits: {len(all_hits)}")

    if not all_hits:
        return None

    all_hits.sort(key=lambda h: h[0])
    CLUSTER_WINDOW = 2048
    clusters = []
    current = [all_hits[0]]
    for hit in all_hits[1:]:
        if hit[0] - current[-1][0] <= CLUSTER_WINDOW:
            current.append(hit)
        else:
            clusters.append(current)
            current = [hit]
    clusters.append(current)

    # Loose clustering finds CANDIDATES quickly; a strict structural check
    # (reading the 9 known member offsets directly and comparing exact
    # values) decides which one, if any, is actually accepted - far
    # stronger evidence than "2+ vtables found somewhere nearby."
    best_match = None
    for cluster in clusters:
        distinct = {name for _, name in cluster}
        if len(distinct) < 2:
            continue
        candidate_base = cluster[0][0]
        matches = verify_candidate_layout(hProcess, candidate_base, targets)
        if best_match is None or matches > best_match[1]:
            best_match = (candidate_base, matches)

    if best_match is None or best_match[1] < MIN_EXACT_OFFSET_MATCHES:
        return None

    cluster_base, matches = best_match
    print(f"Found object base 0x{cluster_base:016X} ({matches}/9 known offsets verified exactly)")
    return cluster_base


def parse_pe_sections(hProcess, module_base):
    """Parses the loaded module's own PE headers (live, via
    ReadProcessMemory) to get its section table. Used to scope the
    module-image scan to just the writable data sections instead of
    guessing names."""
    dos = read_bytes(hProcess, module_base, 0x40)
    if dos is None or dos[:2] != b"MZ":
        raise RuntimeError("Could not read/verify DOS header at module base.")
    e_lfanew = struct.unpack_from("<I", dos, 0x3C)[0]

    nt_header_addr = module_base + e_lfanew
    nt_fixed = read_bytes(hProcess, nt_header_addr, 24)  # Signature(4) + IMAGE_FILE_HEADER(20)
    if nt_fixed is None or nt_fixed[:4] != b"PE\x00\x00":
        raise RuntimeError("Could not read/verify NT header signature.")

    (_machine, num_sections, _timestamp, _ptr_symtab, _num_syms,
     size_opt_header, _characteristics) = struct.unpack_from("<HHIIIHH", nt_fixed, 4)

    section_table_addr = nt_header_addr + 4 + 20 + size_opt_header
    sections = []
    for i in range(num_sections):
        raw = read_bytes(hProcess, section_table_addr + i * 40, 40)
        if raw is None:
            continue
        (name_raw, virt_size, virt_addr, raw_size, _ptr_raw, _ptr_reloc,
         _ptr_line, _n_reloc, _n_line, chars) = struct.unpack("<8sIIIIIIHHI", raw)
        name = name_raw.split(b"\x00", 1)[0].decode(errors="replace")
        sections.append({
            "name": name,
            "rva": virt_addr,
            "size": virt_size if virt_size else raw_size,
            "characteristics": chars,
        })
    return sections


BACKSCAN_WINDOW = 0x1000  # bytes to search backward from a hit for plausible vtable anchors
VTABLE_CHECK_ENTRIES = 4  # qwords to sample at a candidate vtable address
VTABLE_CHECK_MIN_HITS = 2  # how many of those must land in .text to accept it as vtable-shaped


def get_rdata_bounds(module_base, sections):
    for s in sections:
        if s["name"] == ".rdata" and s["size"] > 0:
            start = module_base + s["rva"]
            return start, start + s["size"]
    return None


def get_text_bounds(module_base, sections):
    for s in sections:
        if s["name"] == ".text" and s["size"] > 0:
            start = module_base + s["rva"]
            return start, start + s["size"]
    return None


def looks_like_vtable(hProcess, vtable_addr, text_bounds):
    """A real vtable is an array of function pointers, so several
    consecutive qwords starting AT THE VTABLE ITSELF should resolve into
    the module's executable .text section. Merely "this one value falls
    somewhere in .rdata" is much weaker evidence - .rdata also holds
    strings, RTTI, and constant tables that are not vtables at all.

    vtable_addr must be the address the candidate POINTS TO (i.e. the
    .rdata value itself), not the heap location holding that pointer -
    those are different addresses and checking the wrong one silently
    validates nothing."""
    text_start, text_end = text_bounds
    data = read_bytes(hProcess, vtable_addr, 8 * VTABLE_CHECK_ENTRIES)
    if data is None:
        return False
    hits = 0
    for i in range(VTABLE_CHECK_ENTRIES):
        value = struct.unpack_from("<Q", data, i * 8)[0]
        if text_start <= value < text_end:
            hits += 1
    return hits >= VTABLE_CHECK_MIN_HITS


def find_vtable_anchor_candidates(hProcess, module_base, sections, field_address):
    """A heap hit's address is where a POINTER TO our needle lives - i.e.
    a member field inside some owning object - not necessarily "the"
    object's base address in any single, well-defined sense. This
    codebase is confirmed to use multiple inheritance (EndTurnButton
    itself has 9 distinct vtables at 9 different offsets, from Phase 4),
    so a legitimate pointer elsewhere in memory can target ANY of an
    object's base-class subobjects, not just its primary offset-0
    vtable - there is no single "the object base" to discover here, and
    describing this as finding one overclaims what the evidence supports.

    So instead of guessing at one true base, this scans backward from the
    field for every qword that looks like a genuine vtable - checked by
    actually dereferencing it and counting how many of ITS entries point
    into the module's executable .text section (much stronger evidence
    than merely the value falling somewhere in .rdata, though still a
    heuristic, not proof - a weird constant table could in principle
    pass too) - and returns every such candidate found in the window,
    nearest first. Each is a legitimate thing some pointer elsewhere
    could plausibly target. Which one, if any, actually leads somewhere
    is for the next climb-and-relaunch round to determine
    empirically (does searching for pointers to it lead anywhere, does it
    eventually stabilize into a module-relative RVA) - not for this
    heuristic to decide up front.
    """
    rdata_bounds = get_rdata_bounds(module_base, sections)
    text_bounds = get_text_bounds(module_base, sections)
    if rdata_bounds is None or text_bounds is None:
        return []
    rdata_start, rdata_end = rdata_bounds

    window_start = max(0, field_address - BACKSCAN_WINDOW)
    size = field_address - window_start
    if size <= 0:
        return []
    data = read_bytes(hProcess, window_start, size)
    if data is None:
        return []

    candidates = []
    for off in range(size - 8, -1, -8):
        value = struct.unpack_from("<Q", data, off)[0]
        if rdata_start <= value < rdata_end:
            candidate_addr = window_start + off
            # candidate_addr is the heap location HOLDING the pointer (what we
            # report/climb with - the vptr sits at a subobject's own offset 0).
            # `value` is what it points TO - the actual vtable, in .rdata - and
            # that's what needs dereferencing to check for vtable shape.
            if looks_like_vtable(hProcess, value, text_bounds):
                candidates.append((candidate_addr, field_address - candidate_addr))
    return candidates


def scan_module_image_for_needle(hProcess, module_base, sections, needle_bytes):
    hits = []
    for s in sections:
        abs_addr = module_base + s["rva"]
        size = s["size"]
        if size <= 0:
            continue
        data = read_bytes(hProcess, abs_addr, size)
        if data is None:
            continue
        for off in find_needle_offsets(data, needle_bytes):
            hit_addr = abs_addr + off
            hits.append({"address": hit_addr, "rva": hit_addr - module_base, "section": s["name"]})
    return hits


def scan_heap_for_needle(hProcess, needle_bytes):
    hits = []
    addr = 0
    mbi = MEMORY_BASIC_INFORMATION()
    USER_SPACE_CEILING = 0x00007FFFFFFFFFFF

    print("Scanning heap (MEM_COMMIT + MEM_PRIVATE) for pointers to the needle (~1-2 minutes)...")
    t0 = time.time()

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
                data = read_bytes(hProcess, region_base + offset, chunk_size)
                if data:
                    for off in find_needle_offsets(data, needle_bytes):
                        hits.append(region_base + offset + off)
                offset += chunk_size

        addr = region_base + region_size

    print(f"Heap scan done in {time.time() - t0:.1f}s. Hits: {len(hits)}")
    return hits


def main():
    needle_addr = None
    if len(sys.argv) > 1:
        try:
            needle_addr = int(sys.argv[1], 16)
        except ValueError:
            print(f"Could not parse '{sys.argv[1]}' as a hex address. Example: 0x1A2B3C4D5E6F")
            sys.exit(1)

    pid = find_pid_by_name("Gladius.exe")
    if pid is None:
        print("Could not find a running Gladius.exe process.")
        sys.exit(1)
    print(f"Found Gladius.exe, PID {pid}.")

    module_base = find_module_base(pid, "Gladius.exe")
    if module_base is None:
        print("Could not resolve module base.")
        sys.exit(1)
    print(f"Module base: 0x{module_base:016X}")

    hProcess = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not hProcess:
        print(f"OpenProcess failed (WinError {ctypes.get_last_error()}).")
        sys.exit(1)

    try:
        if needle_addr is None:
            print("No address given - locating the EndTurnButton object first (vtable scan)...")
            needle_addr = locate_endturnbutton(hProcess, module_base)
            if needle_addr is None:
                print("Could not locate the EndTurnButton object. Is a game currently loaded?")
                sys.exit(1)
            label = "EndTurnButton"
        else:
            label = f"0x{needle_addr:016X}"

        print(f"\nSearching for pointers to 0x{needle_addr:016X} ({label})...\n")
        needle_bytes = struct.pack("<Q", needle_addr)

        sections = parse_pe_sections(hProcess, module_base)
        writable_sections = [s for s in sections if s["characteristics"] & IMAGE_SCN_MEM_WRITE]
        print(
            f"Module has {len(sections)} section(s), {len(writable_sections)} writable "
            f"({', '.join(s['name'] for s in writable_sections)})."
        )

        module_hits = scan_module_image_for_needle(hProcess, module_base, writable_sections, needle_bytes)
        heap_hits = scan_heap_for_needle(hProcess, needle_bytes)

        print(f"\n=== Results for needle 0x{needle_addr:016X} ({label}) ===")
        print(f"Module base this run: 0x{module_base:016X}\n")

        if module_hits:
            print(f"MODULE-IMAGE hits ({len(module_hits)}) - these are the interesting ones:")
            for h in module_hits:
                print(f"  0x{h['address']:016X}  RVA=0x{h['rva']:X}  section={h['section']}")
            print("  -> Rerun this scan after 2-3 fresh relaunches of the game. Any RVA that")
            print("     reproduces EVERY time is a real static pointer - check with diff_pointer_scans.py.")
        else:
            print("MODULE-IMAGE hits: none.")

        print()
        heap_hit_records = []
        if heap_hits:
            print(f"HEAP hits ({len(heap_hits)}) - candidate intermediate pointer targets:")
            first_candidate_addr = None
            for addr in heap_hits:
                candidates = find_vtable_anchor_candidates(hProcess, module_base, sections, addr)
                heap_hit_records.append({
                    "address": addr,
                    "candidates": [{"address": c[0], "distance": c[1]} for c in candidates],
                })
                if candidates:
                    print(f"  field @ 0x{addr:016X}  candidate vtable anchors (nearest first):")
                    for c_addr, dist in candidates:
                        print(f"      0x{c_addr:016X}  (-0x{dist:X} bytes back)")
                    if first_candidate_addr is None:
                        first_candidate_addr = candidates[0][0]
                else:
                    print(f"  field @ 0x{addr:016X}  (no vtable-shaped candidate found in the backscan window)")
            print("  -> IMPORTANT: a hit's address is where the POINTER ITSELF lives (a member field")
            print("     inside some owning object) - it is NOT necessarily a 'complete object' base in")
            print("     the C++ sense. This codebase uses multiple inheritance (EndTurnButton itself has")
            print("     9 vtables at 9 offsets), so a pointer into what looks like the 'middle' of an")
            print("     object can be entirely legitimate - it may be an adjusted pointer to one of that")
            print("     object's OTHER base-class subobjects, which is exactly why several candidates are")
            print("     listed per field instead of one 'the' answer. Try climbing with any of them -")
            print("     one that leads somewhere (eventually stabilizing into a module-relative RVA) is")
            print("     useful; one that dead-ends isn't. The chain itself is the real evidence, not this")
            print("     heuristic. Heap addresses are also NOT stable across relaunches by themselves.")
            if first_candidate_addr is not None:
                print(f"       python find_pointer_chain.py 0x{first_candidate_addr:016X}")
        else:
            print("HEAP hits: none.")

        timestamp = time.strftime("%Y%m%d_%H%M%S")
        safe_label = label.replace(" ", "_").replace(":", "")
        base_name = f"pointer_scan_{safe_label}_{timestamp}"
        out_name = f"{base_name}.txt"
        suffix = 1
        f = None
        while f is None:
            try:
                f = open(out_name, "x")
            except FileExistsError:
                out_name = f"{base_name}_{suffix}.txt"
                suffix += 1
        with f:
            f.write(f"needle=0x{needle_addr:016X}\n")
            f.write(f"label={label}\n")
            f.write(f"module_base=0x{module_base:016X}\n")
            f.write(f"timestamp={timestamp}\n")
            f.write("[module_hits]\n")
            for h in module_hits:
                f.write(f"0x{h['address']:016X} rva=0x{h['rva']:X} section={h['section']}\n")
            f.write("[heap_hits]\n")
            for h in heap_hit_records:
                if h["candidates"]:
                    cand_str = ",".join(f"0x{c['address']:X}:0x{c['distance']:X}" for c in h["candidates"])
                else:
                    cand_str = "none"
                f.write(f"0x{h['address']:016X} candidates={cand_str}\n")
        print(f"\nSaved results to {out_name}")

    finally:
        kernel32.CloseHandle(hProcess)


if __name__ == "__main__":
    main()
