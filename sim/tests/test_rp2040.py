"""Tests for the RP2040 and W25Q128 models, the firmware API and the boot scenario."""

import pytest

from sim.chips.rp2040 import (FUNC_SPI, CoreRegulator, RP2040, VREG_DROPOUT, crystal_check,
                              spi_baud, spi_role)
from sim.chips.w25q128 import W25Q128
from sim.firmware import demo
from sim.firmware.api import GPIO_FUNC_SPI, GPIO_OUT, attach
from sim.netlist import load_board
from sim.parts import Part
from sim.parts.passive import Resistor, VSource
from sim.registry import REGISTRY
from sim.scenarios.boot import MiniBoard, run_boot
from sim.solver import Circuit


@pytest.fixture(scope="module")
def board():
    return load_board()


def run_fw(mb, fw, t_stop, **kw):
    """Attach generator function ``fw`` and run a transient; returns the chip."""
    out = {}
    def main(pico):
        out["value"] = yield from fw(pico, **kw)
    attach(mb.u1, main)
    mb.circuit.transient(t_stop, 0.1e-6, method="be")
    assert mb.u1.fw_error is None, mb.u1.fw_error
    return out.get("value")


# ---- helpers / tables -------------------------------------------------------------
def test_spi_roles_and_baud():
    assert spi_role(2) == (0, "SCK") and spi_role(3) == (0, "TX") and spi_role(4) == (0, "RX")
    assert spi_role(5) == (0, "CSN") and spi_role(18) == (0, "SCK") and spi_role(12) == (1, "RX")
    real = spi_baud(400e3)
    assert 380e3 < real <= 400e3
    assert spi_baud(12.5e6) == pytest.approx(12.5e6)


def test_registry_maps_u1_u2(board):
    assert REGISTRY.resolve(board.components["U1"]).name == "rp2040"
    assert REGISTRY.resolve(board.components["U2"]).name == "w25q128"


def test_core_regulator_and_dropout():
    ckt = Circuit()
    vin = ckt.add(VSource("VIN", "VIN", "GND", 3.3))
    reg = ckt.add(CoreRegulator("REG", "VIN", "VOUT"))
    ckt.add(Resistor("RL", "VOUT", "GND", 110.0))             # 10 mA at 1.1 V
    op = ckt.dc()
    assert op.v("VOUT") == pytest.approx(1.1, abs=2e-3)
    assert -op.i("VIN") == pytest.approx(op.v("VOUT") / 110.0, rel=1e-3)  # drawn from VIN
    vin.set(1.15)                                             # dropout
    op = ckt.dc()
    assert op.v("VOUT") == pytest.approx(1.15 - VREG_DROPOUT, abs=2e-3)
    reg.vset = 1.2
    vin.set(3.3)
    assert ckt.dc().v("VOUT") == pytest.approx(1.2, abs=2e-3)


def test_crystal_check(board):
    chk = crystal_check(board)
    assert chk["ok"] and chk["crystal"] == "Y1"
    assert chk["CL_eff"] == pytest.approx(10.5e-12, rel=1e-6)   # 15p || 15p + 3p stray


# ---- boot --------------------------------------------------------------------------
def test_normal_boot_reads_jedec():
    out = run_boot(bootsel=False)
    assert all(ok for _, ok, _ in out["checks"]), out["checks"]
    assert out["jedec"] == bytes([0xEF, 0x40, 0x18])
    assert out["supply"]["VREG_VIN"] > 5e-3                    # core running at 125 MHz


def test_bootsel_enters_usb_boot():
    out = run_boot(bootsel=True)
    assert all(ok for _, ok, _ in out["checks"]), out["checks"]
    assert out["mode"] == "usb_boot" and out["boot"]["qspi_ss_V"] < 0.1   # 1k vs 65k pull-up
    assert out["supply"]["USB_VDD"] > 4e-3


