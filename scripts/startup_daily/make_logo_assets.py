"""
Builds transparent versions of the Startup Daily logo from assets/logo.png (art on a grey backdrop).
  logo_transparent.png : the whole logo, backdrop removed
  logo_mark.png        : just the SD mark, trimmed, for the small badge on the footage
Run once: python scripts/startup_daily/make_logo_assets.py
"""
from pathlib import Path

import numpy as np
from PIL import Image

ASSETS = Path(__file__).parent / "assets"
BACKDROP = 45.0  # typical grey of the backdrop, removed from semi-transparent edge pixels


def cut_out(rgb: np.ndarray) -> np.ndarray:
    """RGBA where the neutral grey backdrop (and its drop shadows) becomes transparent."""
    rgb = rgb.astype(float)
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1), 0)
    coloured = np.clip((sat - 0.15) / 0.25, 0, 1) * np.clip((mx - 60) / 40, 0, 1)  # orange art
    white = np.clip((mx - 110) / 60, 0, 1)                                         # white lettering
    alpha = np.maximum(coloured, white)
    # Un-mix the grey backdrop from soft edges so they don't leave a dark fringe
    a = np.maximum(alpha, 1e-3)[..., None]
    colour = np.clip((rgb - (1 - a) * BACKDROP) / a, 0, 255)
    return np.dstack([colour, alpha * 255]).astype(np.uint8)


def trim(img: Image.Image, pad: int = 6) -> Image.Image:
    alpha = np.array(img)[..., 3]
    ys, xs = np.nonzero(alpha > 8)
    return img.crop((max(0, xs.min() - pad), max(0, ys.min() - pad), xs.max() + pad + 1, ys.max() + pad + 1))


if __name__ == "__main__":
    # The source image has a thin light line along its edges; drop an 8px border
    src = np.array(Image.open(ASSETS / "logo.png").convert("RGB"))[8:-8, 8:-8]
    full = Image.fromarray(cut_out(src))
    trim(full).save(ASSETS / "logo_transparent.png")
    # The SD mark sits above the lettering (which starts around 68% of the height)
    mark_rows = int(src.shape[0] * 0.66)
    trim(Image.fromarray(cut_out(src[:mark_rows]))).save(ASSETS / "logo_mark.png")
    print("wrote logo_transparent.png and logo_mark.png")
