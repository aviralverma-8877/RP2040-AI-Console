"""Tests for the digital pin bridge (sim.parts.digital)."""

import pytest

from sim.parts import Behavioral
from sim.parts.digital import LogicBus, LogicLevels, Pin, SpiMaster, SpiSlave
from sim.parts.passive import Resistor, VSource
from sim.solver import Circuit


# ---- thresholds -----------------------------------------------------------
def test_thresholds_plain():
    lv = LogicLevels(0.8, 2.0, hyst=0.0)
    assert lv.read(0.0) == 0 and lv.read(0.8) == 0
    assert lv.read(2.0) == 1 and lv.read(3.3) == 1
    assert lv.read(1.39) == 0 and lv.read(1.41) == 1      # midpoint 1.4 V
    assert not lv.valid(1.4) and lv.valid(0.5) and lv.valid(2.5)


def test_thresholds_hysteresis():
    lv = LogicLevels(0.8, 2.0, hyst=0.4)                  # switch at 1.6 up, 1.2 down
    assert lv.read(1.5, prev=0) == 0
    assert lv.read(1.7, prev=0) == 1
    assert lv.read(1.3, prev=1) == 1
    assert lv.read(1.1, prev=1) == 0
    with pytest.raises(ValueError):
        LogicLevels(2.0, 0.8)


def test_pin_reads_divider_voltage():
    """Pin input on a driven node: reads 1 above VIH, 0 below VIL, flags the middle."""
    ckt = Circuit()
    src = ckt.add(VSource("V1", "IN", "GND", 3.0))
    ckt.add(Resistor("R1", "IN", "X", 1e3))
    ckt.add(Resistor("R2", "X", "GND", 1e3))
    pin = ckt.add(Pin("U.P", "X", vdd=3.3, levels=LogicLevels(0.8, 2.0, 0.0)))
    pin.read(ckt.dc())                          # 1.5 V: between VIL and VIH
    assert pin.indeterminate and abs(pin.voltage - 1.5) < 1e-6
    src.set(5.0)
    assert pin.read(ckt.dc()) == 1 and not pin.indeterminate
    src.set(1.0)
    assert pin.read(ckt.dc()) == 0 and not pin.indeterminate


# ---- driver -------------------------------------------------------------------
def test_drive_high_thevenin_into_load():
    """V_OH behind r_high into 1k: V = 3.3 * 1k / (1k + r_high)."""
    ckt = Circuit()
    pin = ckt.add(Pin("U.P", "N", vdd=3.3, r_high=170.0, r_low=125.0, drive=1))
    ckt.add(Resistor("RL", "N", "GND", 1e3))
    op = ckt.dc()
    assert op.v("N") == pytest.approx(3.3 * 1e3 / 1170.0, rel=1e-6)
    assert pin.pin_current(op) == pytest.approx(-op.v("N") / 1e3, rel=1e-6)
    pin.drive(0)
    ckt.add(VSource("VP", "P", "GND", 3.3))
    ckt.add(Resistor("RU", "P", "N", 1e3))
    op = ckt.dc()
    # low driver 125R to GND, RL 1k to GND, RU 1k to 3.3 V
    rpar = 1 / (1 / 125 + 1 / 1e3)
    assert op.v("N") == pytest.approx(3.3 * rpar / (rpar + 1e3), rel=1e-6)


def test_drive_from_supply_node_draws_rail_current():
    ckt = Circuit()
    ckt.add(VSource("VDD", "IOVDD", "GND", 3.3))
    ckt.add(Pin("U.P", "N", vdd="IOVDD", r_high=100.0, drive=1))
    ckt.add(Resistor("RL", "N", "GND", 900.0))
    op = ckt.dc()
    assert op.v("N") == pytest.approx(3.3 * 0.9, rel=1e-6)
    assert -op.i("VDD") == pytest.approx(3.3 / 1000.0, rel=1e-6)


def test_tristate_and_pulls():
    ckt = Circuit()
    pin = ckt.add(Pin("U.P", "N", vdd=3.3, pull="up", r_pull=50e3))
    ckt.add(Resistor("RD", "N", "GND", 50e3))
    op = ckt.dc()
    assert op.v("N") == pytest.approx(1.65, rel=1e-3)     # 50k/50k divider, 1G leak
    pin.set_pull("down")
    assert ckt.dc().v("N") == pytest.approx(0.0, abs=1e-6)
    pin.set_pull(None)
    ckt.add(VSource("V", "S", "GND", 3.3))
    ckt.add(Resistor("RS", "S", "N", 50e3))
    assert ckt.dc().v("N") == pytest.approx(1.65, rel=1e-3)
    assert pin.take_changed()
    with pytest.raises(ValueError):
        pin.set_pull("sideways")


def test_logic_bus_roundtrip():
    ckt = Circuit()
    outs = [ckt.add(Pin(f"A{k}", f"D{k}", vdd=3.3)) for k in range(4)]
    ins = [ckt.add(Pin(f"B{k}", f"D{k}", vdd=3.3)) for k in range(4)]
    a, b = LogicBus(outs), LogicBus(ins)
    assert a.drive(0b1010)
    assert b.read(ckt.dc()) == 0b1010 and not b.indeterminate()
    a.release()
    b.read(ckt.dc())
    assert b.read(ckt.dc()) == 0                          # leak to GND only


# ---- SPI ------------------------------------------------------------------------
class _MasterChip(Behavioral):
    def __init__(self, data, freq=1e6, mode=0):
        super().__init__("M", ())
        self.pins = [Pin("M.SCK", "SCK"), Pin("M.MOSI", "MOSI"), Pin("M.MISO", "MISO"),
                     Pin("M.CS", "CS")]
        self.spi = SpiMaster(*self.pins, freq=freq, mode=mode)
        self.data, self.rx, self.started = data, None, False

    def subparts(self):
        return self.pins

    def stamp(self, ctx):
        pass

    def sample(self, t, sol):
        if not self.started:
            self.started = True
            self.spi.start(t + 1e-6, self.data, done=lambda rx: setattr(self, "rx", rx))
        nxt = self.spi.poll(t, sol)
        return nxt

    def update(self, t):
        return self.spi.take_changed()


class _SlaveChip(Behavioral):
    def __init__(self, reply, mode=0):
        super().__init__("S", ())
        self.pins = [Pin("S.SCK", "SCK"), Pin("S.MOSI", "MOSI"), Pin("S.MISO", "MISO"),
                     Pin("S.CS", "CS")]
        it = iter(reply)
        self.spi = SpiSlave(*self.pins, mode=mode, on_select=lambda: next(it, None),
                            on_byte=lambda rx: next(it, None))

    def subparts(self):
        return self.pins

    def stamp(self, ctx):
        pass

    def sample(self, t, sol):
        self.spi.poll(sol)
        return None

    def update(self, t):
        return self.spi.take_changed()


@pytest.mark.parametrize("mode", [0, 3])
def test_spi_master_slave_bit_level(mode):
    ckt = Circuit()
    m = ckt.add(_MasterChip(b"\x9f\x00\x00", mode=mode))
    s = ckt.add(_SlaveChip([0xEF, 0x40, 0x18], mode=mode))
    ckt.transient(40e-6, 50e-9, method="be")
    assert bytes(s.spi.received) == b"\x9f\x00\x00"
    assert m.rx == bytes([0xEF, 0x40, 0x18])
    assert m.spi.misreads == 0 and not m.spi.busy
