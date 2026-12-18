#!/usr/bin/env python3
"""
Binary patch for Artemis Spaceship Bridge Simulator 2.9.5 (Artemis.exe).

Fixes Fighter analog steering (FIGHTER_ANALOG_YAW / PITCH / ROLL) unconditionally
overwriting keyboard steering (WASD / QE) every frame whenever useJoystick=1 and
joy 0 is connected — even while the joystick sits idle at center.

What it does:
  Replaces the three 8-byte `movss [edi+offset], xmm0` stores for Fighter analog
  yaw (0x4250BA), pitch (0x4251F1), and roll (0x425331) with relative calls to a
  69-byte position-independent helper placed in the zero-padded tail of .text
  (VA 0x596F10, file offset 0x196310).

  The helper writes xmm0 only if fabsf(xmm0 - 0.5f) > deadzone * 0.5f
  (default deadzone=0.10 -> threshold 0.05f, matching Helm's ANALOG_RUDDER
  check at 0x4244BF). When the stick is idle at center, the store is skipped so
  keyboard WASD/QE input is preserved (and if no key is held, Artemis already
  reset the axis to 0.5f earlier in the same frame, so releasing the stick still
  recenters cleanly).

  No relocation entries are touched, and the stub uses zero absolute addresses,
  so ASLR (DYNAMIC_BASE) remains intact.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import struct
import sys
from pathlib import Path

EXPECTED_SHA256 = "726c230f03f72a63ad42dfea18136e7d27e27c601e5edbfe18fd493216929ff5"
EXPECTED_SIZE = 2802176

IMAGE_BASE = 0x00400000
TEXT_VA = IMAGE_BASE + 0x1000
TEXT_RA = 0x0400
TEXT_DELTA = TEXT_VA - TEXT_RA  # 0x00400C00

# .text VirtualSize field in PE section header
TEXT_VSIZE_OFFSET = 0x220
ORIG_TEXT_VSIZE = 0x00195F03
NEW_TEXT_VSIZE = 0x00195F60

# Zero-padded cave at the end of .text (RA 0x196310..0x196400)
CAVE_RA = 0x196310
CAVE_VA = CAVE_RA + TEXT_DELTA  # 0x00596F10
CAVE_LEN = 69  # 0x45 bytes

SITES = [
    # (name, va, original_bytes, cave_entry_offset)
    ("yaw",   0x004250BA, bytes.fromhex("f30f11871c0a0000"), 0x00),
    ("pitch", 0x004251F1, bytes.fromhex("f30f1187440f0000"), 0x08),
    ("roll",  0x00425331, bytes.fromhex("f30f1187400f0000"), 0x10),
]


def build_cave(deadzone: float) -> bytes:
    """Assemble the 69-byte position-independent SSE2 stub."""
    threshold = deadzone * 0.5
    thresh_bytes = struct.pack("<f", threshold)
    stub = bytearray()
    # +0x00: store_yaw
    stub += bytes.fromhex("8d871c0a0000")  # lea eax, [edi+0A1Ch]
    stub += bytes.fromhex("eb0e")          # jmp +0x0E (-> +0x16)
    # +0x08: store_pitch
    stub += bytes.fromhex("8d87440f0000")  # lea eax, [edi+0F44h]
    stub += bytes.fromhex("eb06")          # jmp +0x06 (-> +0x16)
    # +0x10: store_roll
    stub += bytes.fromhex("8d87400f0000")  # lea eax, [edi+0F40h]
    # +0x16: store_if_active
    stub += bytes.fromhex("b90000003f")    # mov ecx, 3F000000h (0.5f)
    stub += bytes.fromhex("660f6ec9")      # movd xmm1, ecx
    stub += bytes.fromhex("0f28d0")        # movaps xmm2, xmm0
    stub += bytes.fromhex("f30f5cd1")      # subss xmm2, xmm1
    stub += bytes.fromhex("b9ffffff7f")    # mov ecx, 7FFFFFFFh (abs mask)
    stub += bytes.fromhex("660f6ec9")      # movd xmm1, ecx
    stub += bytes.fromhex("0f54d1")        # andps xmm2, xmm1
    stub += b"\xb9" + thresh_bytes         # mov ecx, threshold
    stub += bytes.fromhex("660f6ec9")      # movd xmm1, ecx
    stub += bytes.fromhex("0f2ed1")        # ucomiss xmm2, xmm1
    stub += bytes.fromhex("7604")          # jbe done (+4; also skips NaN)
    stub += bytes.fromhex("f30f1100")      # movss dword ptr [eax], xmm0
    stub += bytes.fromhex("c3")            # ret
    assert len(stub) == CAVE_LEN, f"Unexpected stub length: {len(stub)}"
    return bytes(stub)


def make_call_patch(site_va: int, target_va: int) -> bytes:
    """Assemble `call rel32; nop; nop; nop` (8 bytes)."""
    rel32 = target_va - (site_va + 5)
    return b"\xe8" + struct.pack("<i", rel32) + b"\x90\x90\x90"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_already_patched(data: bytes) -> bool:
    if len(data) != EXPECTED_SIZE:
        return False
    for _, va, _, entry_off in SITES:
        ra = va - TEXT_DELTA
        if data[ra:ra + 8] != make_call_patch(va, CAVE_VA + entry_off):
            return False
    return True


def patch_bytes(data: bytes, deadzone: float) -> bytearray:
    buf = bytearray(data)
    if len(buf) != EXPECTED_SIZE:
        raise ValueError(f"Unexpected file size: {len(buf)} (expected {EXPECTED_SIZE})")

    digest = sha256_bytes(data)
    if digest != EXPECTED_SHA256:
        raise ValueError(
            f"SHA-256 mismatch:\n  got:      {digest}\n  expected: {EXPECTED_SHA256}\n"
            "This patch is only for unpatched Artemis 2.9.5 (Artemis.exe)."
        )

    vsize = struct.unpack_from("<I", buf, TEXT_VSIZE_OFFSET)[0]
    if vsize != ORIG_TEXT_VSIZE:
        raise ValueError(f"Unexpected .text VirtualSize: 0x{vsize:x}")

    if any(b != 0 for b in buf[CAVE_RA:CAVE_RA + CAVE_LEN]):
        raise ValueError(f"Code cave at 0x{CAVE_RA:x} is not empty")

    for name, va, orig, entry_off in SITES:
        ra = va - TEXT_DELTA
        actual = bytes(buf[ra:ra + 8])
        if actual != orig:
            raise ValueError(
                f"Unexpected bytes at {name} (VA 0x{va:x}): "
                f"{actual.hex()} != {orig.hex()}"
            )
        buf[ra:ra + 8] = make_call_patch(va, CAVE_VA + entry_off)

    buf[CAVE_RA:CAVE_RA + CAVE_LEN] = build_cave(deadzone)
    struct.pack_into("<I", buf, TEXT_VSIZE_OFFSET, NEW_TEXT_VSIZE)
    return buf


def main() -> int:
    default_exe = Path(__file__).resolve().parent.parent / "Artemis.exe"
    parser = argparse.ArgumentParser(
        description="Patch Artemis 2.9.5 Fighter analog steering deadzone."
    )
    parser.add_argument(
        "target",
        nargs="?",
        type=Path,
        default=default_exe,
        help=f"Path to Artemis.exe (default: {default_exe})",
    )
    parser.add_argument(
        "--deadzone",
        type=float,
        default=0.10,
        help="Stick deadzone fraction 0.0..0.95 (default: 0.10 = 10%% of full throw, matching Helm).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write patched exe to a separate file instead of modifying target in place.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify target without modifying anything.",
    )
    parser.add_argument(
        "--revert",
        action="store_true",
        help="Restore target from <target>.bak (or verify clean).",
    )
    args = parser.parse_args()

    if not (0.0 <= args.deadzone <= 0.95):
        print("Error: --deadzone must be between 0.0 and 0.95", file=sys.stderr)
        return 2

    target: Path = args.target
    backup = target.with_name(target.name + ".bak")

    if args.revert:
        if not backup.exists():
            print(f"Error: backup not found at {backup}", file=sys.stderr)
            return 1
        bak_data = backup.read_bytes()
        if sha256_bytes(bak_data) != EXPECTED_SHA256:
            print(f"Warning: {backup} SHA-256 does not match stock 2.9.5; restoring anyway.")
        shutil.copy2(backup, target)
        print(f"Restored {target} from {backup}.")
        return 0

    if not target.exists():
        print(f"Error: {target} not found.", file=sys.stderr)
        return 1

    data = target.read_bytes()
    if is_already_patched(data):
        print(f"{target} is already patched (SHA-256: {sha256_bytes(data)}).")
        return 0

    try:
        patched = patch_bytes(data, args.deadzone)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    new_sha = sha256_bytes(bytes(patched))
    if args.check:
        print(f"OK: {target} matches stock Artemis 2.9.5 and is ready to patch.")
        print(f"  Deadzone: {args.deadzone:.3f} (threshold {args.deadzone * 0.5:.4f})")
        print(f"  Patched SHA-256 would be: {new_sha}")
        return 0

    out_path = args.output or target
    if args.output is None and not backup.exists():
        shutil.copy2(target, backup)
        print(f"Backup created: {backup}")

    out_path.write_bytes(patched)
    print(f"Patched successfully -> {out_path}")
    print(f"  Deadzone: {args.deadzone:.3f} (threshold {args.deadzone * 0.5:.4f})")
    print(f"  SHA-256:  {new_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
