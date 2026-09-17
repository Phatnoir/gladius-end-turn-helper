"""
Auto-End-Turn helper for Warhammer 40,000: Gladius - Relics of War.

Locates the live gladius::gui::world::EndTurnButton object by scanning the
process's committed memory for one of its known vtable pointers, then
verifying the surrounding object layout against the button's other known
vtable offsets (see locate_endturnbutton() below for the exact method).
Once located, it continuously reads the confirmed state field at
object_base + 0x468. The instant that field transitions INTO one of the
enabled states (see auto_press_config.json) - not while it merely stays
there - it waits SETTLE_DELAY_SECONDS, re-checks the state hasn't changed,
and then synthesizes a single Space keypress via SendInput, exactly as if
you had pressed Space yourself. The settle delay exists because the state
field can flip before a closing UI screen (e.g. Choose Research) has fully
released input, which could otherwise swallow an immediately-sent
keystroke.

Which states trigger a keypress is controlled by auto_press_config.json,
a flat {"StateName": true/false} map next to this script. If the file is
missing or fails to parse, only "EndTurn" is enabled by default so the
tool still works out of the box.

Safety notes:
- Space is bound to Controls/NextTask, the same polymorphic control used
  for every one of the button's ~9 meanings (Order Units, Skip City,
  etc.), not a dedicated "end turn" key. Correctness rests entirely on
  the enabled-states gate; if that gate were ever wrong, the worst case is
  an extra Space press that just advances to the next unit/city, same as
  a stray real keypress would.
- The keypress only fires while Gladius is the foreground/focused window.
  It never steals or forces focus - if you've alt-tabbed away, the
  transition is skipped (and will not retroactively fire once you tab
  back, since it already left the enabled state or a later poll will
  just see it's no longer in one).
- Locating the object is read-only (OpenProcess with only
  PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, ReadProcessMemory). No
  memory writes, no injection, no debugger, no suspension. The only
  interaction with the game at all is the single synthesized keypress.

Controls while running:
    Ctrl+Alt+P - pause / resume (state is still polled and printed, but
        no keypress will be sent while paused)
    Ctrl+Alt+Q - quit

Usage:
    python auto_end_turn.py
"""

import ctypes
from ctypes import wintypes
import json
import os
import struct
import sys
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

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
POLL_INTERVAL_SECONDS = 0.25
SETTLE_DELAY_SECONDS = 0.25

STATE_NAMES = {
    1: "Choose Research",
    2: "End Turn (ready)",
    3: "Execute Queued Orders",
    4: "Exit City",
    5: "Order City",
    6: "Order Units",
    7: "Please Wait...",
    8: "Skip City",
    9: "Skip Unit",
}

# Config keys accepted in auto_press_config.json. "Please Wait" (7) is
# deliberately excluded - it's a processing overlay, not a real NextTask
# meaning, so there's never a sensible reason to auto-press through it.
# "ClearNotifications" is also excluded - its numeric state value hasn't
# been observed live yet (see README), so there's nothing to map it to.
STATE_VALUE_BY_NAME = {
    "ChooseResearch": 1,
    "EndTurn": 2,
    "ExecuteQueuedOrders": 3,
    "ExitCity": 4,
    "OrderCity": 5,
    "OrderUnits": 6,
    "SkipCity": 8,
    "SkipUnit": 9,
}

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_press_config.json")
DEFAULT_AUTO_PRESS_STATES = {STATE_VALUE_BY_NAME["EndTurn"]}


def load_auto_press_states(path):
    """Read {"StateName": true/false} from path and return the set of enabled
    state values. Falls back to {EndTurn} if the file is missing, unreadable,
    or not valid JSON, so the tool still works with no config file present."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        print(f"No config file at {path} - defaulting to EndTurn only.")
        return set(DEFAULT_AUTO_PRESS_STATES)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read {path} ({exc}) - defaulting to EndTurn only.")
        return set(DEFAULT_AUTO_PRESS_STATES)

    if not isinstance(raw, dict):
        print(f"{path} does not contain a JSON object - defaulting to EndTurn only.")
        return set(DEFAULT_AUTO_PRESS_STATES)

    enabled = set()
    for name, value in raw.items():
        if name not in STATE_VALUE_BY_NAME:
            print(f"Ignoring unknown state name in {os.path.basename(path)}: {name!r}")
            continue
        if value:
            enabled.add(STATE_VALUE_BY_NAME[name])

    if not enabled:
        print("Warning: no states enabled in config - Space will never be sent.")

    return enabled


INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_SPACE = 0x20
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_P = 0x50
VK_Q = 0x51


# ---- structures (same as find_endturnbutton.py / poll_endturn_state.py) ----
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


# ---- SendInput structures ----
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_short),
        ("wParamH", ctypes.c_ushort),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", KEYBDINPUT),
        ("mi", MOUSEINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("union", INPUT_UNION),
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

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = ctypes.c_uint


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
    (measured: 82.6s -> ~10s). Each raw hit is verified inline (all nine vtable
    slots checked at their known offsets) as soon as it's found, and the scan
    returns immediately on the first verified match - no clustering, and no
    reason to keep reading/searching the rest of the heap once a real object
    has been confirmed. A stray/stale hit that fails verification (e.g. a
    leftover copy in freed-but-not-yet-reused memory) is skipped and the scan
    continues.
    """
    targets = {name: base + rva for name, rva in VTABLE_RVAS.items()}

    NEEDLE_NAME = "WorldListener"
    NEEDLE_OFFSET = VTABLE_MEMBER_OFFSET[NEEDLE_NAME]  # 0x420
    needle_bytes = struct.pack("<Q", targets[NEEDLE_NAME])

    hit_count = 0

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
                    hit_offsets = find_needle_offsets(data, needle_bytes)
                    t_search += time.time() - t_s

                    for off in hit_offsets:
                        hit_count += 1
                        hit_addr = region_base + offset + off
                        candidate_base = hit_addr - NEEDLE_OFFSET
                        if candidate_base < 0:
                            continue
                        matches = verify_candidate_layout(hProcess, candidate_base, targets)
                        if matches >= MIN_EXACT_OFFSET_MATCHES:
                            t_total = time.time() - t0
                            print(f"Scan stopped early at {t_total:.1f}s  "
                                  f"(reads: {t_read:.1f}s  search: {t_search:.1f}s)  "
                                  f"after {hit_count} {NEEDLE_NAME} hit(s)")
                            print(f"Found object base 0x{candidate_base:016X} ({matches}/9 known offsets verified exactly)")
                            return candidate_base

                offset += chunk_size

        addr = region_base + region_size

    t_total = time.time() - t0
    print(f"Scan done in {t_total:.1f}s  "
          f"(reads: {t_read:.1f}s  search: {t_search:.1f}s)  "
          f"{NEEDLE_NAME} hits: {hit_count}")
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


