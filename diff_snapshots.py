"""
Diff two memory snapshots taken by dump_snapshot.py.

Prints every 8-byte-aligned word that differs between the two files,
showing each as raw hex bytes and as a little-endian 64-bit value (in
case it's a pointer or integer), so we can spot which offset(s) hold
the button's current state/label.

Usage:
    python diff_snapshots.py snapshot_orderunits3.bin snapshot_endturn.bin
"""

import struct
import sys


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)

    with open(sys.argv[1], "rb") as f:
        a = f.read()
    with open(sys.argv[2], "rb") as f:
        b = f.read()

    if len(a) != len(b):
        print(f"WARNING: snapshot sizes differ ({len(a)} vs {len(b)} bytes) - diffing up to the shorter length.\n")

    length = min(len(a), len(b))
    diffs_found = 0

    print(f"{'offset':>8}  {'-- ' + sys.argv[1]:<28} {'-- ' + sys.argv[2]:<28}")
    for i in range(0, length - (length % 8), 8):
        wa = a[i : i + 8]
        wb = b[i : i + 8]
        if wa != wb:
            diffs_found += 1
            va = struct.unpack("<Q", wa)[0]
            vb = struct.unpack("<Q", wb)[0]
            print(
                f"+0x{i:04X}   {wa.hex(' '):<24} (0x{va:016X})   "
                f"{wb.hex(' '):<24} (0x{vb:016X})"
            )

    # catch any trailing bytes that don't form a full 8-byte word
    tail_start = length - (length % 8)
    if a[tail_start:length] != b[tail_start:length]:
        diffs_found += 1
        print(f"+0x{tail_start:04X}   {a[tail_start:length].hex(' ')}   {b[tail_start:length].hex(' ')}  (trailing partial word)")

    print(f"\n{diffs_found} differing 8-byte word(s) out of {length // 8}.")
    if diffs_found == 0:
        print("No differences found - the two snapshots are byte-for-byte identical in this range.")


if __name__ == "__main__":
    main()
