# Artemis 2.9.5 Fighter Controls Patch

Fixes a bug in `Artemis.exe` (v2.9.5) where Fighter analog steering (`FIGHTER_ANALOG_YAW`, `FIGHTER_ANALOG_PITCH`, `FIGHTER_ANALOG_ROLL`) unconditionally overwrites keyboard steering (`WASD` / `QE`) every frame whenever `useJoystick=1` and `joy 0` is connected — even when the joystick/throttle is sitting idle at center.

## How it works

In `Artemis.exe`, Helm's `ANALOG_RUDDER` (`0x424422`) checks `fabsf(axis * 0.5f) > 0.05f` before overriding the keyboard. Fighter steering (`0x424F9E`–`0x425339`) skips that check and always writes the joystick value over the keyboard result.

This patch replaces the three 8-byte `movss [edi+offset], xmm0` stores with relative calls to a 69-byte position-independent SSE2 stub in the zero-padded tail of `.text`:

| Site | Virtual Address | File Offset | Original | Patched |
|---|---|---|---|---|
| Fighter Yaw | `0x004250BA` | `0x0244BA` | `movss [edi+0x0A1C], xmm0` | `call 0x00596F10; nop x3` |
| Fighter Pitch | `0x004251F1` | `0x0245F1` | `movss [edi+0x0F44], xmm0` | `call 0x00596F18; nop x3` |
| Fighter Roll | `0x00425331` | `0x024731` | `movss [edi+0x0F40], xmm0` | `call 0x00596F20; nop x3` |
| Stub (code cave) | `0x00596F10` | `0x196310` | 69 zero bytes | `fabsf(xmm0 - 0.5f) > 0.05f` guard |
| `.text` VirtualSize | header | `0x000220` | `0x00195F03` | `0x00195F60` |

- Default deadzone is `0.10` (±10% of full stick throw, i.e. `0.05f` on the internal `[0, 1]` scale), matching Helm.
- When the stick is idle at center, the write is skipped so `WASD` / `QE` work normally. When you release the stick without holding a key, the axis still recenters because Artemis resets it to `0.5f` earlier in the same frame.
- NaN values are also safely skipped (`ucomiss` + `jbe`).
- **ASLR-safe:** no `.reloc` entries are modified and the stub contains zero absolute addresses.

## Usage

Make sure `Artemis.exe` is closed first.

- **Apply:** run `apply_patch.bat` (creates `Artemis.exe.bak` automatically), or:
  ```powershell
  python Patch\patch_artemis_fighter.py
  ```
- **Revert:** run `revert_patch.bat`, or:
  ```powershell
  python Patch\patch_artemis_fighter.py --revert
  ```
- **Dry-run / verify:**
  ```powershell
  python Patch\patch_artemis_fighter.py --check
  ```
- **Custom deadzone** (e.g. 15% for a drifting stick):
  ```powershell
  python Patch\patch_artemis_fighter.py --deadzone 0.15
  ```
