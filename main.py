#!/usr/bin/env python3
"""One Image: The Fridge at 3 A.M.

Draws (pure Python stdlib, no network, no external assets) a single PNG:
the inside of a fridge at 3 a.m., where the food is living its secret
night life.

The joke, readable at thumbnail size with no words at all:
  * centre: the leftovers are holding a meeting around a plate-table,
    one of them standing on a crate, presenting at a whiteboard whose
    chart is literally a pie (one slice pulled out);
  * left: the milk carton stands guard with a toothpick spear and a
    bottle-cap helmet;
  * below: the cake has a slice missing, and the missing slice is hiding
    behind the jam jar, peeking out.

The clock on the wall reads 3:00 and the fridge bulb glows against the
dark kitchen. The program writes exactly one file, /output/entry.png
(or $MAKEFUN_OUTPUT_DIR/entry.png), a whole PNG of at most 1 MiB and
1024x1024 pixels. It is fully deterministic: same bytes every run.
"""

import binascii
import math
import os
import struct
import zlib

# ---------------------------------------------------------------- canvas

W = 1024          # output width/height in pixels
SS = 2            # supersampling factor (draw at 2048, downsample to 1024)
SW = W * SS       # working width


def rgb(hexstr):
    """'#rrggbb' -> (r, g, b)."""
    h = hexstr.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def lerp(c1, c2, t):
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))


