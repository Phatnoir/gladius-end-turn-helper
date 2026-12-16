"""
trace_from_static.py - Multi-path BFS from .data static globals to EndTurnButton.

Runs a bounded BFS from all static globals in .data with multi-predecessor tracking
(DAG-safe: only records shorter-or-equal paths to already-seen nodes). After BFS,
reconstructs ALL qualifying paths from any .data anchor to EndTurnButton and saves
them to a timestamped JSON file for cross-session comparison.

Run this after finding EndTurnButton via the vtable scan in poll_endturn_state.py.
The object base address is printed as "Found object base 0x..." in that script's output.

Usage: python trace_from_static.py <endturn_addr_hex>
"""

import ctypes, struct, sys, collections, json
from ctypes import wintypes
from datetime import datetime

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x00000002

DATA_SECTION_RVA  = 0x00B5A000
DATA_SECTION_SIZE = 0x00084730

HEAP_LOW  = 0x0000000100000000
HEAP_HIGH = 0x00007FF000000000

MAX_DEPTH = 8
MAX_PTRS_PER_NODE = 64
OBJECT_SCAN_SIZE = 0x500
MAX_PATHS = 500   # cap on total reconstructed paths; reported if hit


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
    ok = ctypes.windll.kernel32.ReadProcessMemory(
        hProcess, ctypes.c_void_p(addr), buf, size, ctypes.byref(read))
    if not ok or read.value == 0:
        return None
    return buf.raw[:read.value]


def get_heap_ptrs_from(hProcess, addr):
    data = read_bytes(hProcess, addr, OBJECT_SCAN_SIZE)
    if data is None:
        return []
    results = []
    for i in range(0, len(data) - 7, 8):
        v = struct.unpack_from("<Q", data, i)[0]
        if HEAP_LOW <= v < HEAP_HIGH and v != addr:
            results.append((i, v))
        if len(results) >= MAX_PTRS_PER_NODE:
            break
    return results


def reconstruct_all_paths(target8, predecessors, max_paths):
    """DFS backward through the multi-predecessor DAG, collecting all (anchor_rva, offsets) paths.

    predecessors[node] is a list of (parent, field_offset, anchor_rva):
      - parent=None  → this node is a static root; anchor_rva holds the .data RVA
      - parent=<addr> → heap edge; anchor_rva=None
    """
    results = []

    def dfs(node, offsets_rev, in_path):
        if len(results) >= max_paths:
            return
        for parent, field_offset, anchor_rva in predecessors.get(node, []):
            if parent is None:
                results.append((anchor_rva, list(reversed(offsets_rev))))
            elif parent not in in_path:
                in_path.add(parent)
                dfs(parent, offsets_rev + [field_offset], in_path)
                in_path.remove(parent)

    dfs(target8, [], {target8})
    return results


