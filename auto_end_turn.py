"""
Auto-End-Turn helper for Warhammer 40,000: Gladius - Relics of War.

Watches the live gladius::gui::world::EndTurnButton object and, the moment
its state field transitions INTO one of the enabled states (see
auto_press_config.json), waits SETTLE_DELAY_SECONDS, re-checks the state,
and synthesizes a single Space keypress via SendInput. The settle delay
exists because the state field can flip before a closing UI screen (e.g.
Choose Research) has fully released input.

Finding the object survives game updates:
1. At startup the button's vtable RVAs and their subobject offsets are read
   from the MSVC RTTI baked into Gladius.exe itself (TypeDescriptor ->
   CompleteObjectLocators -> vtables). Nothing build-specific is hardcoded
   except the state field offset (+0x468) and the state values, which live
   in the button's own members and need a live re-check if a patch ever
   changes them.
2. Committed private memory is scanned for one of those vtable pointers and
   each hit is verified against all of the others at their offsets.

The helper can be started at any time: it waits for Gladius to launch,
waits for a game to be loaded, rescans when the button goes away (back to
the menu, loading another save), and goes back to waiting if Gladius exits.

Safety notes:
- Space is bound to Controls/NextTask, the same polymorphic control used for
  every one of the button's meanings, not a dedicated "end turn" key.
  Correctness rests on the enabled-states gate; the worst case of a wrong
  gate is an extra Space press, same as a stray real keypress.
- The keypress only fires while Gladius is the foreground window. It never
  steals focus, and transitions seen while unfocused or paused are skipped,
  not queued.
- Process access is read-only (PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
  ReadProcessMemory). No memory writes, no injection, no debugger.

Controls (global hotkeys, work from inside the game):
    Ctrl+Alt+P - pause / resume
    Ctrl+Alt+Q - quit

Usage:
    Double-click auto_end_turn.py, or run: python auto_end_turn.py
"""

import ctypes
from ctypes import wintypes
import json
import os
import struct
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

# ---- tunables ----
STATE_FIELD_OFFSET = 0x468
POLL_INTERVAL_SECONDS = 0.25
SETTLE_DELAY_SECONDS = 0.25
WAIT_FOR_PROCESS_SECONDS = 2.0
RESCAN_INTERVAL_SECONDS = 5.0

PROCESS_NAME = "Gladius.exe"
RTTI_CLASS_NAME = b".?AVEndTurnButton@world@gui@gladius@@\0"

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

# Config keys accepted in auto_press_config.json. "Please Wait" (7) is a
# processing overlay, not a real NextTask meaning, so it's never offered.
# "ClearNotifications" has never been observed live, so it has no value.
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

# ---- Win32 constants ----
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
STILL_ACTIVE = 259
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
MAX_PATH = 260
USER_SPACE_CEILING = 0x00007FFFFFFFFFFF

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_SPACE = 0x20
VK_P = 0x50
VK_Q = 0x51
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
HOTKEY_PAUSE = 1
HOTKEY_QUIT = 2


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


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class MOUSEINPUT(ctypes.Structure):
    # Unused, but it's the largest union member and so sets sizeof(INPUT),
    # which SendInput checks.
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", INPUT_UNION)]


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
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.VirtualQueryEx.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MEMORY_BASIC_INFORMATION), ctypes.c_size_t]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t
kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = ctypes.c_uint
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
user32.PeekMessageW.restype = wintypes.BOOL


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---- config ----
def write_default_config(path):
    """Create the config with every known state listed, only EndTurn on.
    The file is per-user (git-ignored), so this is how a fresh copy gets one."""
    defaults = {name: value in DEFAULT_AUTO_PRESS_STATES for name, value in STATE_VALUE_BY_NAME.items()}
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(defaults, f, indent=2)
            f.write("\n")
        print(f"Created {os.path.basename(path)} with EndTurn enabled. "
              f"Edit it to turn on other states, then restart the helper.")
    except OSError as exc:
        print(f"Couldn't create {path} ({exc}) - using EndTurn only.")


def load_auto_press_states(path):
    """Read {"StateName": true/false} and return the set of enabled state
    values. Creates a default file if missing; falls back to {EndTurn} if
    the file is unreadable."""
    if not os.path.exists(path):
        write_default_config(path)
        return set(DEFAULT_AUTO_PRESS_STATES)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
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
        elif value:
            enabled.add(STATE_VALUE_BY_NAME[name])

    if not enabled:
        print("Warning: no states enabled in config - Space will never be sent.")
    return enabled


# ---- hotkeys ----
class QuitRequested(Exception):
    pass


