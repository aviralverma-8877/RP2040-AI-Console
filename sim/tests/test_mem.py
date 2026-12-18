"""Tests for the memory models: APS6404L PSRAM, microSD card, test image, scenarios.

Unit tests use a tiny circuit (ideal 3.3 V, four bus nodes, pull-ups) with
the stand-in host from ``sim.scenarios.sd_read``; the scenario tests build
the real schematic nets.
"""

from __future__ import annotations

import pytest

from sim.chips.aps6404l import Aps6404l, CMD
from sim.chips.sdcard import (DATA_ACCEPTED, R1_CRC, R1_IDLE, R1_ILLEGAL, SdCard, command_frame,
                              crc7, crc16, pullup_check)
from sim.data.make_sd_image import build_image, fat16_open, ines_rom, read_file
from sim.parts.passive import Resistor, VSource, ramp
from sim.scenarios import psram as psram_scn
from sim.scenarios import sd_read as sd_scn
from sim.scenarios.sd_read import (HostError, SdLog, SpiHost, run_until_done, sd_command,
                                   sd_init, sd_read_block, sd_write_block)
from sim.solver import Circuit


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def bus(program, vdd=3.3, pullups=("MISO", "CS", "MOSI"), **host_kw):
    """Circuit with a VDD source, pull-ups and a host on SCK/MOSI/MISO/CS."""
    ckt = Circuit()
    ckt.add(VSource("V1", "VDD", "GND", vdd))
    for n in pullups:
        ckt.add(Resistor(f"RPU_{n}", "VDD", n, 10e3))
    host = SpiHost("H", "SCK", "MOSI", "MISO", "CS", program, vdd="VDD", **host_kw)
    ckt.add(host)
    return ckt, host


def add_psram(ckt, sio_pullups=True):
    if sio_pullups:
        ckt.add(Resistor("R15", "VDD", "SIO2", 10e3))
        ckt.add(Resistor("R16", "VDD", "SIO3", 10e3))
    return ckt.add(Aps6404l("U3", ce="CS", so="MISO", sio2="SIO2", si="MOSI", sclk="SCK",
                            sio3="SIO3", vdd="VDD", vss="GND"))


def cmd(host, data, freq=20e6):
    host.set_freq(freq)
    yield from host.cs(0)
    rx = yield from host.xfer(data)
    yield from host.cs(1)
    return rx


def run(ckt, host, t_max=0.1):
    run_until_done(ckt, host, t_max=t_max, chunk=2e-3)
    assert host.done, "host program did not finish"
    return host.result


# ---------------------------------------------------------------------------
# CRC and image
# ---------------------------------------------------------------------------
def test_crc_known_values():
    assert command_frame(0)[-1] == 0x95                 # CMD0 CRC from the spec
    assert command_frame(8, 0x1AA)[-1] == 0x87          # CMD8 0x1AA
    assert crc7(bytes([0x40, 0, 0, 0, 0])) == 0x4A
    assert crc16(b"\xff" * 512) == 0x7FA1               # spec example block


def test_sd_image_fat16_with_ines_file():
    img = build_image()
    geo = fat16_open(lambda lba: img[lba * 512:(lba + 1) * 512])
    assert geo["fstype"] == b"FAT16   " and geo["lba0"] == 2048
    rom = read_file(img, "/NES/TEST.NES")
    assert rom == ines_rom()
    assert rom[:4] == b"NES\x1a" and rom[4] == 2 and rom[5] == 1
    assert len(rom) == 16 + 2 * 16384 + 8192


# ---------------------------------------------------------------------------
# PSRAM
# ---------------------------------------------------------------------------
def test_psram_id_write_read_fast_read():
    data = bytes(range(10, 26))

    def prog(h):
        yield from h.wait(160e-6)
        rid = yield from cmd(h, [CMD["read_id"], 0, 0, 0, 0xFF, 0xFF])
        yield from cmd(h, [CMD["write"], 0x12, 0x34, 0x00, *data], 33e6)
        rd = yield from cmd(h, [CMD["read"], 0x12, 0x34, 0x00, *[0xFF] * 16], 33e6)
        fr = yield from cmd(h, [CMD["fast_read"], 0x12, 0x34, 0x00, 0xFF, *[0xFF] * 16], 80e6)
        return rid[4:6], rd[4:], fr[5:]

    ckt, host = bus(prog)
    u3 = add_psram(ckt)
    rid, rd, fr = run(ckt, host)
    assert host.error is None
    assert rid == bytes([0x0D, 0x5D])
    assert rd == data and fr == data
    assert u3.mem[0x123400:0x123410] == data
    assert u3.violations == [] and host.spi.misreads == 0
    assert u3.sio_state["SIO2"][1] and u3.sio_state["SIO3"][1]


