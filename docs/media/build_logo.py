"""Builds the dark logo, mark and loading GIF from the light source logo.

Usage: python build_logo.py <source image> <out dir> [gif size px]
"""
import sys
import numpy as np
from PIL import Image
from scipy import ndimage as nd

src, out = sys.argv[1], sys.argv[2]
a = np.asarray(Image.open(src).convert("RGB")).astype(float)
a = a[213:733, 252:772]  # square crop around logo
Y, S = a.mean(2), a.max(2) - a.min(2)

BG = np.array([14, 17, 22.0])       # #0E1116
LIGHT = np.array([227, 232, 238.0])  # #E3E8EE
GOLD = np.array([251, 206, 46.0])

w = np.clip((S - 25) / 60, 0, 1)[..., None]           # yellow-ness
ink = np.clip((235 - Y) / (235 - 50), 0, 1)[..., None]  # 0 = paper, 1 = darkest outline

# Solid dark version: invert lightness, keep the gold eye.
solid = w * a + (1 - w) * (BG + ink * (LIGHT - BG))
Image.fromarray(solid.clip(0, 255).astype(np.uint8)).save(f"{out}/logo-dark-bg.png")
# Small app-icon tile (tight crop) for favicons and brand marks.
Image.fromarray(solid[30:470, 40:480].clip(0, 255).astype(np.uint8)).resize((128, 128), Image.LANCZOS).save(
    f"{out}/mark.png", optimize=True)

# Transparent version for dark surfaces.
alpha = w + (1 - w) * ink
rgb = (w * a + (1 - w) * ink * LIGHT) / np.maximum(alpha, 1e-6)
rgba = np.dstack([rgb, alpha[..., 0] * 255]).clip(0, 255).astype(np.uint8)
Image.fromarray(rgba, "RGBA").save(f"{out}/logo-dark.png")

# Loader: three heads' eyes light up in turn, then the central eye pulses.
lab, _ = nd.label((Y > 190) & (S < 40))
def soft(*pts):
    m = np.isin(lab, [lab[y, x] for y, x in pts]).astype(float)
    return nd.gaussian_filter(nd.binary_dilation(m, iterations=1).astype(float), 1.2)[..., None]
left = soft((369 - 213, 372 - 252))
center = soft((356 - 213, 480 - 252), (357 - 213, 542 - 252))
right = soft((369 - 213, 652 - 252))
yy, xx = np.mgrid[: a.shape[0], : a.shape[1]]
halo = np.exp(-(((xx - (512 - 252)) / 75.0) ** 2 + ((yy - (528 - 213)) / 55.0) ** 2))[..., None]

def bump(t, c, width=0.18):  # smooth 0..1..0 pulse centred at c, wraps around
    d = min(abs(t - c), 1 - abs(t - c))
    return max(0.0, np.cos(np.pi * d / (2 * width))) ** 2 if d < width else 0.0

N, SIZE = 48, int(sys.argv[3]) if len(sys.argv) > 3 else 320
frames = []
for i in range(N):
    t = i / N
    f = solid.copy()
    # heads stay lit from their turn until the eye pulse, then all fade together
    for mask, start in ((left, 0.05), (center, 0.2), (right, 0.35)):
        k = np.clip((t - start) / 0.08, 0, 1) * np.clip((0.85 - t) / 0.1, 0, 1)
        f = f + k * mask * (GOLD - f)
    g = bump(t, 0.6, 0.22)
    f = f + 0.35 * g * halo * (1 - ink) * (GOLD - f) * (1 - w)  # glow on the dark paper only
    f = f * (1 + 0.15 * g * w)  # eye brightens
    frames.append(Image.fromarray(f.clip(0, 255).astype(np.uint8)).resize((SIZE, SIZE), Image.LANCZOS))

frames[0].save(f"{out}/logo-loading.gif", save_all=True, append_images=frames[1:],
               duration=45, loop=0, disposal=1)
