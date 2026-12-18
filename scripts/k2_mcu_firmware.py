#!/usr/bin/env python3
# Build Kalico for the K2 Pro main and nozzle boards, packed for Creality's loader
#
# The boards keep Creality's bootloader (0x08000000-0x08002fff). It accepts
# only an application at 0x08003000 with Creality's header at +0x200, and
# the stock updater on the T113 (mcu_update / mcu_util) flashes a file named
# <boot>-<app>.bin. So the image is the stock application with three changes,
# and Kalico linked at 0x0800B000 after it:
#
#   +0x0dc  a trampoline in unused vector slots: VTOR = 0x0800B000, load the
#           stack pointer from Kalico's vector table, jump to its reset vector
#   +0x200  the header: version "kal0_xxx_yyy", CRC-16, length
#   one bl  in the stock start-up, after its clock and NVIC set-up, becomes
#           b.w to the trampoline; the rest of the stock code never runs
#   +0x8000 Kalico (CONFIG_STM32_FLASH_START_B000)
#
# The layout is Jacob10383's native-mcu-beta images, read back from his
# fw/*.bin. Only stock files whose SHA-256 is listed in STOCK_BASES are
# accepted, each with its own hand-off offset. Nothing here flashes: the
# installer helper (t113.sh mcu-kalico) stages the files on the T113.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import argparse
import hashlib
import json
import os
import pathlib
import struct
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config" / "k2" / "firmware"

APP_BASE = 0x08003000
KALICO_OFFSET = 0x8000  # Kalico at 0x0800B000
TRAMPOLINE_OFFSET = 0xDC
TRAMPOLINE = bytes.fromhex(
    "72b6"  # cpsid i
    "0748"  # ldr r0, =0x0800B000
    "074a"  # ldr r2, =SCB->VTOR
    "1060"  # str r0, [r2]
    "bff34f8f"  # dsb sy
    "bff36f8f"  # isb sy
    "0168"  # ldr r1, [r0]       Kalico's initial stack pointer
    "81f30888"  # msr MSP, r1
    "81f30988"  # msr PSP, r1
    "4068"  # ldr r0, [r0, #4]   Kalico's reset vector
    "0047"  # bx r0
    "0000"
    "00b00008"  # .word 0x0800B000
    "08ed00e0"  # .word 0xE000ED08
)
HEADER = 0x200  # 12-char version, u16 CRC at +0x20C, u32 length at +0x20E

# Stock application -> (where its start-up hands off, the CRC polynomial its
# loader checks). Jacob's images patch the same `bl` (same code, same 24
# bytes before it) in each base. The nozzle loader uses 0x8005 like the
# CFS, the main board loader 0x1021; both checked against the stock files.
STOCK_BASES = {
    # noz0_130_G30-noz0_021_000 (K2 Pro F012 = K2 Plus F008), 1.1.0.48-293
    "6915e65bcbc543857a915ea93e4f0000879c851865efe776d83a8c9354be3208": (
        0x54F6,
        0x8005,
    ),
    # mcu0_120_G32-mcu0_001_000 (K2 Pro F012), 1.1.0.48-312
    "bec548e946f0dd37d15f87569b23d55fb12410068f1a3ad2a95c45bf89c756d6": (
        0x54EE,
        0x1021,
    ),
}

TARGETS = {
    # name: (Kconfig, boot token of the board)
    "nozzle": ("nozzle.config", "noz0_130_G30"),
    "main": ("main.config", "mcu0_120_G32"),
}


def crc16(image, poly):
    """Creality container CRC-16: init 0, MSB first, with the six header
    bytes at +0x20C counted as zero."""
    crc = 0
    for off, value in enumerate(image):
        if 0x20C <= off < 0x212:
            value = 0
        crc ^= value << 8
        for _ in range(8):
            crc = (
                ((crc << 1) ^ poly) & 0xFFFF
                if crc & 0x8000
                else (crc << 1) & 0xFFFF
            )
    return crc


def header_ok(image, poly):
    crc, length = struct.unpack_from("<HI", image, 0x20C)
    return length == len(image) and crc == crc16(image, poly)


def seal(image, version, poly):
    image = bytearray(image)
    image.extend(b"\xff" * (-len(image) % 4))
    image[HEADER:0x20C] = version.encode("ascii")
    image[0x20C:0x212] = bytes(6)
    struct.pack_into("<I", image, 0x20E, len(image))
    struct.pack_into("<H", image, 0x20C, crc16(image, poly))
    return bytes(image)


def thumb_branch(src, dst, link):
    """Thumb-2 BL (link) or B.W (encoding T4) at address src to dst."""
    offset = dst - (src + 4)
    if offset % 2 or not -(1 << 24) <= offset < (1 << 24):
        raise ValueError("branch out of range")
    s = (offset >> 24) & 1
    j1 = (~((offset >> 23) & 1) ^ s) & 1
    j2 = (~((offset >> 22) & 1) ^ s) & 1
    hi = 0xF000 | (s << 10) | ((offset >> 12) & 0x3FF)
    lo = (
        (0xD000 if link else 0x9000)
        | (j1 << 13)
        | (j2 << 11)
        | ((offset >> 1) & 0x7FF)
    )
    return struct.pack("<HH", hi, lo)


