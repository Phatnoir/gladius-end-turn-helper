# Gladius Auto-End-Turn

I wanted to spend less time confirming that I was finished with a turn. This is a small external helper for *Warhammer 40,000: Gladius – Relics of War* that presses Space when the main action button changes to **End Turn**. You play the turn; it handles the final confirmation.

The distinction matters because Space is bound to `Controls/NextTask`, not exclusively to ending turns. The same input also handles unit orders, city management, research, and other prompts. The helper watches the button’s actual state rather than pressing Space on a timer.

## How it works

The button’s state logic lives in the executable, so this implementation uses read-only process access rather than an XML mod. At startup, it reads the `EndTurnButton` class's vtable addresses from the RTTI type information inside `Gladius.exe`, so most game patches don't break it. It then finds the live button by scanning for one of those vtables and checking the others at their expected offsets. Once located, it reads a single 32-bit state field every 250 ms.

When the state changes to `EndTurn`, it checks that Gladius has focus, waits 250 ms for closing UI transitions to settle, checks the state again, and sends one Space keypress through Windows `SendInput`. It does not repeatedly press while the button remains in that state.

There are no game-file changes, memory writes, code injection, or debugger attachment. The runtime is one Python script using only the standard library; no game binaries or symbols are needed alongside it.

## Running it

Requires Windows, 64-bit Python 3 from [python.org](https://www.python.org/downloads/), and Space bound to the game’s Next Task action. No packages or virtual environment are needed: it's one script that uses only the standard library, and you can read all of it before running it.

Double-click `auto_end_turn.py`, or run it from a terminal:

```powershell
python auto_end_turn.py
```

You can start it before or after launching Gladius. It waits for the game and for a save to be loaded, and finds the button again if you return to the menu or load another save.

**Ctrl+Alt+P** pauses/resumes; **Ctrl+Alt+Q** quits. It starts unpaused. Transitions observed while paused or unfocused are skipped, not queued for later.

On first run it creates `auto_press_config.json` next to the script, with only `EndTurn` enabled. You can also enable states such as `ChooseResearch`, `ExitCity` or `ExecuteQueuedOrders`; each enabled state triggers the same single Space press. Restart the helper after changing the configuration. The file is yours: it's git-ignored, so updates won't overwrite it.

## Limitations

The game can display **End Turn** while optional actions are still available. This helper does not evaluate whether you are tactically finished—pause it when you want to use an ability, select a target, or reconsider before the turn advances.

This relies on game internals, not a supported API. The vtable addresses are looked up automatically, but the state field's offset (`+0x468`) and its values are still hardcoded. A patch that changes the button's own data would need those re-checked. If that happens, the helper logs "unknown value" warnings.

An independent project, not an official Proxy Studios or Slitherine tool. Free and open source under the [MIT License](LICENSE).

## Repository layout

- `auto_end_turn.py`: the helper. It's the only file you need.
- `investigation/`: how this was figured out. It holds the research scripts, memory snapshots and `PROJECT_LOG.md`. You don't need any of it to run the helper.

## Checking the work yourself

A tool that reads a game's memory shouldn't be taken on trust. [`investigation/PROJECT_LOG.md`](investigation/PROJECT_LOG.md) records how each piece was worked out: why an XML mod couldn't do this, how the button object and its vtables were identified, how the state field at `+0x468` was found by diffing memory snapshots, and how the December 2026 update was handled. The note at the top of the log points to the sections that back each fact. The log is a working notebook, so parts of it are outdated, and the scripts in that folder still use the September 2026 addresses.
