"""Build a small FAT16 microSD image with ``/NES/TEST.NES`` for the SD scenarios.

The image is made at run time (nothing big is committed)::

    from sim.data.make_sd_image import build_image
    img = build_image()                  # bytes, ~5 MiB
    py -3.12 -m sim.data.make_sd_image   # also writes sim/data/test_sd.img

Layout: an MBR with one FAT16 partition (type 0x06) at LBA 2048, then a
FAT16 volume (512-byte sectors, 1 sector per cluster, 2 FATs, 512 root
entries). 8192 volume sectors give ~8100 clusters, inside the FAT16 range
(4085..65524), so FatFs and similar readers detect FAT16 by cluster count.

``TEST.NES`` is a valid iNES file: header ``NES\\x1a``, 2 x 16 KB PRG,
1 x 8 KB CHR, mapper 0, then deterministic PRG/CHR filler with the reset
vector at the end of PRG. :func:`read_file` is a tiny FAT16 reader used to
cross-check the image (and by the scenarios to know what to expect).
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

SECTOR = 512
PART_LBA = 2048
VOL_SECTORS = 8192
RESERVED = 4
N_FATS = 2
ROOT_ENTRIES = 512
SPC = 1                          # sectors per cluster
OUT_PATH = Path(__file__).with_name("test_sd.img")


def ines_rom(prg_banks: int = 2, chr_banks: int = 1, mapper: int = 0, seed: int = 0x2040) -> bytes:
    """A deterministic iNES 1.0 ROM (header + PRG + CHR)."""
    header = b"NES\x1a" + bytes([prg_banks, chr_banks, (mapper & 0x0F) << 4,
                                 mapper & 0xF0]) + bytes(8)
    n = prg_banks * 16384 + chr_banks * 8192
    x, body = seed, bytearray(n)
    for k in range(n):                       # xorshift filler
        x ^= (x << 7) & 0xFFFF
        x ^= x >> 9
        x ^= (x << 8) & 0xFFFF
        body[k] = x & 0xFF
    prg = prg_banks * 16384
    body[prg - 4:prg] = bytes([0x00, 0x80, 0x00, 0x80])   # RESET=$8000, IRQ=$8000
    return header + bytes(body)


def _dirent(name83: bytes, attr: int, cluster: int, size: int) -> bytes:
    """32-byte FAT directory entry (date 2026-12-10 12:00)."""
    date = ((2026 - 1980) << 9) | (12 << 5) | 10
    time = 12 << 11
    return struct.pack("<11sBBBHHHHHHHI", name83, attr, 0, 0, time, date, date, 0,
                       time, date, cluster, size)


def build_image(rom: bytes | None = None, mbr: bool = True) -> bytes:
    """Return the full card image (MBR + FAT16 volume) as bytes."""
    rom = rom if rom is not None else ines_rom()
    root_secs = ROOT_ENTRIES * 32 // SECTOR
    n_clusters_guess = VOL_SECTORS - RESERVED - root_secs
    fat_secs = -(-((n_clusters_guess + 2) * 2) // SECTOR)
    data_start = RESERVED + N_FATS * fat_secs + root_secs
    n_clusters = (VOL_SECTORS - data_start) // SPC
    assert 4085 <= n_clusters < 65525, n_clusters

    vol = bytearray(VOL_SECTORS * SECTOR)
    # --- boot sector / BPB (FAT spec sec 3) ---
    bs = bytearray(SECTOR)
    bs[0:3] = b"\xEB\x3C\x90"
    bs[3:11] = b"RP2040SM"
    struct.pack_into("<HBHBHHBHHHII", bs, 11, SECTOR, SPC, RESERVED, N_FATS, ROOT_ENTRIES,
                     VOL_SECTORS, 0xF8, fat_secs, 63, 255, PART_LBA if mbr else 0, 0)
    struct.pack_into("<BBBI11s8s", bs, 36, 0x80, 0, 0x29, 0x20401234, b"RETROSD    ",
                     b"FAT16   ")
    bs[510:512] = b"\x55\xAA"
    vol[0:SECTOR] = bs

    # --- clusters: 2 = /NES directory, 3.. = TEST.NES ---
    fat = [0] * (n_clusters + 2)
    fat[0], fat[1] = 0xFFF8, 0xFFFF
    nes_dir = 2
    fat[nes_dir] = 0xFFFF
    file_clusters = -(-len(rom) // (SPC * SECTOR))
    first = 3
    for k in range(file_clusters):
        c = first + k
        fat[c] = c + 1 if k < file_clusters - 1 else 0xFFFF
    fat_bytes = struct.pack(f"<{len(fat)}H", *fat)
    for f in range(N_FATS):
        off = (RESERVED + f * fat_secs) * SECTOR
        vol[off:off + len(fat_bytes)] = fat_bytes

    # --- root directory: volume label + NES dir ---
    root = (RESERVED + N_FATS * fat_secs) * SECTOR
    vol[root:root + 32] = _dirent(b"RETROSD    ", 0x08, 0, 0)
    vol[root + 32:root + 64] = _dirent(b"NES        ", 0x10, nes_dir, 0)

    def cluster_off(c):
        return (data_start + (c - 2) * SPC) * SECTOR

    d = cluster_off(nes_dir)
    vol[d:d + 32] = _dirent(b".          ", 0x10, nes_dir, 0)
    vol[d + 32:d + 64] = _dirent(b"..         ", 0x10, 0, 0)
    vol[d + 64:d + 96] = _dirent(b"TEST    NES", 0x20, first, len(rom))
    f = cluster_off(first)
    vol[f:f + len(rom)] = rom

    if not mbr:
        return bytes(vol)
    m = bytearray(SECTOR)
    # partition entry 1: status, CHS start (dummy), type 0x06 FAT16, CHS end, LBA, count
    struct.pack_into("<B3sB3sII", m, 446, 0x00, b"\xFE\xFF\xFF", 0x06, b"\xFE\xFF\xFF",
                     PART_LBA, VOL_SECTORS)
    m[510:512] = b"\x55\xAA"
    return bytes(m) + bytes((PART_LBA - 1) * SECTOR) + bytes(vol)


# ---------------------------------------------------------------------------
# Minimal FAT16 reader (works on any block-read function)
# ---------------------------------------------------------------------------
def fat16_open(read_block):
    """Parse MBR + BPB with ``read_block(lba) -> 512 bytes``; returns a geometry dict."""
    s0 = read_block(0)
    if s0[510:512] != b"\x55\xAA":
        raise ValueError("no boot signature in sector 0")
    lba0 = 0
    if s0[0] not in (0xEB, 0xE9):                      # MBR, not a bare volume
        lba0 = struct.unpack_from("<I", s0, 446 + 8)[0]
        s0 = read_block(lba0)
    bps, spc, res, nf, nroot, _ts, _md, fsz = struct.unpack_from("<HBHBHHBH", s0, 11)
    if bps != SECTOR:
        raise ValueError(f"sector size {bps}")
    root = lba0 + res + nf * fsz
    return {"lba0": lba0, "spc": spc, "fat": lba0 + res, "root": root,
            "root_secs": nroot * 32 // SECTOR, "data": root + nroot * 32 // SECTOR,
            "fstype": bytes(s0[54:62])}


def fat16_find(read_block, geo, path: str):
    """Directory entry ``(cluster, size, attr)`` of ``path`` (e.g. ``/NES/TEST.NES``)."""
    parts = [p for p in path.upper().split("/") if p]
    secs = [geo["root"] + k for k in range(geo["root_secs"])]
    for depth, name in enumerate(parts):
        base, _, ext = name.partition(".")
        want = (base.ljust(8) + ext.ljust(3)).encode()
        hit = None
        for lba in secs:
            blk = read_block(lba)
            for k in range(0, SECTOR, 32):
                e = blk[k:k + 32]
                if e[0] == 0:
                    break
                if e[:11] == want:
                    hit = (struct.unpack_from("<H", e, 26)[0], struct.unpack_from("<I", e, 28)[0],
                           e[11])
                    break
            if hit:
                break
        if hit is None:
            raise FileNotFoundError(path)
        if depth < len(parts) - 1:
            secs = [geo["data"] + (hit[0] - 2) * geo["spc"] + k for k in range(geo["spc"])]
    return hit


def cluster_lba(geo, cluster: int) -> int:
    return geo["data"] + (cluster - 2) * geo["spc"]


def read_file(image: bytes, path: str = "/NES/TEST.NES") -> bytes:
    """Read a whole file from an image (follows the FAT chain)."""
    rb = lambda lba: image[lba * SECTOR:(lba + 1) * SECTOR]
    geo = fat16_open(rb)
    cl, size, _ = fat16_find(rb, geo, path)
    out = bytearray()
    while 2 <= cl < 0xFFF8 and len(out) < size:
        for k in range(geo["spc"]):
            out += rb(cluster_lba(geo, cl) + k)
        fat_lba = geo["fat"] + (cl * 2) // SECTOR
        cl = struct.unpack_from("<H", rb(fat_lba), (cl * 2) % SECTOR)[0]
    return bytes(out[:size])


def main(argv=None) -> int:
    img = build_image()
    OUT_PATH.write_bytes(img)
    rom = read_file(img)
    print(f"wrote {OUT_PATH} ({len(img)} bytes); /NES/TEST.NES {len(rom)} bytes, "
          f"header {rom[:16].hex(' ')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
