# sim interfaces: solver and part contract

Owner: core part 1 (`sim/solver.py`, `sim/parts/__init__.py`, `sim/parts/passive.py`).
Everything else in `sim/` builds on the names below. Do not change them without updating this file.

## 1. Nodes

- A node is a **string**: the KiCad net name, verbatim (`"+3V3"`, `"/USB_SEL"`, `"Net-(U4-ADJ)"`).
- Ground aliases: `"0"`, `"GND"`, `"gnd"` (all the same node, voltage 0, not an unknown).
- A part may need private nodes (ESR midpoint, crystal arms). Name them `f"{self.name}.<x>"` and
  list them in `self.internal`. The solver creates every node listed in `nodes` + `internal`.
- Referencing a node that no part declared raises `KeyError` naming the part and node.

## 2. Circuit / solver API (`sim.solver`)

```python
from sim.solver import Circuit
from sim.parts.passive import VSource, Resistor, Capacitor

ckt = Circuit(gmin=1e-12)
ckt.add(VSource("V1", "VIN", "GND", 5.0))          # add() returns the part
ckt.add(Resistor("R1", "VIN", "OUT", 10e3))
c = ckt.add(Capacitor("C1", "OUT", "GND", 1e-6))

op = ckt.dc()                       # Solution at t=0 (C open, L short); raises ConvergenceError
op.v("OUT"); op.vd("VIN", "OUT")    # node voltage / difference
op.i("V1")                          # branch current k=0 of a part with branches
ckt["C1"].report(op)                # {"V":{node:V}, "I":{node:A into part}, "P": W absorbed}

res = ckt.transient(t_stop=50e-3, dt=10e-6, method="trap",  # "be" or "trap"
                    uic=True,        # start from 0 V / part ICs instead of the DC point
                    adaptive=True, dt_min=1e-12, dt_max=None, dv_max=0.2)
res.t                               # np.ndarray of accepted time points
res.v("OUT")                        # np.ndarray, same length as res.t
res.i("V1")                         # branch current history
res.current("R1", 0)                # recorded terminal current history (A into terminal 0)
res.at(1e-3)                        # Solution nearest to t
res.final                           # last Solution
res.events                          # [(t, text)] log of scheduled events and part notes

ckt.schedule(2e-3, lambda ckt, t: ckt["SW1"].set(True), "press SW1")  # timed callback
```

- `Solution` fields: `t`, `dt` (0 for DC), `mode` (`"dc"`/`"tran"`), `method` (`"be"`/`"trap"`),
  `newton` (`NewtonInfo(iterations, converged, max_dx, worst)`), plus `v()`, `vd()`, `i()`,
  `voltages()` (dict of every node).
- Newton: damped (per-iteration node change capped at `Circuit.v_step_max`, default 0.5 V),
  converges on `|dx| < abstol + reltol*|x|`. DC falls back to gmin stepping, then source stepping.
- Transient step control: Newton failure or `max|dV| > dv_max` halves dt and retries; easy steps grow
  dt by 1.5x up to `dt_max`. The solver lands exactly on breakpoints (scheduled events, part
  `next_breakpoint`, times returned by `sample`) and takes one backward-Euler step after each.

## 3. Part contract (`sim.parts.Part`)

```python
from sim.parts import Part

class Pullup(Part):
    """Example: resistor to a fixed rail, with a Thevenin form."""
    def __init__(self, name, node, v=3.3, r=50e3):
        super().__init__(name, (node,))     # nodes tuple; terminal k = self.nodes[k]
        self.v, self.r = v, r
        self.branches = 1                   # extra MNA unknowns (vsource/inductor currents)

    def stamp(self, ctx):                   # called every Newton iteration
        # V(node) - V(gnd) - r*i = v  ->  Thevenin source v behind r
        ctx.add_vsource(self.nodes[0], "0", self.v, branch=0, r=self.r)

    def currents(self, sol):                # A flowing INTO each terminal, same order as nodes
        return [sol.i(self, 0)]
```

Attributes: `name`, `nodes` (tuple), `internal` (tuple, default `()`), `branches` (int, default 0),
`nonlinear` (bool, default False; set True if `stamp` depends on `ctx.v`).
`Circuit.add` sets `part.circuit`; a part may log with `self.circuit.note(t, text)` (shows in `res.events`).
The solver adds `gmin` (1e-12 S) from every node to ground, so expect ~1e-8 relative error on 10k nodes.

Hooks (all optional except `stamp`):

| hook | called | purpose |
|---|---|---|
| `stamp(ctx)` | every Newton iteration | add the part's linearised equations |
| `init(sol, uic)` | once before a transient, `sol` = DC point or None when `uic` | set integrator/thermal state |
| `accept(sol)` | after every accepted point (and the DC point) | commit state (cap charge, PTC temperature) |
| `sample(t, sol)` | after accept, behavioral parts | read pin voltages; return next event time or None |
| `update(t)` | after sample | change outputs (Thevenin v/r); return True if anything changed |
| `next_breakpoint(t)` | before each step | next time > t where the waveform has a corner, or None |
| `max_dt(t)` | before each step | step limit in seconds, or None |
| `currents(sol)` | after accept (recorded) | list of currents into each terminal |
| `report(sol)` | on demand | `{"V":{node:V}, "I":{node:I}, "P":W}` (default built from `currents`) |
| `subparts()` | at compile | list of child parts to flatten in (crystal, ESR cap); parent stamps nothing |