class Canvas:
    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.buf = bytearray(w * h * 3)

    def _off(self, x, y):
        return (y * self.w + x) * 3

    def px(self, x, y, c):
        if 0 <= x < self.w and 0 <= y < self.h:
            o = self._off(x, y)
            self.buf[o:o + 3] = bytes(c)

    def hline(self, x0, x1, y, c):
        """Fill one horizontal run (coords already in working pixels)."""
        if y < 0 or y >= self.h:
            return
        x0 = max(0, x0)
        x1 = min(self.w - 1, x1)
        if x1 < x0:
            return
        o = self._off(x0, y)
        n = x1 - x0 + 1
        self.buf[o:o + n * 3] = bytes(c) * n

    def fill_rect(self, x0, y0, x1, y1, c):
        for y in range(max(0, y0), min(self.h, y1 + 1)):
            self.hline(x0, x1, y, c)

    def fill_ellipse(self, cx, cy, rx, ry, c):
        rx = abs(rx)
        ry = abs(ry)
        if rx == 0 or ry == 0:
            return
        for y in range(max(0, cy - ry), min(self.h, cy + ry + 1)):
            dy = (y - cy) / ry
            dx = rx * math.sqrt(max(0.0, 1.0 - dy * dy))
            self.hline(int(cx - dx), int(cx + dx), y, c)

    def fill_circle(self, cx, cy, r, c):
        self.fill_ellipse(cx, cy, r, r, c)

    def ring(self, cx, cy, r_outer, r_inner, c):
        """Filled ring (circle outline of thickness r_outer - r_inner)."""
        for y in range(max(0, cy - r_outer), min(self.h, cy + r_outer + 1)):
            dy = y - cy
            o2 = r_outer * r_outer - dy * dy
            i2 = r_inner * r_inner - dy * dy
            if o2 < 0:
                continue
            xo = int(math.sqrt(o2))
            if i2 <= 0:
                self.hline(cx - xo, cx + xo, y, c)
            else:
                xi = int(math.sqrt(i2))
                self.hline(cx - xo, cx - xi - 1, y, c)
                self.hline(cx + xi + 1, cx + xo, y, c)

    def poly(self, pts, c):
        """Scanline-filled polygon, pts = [(x, y), ...] in working pixels."""
        if len(pts) < 3:
            return
        ys = [p[1] for p in pts]
        for y in range(max(0, min(ys)), min(self.h, max(ys) + 1)):
            xs = []
            n = len(pts)
            for i in range(n):
                x0, y0 = pts[i]
                x1, y1 = pts[(i + 1) % n]
                if (y0 <= y < y1) or (y1 <= y < y0):
                    t = (y - y0) / (y1 - y0)
                    xs.append(int(x0 + t * (x1 - x0)))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                self.hline(xs[i], xs[i + 1], y, c)

    def disc(self, cx, cy, r, c):
        self.fill_circle(cx, cy, r, c)

    def line(self, x0, y0, x1, y1, w, c):
        """Thick line drawn as a chain of discs."""
        dx = x1 - x0
        dy = y1 - y0
        dist = math.hypot(dx, dy)
        steps = max(1, int(dist / max(1, w // 2)))
        r = w // 2
        for i in range(steps + 1):
            t = i / steps
            self.disc(int(x0 + dx * t), int(y0 + dy * t), r, c)

    def arc(self, cx, cy, r, a0, a1, w, c):
        """Arc (angles in radians) drawn as a chain of discs."""
        steps = max(4, int(abs(a1 - a0) * r / max(1, w // 2)))
        for i in range(steps + 1):
            a = a0 + (a1 - a0) * i / steps
            self.disc(int(cx + r * math.cos(a)), int(cy + r * math.sin(a)),
                      w // 2, c)

    def rrect(self, x0, y0, x1, y1, rad, c):
        """Filled rounded rectangle."""
        self.fill_rect(x0 + rad, y0, x1 - rad, y1, c)
        self.fill_rect(x0, y0 + rad, x1, y1 - rad, c)
        for cx, cy in ((x0 + rad, y0 + rad), (x1 - rad, y0 + rad),
                       (x0 + rad, y1 - rad), (x1 - rad, y1 - rad)):
            self.fill_circle(cx, cy, rad, c)


# Coordinates in the helpers below are in 1024-space; S scales to working px.
def S(v):
    return int(round(v * SS))


def apply_glow(cv, cx, cy, radius, warm, strength):
    """Blend a warm radial glow over the canvas, alpha fading to zero at
    the edge so no boundary shows. `strength` is 0..255 at the centre.
    Only the chord inside the radius is visited, and a 256-entry table
    gives the falloff from the squared distance (quadratic falloff)."""
    table = []
    for i in range(257):
        t = 1.0 - i / 256.0
        table.append(int(strength * t * t))
    r2 = radius * radius
    wr, wg, wb = warm
    buf = cv.buf
    w = cv.w
    y0 = max(0, cy - radius)
    y1 = min(cv.h - 1, cy + radius)
    for y in range(y0, y1 + 1):
        dy = y - cy
        rem = r2 - dy * dy
        if rem <= 0:
            continue
        dx = int(math.sqrt(rem))
        x0 = max(0, cx - dx)
        x1 = min(w - 1, cx + dx)
        for x in range(x0, x1 + 1):
            ddx = x - cx
            a = table[min(256, (ddx * ddx + dy * dy) * 256 // r2)]
            if a == 0:
                continue
            o = (y * w + x) * 3
            buf[o] += (wr - buf[o]) * a // 256
            buf[o + 1] += (wg - buf[o + 1]) * a // 256
            buf[o + 2] += (wb - buf[o + 2]) * a // 256


# ---------------------------------------------------------------- palette
INK = rgb("#20242e")        # dark outlines / faces
WALL_TOP = rgb("#cfe2ec")
WALL_BOT = rgb("#9dc0d2")
WALL_SIDE = rgb("#a9c7d7")
SHELF = rgb("#6f9ab2")
SHELF_TOP = rgb("#d5e7f0")
FLOOR = rgb("#8fb2c4")
GLOW_EDGE = rgb("#d8e6ee")
GLOW_CORE = rgb("#fff6cf")
BULB = rgb("#fffbe8")
BULB_RIM = rgb("#e8d48a")
FRAME = rgb("#070b16")
CLOCK_FACE = rgb("#f7f5ee")
BOARD = rgb("#fbfaf6")
BOARD_FRAME = rgb("#8a7f6a")
TABLE_TOP = rgb("#efe6d2")
TABLE_SIDE = rgb("#b9a888")
CRATE = rgb("#a9805a")
MILK = rgb("#f5f5f0")
MILK_CAP = rgb("#d62828")
CAKE_BODY = rgb("#6b4226")
CAKE_DARK = rgb("#3d2716")
FROST = rgb("#f7e8c9")
FROST_PINK = rgb("#f2b8c6")
JAM = rgb("#b03a2e")
JAM_LID = rgb("#e8c33c")
PICKLE = rgb("#7a9a3d")
GLASS = rgb("#d7e8c8")


# ---------------------------------------------------------------- drawing

def draw_background(cv):
    # Kitchen at night around the fridge.
    cv.fill_rect(0, 0, SW - 1, SW - 1, FRAME)
    # Fridge cavity.
    x0, y0, x1, y1 = S(64), S(48), S(960), S(976)
    for y in range(y0, y1 + 1):
        t = (y - y0) / (y1 - y0)
        cv.hline(x0, x1, y, lerp(WALL_TOP, WALL_BOT, t))
    # Side walls a touch darker, floor a touch darker still.
    cv.fill_rect(x0, y0, S(118), y1, WALL_SIDE)
    cv.fill_rect(S(906), y0, x1, y1, WALL_SIDE)
    cv.fill_rect(x0, S(880), x1, y1, FLOOR)
    # Warm bulb glow: a true radial falloff blended per pixel over the
    # wall, so it has no visible band or edge. Drawn before any object.
    apply_glow(cv, S(512), S(96), S(460), GLOW_CORE, 150)
    # Condensation dots on the back wall (fixed positions, deterministic).
    dots = [(180, 380, 4), (240, 250, 3), (330, 420, 4), (700, 260, 3),
            (860, 380, 4), (620, 210, 3), (150, 640, 3), (880, 640, 3),
            (420, 250, 3), (760, 180, 4), (290, 760, 3), (660, 770, 3)]
    for dx, dy, dr in dots:
        cv.fill_circle(S(dx), S(dy), S(dr), rgb("#e8f2f7"))


def draw_bulb(cv):
    cx, cy = S(512), S(100)
    cv.fill_rect(S(500), S(48), S(524), S(78), rgb("#3a3f4a"))  # socket
    cv.fill_circle(cx, cy, S(26), BULB_RIM)
    cv.fill_circle(cx, cy, S(21), BULB)
    cv.fill_circle(S(505), S(92), S(6), rgb("#ffffff"))  # highlight


def draw_clock(cv):
    cx, cy, r = S(168), S(168), S(50)
    cv.fill_circle(cx, cy, r, INK)
    cv.fill_circle(cx, cy, S(44), CLOCK_FACE)
    # Hands: 12 and 3 -> 3:00. No digits: the hands alone say the hour.
    cv.line(cx, cy, cx, cy - S(30), S(6), INK)
    cv.line(cx, cy, cx + S(30), cy, S(6), INK)
    cv.fill_circle(cx, cy, S(5), INK)


def draw_top_shelf(cv):
    # Shelf band with a highlight on its top edge.
    cv.fill_rect(S(64), S(300), S(960), S(316), SHELF)
    cv.fill_rect(S(64), S(300), S(960), S(303), SHELF_TOP)
    # Pickle jar (dressing, upper right).
    jx0, jy0, jx1, jy1 = S(700), S(212), S(800), S(300)
    cv.rrect(jx0, jy0, jx1, jy1, S(10), GLASS)
    cv.fill_rect(jx0, jy0, jx1, S(232), rgb("#8a9a5b"))  # lid
    for px, py in ((725, 262), (758, 272), (738, 288)):
        cv.fill_circle(S(px), S(py), S(13), PICKLE)
        cv.fill_circle(S(px - 3), S(py - 3), S(4), rgb("#a8bd6a"))
    # Small jam jar (dressing, upper left).
    kx0, ky0, kx1, ky1 = S(240), S(232), S(310), S(300)
    cv.rrect(kx0, ky0, kx1, ky1, S(8), GLASS)
    cv.fill_rect(kx0, ky0, kx1, S(248), JAM_LID)
    cv.fill_rect(S(252), S(256), S(298), S(292), JAM)


def draw_face(cv, cx, cy, eye_dx, eye_r, mouth_w, mouth_h, talking=False):
    cv.fill_circle(cx - eye_dx, cy, eye_r, INK)
    cv.fill_circle(cx + eye_dx, cy, eye_r, INK)
    if talking:
        cv.fill_ellipse(cx, cy + S(16), S(7), S(9), INK)
    else:
        cv.arc(cx, cy + S(6), mouth_w, 0.25 * math.pi, 0.75 * math.pi,
               S(4), INK)


def draw_tub(cv, cx, base_y, w, h, body, lid, talking=False):
    """A leftover tub (rounded body + lid + face), base_y = its bottom."""
    x0 = cx - w // 2
    x1 = cx + w // 2
    y1 = base_y
    y0 = base_y - h
    cv.rrect(x0, y0 + S(18), x1, y1, S(12), body)
    cv.rrect(x0 - S(4), y0, x1 + S(4), y0 + S(26), S(9), lid)
    cv.fill_rect(x0 - S(4), y0 + S(18), x1 + S(4), y0 + S(26), lid)
    draw_face(cv, cx, y0 + S(58), S(20), S(6), S(11), S(5), talking)
    # Soft shadow under the tub.
    cv.fill_ellipse(cx, y1 + S(4), w // 2, S(6), rgb("#5d8296"))


def draw_meeting(cv):
    # Main shelf.
    cv.fill_rect(S(64), S(700), S(960), S(730), SHELF)
    cv.fill_rect(S(64), S(700), S(960), S(703), SHELF_TOP)
    # Plate-table: an ellipse, top face over a darker rim.
    cv.fill_ellipse(S(480), S(706), S(300), S(44), TABLE_SIDE)
    cv.fill_ellipse(S(480), S(698), S(300), S(44), TABLE_TOP)
    cv.fill_rect(S(468), S(730), S(492), S(760), TABLE_SIDE)  # pedestal
    # Four seated tubs around the table, facing the viewer.
    tubs = [
        (250, rgb("#e4572e"), rgb("#f6c9b8")),
        (360, rgb("#43a047"), rgb("#c4e3c6")),
        (470, rgb("#f2992e"), rgb("#fbd9a0")),
        (575, rgb("#7b5ea7"), rgb("#d5c8e8")),
    ]
    for tx, body, lid in tubs:
        draw_tub(cv, S(tx), S(694), S(104), S(112), body, lid)
    # Presenter: standing on a crate at the right end, talking, arm
    # pointing at the whiteboard.
    cv.fill_rect(S(616), S(650), S(676), S(700), CRATE)
    cv.fill_rect(S(616), S(650), S(676), S(656), rgb("#c49a6c"))
    draw_tub(cv, S(646), S(650), S(100), S(108),
             rgb("#2a9d8f"), rgb("#bfe8e2"), talking=True)
    cv.line(S(690), S(580), S(742), S(548), S(8), rgb("#2a9d8f"))
    cv.fill_circle(S(744), S(547), S(6), rgb("#2a9d8f"))
    # Whiteboard on an easel, right side: the chart is literally a pie.
    bx0, by0, bx1, by1 = S(762), S(430), S(920), S(620)
    cv.line(S(782), by1, S(770), S(700), S(8), BOARD_FRAME)
    cv.line(S(900), by1, S(912), S(700), S(8), BOARD_FRAME)
    cv.fill_rect(bx0, by0, bx1, by1, BOARD_FRAME)
    cv.fill_rect(bx0 + S(6), by0 + S(6), bx1 - S(6), by1 - S(6), BOARD)
    pcx, pcy, pr = S(841), S(525), S(62)
    wedges = [
        (0.0, 1.26, rgb("#e4572e")),
        (1.26, 2.51, rgb("#43a047")),
        (2.51, 3.77, rgb("#f2992e")),
        (3.77, 5.03, rgb("#2a9d8f")),
        (5.03, 2 * math.pi, rgb("#7b5ea7")),
    ]
    for a0, a1, col in wedges:
        pts = [(pcx, pcy)]
        n = 24
        for i in range(n + 1):
            a = a0 + (a1 - a0) * i / n
            pts.append((int(pcx + pr * math.cos(a)),
                        int(pcy + pr * math.sin(a))))
        cv.poly(pts, col)
    # One slice pulled out of the pie, along its bisector.
    a0, a1 = 0.0, 1.26
    ox, oy = int(S(14) * math.cos(0.63)), int(S(14) * math.sin(0.63))
    pts = [(pcx + ox, pcy + oy)]
    for i in range(25):
        a = a0 + (a1 - a0) * i / 24
        pts.append((int(pcx + ox + pr * math.cos(a)),
                    int(pcy + oy + pr * math.sin(a))))
    cv.poly(pts, rgb("#e4572e"))
    cv.ring(pcx, pcy, pr + S(3), pr, INK)


def draw_milk_guard(cv):
    # Tall carton standing guard at the left end of the main shelf,
    # bottle-cap helmet, toothpick spear, at attention.
    x0, y0, x1, y1 = S(112), S(548), S(196), S(700)
    cv.fill_ellipse(S(154), S(700), S(48), S(8), rgb("#5d8296"))  # shadow
    cv.rrect(x0, y0 + S(26), x1, y1, S(8), MILK)
    # Gable top.
    cv.poly([(x0, y0 + S(30)), (x1, y0 + S(30)), (S(188), y0 + S(8)),
             (S(120), y0 + S(8))], MILK)
    cv.fill_rect(S(132), y0, S(176), y0 + S(12), MILK_CAP)  # cap = helmet
    cv.fill_rect(S(132), y0 + S(12), S(176), y0 + S(16), rgb("#a81f1f"))
    # Label stripe.
    cv.fill_rect(x0, S(600), x1, S(636), rgb("#2f6fb2"))
    cv.fill_rect(x0, S(636), x1, S(642), rgb("#ffffff"))
    # Face: determined eyes, flat mouth.
    cv.fill_circle(S(140), S(580), S(6), INK)
    cv.fill_circle(S(168), S(580), S(6), INK)
    cv.fill_rect(S(146), S(596), S(162), S(600), INK)
    # Little red shield on its chest: it is on duty.
    cv.poly([(S(154), S(648)), (S(140), S(660)), (S(140), S(676)),
             (S(154), S(688)), (S(168), S(676)), (S(168), S(660))],
            rgb("#d62828"))
    cv.fill_circle(S(154), S(666), S(4), rgb("#ffffff"))
    # Toothpick spear in its right hand: thick, dark wood, steel tip.
    cv.line(S(200), S(644), S(200), S(536), S(7), rgb("#8a6a3b"))
    cv.poly([(S(200), S(522)), (S(190), S(542)), (S(210), S(542))],
            rgb("#d7dee2"))
    cv.line(S(194), S(640), S(212), S(630), S(8), MILK)


def draw_cake_and_slice(cv):
    # Lower compartment: the cake, a slice missing, an empty plate.
    ccx = S(300)
    # Plate under the cake, so it sits on something.
    cv.fill_ellipse(ccx, S(960), S(168), S(18), rgb("#f5f5f0"))
    # Cake body with a wide wedge cut out of its front-right, showing
    # the pale layers inside: the slice is gone, and the cake is
    # pretending nothing happened.
    cv.fill_ellipse(ccx, S(906), S(150), S(34), FROST)
    cv.fill_ellipse(ccx, S(912), S(150), S(30), FROST_PINK)
    cv.fill_rect(S(150), S(906), S(450), S(952), CAKE_BODY)
    cv.fill_rect(S(150), S(928), S(450), S(937), FROST)  # cream layer
    cv.fill_ellipse(ccx, S(952), S(150), S(18), CAKE_DARK)
    # The missing wedge: wide, dark interior with two cream lines.
    cv.poly([(ccx, S(906)), (S(442), S(922)), (S(404), S(956))], CAKE_DARK)
    cv.poly([(ccx, S(914)), (S(432), S(926)), (S(414), S(936))], FROST)
    cv.poly([(ccx, S(930)), (S(424), S(938)), (S(410), S(946))], FROST)
    # A cherry on top, untouched.
    cv.fill_circle(S(268), S(888), S(10), rgb("#d62828"))
    cv.fill_circle(S(265), S(885), S(3), rgb("#ff8a8a"))
    # Empty plate with a fork: somebody was here.
    cv.fill_ellipse(S(540), S(948), S(62), S(13), rgb("#f5f5f0"))
    cv.line(S(586), S(918), S(612), S(950), S(5), rgb("#9aa7ad"))
    for fx in (580, 588, 596):
        cv.line(S(fx), S(916), S(fx + 6), S(934), S(3), rgb("#9aa7ad"))
    # The missing slice, hiding behind the jam jar, peeking out.
    # Slice first, jar over its left third; its eyes sit on the slice.
    scx = S(800)
    cv.poly([(scx, S(856)), (S(946), S(902)), (S(946), S(950)),
             (scx, S(950))], CAKE_BODY)
    cv.poly([(scx, S(856)), (S(946), S(902)), (S(946), S(920)),
             (scx, S(880))], FROST)
    cv.poly([(scx, S(880)), (S(946), S(920)), (S(946), S(934)),
             (scx, S(896))], FROST_PINK)
    cv.fill_circle(S(884), S(868), S(6), INK)
    cv.fill_circle(S(908), S(868), S(6), INK)
    # Jam jar in front of it.
    jx0, jy0, jx1, jy1 = S(730), S(842), S(836), S(962)
    cv.rrect(jx0, jy0, jx1, jy1, S(10), GLASS)
    cv.fill_rect(jx0, jy0, jx1, S(866), JAM_LID)
    cv.fill_rect(S(742), S(876), S(824), S(950), JAM)
    cv.fill_circle(S(760), S(896), S(8), rgb("#d4695e"))


# ---------------------------------------------------------------- png

def write_png(path, cv1024):
    """Encode a 1024x1024 RGB canvas as a PNG (filter 0 per row)."""
    w = h = W
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw += cv1024.buf[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        out = struct.pack(">I", len(data)) + tag + data
        out += struct.pack(">I", binascii.crc32(tag + data) & 0xFFFFFFFF)
        return out

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


def downsample(cv):
    """Box-average the 2048 working canvas down to 1024."""
    out = Canvas(W, W)
    src = cv.buf
    dst = out.buf
    sw = SW
    for y in range(W):
        r0 = (2 * y) * sw * 3
        r1 = (2 * y + 1) * sw * 3
        for x in range(W):
            o = (2 * x) * 3
            d = (y * W + x) * 3
            for k in range(3):
                dst[d + k] = (src[r0 + o + k] + src[r0 + o + 3 + k] +
                              src[r1 + o + k] + src[r1 + o + 3 + k]) // 4
    return out


def main():
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    # Never chmod / rmtree / rename the output directory itself: the
    # grader runs as uid 65534 on a root-owned mount. Only create it if
    # it is missing, and only chmod files we write.
    os.makedirs(out_dir, exist_ok=True)

    cv = Canvas(SW, SW)
    draw_background(cv)
    draw_bulb(cv)
    draw_clock(cv)
    draw_top_shelf(cv)
    draw_meeting(cv)
    draw_milk_guard(cv)
    draw_cake_and_slice(cv)

    small = downsample(cv)
    path = os.path.join(out_dir, "entry.png")
    size = write_png(path, small)
    print(f"wrote {path}: {W}x{W}, {size} bytes")


if __name__ == "__main__":
    main()