def main():
    if len(sys.argv) < 2:
        print("Usage: python trace_from_static.py <endturn_addr_hex>")
        print("  Get this address from poll_endturn_state.py's 'Found object base 0x...' line.")
        sys.exit(1)

    target8 = int(sys.argv[1], 16) & ~7
    print(f"Target (EndTurnButton): 0x{target8:016X}")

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

    # Scan .data for static roots
    data_addr = module_base + DATA_SECTION_RVA
    chunk_size = 0x10000
    static_roots = []
    for offset in range(0, DATA_SECTION_SIZE, chunk_size):
        size = min(chunk_size, DATA_SECTION_SIZE - offset)
        data = read_bytes(hProcess, data_addr + offset, size)
        if data is None:
            continue
        for i in range(0, len(data) - 7, 8):
            val = struct.unpack_from("<Q", data, i)[0]
            if HEAP_LOW <= val < HEAP_HIGH:
                rva = DATA_SECTION_RVA + offset + i
                static_roots.append((rva, val))

    print(f"\nFound {len(static_roots)} static roots in .data")

    # Multi-predecessor BFS.
    # seen: node -> depth at first discovery.
    # predecessors: node -> list of (parent_or_None, field_offset_or_rva, anchor_rva_or_None).
    #   Static root entry: (None, rva, rva)
    #   Heap edge entry:   (parent_addr, field_offset, None)
    seen = {}
    predecessors = {}
    frontier = collections.deque()

    for rva, val in static_roots:
        addr8 = val & ~7
        if addr8 == target8:
            # Direct static pointer to target
            predecessors.setdefault(target8, []).append((None, rva, rva))
            continue
        if addr8 not in seen:
            seen[addr8] = 0
            predecessors[addr8] = [(None, rva, rva)]
            frontier.append((addr8, 0))
        else:
            # Multiple .data slots point to the same heap object — record all anchors
            predecessors[addr8].append((None, rva, rva))

    nodes_visited = 0
    extra_edges = 0

    print(f"Starting BFS from {len(seen)} unique root addresses "
          f"(max depth {MAX_DEPTH}, max paths {MAX_PATHS})...")

    while frontier:
        node, depth = frontier.popleft()
        nodes_visited += 1
        if nodes_visited % 5000 == 0:
            print(f"  Visited {nodes_visited}, depth {depth}, frontier {len(frontier)}...")
        if depth >= MAX_DEPTH:
            continue

        ptrs = get_heap_ptrs_from(hProcess, node)
        for field_offset, child in ptrs:
            child8 = child & ~7
            if child8 == node:
                continue

            if child8 == target8:
                # Record every edge that reaches target; don't expand target.
                predecessors.setdefault(target8, []).append((node, field_offset, None))

            elif child8 not in seen:
                seen[child8] = depth + 1
                predecessors[child8] = [(node, field_offset, None)]
                frontier.append((child8, depth + 1))

            elif seen[child8] > depth:
                # Found a strictly shorter path to an already-known node.
                # DAG-safe: depth ordering guarantees no backward edges.
                predecessors[child8].append((node, field_offset, None))
                extra_edges += 1

    print(f"\nBFS complete. Visited {nodes_visited} nodes, {extra_edges} extra edges recorded.")

    if target8 not in predecessors:
        print(f"\nEndTurnButton NOT found within {MAX_DEPTH} hops from .data roots.")
        print("Increase MAX_DEPTH or check that the address is correct.")
        ctypes.windll.kernel32.CloseHandle(hProcess)
        return

    paths = reconstruct_all_paths(target8, predecessors, MAX_PATHS)
    capped = len(paths) >= MAX_PATHS

    # Deduplicate by (anchor_rva, offsets_tuple)
    seen_keys = set()
    unique_paths = []
    for anchor_rva, offsets in paths:
        key = (anchor_rva, tuple(offsets))
        if key not in seen_keys:
            seen_keys.add(key)
            unique_paths.append((anchor_rva, offsets))

    print(f"\nFound {len(unique_paths)} unique (anchor, offsets) path(s)"
          f"{' — MAX_PATHS limit hit, more may exist' if capped else ''}:\n")

    for anchor_rva, offsets in unique_paths:
        offsets_str = " -> ".join(f"0x{o:X}" for o in offsets)
        print(f"  Anchor RVA: 0x{anchor_rva:X}  depth={len(offsets)}  Offsets: [{offsets_str}]")

    # Save timestamped JSON for cross-session intersection
    ts = datetime.now()
    output = {
        "timestamp": ts.isoformat(),
        "module_base": f"0x{module_base:016X}",
        "endturn_addr": f"0x{target8:016X}",
        "paths_capped": capped,
        "unique_path_count": len(unique_paths),
        "paths": [
            {
                "anchor_rva": f"0x{r:X}",
                "offsets": [f"0x{o:X}" for o in offs],
                "depth": len(offs),
            }
            for r, offs in unique_paths
        ],
    }
    fname = f"paths_{ts.strftime('%Y%m%d_%H%M%S')}.json"
    with open(fname, "w") as f:
        json.dump(output, f, indent=2)
    print(f"\nSaved to {fname} — run across sessions then intersect the 'paths' lists.")

    ctypes.windll.kernel32.CloseHandle(hProcess)


if __name__ == "__main__":
    main()
