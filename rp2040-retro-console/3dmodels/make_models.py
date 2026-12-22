#!/usr/bin/env python3
"""Generate simplified STEP models for parts without a KiCad library model.

The KiCad 3D library has no model for the USAKRO UK-B0240G25-SP25Y tact
switch (SW1, SW2), the SHOU HAN TF PUSH microSD socket (J3) or the HRO
TYPE-C-31-M-12 USB-C receptacle (J1), so the board render was missing them.
This script builds them from coloured boxes, using
dimensions from the footprints in this project. The models show the outline,
height and terminal side, not mechanical detail.

KiCad models use X right, Y up and Z out of the board. Footprint Y points
down, so footprint coordinates are flipped in Y here. Units are millimetres.

Usage: python3 make_models.py   (writes the .step files next to this script)
"""
from __future__ import annotations

import os
from dataclasses import dataclass

BLACK = (0.10, 0.10, 0.10)
DARK = (0.20, 0.20, 0.22)
METAL = (0.78, 0.78, 0.80)
TIN = (0.85, 0.85, 0.88)
GOLD = (0.86, 0.70, 0.29)


@dataclass
class Box:
    name: str
    x0: float
    x1: float
    y0: float
    y1: float
    z0: float
    z1: float
    color: tuple


def fp_box(name, x0, x1, y0, y1, z0, z1, color):
    """Box given in footprint coordinates (Y down), converted to model space."""
    return Box(name, min(x0, x1), max(x0, x1), -max(y0, y1), -min(y0, y1), z0, z1, color)