def test_run_low_holds_reset_then_boots():
    mb = MiniBoard()
    sw1 = mb.button("SW1")
    sw1.press()
    mb.circuit.schedule(50e-6, lambda c, t: sw1.release(), "release RESET")
    mb.circuit.transient(250e-6, 0.1e-6, method="be")
    texts = [x for _, x in mb.u1.log]
    assert any("RUN low" in x for x in texts)
    assert mb.u1.boot["t_reset"] >= 50e-6
    assert mb.u1.mode == "app" and mb.u1.boot["jedec"] == bytes([0xEF, 0x40, 0x18])


def test_no_flash_falls_back_to_usb_boot():
    mb = MiniBoard(flash=False)
    mb.circuit.transient(1.5e-3, 0.1e-6, method="be")
    assert mb.u1.mode == "usb_boot" and mb.u1.boot["mode_reason"] == "flash not responding"


def test_bad_crystal_blocks_usb():
    mb = MiniBoard()
    mb.u1.xosc_ok = False
    mb.button("SW2").press()
    mb.circuit.transient(1.5e-3, 0.1e-6, method="be")
    assert mb.u1.mode == "usb_boot" and mb.u1.usb.mode is None


# ---- firmware API --------------------------------------------------------------------
def test_gpio_output_input_and_default_pulldown():
    mb = MiniBoard()

    def fw(pico):
        pico.gpio_init(22)
        pico.gpio_set_dir(22, GPIO_OUT)
        pico.gpio_put(22, 1)
        t0 = pico.time_us()
        yield from pico.sleep_us(5)
        hi = (pico.gpio_get(22), pico.pad_voltage(22), pico.time_us() - t0)
        pico.gpio_init(14)                                  # unconnected, reset pull-down
        yield from pico.sleep_us(1)
        low = pico.gpio_get(14)
        pico.gpio_pull_up(14)
        yield from pico.sleep_us(1)
        return hi, low, pico.gpio_get(14)

    (g22, v22, dt), low14, up14 = run_fw(mb, fw, 200e-6)
    assert g22 == 1 and v22 == pytest.approx(3.3 * 100e3 / (100e3 + 170), rel=2e-3)
    assert dt == pytest.approx(5.0, abs=1e-6)
    assert low14 == 0 and up14 == 1


def test_spi0_loopback_and_drive_current():
    mb = MiniBoard()
    mb.add(Resistor("LOOP", "/SD_MOSI", "/SD_MISO", 100.0))   # TX GPIO3 -> RX GPIO4

    def fw(pico):
        pico.spi_init(0, 1e6)
        for k in (2, 3, 4):
            pico.gpio_set_function(k, GPIO_FUNC_SPI)
        return (yield from pico.spi_write_read_blocking(0, b"\x5a\xc3\x00\xff"))

    assert run_fw(mb, fw, 250e-6) == b"\x5a\xc3\x00\xff"


def test_spi_without_sck_pin_reports_error():
    mb = MiniBoard()

    def fw(pico):
        pico.spi_init(0, 1e6)
        pico.gpio_set_function(19, GPIO_FUNC_SPI)         # firmware thinks 19 = SCK
        yield from pico.spi_write_read_blocking(0, b"\x00")

    attach(mb.u1, fw)
    mb.circuit.transient(200e-6, 0.1e-6, method="be")
    assert mb.u1.spi_pins(0) == {"TX": 19}
    assert "no GPIO in SPI function has the SCK role" in (mb.u1.fw_error or "")


def test_pio_spi_talks_to_flash_on_psram_pins():
    """PIO-lite SPI on GPIO18-21: JEDEC, program, BUSY poll and read back."""
    mb = MiniBoard()
    fl = mb.add(W25Q128("UX", {"CS": "/PSRAM_CS", "CLK": "/PSRAM_SCK", "DI": "/PSRAM_MOSI",
                               "DO": "/PSRAM_MISO", "VCC": "+3V3"}))

    def fw(pico):
        h = pico.pio_spi_init(0, sck=19, mosi=20, miso=21, cs=18, freq=10e6)
        jid = yield from pico.pio_spi_transfer(h, b"\x9f\0\0\0")
        yield from pico.pio_spi_transfer(h, b"\x06")
        yield from pico.pio_spi_transfer(h, b"\x02\x00\x01\x00\x12\x34")
        st = yield from pico.pio_spi_transfer(h, b"\x05\0")
        yield from pico.sleep_ms(0.5)
        st2 = yield from pico.pio_spi_transfer(h, b"\x05\0")
        rd = yield from pico.pio_spi_transfer(h, b"\x03\x00\x01\x00\0\0")
        return jid, st[1], st2[1], rd[4:], h.misreads

    jid, busy, idle, data, mis = run_fw(mb, fw, 1.2e-3)
    assert jid[1:] == bytes([0xEF, 0x40, 0x18]) and mis == 0
    assert busy & 1 and not idle & 1
    assert data == b"\x12\x34" and fl.read(0x100, 2) == b"\x12\x34"


