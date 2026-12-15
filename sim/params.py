"""Datasheet parameters for the parts on the RP2040 retro console.

Every number has a source comment: the datasheet (document number or
revision), and the table or section where known.  Units are SI (V, A, ohm,
F, Hz, s, W, degC) unless the key name says otherwise (``_mA``, ``_pF``...).

Confidence tags in the comments:
    [DS]     value from the datasheet table cited.
    [verify] value from the datasheet family, recalled while web access was not
             available when this file was written. Check it against the PDF
             before relying on a pass/fail margin that depends on it.
    [est]    engineering estimate. The datasheet gives no number; the basis
             is stated.

Parts are keyed by MPN (as in the schematic ``MPN`` field), so
``PARTS[mpn]`` works with ``sim.netlist.Component.mpn``. Use ``for_mpn()`` for
lookups that tolerate packaging suffixes.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Physical constants for the copper / PCB model
# ---------------------------------------------------------------------------
COPPER = {
    "rho_20C": 1.72e-8,        # ohm*m, annealed copper at 20 degC (IEC 60028) [DS]
    "alpha": 0.00393,          # 1/K, resistance temperature coefficient of Cu [DS]
    "t_outer_1oz": 35e-6,      # m, 1 oz/ft^2 finished outer copper (JLCPCB 2-layer default) [DS]
    "via_plating": 25e-6,      # m, JLCPCB nominal via barrel plating (18-25 um typ) [verify]
    "board_thickness": 1.6e-3, # m, board stack (project.md: 2 layers, 1.6 mm) [DS]
}

# ---------------------------------------------------------------------------
# RP2040  (U1)  - Raspberry Pi "RP2040 Datasheet", ch. 5 Electrical & Mechanical
# ---------------------------------------------------------------------------
RP2040 = {
    # --- supplies, sec 5.5.3 "Recommended Operating Conditions" ---
    "IOVDD_min": 1.62, "IOVDD_max": 3.63,      # V [DS]
    "DVDD_min": 0.99, "DVDD_nom": 1.10, "DVDD_max": 1.21,  # V [DS]
    "VREG_VIN_min": 1.62, "VREG_VIN_max": 3.63,  # V [DS]
    "USB_VDD_min": 3.135, "USB_VDD_max": 3.63,   # V, USB PHY needs 3.3 V +/-5 % [DS]
    "ADC_AVDD_min": 1.62, "ADC_AVDD_max": 3.63,  # V [DS]
    "abs_max_IOVDD": 3.63, "abs_max_DVDD": 1.32,  # V, sec 5.5.1 Absolute Maximum Ratings [verify]
    "abs_max_pin_over_IOVDD": 0.5,               # V, pin may go to IOVDD+0.5 V [verify]

    # --- digital IO at IOVDD = 3.3 V, sec 5.5.3 "IO Electrical Characteristics" ---
    "VIH_min": 2.0,          # V [DS]
    "VIL_max": 0.8,          # V [DS]
    "VOH_min": 2.62,         # V at the selected drive current [DS]
    "VOL_max": 0.5,          # V at the selected drive current [DS]
    "schmitt_hyst": 0.2,     # V, Schmitt trigger on by default (PADS_BANK0 SCHMITT); width not tabulated [est]
    "pull_up_R": (50e3, 80e3),    # ohm min/max, RPU [DS]
    "pull_down_R": (50e3, 80e3),  # ohm min/max, RPD [DS]
    "pull_typ_R": 65e3,           # ohm, mid-range of RPU/RPD for the model [est]
    "input_leak": 1e-6,           # A, max pin leakage [DS]
    "pin_cap": 5e-12,             # F, input capacitance (QFN-56 pad + ESD) [est]
    "drive_mA": (2, 4, 8, 12),    # selectable drive strengths, PADS_BANK0 DRIVE field [DS]
    "drive_default_mA": 4,        # reset value of DRIVE [DS]
    # Thevenin output resistance per drive setting, derived as
    # R = (IOVDD - VOH_min) / I_drive = 0.68 V / I  (and VOL_max / I for low side).
    "rout_high": {2: 340.0, 4: 170.0, 8: 85.0, 12: 56.7},   # ohm [est, from VOH_min]
    "rout_low": {2: 250.0, 4: 125.0, 8: 62.5, 12: 41.7},    # ohm [est, from VOL_max]
    "I_IOVDD_total_max": 50e-3,   # A, max total current from all IOVDD pins [DS]
    "I_IOVSS_total_max": 50e-3,   # A, max total sink into IOVSS [DS]

    # --- internal core regulator, sec 2.10 "Core Supply Regulator" ---
    "vreg_vout_default": 1.10,    # V, reset value of VREG.VSEL [DS]
    "vreg_vout_range": (0.80, 1.30),  # V, programmable range in 50 mV steps [DS]
    "vreg_I_max": 100e-3,         # A, max output current [DS]
    "vreg_vout_overclock": 1.20,  # V, typical setting for 252 MHz PicoDVI builds (PicoDVI README) [est]

    # --- supply current, sec 5.5.4 "Power Consumption" (typical, 25 degC) ---
    "I_DVDD_bootsel_mA": 6.0,     # BOOTSEL (USB boot, idle) DVDD current [verify]
    "I_DVDD_popcorn_mA": 21.0,    # "Popcorn" media workload, 125 MHz [verify]
    "I_DVDD_dormant_mA": 0.18,    # dormant [verify]
    "I_DVDD_per_MHz_mA": 0.17,    # dynamic DVDD ~ 21 mA / 125 MHz, scale with f*V^2 [est]
    "I_IOVDD_static_mA": 0.5,     # IO bank quiescent, excluding pin loads [est]
    "I_USB_VDD_mA": 5.0,          # USB PHY active (full speed host/device) [est]
    "I_ADC_AVDD_mA": 0.2,         # ADC idle/enabled [est]

    # --- clocks, sec 2.16 XOSC ---
    "xosc_f_range": (1e6, 15e6),  # Hz, crystal range (12 MHz recommended for USB/boot) [DS]
    "xosc_f_nom": 12e6,           # Hz, bootrom assumes 12 MHz [DS]
    "xosc_startup_delay_ms": 1.0, # STARTUP_DELAY default ~1 ms at 12 MHz (bootrom) [verify]
    "sys_clk_max": 133e6,         # Hz, rated max sys clock [DS]
    "sys_clk_dvi": 252e6,         # Hz, PicoDVI 640x480 overclock (10 x 25.2 MHz) [DS: PicoDVI README]

    # --- reset / boot, sec 2.13 and hardware design guide ---
    "RUN_pullup": True,           # RUN has an internal pull-up; low holds the chip in reset [DS]
    "RUN_VIH": 2.0, "RUN_VIL": 0.8,  # V, standard IO thresholds [verify]
    "por_threshold": 0.95,        # V on DVDD, power-on reset release (sec 2.13.2 POR) [verify]
    "bod_threshold": 0.86,        # V on DVDD, brown-out default [verify]
    "QSPI_SS_pullup": True,       # internal pull-up; low at boot = BOOTSEL mode (sec 2.8.1) [DS]
    "usb_series_R": 27.0,         # ohm, required D+/D- series resistors (HW design guide) [DS]
}

# ---------------------------------------------------------------------------
# W25Q128JVSIQ  (U2)  - Winbond W25Q128JV datasheet rev. I/J, sec 9
# ---------------------------------------------------------------------------
W25Q128JV = {
    "VCC_range": (2.7, 3.6),      # V [DS]
    "VIH_frac": 0.7, "VIL_frac": 0.3,  # x VCC, sec 9.4 DC characteristics [DS]
    "VOH_drop": 0.2,              # V [DS]
    "VOL_max": 0.4,               # V at IOL=1.6 mA [verify]
    "I_standby": 10e-6,           # A typ (50 uA max), CS high [DS]
    "I_power_down": 1e-6,         # A typ, after 0xB9 [DS]
    "I_read_mA": 15.0,            # mA typ fast/quad read at 133 MHz (25 mA max) [verify]
    "I_program_mA": 20.0,         # mA typ page program / erase (25 mA max) [verify]
    "f_max": 133e6,               # Hz, all SPI/QSPI read instructions [DS]
    "f_read_03h_max": 50e6,       # Hz, plain 0x03 Read Data [DS]
    "tVSL": 20e-6,                # s, VCC(min) to first CS low [DS]
    "jedec_id": (0xEF, 0x40, 0x18),  # 0x9F: Winbond, SPI, 128 Mbit [DS]
    "size_bytes": 16 * 1024 * 1024,  # [DS]
    "page_bytes": 256, "sector_bytes": 4096,  # [DS]
    "t_page_program": 0.4e-3,     # s typ (3 ms max) [DS]
    "t_sector_erase": 45e-3,      # s typ (400 ms max) [DS]
    "pin_cap": 6e-12,             # F, CIN max [verify]
}

# ---------------------------------------------------------------------------
# APS6404L-3SQR-SN  (U3)  - AP Memory APS6404L-3SQR datasheet v2.x
# ---------------------------------------------------------------------------
APS6404L = {
    "VDD_range": (2.7, 3.6),      # V [DS]
    "VIH_frac": 0.8, "VIL_frac": 0.2,  # x VDD, DC characteristics [verify]
    "VOH_min_frac": 0.8, "VOL_max_frac": 0.2,  # x VDD at +/-1 mA [verify]
    "I_standby": 200e-6,          # A max standby (CE# high) [verify]
    "I_active_mA": 25.0,          # mA read/write at 133 MHz [verify]
    "f_max": 133e6,               # Hz, fast/quad read (wrapped burst) [DS]
    "f_read_03h_max": 33e6,       # Hz, slow 0x03 Read [DS]
    "tCEM_max": 8e-6,             # s, max CE# low time (self-refresh constraint) [DS]
    "t_powerup": 150e-6,          # s, VDD stable to first command [DS]
    "read_id": (0x0D, 0x5D),      # 0x9F: MF ID (AP Memory), KGD = 0x5D pass [DS]
    "size_bytes": 8 * 1024 * 1024,  # 64 Mbit [DS]
    "page_bytes": 1024,           # wrap boundary for linear burst [DS]
    "commands": {"read": 0x03, "fast_read": 0x0B, "write": 0x02,
                 "read_id": 0x9F, "enter_qpi": 0x35, "reset_enable": 0x66,
                 "reset": 0x99},  # [DS]
}

# ---------------------------------------------------------------------------
# microSD card in J3 (Wurth 693072010801 push-push socket)
# SD Physical Layer Simplified Spec v9.x, sec 6.4 (power) and 7 (SPI mode)
# ---------------------------------------------------------------------------
SDCARD = {
    "VDD_range": (2.7, 3.6),      # V [DS]
    "VIH_frac": 0.625, "VIL_frac": 0.25,  # x VDD, sec 6.6.1 bus signal levels [DS]
    "VOH_min_frac": 0.75, "VOL_max_frac": 0.125,  # x VDD [DS]
    "I_max_default_mA": 100.0,    # mA, default-speed max (sec 6.6.3) [DS]
    "I_max_highspeed_mA": 200.0,  # mA, high speed / SDXC power class [verify]
    "I_idle_mA": 1.0,             # mA typ idle (card dependent) [est]
    "C_card_max": 10e-6,          # F, card bypass the host must charge at insertion [verify]
    "f_init_max": 400e3,          # Hz, identification-mode clock [DS]
    "f_spi_max": 25e6,            # Hz, default-speed max clock [DS]
    "t_powerup_ms": 1.0,          # ms, VDD ramp + 74 clocks before CMD0 [DS]
    "acmd41_timeout_s": 1.0,      # s, max initialisation time [DS]
    "cmd8_check": 0x1AA,          # CMD8 argument / echo for 2.7-3.6 V [DS]
    "block_bytes": 512,           # [DS]
    "socket_contact_R": 0.1,      # ohm, socket contact resistance max (Wurth WR-CRD) [verify]
}

# ---------------------------------------------------------------------------
# FSUSB42MUX  (U6)  - onsemi FSUSB42 datasheet rev. 1.x
# ---------------------------------------------------------------------------
FSUSB42 = {
    "VCC_range": (1.65, 4.3),     # V [verify]
    "R_on_typ": 4.5,              # ohm, VCC=3.3 V, VIN=0.4 V [verify]
    "R_on_max": 6.5,              # ohm [verify]
    "R_on_flatness": 0.5,         # ohm, 0-0.4 V [verify]
    "R_off": 1e9,                 # ohm, off isolation as leakage (Ioff ~ nA) [est]
    "C_on": 3.7e-12,              # F, on capacitance [verify]
    "bandwidth": 1.0e9,           # Hz, -3 dB [verify]
    "SEL_VIH": 1.3, "SEL_VIL": 0.5,  # V at VCC 2.7-3.6 V [verify]
    "OE_active_low": True,        # /OE high = all switches off [DS]
    "I_CC": 1e-6,                 # A, max quiescent [verify]
    "truth_table": {0: "HSD1", 1: "HSD2"},  # SEL low -> HSD1 (USB-C J1), high -> HSD2 (hub) [DS]
}

# ---------------------------------------------------------------------------
# FE1.1s-BSOP28BCNTR  (U5)  - Terminus FE1.1s datasheet Rev B (B12.8, LCSC C42383361)
# ---------------------------------------------------------------------------
FE11S = {
    "VDD5_range": (4.5, 5.5),     # V, pin 20 when used; Rev B 3.3 V-only = pin 20 NC [DS]
    "VD33_range": (3.0, 3.6),     # V, pin 21 VD33F supply in 3.3 V-only mode [verify]
    "VD18_nom": 1.8,              # V, internal regulator output (pin 12) [DS]
    "rev_b_pins": {               # expected Rev B config (project.md history) [DS]
        "12": "NC", "28": "NC", "13": "NC or tied to 21", "20": "NC",
        "21": "+3V3", "22": "10k pull-down strap", "24": "10k pull-down strap",
    },
    "REXT": 2.7e3,                # ohm 1 %, to GND [DS]
    "xtal_f": 12e6,               # Hz [DS]
    "xtal_load_caps_internal": True,  # vendor app circuit uses no external caps [DS]
    "I_active_hs_mA": 90.0,       # mA, 4 ports HS active (Rev B power table) [verify]
    "I_active_fs_mA": 45.0,       # mA, FS/LS devices only (gamepads) [verify]
    "I_suspend_mA": 0.3,          # mA, suspend [verify]
    "XRSTJ_active_low": True,     # external reset, low = reset [DS]
    "ports": 4,                   # [DS]
}

# ---------------------------------------------------------------------------
# MCP1826S-3302E/DB  (U4)  - Microchip MCP1826/MCP1826S datasheet DS22057
# ---------------------------------------------------------------------------
MCP1826S = {
    "VIN_range": (2.3, 6.0),      # V [DS]
    "VOUT_nom": 3.3,              # V [DS]
    "VOUT_tol": 0.025,            # +/-2.5 % over line/load/temp (+/-0.5 % typ at 25 degC) [verify]
    "I_out_max": 1.0,             # A rated [DS]
    "V_dropout_typ": 0.25,        # V at 1 A [DS]
    "V_dropout_max": 0.40,        # V at 1 A [verify]
    "I_limit_typ": 2.2,           # A, short-circuit current (foldback-free limit) [verify]
    "I_q_typ": 120e-6,            # A, ground current at no load [DS]
    "I_q_max": 220e-6,            # A [verify]
    "line_reg": 0.0006,           # 1/V (0.06 %/V typ) [verify]
    "load_reg": 0.005,            # +/-0.5 % from 0.1 mA to 1 A [verify]
    "psrr_1kHz_dB": 60.0,         # dB [verify]
    "T_shutdown": 150.0,          # degC [DS]
    "T_shutdown_hyst": 10.0,      # degC [DS]
    "theta_JA": 62.0,             # degC/W, SOT-223 (DB) on JEDEC board [verify]
    "theta_JC": 15.0,             # degC/W [verify]
    "T_j_max": 125.0,             # degC operating [DS]
    "C_out_min": 1e-6,            # F, stable with ceramic >= 1 uF [DS]
    "ESR_out_range": (0.0, 2.0),  # ohm, ceramic-stable (unlike MIC5209) [DS]
    "t_startup": 100e-6,          # s, typ (no SHDN pin on the 3-pin S variant) [verify]
}

# ---------------------------------------------------------------------------
# PTC resettable fuses - Littelfuse 1206L series datasheet
# ---------------------------------------------------------------------------
PTC_1206L150 = {                  # F1 1206L150THWR (USB-C input)
    "I_hold": 1.5, "I_trip": 3.0,  # A at 23 degC [DS]
    "V_max": 6.0,                 # V [DS]
    "I_max": 100.0,               # A, fault current [verify]
    "R_min": 0.040, "R1_max": 0.120,  # ohm, before / 1 h after trip [verify]
    "t_trip": (8.0, 0.30),        # (A, s) max time to trip [verify]
    "P_tripped": 0.8,             # W typ in tripped state [verify]
    "derate_per_C": -0.007,       # fraction of I_hold per degC above 23 degC [est]
}
PTC_1206L050 = {                  # F2/F3 1206L050YR (USB-A VBUS1/VBUS2)
    "I_hold": 0.5, "I_trip": 1.0,  # A at 23 degC [DS]
    "V_max": 15.0,                # V [verify]
    "I_max": 100.0,               # A [verify]
    "R_min": 0.150, "R1_max": 1.000,  # ohm [verify]
    "t_trip": (8.0, 0.10),        # (A, s) [verify]
    "P_tripped": 0.6,             # W [verify]
    "derate_per_C": -0.007,       # [est]
}

# ---------------------------------------------------------------------------
# Crystals
# ---------------------------------------------------------------------------
ABM8_272 = {                      # Y1 ABM8-272-T3, Abracon ABM8 datasheet; RP2040 HW design guide sec 2.3
    "f": 12e6,                    # Hz [DS]
    "CL": 10e-12,                 # F, specified load capacitance [DS]
    "ESR_max": 50.0,              # ohm [DS]
    "C0": 3e-12,                  # F, shunt capacitance (max) [verify]
    "tol_ppm": 20, "stab_ppm": 20,  # [verify]
    "drive_max": 200e-6,          # W, max drive level [verify]
    "load_caps_design": 15e-12,   # F each, C16/C17 per the HW design guide [DS]
    "stray_pF": 3.0,              # pF, PCB stray + pin capacitance (guide assumes ~3-5 pF) [est]
    "series_R": 1e3,              # ohm, R6 on XOUT limits drive level [DS]
}
ABLS_12M_B4 = {                   # Y2 ABLS-12.000MHZ-B4-T, Abracon ABLS (HC-49/US SMD)
    "f": 12e6,                    # Hz [DS]
    "CL": 18e-12,                 # F, "B4" option load capacitance [verify]
    "ESR_max": 50.0,              # ohm, 10-16 MHz fundamental [verify]
    "C0": 7e-12,                  # F max [verify]
    "tol_ppm": 50, "stab_ppm": 50,  # [verify]
    "drive_max": 500e-6,          # W [verify]
}


def crystal_load_capacitance(c1: float, c2: float, stray: float) -> float:
    """Effective load seen by a Pierce crystal: C1*C2/(C1+C2) + C_stray."""
    return c1 * c2 / (c1 + c2) + stray


# ---------------------------------------------------------------------------
# Connectors and switches
# ---------------------------------------------------------------------------
USB_C_RECEPTACLE = {              # J1 TYPE-C-31-M-12 (Korean Hroparts), USB Type-C spec R2.x
    "contact_R": 0.04,            # ohm per VBUS/GND contact (datasheet max 40 mohm) [verify]
    "I_rating": 3.0,              # A, sum over 4 VBUS pins [verify]
    "Rd": 5.1e3,                  # ohm, sink pull-down per CC (Type-C spec 4.11.1, +/-10 %) [DS]
    "Rp_default_to_5V": 56e3,     # ohm, legacy A-to-C cable Rp (Type-C spec Table 4-24) [DS]
    "source_current": {"default": 0.5, "default_usb3": 0.9, "1.5A": 1.5, "3.0A": 3.0},  # A [DS]
    # vRd window for the CC voltage seen across Rd (Type-C spec Table 4-36) [DS]
    "vRd_default": (0.25, 0.61), "vRd_1A5": (0.70, 1.16), "vRd_3A0": (1.31, 2.04),
}
USB_A_RECEPTACLE = {              # J8/J9 Molex 67643-0910, USB 2.0 spec sec 7.2
    "contact_R": 0.03,            # ohm per contact [verify]
    "I_rating": 1.5,              # A per contact [verify]
    "vbus_min_at_port": 4.75,     # V, powered hub port (USB 2.0 Table 7-7) [DS]
    "port_current_max": 0.5,      # A, one unit-load x5 for a high-power port [DS]
    "C_vbus_min": 120e-6,         # F, downstream port bulk (USB 2.0 sec 7.2.4.1) [DS]
    "C_device_max": 10e-6,        # F, max inrush cap a device may present [DS]
}
HDMI_A = {                        # J2 Molex 208658-1001; HDMI 1.4 spec sec 4.2
    "contact_R": 0.03,            # ohm [verify]
    "sink_term_R": 50.0,          # ohm, each TMDS line to AVcc in the sink [DS]
    "sink_AVcc": 3.3,             # V +/-5 % [DS]
    "swing_min_mV": 150.0, "swing_max_mV": 1200.0,  # single-ended swing window at the sink (sec 4.2.4) [DS]
    "Vicm_range": (2.7, 3.3),     # V, sink common-mode, DC-coupled (AVcc-0.4 .. AVcc) [verify]
    "plus5V_min_I": 55e-3,        # A, source must supply >= 55 mA on +5V pin [DS]
    "series_R_design": 270.0,     # ohm, PicoDVI-style series resistors R7-R14 [DS]
}
SW_UK_B0240 = {                   # SW1/SW2 USAKRO UK-B0240G25-SP25Y tact switch
    "R_on": 0.1,                  # ohm, contact resistance max [verify]
    "R_off": 100e6,               # ohm, insulation resistance min [verify]
    "bounce_ms": 5.0,             # ms, typical tact switch bounce [est]
}
PIN_HEADER_254 = {                # J7 2.54 mm 1x3 SWD header (generic, LCSC "2.54-1*3PPin")
    "contact_R": 0.02,            # ohm per pin, generic gold-flash header [est]
    "I_rating": 3.0,              # A per pin, typical 2.54 mm header rating [est]
}
LED_LTST_C191KGKT = {             # D1 Lite-On green 0603
    "Vf_typ": 2.0, "Vf_max": 2.4,  # V at 20 mA [verify]
    "I_max": 30e-3,               # A continuous [verify]
    "n_ideality": 2.0, "Is": 1e-18,  # diode-equation fit for Vf~1.9 V at 1.3 mA [est]
}
LED_LTST_C150KGKT = {             # D1 Lite-On green 1206 (rev 1.1 hand-solder); same AlInGaP KG die family as C191KGKT
    "Vf_typ": 2.0, "Vf_max": 2.4,  # V at 20 mA [verify]
    "I_max": 30e-3,               # A continuous [verify]
    "n_ideality": 2.0, "Is": 1e-18,  # same fit as LTST-C191KGKT [est]
}

# ---------------------------------------------------------------------------
# Passive technology data (for ESR/ESL and tolerance in the solver)
# ---------------------------------------------------------------------------
MLCC = {                          # Samsung CL series X5R/X7R/C0G
    "ESR": 0.01,                  # ohm, 0603/0805 near SRF [est]
    "ESL": 0.5e-9,                # H, 0603 [est]
    "dc_bias_derating": {         # fraction of nominal C left at the working voltage [est, Samsung curves]
        "CL21A226MAQNNNE@5V": 0.45, "CL21A106KAYNNNE@5V": 0.55,
        "CL21A106KAYNNNE@3.3V": 0.70, "CL10A106KP8NNNC@1.8V": 0.60,
        "CL10A105KA8NNNC@1.1V": 0.95,
        # rev 1.1 1206 parts (50 V X5R/X7R lose less at low bias) [est, unverified - check Samsung curves]
        "CL31A106KBHNNNE@5V": 0.80, "CL31A106KBHNNNE@3.3V": 0.88,
        "CL31A226KAHNNNE@5V": 0.55,
        "CL31B105KBHNNNE@3.3V": 0.97, "CL31B105KBHNNNE@1.1V": 0.99,
    },
}
RESISTOR_TOL = {"F": 0.01, "J": 0.05}  # Yageo RC0603 'F' = 1 %; UniOhm 1206W4F... 'F' = 1 % [DS]

# ---------------------------------------------------------------------------
# Lookup by MPN
# ---------------------------------------------------------------------------
PARTS = {
    "RP2040": RP2040,
    "W25Q128JVSIQ": W25Q128JV,
    "APS6404L-3SQR-SN": APS6404L,
    "FSUSB42MUX": FSUSB42,
    "FE1.1s-BSOP28BCNTR": FE11S,
    "MCP1826S-3302E/DB": MCP1826S,
    "1206L150THWR": PTC_1206L150,
    "1206L050YR": PTC_1206L050,
    "ABM8-272-T3": ABM8_272,
    "ABLS-12.000MHZ-B4-T": ABLS_12M_B4,
    "TYPE-C-31-M-12": USB_C_RECEPTACLE,
    "67643-0910": USB_A_RECEPTACLE,
    "2086581001": HDMI_A,
    "693072010801": SDCARD,
    "UK-B0240G25-SP25Y": SW_UK_B0240,
    "LTST-C191KGKT": LED_LTST_C191KGKT,
    "LTST-C150KGKT": LED_LTST_C150KGKT,
    "2.54-1*3PPin": PIN_HEADER_254,
}


def for_mpn(mpn: str | None) -> dict | None:
    """Parameters for ``mpn``; tolerates packaging suffixes (e.g. ``-TR``)."""
    if not mpn:
        return None
    if mpn in PARTS:
        return PARTS[mpn]
    for key, val in PARTS.items():
        if mpn.startswith(key) or key.startswith(mpn):
            return val
    return None