def test_psram_wraps_inside_1k_page():
    def prog(h):
        yield from h.wait(160e-6)
        yield from cmd(h, [CMD["write"], 0x00, 0x03, 0xFE, 1, 2, 3, 4])
        return None

    ckt, host = bus(prog)
    u3 = add_psram(ckt)
    run(ckt, host)
    assert u3.mem[0x3FE:0x400] == bytes([1, 2]) and u3.mem[0x000:0x002] == bytes([3, 4])


def test_psram_flags_tcem_powerup_reset_qpi_and_clock():
    def prog(h):
        yield from cmd(h, [CMD["read_id"], 0, 0, 0, 0xFF, 0xFF])         # too early
        yield from h.wait(200e-6)
        yield from cmd(h, [CMD["reset"]])                                  # no 0x66
        yield from cmd(h, [CMD["enter_qpi"]])
        yield from cmd(h, [CMD["read"], 0, 0, 0, *[0xFF] * 8], 1e6)        # 96 us > tCEM
        yield from cmd(h, [CMD["read"], 0, 0, 0, 0xFF], 50e6)              # 0x03 > 33 MHz
        return None

    ckt, host = bus(prog)
    u3 = add_psram(ckt)
    run(ckt, host)
    text = " | ".join(u3.violations.texts())
    assert "after power-up" in text
    assert "without 0x66" in text
    assert "Enter QPI" in text
    assert "tCEM" in text
    assert "MHz > 33 MHz" in text
    assert u3.resets == 0


def test_psram_flags_floating_sio_pins():
    def prog(h):
        yield from h.wait(160e-6)
        yield from cmd(h, [CMD["read_id"], 0, 0, 0, 0xFF, 0xFF])
        return None

    ckt, host = bus(prog)
    u3 = add_psram(ckt, sio_pullups=False)
    run(ckt, host)
    assert not u3.sio_state["SIO2"][1] and not u3.sio_state["SIO3"][1]
    assert sum("must be pulled up" in v for v in u3.violations.texts()) == 2


def test_psram_draws_active_current_when_selected():
    def prog(h):
        yield from h.wait(160e-6)
        h.set_freq(33e6)
        yield from h.cs(0)
        h.i_sel = h.circuit["U3"].load.i_set
        yield from h.xfer([CMD["read"], 0, 0, 0])
        h.i_act = h.circuit["U3"].load.i_set
        yield from h.cs(1)
        yield from h.wait(1e-6)
        return h.circuit["U3"].load.i_set

    ckt, host = bus(prog)
    add_psram(ckt)
    i_idle = run(ckt, host)
    assert i_idle == pytest.approx(200e-6)                 # standby (params, max)
    # 25 mA at 133 MHz scaled to 33 MHz, plus standby
    assert host.i_act == pytest.approx(200e-6 + 25e-3 * 33 / 133, rel=0.02)


# ---------------------------------------------------------------------------
# SD card
# ---------------------------------------------------------------------------
def small_image(n_blocks=64):
    img = bytearray(n_blocks * 512)
    for b in range(n_blocks):
        img[b * 512:(b + 1) * 512] = bytes([b]) * 512
    return img


def add_card(ckt, **kw):
    kw.setdefault("image", small_image())
    return ckt.add(SdCard("SD", clk="SCK", cmd="MOSI", dat0="MISO", dat3="CS", vdd="VDD",
                          vss="GND", **kw))


@pytest.mark.parametrize("sdhc", [True, False])
def test_sd_init_read_write(sdhc):
    def prog(h):
        log = SdLog()
        yield from sd_init(h, log)
        blk = yield from sd_read_block(h, log, 5)
        resp = yield from sd_write_block(h, log, 7, bytes([0xAB]) * 512)
        back = yield from sd_read_block(h, log, 7)
        return log, blk, resp, back

    ckt, host = bus(prog)
    card = add_card(ckt, sdhc=sdhc)
    log, blk, resp, back = run(ckt, host)
    assert host.error is None, host.error
    assert log.sdhc is sdhc and log.acmd41_polls == 3
    assert blk == bytes([5]) * 512
    assert resp == DATA_ACCEPTED and back == bytes([0xAB]) * 512
    assert card.blocks_read == [5, 7] and card.blocks_written == [7]
    assert card.violations == []
    assert [c[1] for c in card.commands[:3]] == [0, 8, 55]


def test_sd_crc_illegal_and_range_errors():
    def prog(h):
        log = SdLog()
        yield from h.wait(1.1e-3)
        yield from h.cs(1)
        yield from h.xfer(b"\xff" * 10)
        yield from h.cs(0)
        r0, _ = yield from sd_command(h, log, 0)
        yield from h.xfer(command_frame(8, 0x1AA, crc=0x00))           # bad CRC
        bad = None
        for _ in range(9):
            bad = (yield from h.xfer(b"\xff"))[0]
            if bad != 0xFF:
                break
        r17, _ = yield from sd_command(h, log, 17, 0)                   # before init
        yield from h.cs(1)
        log2 = SdLog()
        yield from sd_init(h, log2)
        try:
            yield from sd_read_block(h, log2, 10_000)                   # beyond the card
        except HostError as e:
            return r0, bad, r17, str(e)
        return r0, bad, r17, None

    ckt, host = bus(prog)
    add_card(ckt)
    r0, bad, r17, err = run(ckt, host)
    assert r0 == R1_IDLE
    assert bad == R1_IDLE | R1_CRC
    assert r17 == R1_IDLE | R1_ILLEGAL
    assert err and "data token 0x08" in err