def is_gladius_foreground(pid):
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    fg_pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
    return fg_pid.value == pid


def key_edge_pressed(vk, was_down):
    """Returns (just_pressed, now_down) for simple debounced hotkey polling."""
    state = user32.GetAsyncKeyState(vk)
    now_down = bool(state & 0x8000)
    return (now_down and not was_down), now_down


def ctrl_alt_down():
    ctrl = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
    alt = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
    return ctrl and alt


def send_space_keypress():
    """Synthesize a single Space keydown+keyup via SendInput."""
    extra = ctypes.c_ulong(0)
    down = INPUT(type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(VK_SPACE, 0, 0, 0, ctypes.pointer(extra))))
    up = INPUT(
        type=INPUT_KEYBOARD,
        union=INPUT_UNION(ki=KEYBDINPUT(VK_SPACE, 0, KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))),
    )
    user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(0.03)
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def main():
    auto_press_states = load_auto_press_states(CONFIG_FILE)
    enabled_names = sorted(
        name for name, val in STATE_VALUE_BY_NAME.items() if val in auto_press_states
    )
    print(f"Auto-press enabled for: {', '.join(enabled_names) if enabled_names else '(none)'}")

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

    object_base = locate_endturnbutton(hProcess, base)
    if object_base is None:
        print("Could not locate the EndTurnButton object. Is a game currently loaded?")
        kernel32.CloseHandle(hProcess)
        sys.exit(1)

    field_address = object_base + STATE_FIELD_OFFSET
    print(f"\nPolling +0x{STATE_FIELD_OFFSET:X} at 0x{field_address:016X} every {POLL_INTERVAL_SECONDS}s.")
    print("Space will be sent automatically on entering an enabled state,")
    print("but only while Gladius is the foreground window.")
    print("Controls: Ctrl+Alt+P = pause/resume, Ctrl+Alt+Q = quit. Play normally.\n")

    last_value = None
    paused = False
    p_was_down = False
    q_was_down = False
    was_foreground = is_gladius_foreground(pid)
    if was_foreground:
        print("Gladius is focused - Space will be sent on enabled states.\n")
    else:
        print("Gladius is NOT focused - Space will NOT be sent until it's focused.\n")

    try:
        while True:
            p_edge, p_was_down = key_edge_pressed(VK_P, p_was_down)
            q_edge, q_was_down = key_edge_pressed(VK_Q, q_was_down)
            modifiers_held = ctrl_alt_down()
            q_pressed = q_edge and modifiers_held
            p_pressed = p_edge and modifiers_held

            if q_pressed:
                print("Ctrl+Alt+Q pressed - quitting.")
                break
            if p_pressed:
                paused = not paused
                print(f"{'Paused' if paused else 'Resumed'}.")

            now_foreground = is_gladius_foreground(pid)
            if now_foreground != was_foreground:
                if now_foreground:
                    print("Gladius is now focused - Space will be sent on enabled states.")
                else:
                    print("Gladius lost focus - Space will NOT be sent until it's focused again.")
                was_foreground = now_foreground

            value = read_u32(hProcess, field_address)
            if value is None:
                print("ReadProcessMemory failed - process may have exited or object address is no longer valid.")
                break

            if value != last_value:
                label = STATE_NAMES.get(value, "(unrecognized state)")
                marker = "  <-- WILL AUTO-PRESS" if value in auto_press_states else ""
                timestamp = time.strftime("%H:%M:%S")
                print(f"[{timestamp}] state = {value:<3} {label}{marker}")

                if value in auto_press_states:
                    if paused:
                        print("  (paused - not sending Space)")
                    elif not now_foreground:
                        print("  (Gladius not foreground - not sending Space)")
                    else:
                        # Give any closing UI (e.g. the Choose Research screen)
                        # a moment to actually finish before injecting the
                        # keystroke, then re-check the state didn't move on
                        # in the meantime.
                        time.sleep(SETTLE_DELAY_SECONDS)
                        confirm_value = read_u32(hProcess, field_address)
                        if confirm_value != value:
                            print("  (state changed during settle delay - not sending Space)")
                            value = confirm_value if confirm_value is not None else value
                        else:
                            send_space_keypress()
                            print("  -> sent Space")

                last_value = value

            time.sleep(POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        kernel32.CloseHandle(hProcess)


if __name__ == "__main__":
    main()
