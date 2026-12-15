"""A small Pico-SDK-like API for Python demo firmware on the RP2040 model.

Firmware is a generator function that takes a :class:`Pico` and yields
whenever time must pass. Calls that take time are generators themselves and
are used with ``yield from``::

    from sim.firmware.api import Pico, GPIO_OUT, attach

    def blink(pico: Pico):
        pico.gpio_init(22)
        pico.gpio_set_dir(22, GPIO_OUT)
        pico.gpio_put(22, 1)
        yield from pico.sleep_us(10)
        rx = yield from pico.spi_write_read_blocking(0, b"\\x9f\\0\\0\\0")
        return rx

    attach(chip, blink)          # runs at every boot into the application

The chip (``sim.chips.rp2040.RP2040``) steps the generator from its
``sample`` hook, so firmware interleaves with the analog solve: a
``gpio_put`` takes effect at the next solver point, and ``gpio_get`` reads
the pad as solved at the last one.

Names follow the pico-sdk (``gpio_init``, ``spi_write_read_blocking``,
``sleep_us`` ...). PIO is a "PIO-lite": ready-made programs (SPI master,
word pattern output) instead of PIO assembly.
"""

from __future__ import annotations

from typing import Callable, Generator

from sim.chips.rp2040 import (FUNC_NULL, FUNC_PIO0, FUNC_PIO1, FUNC_SIO, FUNC_SPI, FUNC_USB,
                              RP2040, Wait)

GPIO_IN, GPIO_OUT = 0, 1
GPIO_FUNC_SPI, GPIO_FUNC_SIO, GPIO_FUNC_NULL = FUNC_SPI, FUNC_SIO, FUNC_NULL
GPIO_FUNC_PIO0, GPIO_FUNC_PIO1, GPIO_FUNC_USB = FUNC_PIO0, FUNC_PIO1, FUNC_USB
spi0, spi1 = 0, 1
pio0, pio1 = 0, 1

Gen = Generator[object, None, object]


class TimeoutError_(RuntimeError):
    """A firmware wait ran out of time."""


class PioSpi:
    """Handle returned by :meth:`Pico.pio_spi_init` (a claimed PIO state machine)."""

    def __init__(self, pico: "Pico", pio: int, sm: int, sck, mosi, miso, cs, freq, mode):
        self.pico, self.pio, self.sm = pico, pio, sm
        self.pins = {"sck": sck, "mosi": mosi, "miso": miso, "cs": cs}
        self.engine = pico.chip.pio_spi(pio, sck, mosi, miso, cs, freq, mode)

    @property
    def misreads(self) -> int:
        return self.engine.misreads