def test_sd_sdhc_card_needs_hcs():
    def prog(h):
        log = SdLog()
        yield from h.wait(1.1e-3)
        yield from h.cs(1)
        yield from h.xfer(b"\xff" * 10)
        yield from h.cs(0)
        yield from sd_command(h, log, 0)
        yield from sd_command(h, log, 8, 0x1AA, extra=4)
        r = None
        for _ in range(6):
            yield from sd_command(h, log, 55)
            r, _ = yield from sd_command(h, log, 41, 0)                 # HCS = 0
        return r

    ckt, host = bus(prog)
    add_card(ckt, sdhc=True)
    assert run(ckt, host) == R1_IDLE                                    # never ready


def test_sd_flags_powerup_clock_violations():
    def prog(h):
        log = SdLog()
        h.set_freq(1e6)                                                 # > 400 kHz
        yield from h.cs(0)                                              # no 74 clocks, no 1 ms
        yield from sd_command(h, log, 0)
        return None

    ckt, host = bus(prog)
    card = add_card(ckt)
    run(ckt, host)
    text = " | ".join(card.violations.texts())
    assert "74 needed" in text and "ms after VDD" in text and "> 400 kHz" in text


def test_sd_without_miso_pullup_fails_visibly():
    def prog(h):
        log = SdLog()
        yield from sd_init(h, log)
        return log

    ckt, host = bus(prog, pullups=("CS", "MOSI"))                       # no MISO pull-up
    add_card(ckt)
    run(ckt, host)
    assert host.error and "CMD0" in host.error

    ckt, host = bus(prog, pullups=("CS", "MOSI"), miso_pull="up")       # RP2040 pull-up on
    add_card(ckt)
    run(ckt, host)
    assert host.error is None


def test_sd_supply_current_and_unpowered_card():
    def prog(h):
        log = SdLog()
        yield from sd_init(h, log)
        return h.circuit["SD"].load.i_set

    ckt, host = bus(prog)
    card = add_card(ckt)
    assert run(ckt, host) == pytest.approx(1e-3)                        # idle, CS high
    assert card.load.i_set < 100e-3

    ckt, host = bus(prog, vdd=2.0)                                      # below 2.7 V
    card = add_card(ckt)
    run(ckt, host)
    assert host.error and not card.spi_mode


# ---------------------------------------------------------------------------
# Board-level: static checks and scenarios on the real nets
# ---------------------------------------------------------------------------
def test_board_sd_pullups():
    from sim import BOARD_JSON
    from sim.netlist import load_board
    board = load_board(BOARD_JSON)
    res = pullup_check(board, "J3")
    assert all(r["ok"] for r in res.values()), res
    assert res["DAT0"]["net"] == "/SD_MISO" and res["DAT0"]["resistors"][0][0] == "R19"
    res = pullup_check(board, "J3", missing=("R19",))
    assert not res["DAT0"]["ok"]
    res = pullup_check(board, "J3", missing=("R19",), host_pullup={"DAT0": 65e3})
    assert res["DAT0"]["ok"]


def test_registry_maps_u3():
    from sim.board_sim import build_board
    sim = build_board(copper=False)
    assert sim.mapped["U3"].model == "aps6404l"
    assert isinstance(sim.mapped["U3"].parts[0], Aps6404l)


def test_psram_hw_spi_roles_mismatch():
    hw = psram_scn.hw_spi_check()
    assert not hw["ok"] and hw["pins"]["SCK"]["hw_role"] == "SPI0 TX"


def test_scenario_sd_read_direct():
    out = sd_scn.run(walk=False)
    assert out["ok"], sd_scn.report(out)
    assert out["header"] == ines_rom()[:16]
    assert out["miso_idle_v"] > 3.0


def test_scenario_sd_read_walk_fat():
    out = sd_scn.run(walk=True, copper=False)
    assert out["ok"], sd_scn.report(out)
    assert out["is_ines"] and len(out["blocks_read"]) == 5


def test_scenario_sd_missing_r19_fails():
    out = sd_scn.run(walk=False, drop_refs=("R19",), copper=False)
    assert not out["ok"] and "CMD0" in (out["error"] or "")


def test_scenario_psram():
    out = psram_scn.run()
    assert out["ok"], psram_scn.report(out)
    assert out["measured"]["ce_idle_V"] > 3.0
    assert out["sio_state"]["SIO2"][1]


def test_scenario_psram_faults():
    out = psram_scn.run(tcem_demo=True, drop_refs=("R15", "R16"), copper=False)
    text = " | ".join(v for _, v in out["violations"])
    assert "tCEM" in text and "SIO2" in text and "SIO3" in text