class Hotkeys:
    """Global Ctrl+Alt+P / Ctrl+Alt+Q via RegisterHotKey. Windows queues the
    presses, so none are missed between polls or during the memory scan."""

    def __init__(self):
        self.paused = False
        self.registered = []
        for hk_id, vk, label in ((HOTKEY_PAUSE, VK_P, "Ctrl+Alt+P"), (HOTKEY_QUIT, VK_Q, "Ctrl+Alt+Q")):
            if user32.RegisterHotKey(None, hk_id, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, vk):
                self.registered.append(hk_id)
            else:
                print(f"Warning: couldn't register {label} (another program may own it).")

    def pump(self):
        """Handle queued hotkey presses. Raises QuitRequested on Ctrl+Alt+Q."""
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
            if msg.wParam == HOTKEY_QUIT:
                raise QuitRequested
            if msg.wParam == HOTKEY_PAUSE:
                self.paused = not self.paused
                log("Paused." if self.paused else "Resumed.")

    def sleep(self, seconds):
        """Sleep while staying responsive to hotkeys."""
        end = time.monotonic() + seconds
        while True:
            self.pump()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.05))

    def close(self):
        for hk_id in self.registered:
            user32.UnregisterHotKey(None, hk_id)


# ---- process helpers ----
def find_pid_by_name(name):
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return None
    try:
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = kernel32.Process32First(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.decode(errors="ignore").lower() == name.lower():
                return entry.th32ProcessID
            ok = kernel32.Process32Next(snap, ctypes.byref(entry))
        return None
    finally:
        kernel32.CloseHandle(snap)


def find_module(pid, module_name):
    """Return (base address, exe path) of the named module, or None."""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, pid)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return None
    try:
        entry = MODULEENTRY32()
        entry.dwSize = ctypes.sizeof(MODULEENTRY32)
        ok = kernel32.Module32First(snap, ctypes.byref(entry))
        while ok:
            if entry.szModule.decode(errors="ignore").lower() == module_name.lower():
                return entry.modBaseAddr, entry.szExePath.decode(errors="replace")
            ok = kernel32.Module32Next(snap, ctypes.byref(entry))
        return None
    finally:
        kernel32.CloseHandle(snap)


def launched_by_double_click():
    """True if Explorer started us (directly, or via the py.exe launcher),
    meaning the console window will vanish the moment we exit."""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return False
    try:
        procs = {}
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = kernel32.Process32First(snap, ctypes.byref(entry))
        while ok:
            procs[entry.th32ProcessID] = (entry.th32ParentProcessID,
                                          entry.szExeFile.decode(errors="ignore").lower())
            ok = kernel32.Process32Next(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)

    parent = procs.get(os.getpid(), (None, ""))[0]
    for _ in range(2):  # python.exe <- [py.exe <-] explorer.exe
        parent_pid, name = procs.get(parent, (None, ""))
        if name == "explorer.exe":
            return True
        if name not in ("py.exe", "pyw.exe", "python.exe"):
            return False
        parent = parent_pid
    return False


def process_alive(hProcess):
    code = wintypes.DWORD(0)
    return bool(kernel32.GetExitCodeProcess(hProcess, ctypes.byref(code))) and code.value == STILL_ACTIVE


def read_bytes(hProcess, address, size):
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(hProcess, ctypes.c_void_p(address), buf, size, ctypes.byref(got))
    if not ok or got.value == 0:
        return None
    return buf.raw[: got.value]


def read_u64(hProcess, address):
    data = read_bytes(hProcess, address, 8)
    return struct.unpack("<Q", data)[0] if data and len(data) == 8 else None


def read_u32(hProcess, address):
    data = read_bytes(hProcess, address, 4)
    return struct.unpack("<I", data)[0] if data and len(data) == 4 else None


def is_foreground(pid):
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    fg_pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
    return fg_pid.value == pid


def send_space_keypress():
    extra = ctypes.c_ulong(0)
    down = INPUT(type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(VK_SPACE, 0, 0, 0, ctypes.pointer(extra))))
    up = INPUT(type=INPUT_KEYBOARD,
               union=INPUT_UNION(ki=KEYBDINPUT(VK_SPACE, 0, KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))))
    user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(0.03)
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