class Pico:
    """The firmware's view of one RP2040 model."""

    def __init__(self, chip: RP2040):
        self.chip = chip

    # ---- time ----------------------------------------------------------------
    def time_us(self) -> float:
        """Microseconds since t = 0 of the simulation."""
        return self.chip.now * 1e6

    def sleep_us(self, us: float) -> Gen:
        yield self.chip.now + us * 1e-6

    def sleep_ms(self, ms: float) -> Gen:
        yield self.chip.now + ms * 1e-3

    def wait_until(self, cond: Callable[[], bool], timeout_us: float | None = None) -> Gen:
        """Wait for ``cond()``; raises :class:`TimeoutError_` after ``timeout_us``."""
        end = None if timeout_us is None else self.chip.now + timeout_us * 1e-6
        yield Wait(until=end, cond=cond)
        if not cond():
            raise TimeoutError_(f"timeout after {timeout_us} us")

    # ---- GPIO --------------------------------------------------------------------
    def gpio_init(self, k: int) -> None:
        """SIO function, input, output latch 0 (pico-sdk ``gpio_init``)."""
        c = self.chip
        c.gpio_set_dir(k, False)
        c.gpio_put(k, 0)
        c.gpio_set_function(k, FUNC_SIO)

    def gpio_set_function(self, k: int, func: int) -> None:
        self.chip.gpio_set_function(k, func)

    def gpio_set_dir(self, k: int, out: int | bool) -> None:
        self.chip.gpio_set_dir(k, bool(out))

    def gpio_put(self, k: int, value: int | bool) -> None:
        self.chip.gpio_put(k, value)

    def gpio_get(self, k: int) -> int:
        return self.chip.gpio_get(k)

    def gpio_pull_up(self, k: int) -> None:
        self.chip.gpio_set_pulls(k, True, False)

    def gpio_pull_down(self, k: int) -> None:
        self.chip.gpio_set_pulls(k, False, True)

    def gpio_disable_pulls(self, k: int) -> None:
        self.chip.gpio_set_pulls(k, False, False)

    def gpio_set_drive_strength(self, k: int, mA: int) -> None:
        self.chip.gpio_set_drive_strength(k, mA)

    def gpio_set_input_enabled(self, k: int, en: bool) -> None:
        self.chip.gpio_set_input_enabled(k, en)

    # ---- SPI ------------------------------------------------------------------------
    def spi_init(self, spi: int, baud: float, mode: int = 0) -> float:
        """Enable SPI ``spi`` at ``baud``; returns the real rate (SDK divider maths)."""
        return self.chip.spi_init(spi, baud, mode)

    def spi_set_baudrate(self, spi: int, baud: float) -> float:
        mode = (self.chip.spi_cfg.get(spi) or {}).get("mode", 0)
        return self.chip.spi_init(spi, baud, mode)

    def spi_write_read_blocking(self, spi: int, tx: bytes) -> Gen:
        """Full-duplex transfer; returns the bytes read (0x00 for a missing RX pin)."""
        eng = self.chip.spi_transfer(spi, bytes(tx))
        yield Wait(cond=lambda: not eng.busy)
        rx = bytes(eng.rx)
        return rx + b"\x00" * (len(tx) - len(rx))

    def spi_write_blocking(self, spi: int, tx: bytes) -> Gen:
        yield from self.spi_write_read_blocking(spi, tx)
        return len(tx)

    def spi_read_blocking(self, spi: int, repeated_tx: int, n: int) -> Gen:
        return (yield from self.spi_write_read_blocking(spi, bytes([repeated_tx]) * n))

    # ---- PIO-lite -----------------------------------------------------------------------
    def pio_gpio_init(self, pio: int, k: int) -> None:
        self.chip.pio_gpio_init(pio, k)

    def pio_claim_unused_sm(self, pio: int) -> int:
        for sm in range(4):
            if (pio, sm) not in self.chip.pio_claimed:
                self.chip.pio_claim(pio, sm)
                return sm
        raise RuntimeError(f"no free state machine on pio{pio}")

    def pio_spi_init(self, pio: int, sck: int, mosi: int, miso: int, cs: int | None = None,
                     freq: float = 1e6, mode: int = 0) -> PioSpi:
        """Load the PIO-lite SPI program on any four pins (PSRAM driver style).

        All pins get the PIO function; MISO gets a pull-up as the drivers do.
        """
        sm = self.pio_claim_unused_sm(pio)
        for k in (sck, mosi, miso, cs):
            if k is not None:
                self.pio_gpio_init(pio, k)
        self.chip.gpio_set_pulls(miso, True, False)
        return PioSpi(self, pio, sm, sck, mosi, miso, cs, freq, mode)

    def pio_spi_transfer(self, h: PioSpi, tx: bytes) -> Gen:
        """CS low, clock ``tx`` out, CS high; returns the bytes read."""
        eng = h.engine
        # CS-high time between frames (tCPH), so the slave sees the deselect
        yield self.chip.now + max(2 * eng.half, 50e-9)
        self.chip.start_engine(eng)
        eng.start(self.chip.now, bytes(tx))
        yield Wait(cond=lambda: not eng.busy)
        return bytes(eng.rx)

    def pio_out_pattern(self, pio: int, gpios: list[int], words: list[int],
                        period: float) -> Gen:
        """Play ``words`` on ``gpios`` (bit k -> gpios[k]) at one word per ``period`` s.

        Returns the pad-voltage samples ``[(t, word, [V per pin])]``.
        """
        sm = self.pio_claim_unused_sm(pio)
        for k in gpios:
            self.pio_gpio_init(pio, k)
        eng = self.chip.pio_pattern(pio, gpios, words, period)
        yield Wait(cond=lambda: not eng.busy)
        self.chip.pio_claimed.discard((pio, sm))
        return eng.samples

    # ---- USB host (PHY stub) ----------------------------------------------------------
    def usb_host_init(self) -> bool:
        """Host mode: 15 k pull-downs on D+/D-. False if the XOSC is not running."""
        if not self.chip.xosc_ok:
            return False
        self.chip.usb.host()
        return True

    def usb_line_state(self) -> str:
        return self.chip.usb.line_state()

    def usb_host_enumerate(self) -> tuple[str | None, list]:
        """Look for an attached device and enumerate it.

        Returns ``(speed, devices)``. ``speed`` comes from the line state
        (``"full"``/``"low"``/None). Devices come from models in the circuit
        that offer ``usb_enumerate()`` (hub / gamepad models); they are only
        asked when a device pull-up is seen electrically.
        """
        speed = self.chip.usb.attached_speed()
        if speed is None:
            return None, []
        devs = []
        for model in self.chip.usb.find_devices(getattr(self.chip, "circuit", None)):
            out = model.usb_enumerate()
            devs.extend(out if isinstance(out, (list, tuple)) else [out])
        return speed, devs

    # ---- clocks -------------------------------------------------------------------------
    def set_sys_clock_khz(self, khz: float, required: bool = True) -> bool:
        self.chip.set_sys_clock(khz * 1e3)
        return True

    def vreg_set_voltage(self, volts: float) -> None:
        self.chip.vreg_set_voltage(volts)

    # ---- sim-only helpers -------------------------------------------------------------------
    def pad_voltage(self, k: int) -> float:
        """Voltage on GPIO ``k`` at the last solver point (not on real hardware)."""
        return self.chip.pad_voltage(k)

    def log(self, text: str) -> None:
        self.chip.note(self.chip.now, f"fw: {text}")


def attach(chip: RP2040, main: Callable[..., Gen], *args, **kw) -> None:
    """Run ``main(Pico(chip), *args, **kw)`` at every boot into the application."""
    chip.load_firmware(lambda: main(Pico(chip), *args, **kw))


__all__ = ["Pico", "PioSpi", "attach", "Wait", "TimeoutError_", "GPIO_IN", "GPIO_OUT",
           "GPIO_FUNC_SPI", "GPIO_FUNC_SIO", "GPIO_FUNC_NULL", "GPIO_FUNC_PIO0",
           "GPIO_FUNC_PIO1", "GPIO_FUNC_USB", "spi0", "spi1", "pio0", "pio1"]