`ctx` (`StampContext`) gives:

- `ctx.t`, `ctx.dt` (0.0 in DC), `ctx.mode` (`"dc"`/`"tran"`), `ctx.method` (`"be"`/`"trap"` for this
  step), `ctx.srcfact` (0..1 during source stepping, already applied inside `add_vsource`; independent
  current sources must multiply by it themselves), `ctx.gmin`.
- `ctx.v(node)`, `ctx.vd(a, b)`: current Newton iterate. `ctx.i(branch=0)`: this part's branch current.
- `ctx.prev`: previous accepted `Solution` (None at the first DC iteration); `ctx.v_prev(node)`.
- `ctx.add_conductance(a, b, g)`: conductance g between a and b.
- `ctx.add_current(a, b, i)`: current source, i amps flowing **from a through the part to b**
  (leaves node a). Linearised nonlinear device: `add_conductance(a,b,gd); add_current(a,b,id-gd*vd)`.
- `ctx.add_vsource(a, b, v, branch=0, r=0.0)`: equation `V(a)-V(b) - r*i = v*srcfact`, with branch
  current i flowing from a through the part to b (SPICE sign: a source delivering power has i < 0).
  `r` > 0 gives a Thevenin output; inductors use it for their companion model.
- `ctx.add_vccs(a, b, ca, cb, gm)`: current gm*(V(ca)-V(cb)) from a through the part to b.

Behavioral chips: read inputs in `sample()` with `sol.v(node)`, run logic, store new output levels,
then return True from `update()`; the new `stamp()` values apply from the next step. Model a driven pin
as `add_vsource(pin, "0", V_OH_or_V_OL, branch=k, r=R_out)` and a high-Z pin as a gmin/leakage
conductance (keep the branch: stamp `add_vsource(..., r=1e9)` so the branch count never changes).

## 4. Passive parts (`sim.parts.passive`)

`Resistor(name,a,b,r)`, `Capacitor(name,a,b,c,esr=0,ic=None)`, `Inductor(name,a,b,l,dcr=0,ic=0)`,
`Diode(name,anode,cathode,is_=1e-14,n=1.0,rs=0)`, `Switch(name,a,b,closed=False,r_on=0.05,r_off=1e9)`
(`set(bool)`, `press()`, `release()`; `Button` = momentary Switch), `PTCFuse(name,a,b,**params)` /
`PTCFuse.from_params(name,a,b,sim.params.PTC_1206L150)` (thermal trip, `.temp`, `.tripped`,
`.trip_time`), `Crystal(name,a,b,f,c1=..,esr=..,c0=..)` / `Crystal.from_params(...)`
(`load_capacitance(c1,c2,stray)`, `pulling_ppm(...)`), `ConnectorPin(name,a,b,r_contact,i_rated)`,
`VSource(name,a,b,v)` and `ISource(name,a,b,i)` (v/i may be a float or `f(t)`; `pwl([(t,v),...])`
and `ramp(t0,t1,v0,v1)` return waveform callables with breakpoints).
Lower-case aliases (`resistor`, `capacitor`, ...) are the same classes.

## 5. Digital pins (`sim.parts.digital`)  (owner: core part 2)

```python
from sim.parts import Behavioral
from sim.parts.digital import Pin, LogicLevels, LogicBus, SpiMaster, SpiSlave

class Chip(Behavioral):
    def __init__(self, ref, nodes):          # nodes from Binding.node(pin)
        super().__init__(ref, ())
        self.sel = Pin(f"{ref}.SEL", nodes["SEL"], vdd="+3V3", pull="down", r_pull=100e3)
        self.out = Pin(f"{ref}.OUT", nodes["OUT"], vdd="+3V3", drive=0)
    def subparts(self): return [self.sel, self.out]   # pins are stamped, the chip is not
    def stamp(self, ctx): pass
    def sample(self, t, sol): self.sel.read(sol); return None   # or the next event time
    def update(self, t):
        self.out.drive(self.sel.value)
        return self.out.take_changed()          # True -> solver re-solves with new outputs
```

- `Pin(name, node, vdd=3.3 | "SUPPLY_NODE", gnd="0", levels=LogicLevels(), r_high, r_low,
  pull=None|"up"|"down", r_pull, drive=None|0|1)`. One branch, always (released = 1 GOhm leak).
  Defaults are RP2040 pads at 4 mA (`params.RP2040`). With `vdd` a node name, the driver and
  pull-up hang off that rail (current is drawn from it, output follows an unpowered rail).
- Control: `drive(0/1/None)`, `release()`, `set_pull()`, `set_strength(r_high, r_low)`,
  `take_changed()`. Input: `read(sol)` -> 0/1 and sets `.value`, `.voltage`, `.indeterminate`
  (VIL < v < VIH). Currents: `pin_current(sol)` (A from net into pin), `pull_current(sol)`.
