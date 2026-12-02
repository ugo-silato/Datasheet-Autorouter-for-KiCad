"""Draws the pictures of the Help tab (language-free: only layer and net names)."""
from PIL import Image, ImageDraw, ImageFont
F = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FB = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
font = lambda n, b=False: ImageFont.truetype(FB if b else F, n)
BG, BOARD = (255, 255, 255), (0, 40, 70)
RED, BLUE, GREEN, ORANGE, GOLD, GREY, YEL = (200, 52, 52), (77, 127, 196), (90, 170, 90), (206, 125, 44), (200, 170, 60), (150, 150, 150), (240, 210, 40)
S = 2                                   # drawn at double size, reduced at the end

def canvas(w, h):
    im = Image.new("RGB", (w * S, h * S), BG)
    return im, ImageDraw.Draw(im)

def save(im, name):
    im.resize((im.width // S, im.height // S), Image.LANCZOS).save(name)

def T(d, xy, txt, size=13, col=(30, 30, 30), bold=False, anchor="la"):
    d.text((xy[0] * S, xy[1] * S), txt, fill=col, font=font(size * S, bold), anchor=anchor)

def R(d, box, col, outline=None):
    d.rectangle([v * S for v in box], fill=col, outline=outline, width=S)

def L(d, pts, col, w):
    d.line([(x * S, y * S) for x, y in pts], fill=col, width=int(w * S), joint="curve")

def C(d, xy, r, col):
    x, y = xy
    d.ellipse([(x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S], fill=col)

# 1. stack-up with the purpose of each layer
im, d = canvas(620, 250)
rows = [("F.Cu", "signal  (+ components on top)", RED), ("In1.Cu", "ground  (GND plane, no tracks)", GREEN),
        ("In2.Cu", "crossings  (GND plane + short crossings)", ORANGE), ("B.Cu", "power  (supplies / +5V zone, + components)", BLUE)]
for i, (n, u, c) in enumerate(rows):
    y = 30 + i * 52
    R(d, (20, y, 300, y + 14), c)
    if i < 3:
        R(d, (20, y + 14, 300, y + 52), (225, 215, 180))
    T(d, (315, y - 2), n, 14, c, True)
    T(d, (315, y + 16), u, 12)
R(d, (60, 16, 110, 30), (60, 60, 60)); T(d, (85, 4), "IC", 10, (60, 60, 60), anchor="ma")
R(d, (200, 186 + 14, 240, 186 + 28), (60, 60, 60)); T(d, (220, 230), "C (bottom side)", 10, (60, 60, 60), anchor="ma")
R(d, (150, 30, 158, 200), GOLD); T(d, (154, 236), "via", 10, (120, 100, 30), anchor="ma")
save(im, "stackup.png")

# 2. supply / ground pin -> capacitor -> via -> plane
im, d = canvas(620, 210)
R(d, (40, 40, 170, 170), (70, 70, 70)); T(d, (105, 100), "IC", 16, (255, 255, 255), True, "mm")
for k in range(4):
    R(d, (170, 55 + k * 30, 200, 67 + k * 30), RED)
T(d, (205, 52), "+VS", 11, RED)
L(d, [(200, 61), (300, 61)], RED, 4)
R(d, (300, 48, 330, 74), RED); R(d, (360, 48, 390, 74), RED); R(d, (330, 52, 360, 70), (180, 180, 180))
T(d, (345, 30), "C (decoupling)", 11, anchor="ma")
L(d, [(315, 74), (315, 110)], RED, 4); C(d, (315, 116), 8, GOLD); C(d, (315, 116), 3.5, BG)
T(d, (328, 110), "via -> +5V zone (B.Cu)", 11, (120, 100, 30))
L(d, [(390, 61), (440, 61), (450, 70)], GREEN, 4); C(d, (456, 76), 8, GOLD); C(d, (456, 76), 3.5, BG)
T(d, (470, 70), "via -> GND plane (In1.Cu)", 11, (40, 120, 40))
T(d, (40, 190), "pin -> capacitor -> via: the current loop stays small; the via is at the capacitor, not at the pin", 11)
save(im, "drop.png")

# 3. zone cut in two pieces, joined by a track
im, d = canvas(620, 200)
R(d, (20, 20, 300, 170), (170, 200, 235)); R(d, (150, 20, 166, 170), BG)
L(d, [(158, 20), (158, 170)], RED, 5); T(d, (160, 182), "track of another net", 11, RED, anchor="ma")
T(d, (85, 95), "piece 1", 13, (30, 60, 110), anchor="mm"); T(d, (233, 95), "piece 2", 13, (30, 60, 110), anchor="mm")
R(d, (340, 20, 600, 170), (170, 200, 235)); R(d, (465, 20, 481, 170), BG)
L(d, [(473, 20), (473, 170)], RED, 5)
L(d, [(420, 130), (530, 130)], BLUE, 5); C(d, (420, 130), 7, GOLD); C(d, (530, 130), 7, GOLD)
T(d, (470, 182), "joined again with a track on another layer", 11, BLUE, anchor="ma")
save(im, "zone_cut.png")

# 4. differential pair
im, d = canvas(620, 170)
R(d, (20, 50, 80, 120), (70, 70, 70)); T(d, (50, 40), "USB", 11, anchor="ma")
for k, (y, c) in enumerate(((70, RED), (95, BLUE))):
    R(d, (80, y - 5, 100, y + 5), c)
L(d, [(100, 70), (110, 70), (118, 78), (462, 78), (470, 70), (480, 70)], RED, 4)
L(d, [(100, 95), (110, 95), (118, 87), (462, 87), (470, 95), (480, 95)], BLUE, 4)
R(d, (480, 63, 510, 77), RED); R(d, (480, 88, 510, 102), BLUE); T(d, (495, 50), "R", 11, anchor="ma")
T(d, (290, 60), "D+", 11, RED, anchor="ma"); T(d, (290, 98), "D-", 11, BLUE, anchor="ma")
T(d, (290, 125), "coupled: same layer, constant gap (DP Width / DP Gap of the net class)", 11, anchor="ma")
T(d, (120, 140), "short legs", 10, GREY, anchor="ma"); T(d, (460, 140), "short legs", 10, GREY, anchor="ma")
save(im, "pair.png")

# 5. critical nets that must cross
im, d = canvas(620, 230)
R(d, (450, 50, 560, 160), (70, 70, 70)); T(d, (505, 105), "IC", 16, (255, 255, 255), True, "mm")
R(d, (430, 80, 450, 90), RED); R(d, (430, 120, 450, 130), RED); T(d, (425, 70), "-IN (3)", 10, anchor="ra"); T(d, (425, 133), "+IN (4)", 10, anchor="ra")
R(d, (40, 30, 70, 50), RED); T(d, (55, 18), "R9", 10, anchor="ma")
R(d, (40, 160, 70, 180), RED); T(d, (55, 186), "C28", 10, anchor="ma")
L(d, [(70, 170), (200, 170), (285, 85), (430, 85)], YEL, 4)
L(d, [(70, 40), (190, 40)], YEL, 4); C(d, (196, 40), 7, GOLD)
L(d, [(196, 40), (196, 60), (261, 125), (300, 125)], (120, 160, 220), 4); C(d, (304, 125), 7, GOLD)
L(d, [(304, 125), (430, 125)], YEL, 4)
T(d, (215, 30), "short hop on the other layer (2 vias)", 11, (60, 100, 170))
T(d, (40, 205), "critical nets: routed first, as short as possible; a via is cheaper than a detour", 11)
save(im, "critical.png")

# 6. keep-out for the autorouter only
im, d = canvas(620, 190)
R(d, (20, 20, 600, 170), (230, 236, 244), outline=(120, 120, 120))
d.rectangle([200 * S, 50 * S, 420 * S, 140 * S], outline=(180, 40, 160), width=2 * S)
for x in range(200, 420, 14):
    L(d, [(x, 50), (min(x + 30, 420), 80)], (220, 160, 215), 1)
T(d, (310, 58), "Rule Area  name: noroute_input", 12, (150, 30, 140), True, "ma")
L(d, [(230, 120), (390, 120)], RED, 4); T(d, (310, 126), "your track: stays", 10, RED, anchor="ma")
L(d, [(40, 150), (180, 150), (190, 160), (430, 160), (440, 150), (580, 150)], BLUE, 4)
T(d, (310, 176), "the autorouter goes around it", 10, BLUE, anchor="ma")
save(im, "noroute.png")
print("ok")
