# Gladius Auto-End-Turn

I wanted to spend less time confirming that I was finished with a turn. This is a small external helper for *Warhammer 40,000: Gladius – Relics of War* that presses Space when the main action button changes to **End Turn**. You play the turn; it handles the final confirmation.

The distinction matters because Space is bound to `Controls/NextTask`, not exclusively to ending turns. The same input also handles unit orders, city management, research, and other prompts. The helper watches the button’s actual state rather than pressing Space on a timer.

## How it works

The button’s state logic lives in the executable, so this implementation uses read-only process access rather than an XML mod. At startup, it locates the live `EndTurnButton` object by scanning for a known vtable pointer and checking the surrounding object layout. Once located, it reads a single 32-bit state field every 250 ms.

When the state changes to `EndTurn`, it checks that Gladius has focus, waits 250 ms for closing UI transitions to settle, checks the state again, and sends one Space keypress through Windows `SendInput`. It does not repeatedly press while the button remains in that state.

There are no game-file changes, memory writes, code injection, or debugger attachment. The runtime is one Python script using only the standard library; no game binaries or symbols are needed alongside it.

## Running it

Requires Windows, 64-bit Python 3, and Space bound to the game’s Next Task action. Keep `auto_end_turn.py` and `auto_press_config.json` together, load a game, then run:

```powershell
python auto_end_turn.py
```

Allow the initial scan to finish, then return to Gladius. **Ctrl+Alt+P** pauses/resumes; **Ctrl+Alt+Q** quits. It starts unpaused. Transitions observed while paused or unfocused are skipped, not queued for later.

The supplied configuration enables only `EndTurn`. You can also enable states such as `ExitCity` or `ExecuteQueuedOrders` in `auto_press_config.json`; each enabled state triggers the same single Space press. Restart the helper after changing the configuration.

## Limitations

The game can display **End Turn** while optional actions are still available. This helper does not evaluate whether you are tactically finished—pause it when you want to use an ability, select a target, or reconsider before the turn advances.

The memory addresses and layout are build-specific, not a supported API. Game updates may require changes, and the script does not automatically verify the game version. Restart it when loading another game or restarting Gladius so it can locate the object again.

An independent project, not an official Proxy Studios or Slitherine tool.