# ---- RTTI: find the button's vtables in the exe ----
def resolve_vtables_from_rtti(exe_path):
    """Read MSVC x64 RTTI from Gladius.exe and return {subobject offset:
    vtable RVA} for every vtable EndTurnButton has.

    TypeDescriptor  = 16 bytes header + mangled class name
    CompleteObjectLocator (COL) = {signature=1, offset, cdOffset,
        TypeDescriptor RVA, ClassHierarchy RVA, self RVA}; one per vtable,
        and its `offset` is where that vtable sits inside the object.
    vtable[-1] = absolute (preferred-base) pointer to its COL.
    """
    with open(exe_path, "rb") as f:
        data = f.read()

    pe = struct.unpack_from("<I", data, 0x3C)[0]
    num_sections = struct.unpack_from("<H", data, pe + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    image_base = struct.unpack_from("<Q", data, opt + 24)[0]
    sections = {}
    for i in range(num_sections):
        o = opt + opt_size + i * 40
        name = data[o:o + 8].rstrip(b"\0").decode(errors="replace")
        _vsize, va, raw_size, raw_ptr = struct.unpack_from("<IIII", data, o + 8)
        sections[name] = (va, raw_ptr, raw_size)

    def off_to_rva(off):
        for va, raw_ptr, raw_size in sections.values():
            if raw_ptr <= off < raw_ptr + raw_size:
                return off - raw_ptr + va
        return None

    name_off = data.find(RTTI_CLASS_NAME)
    if name_off == -1:
        raise RuntimeError("EndTurnButton's RTTI name isn't in Gladius.exe - the class may have been renamed.")
    td_rva = off_to_rva(name_off) - 0x10

    _va, rd_start, rd_size = sections[".rdata"]
    rd_end = rd_start + rd_size

    # Each COL holds td_rva at +12; find those, then confirm signature/self.
    col_offsets = {}
    needle = struct.pack("<I", td_rva)
    hit = data.find(needle, rd_start, rd_end)
    while hit != -1:
        col = hit - 12
        if col >= rd_start:
            sig, obj_off, _cd, td, _chd, self_rva = struct.unpack_from("<IIIIII", data, col)
            if sig == 1 and td == td_rva and self_rva == off_to_rva(col):
                col_offsets[self_rva] = obj_off
        hit = data.find(needle, hit + 1, rd_end)

    vtables = {}
    for col_rva, obj_off in col_offsets.items():
        ref = data.find(struct.pack("<Q", image_base + col_rva), rd_start, rd_end)
        if ref != -1:
            vtables[obj_off] = off_to_rva(ref) + 8

    if not vtables:
        raise RuntimeError("Found EndTurnButton's RTTI name but no vtables for it.")
    return vtables


# ---- locating the live object ----
def count_vtable_matches(hProcess, candidate_base, expected):
    return sum(1 for off, vt in expected.items() if read_u64(hProcess, candidate_base + off) == vt)


def locate_endturnbutton(hProcess, expected, hotkeys):
    """Scan committed private memory for the button. `expected` maps
    subobject offset -> absolute vtable address. Searches for the vtable at
    the largest offset and verifies every hit against all the others,
    returning on the first match (tolerating one flaky read)."""
    needle_off = max(expected)
    needle = struct.pack("<Q", expected[needle_off])
    required = max(1, len(expected) - 1)

    mbi = MEMORY_BASIC_INFORMATION()
    addr = 0
    CHUNK = 8 * 1024 * 1024
    while addr < USER_SPACE_CEILING:
        if not kernel32.VirtualQueryEx(hProcess, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            break
        region_base = mbi.BaseAddress or addr
        region_size = mbi.RegionSize or 0x1000
        readable = (mbi.State == MEM_COMMIT and mbi.Type == MEM_PRIVATE
                    and mbi.Protect != PAGE_NOACCESS and not (mbi.Protect & PAGE_GUARD))
        if readable:
            for chunk_start in range(0, region_size, CHUNK):
                hotkeys.pump()
                data = read_bytes(hProcess, region_base + chunk_start, min(CHUNK, region_size - chunk_start))
                if not data:
                    continue
                i = data.find(needle)
                while i != -1:
                    candidate = region_base + chunk_start + i - needle_off
                    if candidate >= 0 and count_vtable_matches(hProcess, candidate, expected) >= required:
                        return candidate
                    i = data.find(needle, i + 1)
        addr = region_base + region_size
    return None


# ---- main flow ----
def watch_button(hProcess, pid, object_base, first_vtable, auto_press_states, hotkeys):
    """Poll the state field until the button goes away. Returns normally
    when the object is no longer valid (the caller rescans)."""
    field = object_base + STATE_FIELD_OFFSET
    last_value = None
    was_foreground = None

    while True:
        hotkeys.pump()

        if read_u64(hProcess, object_base) != first_vtable:
            log("Button gone (left the game or loaded another save) - looking for it again.")
            return

        now_foreground = is_foreground(pid)
        if now_foreground != was_foreground:
            if was_foreground is not None or not now_foreground:
                log("Gladius focused." if now_foreground else "Gladius not focused - no keypresses until it is.")
            was_foreground = now_foreground

        value = read_u32(hProcess, field)
        if value is None:
            return

        if value != last_value:
            label = STATE_NAMES.get(value)
            if label is None:
                log(f"state = {value}  (unknown value - if this keeps happening the state field "
                    f"at +0x{STATE_FIELD_OFFSET:X} may have moved in a game update)")
            else:
                will_press = value in auto_press_states
                log(f"state = {value}  {label}{'  <-- auto-press' if will_press else ''}")
                if will_press:
                    if hotkeys.paused:
                        print("    (paused - not sending Space)")
                    elif not now_foreground:
                        print("    (Gladius not focused - not sending Space)")
                    else:
                        hotkeys.sleep(SETTLE_DELAY_SECONDS)
                        confirm = read_u32(hProcess, field)
                        if confirm != value:
                            print("    (state changed during settle delay - not sending Space)")
                            value = confirm if confirm is not None else value
                        elif hotkeys.paused:
                            print("    (paused during settle delay - not sending Space)")
                        elif not is_foreground(pid):
                            print("    (Gladius lost focus during settle delay - not sending Space)")
                        else:
                            send_space_keypress()
                            print("    -> sent Space")
            last_value = value

        hotkeys.sleep(POLL_INTERVAL_SECONDS)


def run_session(pid, auto_press_states, hotkeys, rtti_cache):
    """Attach to one Gladius process and work until it exits."""
    module = find_module(pid, PROCESS_NAME)
    if module is None:
        log("Couldn't read Gladius's module info yet - retrying.")
        hotkeys.sleep(WAIT_FOR_PROCESS_SECONDS)
        return
    base, exe_path = module

    key = (exe_path, os.path.getmtime(exe_path))
    if key not in rtti_cache:
        rtti_cache.clear()
        rtti_cache[key] = resolve_vtables_from_rtti(exe_path)
        log(f"Read {len(rtti_cache[key])} EndTurnButton vtables from the exe's RTTI.")
    expected = {off: base + rva for off, rva in rtti_cache[key].items()}

    hProcess = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not hProcess:
        log(f"OpenProcess failed (WinError {ctypes.get_last_error()}) - retrying.")
        hotkeys.sleep(RESCAN_INTERVAL_SECONDS)
        return

    try:
        said_waiting = False
        while process_alive(hProcess):
            if not said_waiting:
                log("Looking for the End Turn button...")
            object_base = locate_endturnbutton(hProcess, expected, hotkeys)
            if object_base is None:
                if not said_waiting:
                    log("Not found - is a game loaded? Will keep checking.")
                    said_waiting = True
                hotkeys.sleep(RESCAN_INTERVAL_SECONDS)
                continue
            said_waiting = False
            log(f"Found it at 0x{object_base:X}. Watching. "
                f"(Ctrl+Alt+P pause, Ctrl+Alt+Q quit{', currently PAUSED' if hotkeys.paused else ''})")
            watch_button(hProcess, pid, object_base, expected[0], auto_press_states, hotkeys)
        log("Gladius exited.")
    finally:
        kernel32.CloseHandle(hProcess)


def main():
    auto_press_states = load_auto_press_states(CONFIG_FILE)
    enabled = sorted(n for n, v in STATE_VALUE_BY_NAME.items() if v in auto_press_states)
    print(f"Auto-press enabled for: {', '.join(enabled) if enabled else '(none)'}")
    print("Ctrl+Alt+P = pause/resume, Ctrl+Alt+Q = quit.\n")

    hotkeys = Hotkeys()
    rtti_cache = {}
    try:
        said_waiting = False
        while True:
            pid = find_pid_by_name(PROCESS_NAME)
            if pid is None:
                if not said_waiting:
                    log("Waiting for Gladius to start...")
                    said_waiting = True
                hotkeys.sleep(WAIT_FOR_PROCESS_SECONDS)
                continue
            said_waiting = False
            log(f"Found Gladius (PID {pid}).")
            run_session(pid, auto_press_states, hotkeys, rtti_cache)
    except (QuitRequested, KeyboardInterrupt):
        print("\nQuitting.")
    except RuntimeError as exc:
        print(f"\nError: {exc}")
    finally:
        hotkeys.close()
        if launched_by_double_click():
            input("Press Enter to close this window.")


if __name__ == "__main__":
    main()