- Do **not** give `Pin` a `sample` method or call it from the solver: the chip reads its pins.
- `LogicLevels(vil, vih, hyst)`: `read(v, prev)`, `valid(v)`, `LogicLevels.cmos(vdd)`.
- `LogicBus(pins)`: `read(sol)` -> int (bit 0 = pins[0]), `drive(int|None)`, `indeterminate()`.
- `SpiMaster(sck, mosi, miso, cs=None, freq, mode=0..3)`: `start(t, data, done=cb, hold_cs=False)`
  returns the end time; call `poll(t, sol)` from `sample` (return its value: next edge or the
  half-way settle point) and `take_changed()` from `update`. `misreads` counts indeterminate MISO.
- `SpiSlave(sck, mosi, miso, cs, mode, on_select=f()->byte, on_byte=f(rx)->byte,
  on_deselect=f())`: call `poll(sol)` from `sample`, `take_changed()` from `update`. MISO is
  released while CS is inactive; `received` holds the bytes since the last select.

## 6. Nets from PCB copper (`sim.nets`)

- Node names: the hub pad of a net (power source pad from `pcb_nets.json` `star.hub`, e.g.
  `U4.3` for `+3V3`, else the first terminal) is the plain net name; every other pad is
  `"<net>@<REF>.<PIN>"` (e.g. `"+3V3@U1.22"`, `"GND@C1.2"`). Ideal nets: every pad = net name.
- `net_wire(net, pads, record, r_pour, unrouted="open"|"ideal", warnings)` ->
  `(NetWire | None, {pad: node})`. A routed net stamps the Kron-reduced pad network from
  `pcb_nets.json`; a pour (GND) stamps a star of `R_POUR/2` from the net node (solver ground
  for GND) to each pad. Pads with no copper path stay on their own node by default (open).
- `NetWire`: `drops(sol)` {pad: V(net)-V(pad)}, `pad_currents(sol)`, `power(sol)` (I^2R),
  `worst(sol)`, `report(sol)`.
- `NetModel.from_board(board.nets, pcb, copper=True|False|{nets}, ideal_nets=set(), unrouted)`:
  `.node(ref, pin)`, `.net(ref, pin)`, `.wires`, `.ideal`, `.warnings`, `.drops(sol, net)`,
  `.summary(sol, top=10)`.

## 7. Part registry (`sim.registry`)

```python
from sim.registry import register

@register(name="fsusb42", mpn="FSUSB42MUX", priority=10)   # in sim/chips/fsusb42.py
def make(b):                    # b: Binding
    return Fsusb42(b.ref, {p: b.node(p) for p in b.comp.pins}, b.params)   # Part or [Part]
```

- Criteria (all given must match): `lib_id` (exact, `"Prefix*"`, or a tuple of either), `mpn`
  (prefix), `value` (regex), `ref_prefix`, `match(comp)`. Highest `priority`, then most criteria,
  wins. Re-registering a `name` replaces it. `kind`: `"model"`, `"interface"`, `"mechanical"`.
- `Binding`: `ref`, `comp`, `params` (`params.for_mpn`), `node(pin_number)` (unconnected pin ->
  private `"<REF>.nc<pin>"`), `node_named(pin_name)`, `pins_named(name)`, `net(pin)`, `value`
  (parsed with `parse_value`), `nominal()` (rail voltage on its pins).
- `load_plugins()` imports every module in `sim.chips` and `sim.parts` (except passive/digital)
  so they self-register; import errors go to `REGISTRY.plugin_errors`, never raised.
- A factory that raises is reported as `Unmapped(..., reason="<name> failed: ...")`.
- Passives are registered: R, C (MLCC ESR + DC-bias derating), L, Polyfuse (PTCFuse from params),
  LED/D (Diode), Crystal (pins 1 and 3 for GND24), SW_Push (Button), Mechanical (no parts),
  Connector* (one `ConnectorPin` per pin from the pad to external node `ext_node(ref, label)`,
  e.g. `"J1:VBUS"`, `"J1:GND"`, `"J2:D2+"`; pins of one net share the external node).

## 8. Board assembly (`sim.board_sim`)

- `build_board(board=None, pcb=True, registry=REGISTRY, copper=True, ideal_nets=(),
  plugins=True, skip=(), unrouted="open")` -> `BoardSim` with `.circuit`, `.nets`, `.mapped`
  `{ref: Mapped(ref, model, kind, parts)}`, `.unmapped [Unmapped(ref, lib_id, value, mpn, reason)]`,
  `.plugins`, `.plugin_errors`, `.node(ref, pin)`, `.ext(ref, label)`, `.add(part)`,
  `.tie(node, v, name, r)`, `.dc()`, `.mapping_report()`.
- Only NetWires that touch a node some part uses are added to the circuit.
- `py -3.12 -m sim.board_sim`: mapping report plus the passive-board DC smoke test (5 V on
  `J1:VBUS`, ideal 3.3 V stub on the U4 output pad).