def is_bl(word):
    hi, lo = struct.unpack("<HH", word)
    return hi & 0xF800 == 0xF000 and lo & 0xD000 == 0xD000


def pack(stock, kalico, bases=STOCK_BASES):
    """Stock application + Kalico -> (sealed container, its version string)."""
    digest = hashlib.sha256(stock).hexdigest()
    if digest not in bases:
        raise ValueError(
            "unknown stock application %s: add its hand-off offset to STOCK_BASES"
            % digest
        )
    patch, poly = bases[digest]
    if not header_ok(stock, poly):
        raise ValueError("stock application header does not check out")
    image = bytearray(stock)
    if any(image[TRAMPOLINE_OFFSET : TRAMPOLINE_OFFSET + len(TRAMPOLINE)]):
        raise ValueError("vector slots for the trampoline are not free")
    if not is_bl(image[patch : patch + 4]):
        raise ValueError("no bl at the hand-off offset 0x%x" % patch)
    if len(image) > KALICO_OFFSET:
        raise ValueError("stock application overlaps Kalico")
    sp, reset = struct.unpack_from("<II", kalico, 0)
    start = APP_BASE + KALICO_OFFSET
    if not (
        0x20000000 < sp <= 0x20010000
        and start < reset < start + len(kalico)
        and reset & 1
    ):
        raise ValueError(
            "Kalico is not linked at 0x%08x (sp 0x%08x, reset 0x%08x)"
            % (start, sp, reset)
        )
    image[TRAMPOLINE_OFFSET : TRAMPOLINE_OFFSET + len(TRAMPOLINE)] = TRAMPOLINE
    image[patch : patch + 4] = thumb_branch(
        APP_BASE + patch, APP_BASE + TRAMPOLINE_OFFSET, link=False
    )
    image.extend(bytes(KALICO_OFFSET - len(image)))
    image.extend(kalico)
    # mcu_update reflashes a board when these 7 characters change
    tag = hashlib.sha256(bytes(image[0x212:])).hexdigest()
    version = "kal0_%s_%s" % (tag[:3], tag[3:6])
    return seal(image, version, poly), version


def build(target, out, jobs):
    config, _boot = TARGETS[target]
    out.mkdir(parents=True, exist_ok=True)
    kconfig = out / ".config"
    kconfig.write_bytes(
        (CONFIG_DIR / config).read_bytes().replace(b"\r\n", b"\n")
    )
    make = [
        "make",
        "-C",
        str(ROOT),
        "KCONFIG_CONFIG=%s" % kconfig,
        "OUT=%s/" % out,
    ]
    subprocess.run(
        make + ["olddefconfig"], check=True, stdout=subprocess.DEVNULL
    )
    subprocess.run(make + ["-j%d" % jobs], check=True)
    with open(out / "klipper.dict") as f:
        dictionary = json.load(f)
    return (out / "klipper.bin").read_bytes(), dictionary


def stock_file(stock_dir, boot):
    found = [
        p
        for p in sorted(pathlib.Path(stock_dir).glob("%s-*.bin" % boot))
        if "-kal0_" not in p.name
    ]
    if len(found) != 1:
        raise SystemExit(
            "need exactly one stock %s-*.bin in %s, found %d"
            % (boot, stock_dir, len(found))
        )
    return found[0]


def main():
    parser = argparse.ArgumentParser(
        description="Build Kalico for the K2 Pro main and nozzle MCUs"
    )
    parser.add_argument(
        "--stock-dir",
        required=True,
        help="folder with the stock Creality files (a copy of /usr/share/klipper/fw/F012)",
    )
    parser.add_argument(
        "--target", choices=sorted(TARGETS) + ["all"], default="all"
    )
    parser.add_argument("--out", default=str(ROOT / "out" / "k2-mcu"))
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args()
    out = pathlib.Path(args.out).resolve()
    summary = {}
    for target in sorted(TARGETS) if args.target == "all" else [args.target]:
        boot = TARGETS[target][1]
        stock_path = stock_file(args.stock_dir, boot)
        kalico, dictionary = build(target, out / target, args.jobs)
        image, version = pack(stock_path.read_bytes(), kalico)
        name = "%s-%s.bin" % (boot, version)
        (out / name).write_bytes(image)
        summary[target] = {
            "file": name,
            "sha256": hashlib.sha256(image).hexdigest(),
            "stock": stock_path.name,
            "kalico": dictionary.get("version"),
            "baud": dictionary.get("config", {}).get("SERIAL_BAUD"),
            "size": len(image),
        }
        print(
            "%-6s %s  %s  Kalico %s on %s"
            % (
                target,
                name,
                summary[target]["sha256"],
                dictionary.get("version"),
                stock_path.name,
            )
        )
    with open(out / "summary.json", "w") as f:
        json.dump(summary, f, indent=2, sort_keys=True)


if __name__ == "__main__":
    main()