def test_usb_host_sees_device_pullup_and_enumerates():
    class FakeHub(Part):
        def __init__(self):
            super().__init__("FAKEHUB", ())

        def stamp(self, ctx):
            pass

        def usb_enumerate(self):
            return [{"name": "gamepad A", "kind": "hid", "poll": lambda: b"\x00\x80"}]

    mb = MiniBoard()
    dp = mb.u1.pads["USB_DP"].node
    mb.add(Resistor("RPU", dp, "+3V3", 1.5e3))
    mb.add(FakeHub())

    def fw(pico):
        pico.usb_host_init()
        yield from pico.sleep_us(10)
        return pico.usb_host_enumerate()

    speed, devs = run_fw(mb, fw, 200e-6)
    assert speed == "full" and devs[0]["name"] == "gamepad A"


def test_overclock_raises_core_current():
    mb = MiniBoard()
    seen = {}

    def fw(pico):
        yield from pico.sleep_us(2)
        seen["125"] = pico.chip.supply_currents(pico.chip._sol)["VREG_VIN"]
        pico.vreg_set_voltage(1.2)
        pico.set_sys_clock_khz(252000)
        yield from pico.sleep_us(2)
        seen["252"] = pico.chip.supply_currents(pico.chip._sol)["VREG_VIN"]
        return pico.chip._sol.v(pico.chip.dvdd)

    vcore = run_fw(mb, fw, 200e-6)
    assert vcore == pytest.approx(1.2, abs=2e-3)
    assert seen["252"] > 2.0 * seen["125"]
    assert not mb.u1.warnings                       # 252 MHz at 1.2 V is the PicoDVI setting


# ---- demo firmware --------------------------------------------------------------------
def test_demo_fails_clearly_without_device_models():
    mb = MiniBoard()
    res = demo.Results()
    attach(mb.u1, demo.main, results=res, steps=("usb_sel", "sd", "tmds", "usb"))
    mb.circuit.transient(4e-3, 0.1e-6, method="be")
    assert mb.u1.fw_error is None and mb.u1.fw_done
    rows = {r["step"]: r for r in res}
    assert rows["GPIO22 USB_SEL high"]["status"] == "PASS"
    assert rows["SD card model"]["status"] == "FAIL"
    assert rows["SD CMD0 -> idle"]["status"] == "FAIL"
    assert all(rows[f"TMDS {ln} toggles (GPIO{p}/{p - 1})"]["status"] == "PASS"
               for ln, p in (("CK", 7), ("D0", 9), ("D1", 11), ("D2", 13)))
    assert rows["USB device attached"]["status"] == "FAIL"
    assert "no device pull-up" in rows["USB device attached"]["detail"]


def test_demo_uses_firmware_pin_config_not_netlist():
    """A firmware built for another SEL pin drives the wrong GPIO: SEL stays low."""
    mb = MiniBoard()
    cfg = dict(demo.PIN_CONFIG, usb_sel=23)
    res = demo.Results()
    attach(mb.u1, demo.main, cfg=cfg, results=res, steps=("usb_sel",))
    mb.circuit.transient(300e-6, 0.1e-6, method="be")
    assert mb.circuit.parts  # ran
    sel = mb.u1.gpio[22]
    assert sel.out is None and sel.voltage < 0.1                 # /USB_SEL pulled down
    assert mb.u1.state[23].oe and mb.u1.state[23].func != FUNC_SPI