class StepWriter:
    def __init__(self, product: str):
        self.product = product
        self.lines: list[str] = []
        self.n = 0

    def add(self, text: str) -> int:
        self.n += 1
        self.lines.append(f"#{self.n}={text};")
        return self.n

    @staticmethod
    def f(v: float) -> str:
        s = f"{v:.6f}".rstrip("0")
        return s + "0" if s.endswith(".") else s

    def pt(self, p):
        return self.add(f"CARTESIAN_POINT('',({','.join(self.f(c) for c in p)}))")

    def dir(self, d):
        return self.add(f"DIRECTION('',({','.join(self.f(c) for c in d)}))")

    def solid(self, b: Box) -> int:
        xs, ys, zs = (b.x0, b.x1), (b.y0, b.y1), (b.z0, b.z1)
        corners = [(xs[i & 1], ys[(i >> 1) & 1], zs[(i >> 2) & 1]) for i in range(8)]
        verts = [self.add(f"VERTEX_POINT('',#{self.pt(c)})") for c in corners]

        edges = {}

        def edge(a, c):
            key = (min(a, c), max(a, c))
            if key not in edges:
                p, q = corners[key[0]], corners[key[1]]
                d = [q[k] - p[k] for k in range(3)]
                length = max(abs(v) for v in d)
                unit = [v / length for v in d]
                vec = self.add(f"VECTOR('',#{self.dir(unit)},{self.f(length)})")
                line = self.add(f"LINE('',#{self.pt(p)},#{vec})")
                edges[key] = self.add(
                    f"EDGE_CURVE('',#{verts[key[0]]},#{verts[key[1]]},#{line},.T.)"
                )
            return edges[key], (a < c)

        # Each face: (axis, side, cyclic corner order); orientation fixed below.
        faces = []
        for axis in range(3):
            for side in (0, 1):
                bit = 1 << axis
                others = [1 << k for k in range(3) if k != axis]
                base = bit if side else 0
                ring = [base, base | others[0], base | others[0] | others[1], base | others[1]]
                normal = [0.0, 0.0, 0.0]
                normal[axis] = 1.0 if side else -1.0
                p0, p1, p2 = (corners[i] for i in ring[:3])
                u = [p1[k] - p0[k] for k in range(3)]
                v = [p2[k] - p1[k] for k in range(3)]
                cross = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
                if sum(cross[k] * normal[k] for k in range(3)) < 0:
                    ring.reverse()
                faces.append((ring, normal))

        face_ids = []
        for ring, normal in faces:
            oriented = []
            for i in range(4):
                e, forward = edge(ring[i], ring[(i + 1) % 4])
                oriented.append(self.add(f"ORIENTED_EDGE('',*,*,#{e},{'.T.' if forward else '.F.'})"))
            loop = self.add(f"EDGE_LOOP('',({','.join(f'#{o}' for o in oriented)}))")
            bound = self.add(f"FACE_OUTER_BOUND('',#{loop},.T.)")
            ref = [1.0, 0.0, 0.0] if abs(normal[0]) < 0.5 else [0.0, 1.0, 0.0]
            ax = self.add(
                f"AXIS2_PLACEMENT_3D('',#{self.pt(corners[ring[0]])},#{self.dir(normal)},#{self.dir(ref)})"
            )
            plane = self.add(f"PLANE('',#{ax})")
            face_ids.append(self.add(f"ADVANCED_FACE('',(#{bound}),#{plane},.T.)"))

        shell = self.add(f"CLOSED_SHELL('',({','.join(f'#{x}' for x in face_ids)}))")
        return self.add(f"MANIFOLD_SOLID_BREP('{b.name}',#{shell})")

    def write(self, path: str, boxes: list[Box]):
        a = self.add
        ctx_len = a("( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) )")
        ctx_ang = a("( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) )")
        ctx_sol = a("( NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT() )")
        unc = a(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-07),#{ctx_len},'distance_accuracy_value','confusion accuracy')")
        ctx = a(
            f"( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{unc})) "
            f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{ctx_len},#{ctx_ang},#{ctx_sol})) REPRESENTATION_CONTEXT('Context #1','3D Context with UNIT and UNCERTAINTY') )"
        )
        origin = a(f"AXIS2_PLACEMENT_3D('',#{self.pt((0, 0, 0))},#{self.dir((0, 0, 1))},#{self.dir((1, 0, 0))})")

        solids = [self.solid(b) for b in boxes]
        rep = a(f"ADVANCED_BREP_SHAPE_REPRESENTATION('{self.product}',(#{origin},{','.join(f'#{s}' for s in solids)}),#{ctx})")

        app = a("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
        a(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#{app})")
        mctx = a(f"PRODUCT_CONTEXT('',#{app},'mechanical')")
        prod = a(f"PRODUCT('{self.product}','{self.product}','',(#{mctx}))")
        a(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#{prod}))")
        form = a(f"PRODUCT_DEFINITION_FORMATION('','',#{prod})")
        dctx = a(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{app},'design')")
        pdef = a(f"PRODUCT_DEFINITION('design','',#{form},#{dctx})")
        pds = a(f"PRODUCT_DEFINITION_SHAPE('','',#{pdef})")
        a(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{rep})")

        styled = []
        for b, s in zip(boxes, solids):
            rgb = a(f"COLOUR_RGB('',{','.join(self.f(c) for c in b.color)})")
            fill = a(f"FILL_AREA_STYLE_COLOUR('',#{rgb})")
            area = a(f"FILL_AREA_STYLE('',(#{fill}))")
            ssfa = a(f"SURFACE_STYLE_FILL_AREA(#{area})")
            side = a(f"SURFACE_SIDE_STYLE('',(#{ssfa}))")
            usage = a(f"SURFACE_STYLE_USAGE(.BOTH.,#{side})")
            pstyle = a(f"PRESENTATION_STYLE_ASSIGNMENT((#{usage}))")
            styled.append(a(f"STYLED_ITEM('color',(#{pstyle}),#{s})"))
        a(f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',({','.join(f'#{x}' for x in styled)}),#{ctx})")

        header = (
            "ISO-10303-21;\nHEADER;\n"
            f"FILE_DESCRIPTION(('{self.product} simplified model'),'2;1');\n"
            f"FILE_NAME('{os.path.basename(path)}','2026-12-22T00:00:00',(''),(''),'make_models.py','make_models.py','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
        )
        with open(path, "w", newline="\n") as fh:
            fh.write(header + "\n".join(self.lines) + "\nENDSEC;\nEND-ISO-10303-21;\n")


def tact_switch() -> list[Box]:
    """USAKRO UK-B0240G25-SP25Y: 6.0 x 3.6 mm body, 2.5 mm tall, pads at +/-3.7 mm."""
    return [
        fp_box("body", -3.0, 3.0, -1.8, 1.8, 0.0, 1.5, BLACK),
        fp_box("cover", -2.9, 2.9, -1.7, 1.7, 1.5, 1.7, METAL),
        fp_box("actuator", -1.3, 1.3, -0.65, 0.65, 1.7, 2.5, DARK),
        fp_box("lead1", -4.2, -3.0, -0.4, 0.4, 0.0, 0.2, TIN),
        fp_box("lead2", 3.0, 4.2, -0.4, 0.4, 0.0, 0.2, TIN),
    ]


def microsd_shouhan_tf_push() -> list[Box]:
    """SHOU HAN TF PUSH push-push microSD socket (LCSC C393941), 2.0 mm tall.

    Body 14.75 x 14.5 mm from the datasheet (footprint X -7.0..7.75,
    Y -5.05..9.45). Pins 1-8 and card detect (9) are on the -Y edge; the
    card enters through the open +Y face.
    """
    xl, xr, yb, yf, h = -7.0, 7.75, -5.05, 9.45, 2.0
    boxes = [
        fp_box("floor", xl, xr, yb, yf, 0.0, 0.3, BLACK),
        fp_box("rear_block", xl, xr, yb, -3.0, 0.3, h - 0.2, BLACK),
        fp_box("left_wall", xl, -6.2, -3.0, yf, 0.3, h - 0.2, BLACK),
        fp_box("right_wall", 5.6, xr, -3.0, yf, 0.3, h - 0.2, BLACK),
        fp_box("cover", xl, xr, yb, yf - 0.45, h - 0.2, h, METAL),
    ]
    pins = [2.25, 1.15, 0.05, -1.05, -2.15, -3.25, -4.35, -5.45, -6.55]
    for i, x in enumerate(pins, start=1):
        boxes.append(fp_box(f"tail{i}", x - 0.25, x + 0.25, -6.0, yb, 0.0, 0.12, TIN))
        if i <= 8:
            boxes.append(fp_box(f"spring{i}", x - 0.2, x + 0.2, -3.0, 1.0, 0.3, 0.45, GOLD))
    for i, (x, y, w, l) in enumerate(
        [(-7.75, -4.3, 1.2, 1.5), (6.85, -4.3, 1.6, 1.5),
         (-7.75, 5.3, 1.2, 2.2), (7.75, 5.3, 1.2, 2.2)], start=1):
        boxes.append(fp_box(f"tab{i}", x - w * 0.35, x + w * 0.35, y - l * 0.35, y + l * 0.35, 0.0, 0.15, TIN))
    for i, x in enumerate((-4.95, 3.05), start=1):
        boxes.append(fp_box(f"post{i}", x - 0.35, x + 0.35, 5.35, 6.05, -0.8, 0.0, BLACK))
    return boxes


def usb_c_hro_type_c_31_m_12() -> list[Box]:
    """HRO TYPE-C-31-M-12 top-mount USB-C receptacle, about 3.26 mm tall.

    Outline from the footprint's F.Fab layer (X +/-4.47, Y -3.65..3.65).
    The plug opening faces +Y in footprint coordinates; SMD tails are at -Y.
    """
    xw, yr, yf, h, t = 4.47, -3.65, 3.65, 3.26, 0.2
    boxes = [
        fp_box("shell_bottom", -xw, xw, yr, yf, 0.0, t, METAL),
        fp_box("shell_top", -xw, xw, yr, yf, h - t, h, METAL),
        fp_box("shell_left", -xw, -xw + t, yr, yf, t, h - t, METAL),
        fp_box("shell_right", xw - t, xw, yr, yf, t, h - t, METAL),
        fp_box("shell_rear", -xw + t, xw - t, yr, yr + t, t, h - t, METAL),
        fp_box("insulator", -xw + t, xw - t, yr + t, 1.6, t, h - t, BLACK),
        fp_box("tongue", -3.3, 3.3, 1.6, 3.2, 1.43, 1.83, BLACK),
    ]
    for x in (-3.25, -2.45, -1.75, -1.25, -0.75, -0.25, 0.25, 0.75, 1.25, 1.75, 2.45, 3.25):
        w = 0.5 if abs(x) in (3.25, 2.45) else 0.25
        boxes.append(fp_box(f"tail{x:+.2f}", x - w / 2, x + w / 2, -4.6, yr, 0.0, 0.1, GOLD))
    for x in (-3.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0):
        boxes.append(fp_box(f"contact{x:+.0f}", x - 0.12, x + 0.12, 1.8, 3.1, 1.83, 1.86, GOLD))
    for i, (x, y, l) in enumerate([(-4.32, -3.13, 1.6), (-4.32, 1.05, 1.1),
                                   (4.32, -3.13, 1.6), (4.32, 1.05, 1.1)], start=1):
        boxes.append(fp_box(f"leg{i}", x - 0.3, x + 0.3, y - l / 2, y + l / 2, -1.0, 0.0, METAL))
    return boxes


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    StepWriter("microSD_SHOUHAN_TF-PUSH").write(
        os.path.join(here, "microSD_SHOUHAN_TF-PUSH.step"), microsd_shouhan_tf_push())
    StepWriter("USB_C_Receptacle_HRO_TYPE-C-31-M-12").write(
        os.path.join(here, "USB_C_Receptacle_HRO_TYPE-C-31-M-12.step"), usb_c_hro_type_c_31_m_12())
    StepWriter("SW_SPST_USAKRO_UK-B0240G25-SP25Y").write(
        os.path.join(here, "SW_SPST_USAKRO_UK-B0240G25-SP25Y.step"), tact_switch())


if __name__ == "__main__":
    main()
