"""
Compares 2+ result files produced by find_pointer_chain.py, ideally each
from a SEPARATE relaunch of the game, and reports which MODULE-IMAGE hits
reproduced at the exact same RVA in every file given - those are the real
static-pointer candidates, since a module-relative offset is fixed for a
given build and should never change between launches. A hit that only
shows up in some files is very likely coincidental heap-pattern noise
that happened to land in a writable module section, and should be
discarded.

Heap hits are NOT diffed for equality - their absolute addresses are
expected to differ every relaunch by design (ASLR re-randomizes heap
layout each run). They're just listed per file so you can eyeball them
if you want to pick one to climb further with find_pointer_chain.py in a
later session. Each heap hit also carries the candidate vtable-anchor
addresses find_pointer_chain.py found for it (when any were found) -
climb with one of THOSE, not the raw field address, since a hit's
address is where the pointer itself lives, not the address of an object.
There can be several candidates per field (this codebase uses multiple
inheritance, so more than one is often legitimate) - if one dead-ends,
try another for the same field.

Usage:
    python diff_pointer_scans.py pointer_scan_a.txt pointer_scan_b.txt [more...]

Needs at least 2 files to say anything useful; 3 is better (a coincidence
surviving 2 relaunches is unlikely but not impossible, surviving 3 is
essentially never).
"""

import re
import sys


def parse_result_file(path):
    module_hits = {}  # rva -> (address, section)
    heap_hits = []  # list of {"address", "candidates": [{"address", "distance"}, ...]}
    section = None
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            if line == "[module_hits]":
                section = "module"
                continue
            if line == "[heap_hits]":
                section = "heap"
                continue
            if not line or line.startswith(("needle=", "label=", "module_base=", "timestamp=")):
                continue
            if section == "module":
                m = re.match(r"(0x[0-9A-Fa-f]+) rva=(0x[0-9A-Fa-f]+) section=(\S+)", line)
                if m:
                    addr, rva, sect = m.groups()
                    module_hits[int(rva, 16)] = (int(addr, 16), sect)
            elif section == "heap":
                m = re.match(r"(0x[0-9A-Fa-f]+) candidates=(\S+)", line)
                if m:
                    addr, cand_str = m.groups()
                    candidates = []
                    if cand_str != "none":
                        for pair in cand_str.split(","):
                            c_addr, c_dist = pair.split(":")
                            candidates.append({"address": int(c_addr, 16), "distance": int(c_dist, 16)})
                    heap_hits.append({"address": int(addr, 16), "candidates": candidates})
    return module_hits, heap_hits


def main():
    if len(sys.argv) < 3:
        print("Usage: python diff_pointer_scans.py <scan1.txt> <scan2.txt> [scan3.txt ...]")
        print("Needs at least 2 files (from separate game relaunches) to be useful.")
        sys.exit(1)

    files = sys.argv[1:]
    parsed = [(path, *parse_result_file(path)) for path in files]

    print(f"Comparing {len(files)} scan(s):")
    for path, module_hits, heap_hits in parsed:
        print(f"  {path}: {len(module_hits)} module hit(s), {len(heap_hits)} heap hit(s)")

    rva_sets = [set(module_hits.keys()) for _, module_hits, _ in parsed]
    stable_rvas = set.intersection(*rva_sets) if rva_sets else set()

    print(f"\n=== RVAs present in ALL {len(files)} scans (real static candidates) ===")
    if stable_rvas:
        _, first_hits, _ = parsed[0]
        for rva in sorted(stable_rvas):
            addr, section = first_hits[rva]
            print(f"  RVA=0x{rva:X}  section={section}  -> module_base + 0x{rva:X}")
        print("\nThese reproduced at the same offset across every relaunch given. Use")
        print("module_base + this RVA as a fixed anchor - dereference it live and confirm")
        print("it leads to a valid object (either EndTurnButton itself, passing the 9-vtable")
        print("check, or the next hop up if this was a climbed intermediate needle).")
    else:
        print("  None. No module-image hit was stable across all scans given.")
        print("  Likely means EndTurnButton isn't pointed to directly by a static var this")
        print("  many hops up yet - pick one of the candidate vtable-anchor addresses listed")
        print("  below for a HEAP hit, climb it with")
        print("  `python find_pointer_chain.py <candidate_address>`, and repeat this whole")
        print("  process one level further up the chain.")

    print("\n=== Heap hits per scan (not diffable - addresses change every relaunch) ===")
    for path, _, heap_hits in parsed:
        print(f"  {path}:")
        if not heap_hits:
            print("    (none)")
        for h in heap_hits:
            if h["candidates"]:
                print(f"    field @ 0x{h['address']:016X}  candidate vtable anchors (nearest first):")
                for c in h["candidates"]:
                    print(f"        0x{c['address']:016X}  (-0x{c['distance']:X} bytes back)")
            else:
                print(f"    field @ 0x{h['address']:016X}  (no vtable-shaped candidate found - do not climb with the raw address)")


if __name__ == "__main__":
    main()
