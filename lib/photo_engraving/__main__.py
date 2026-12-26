"""python -m lib.photo_engraving photo.jpg engraving.svg"""
import argparse
from pathlib import Path
import re

from .engrave import PAGES, Settings, engrave, page_size, read_tone


def ink(text):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a #RRGGBB color")
    return text


def main():
    d = Settings()
    ap = argparse.ArgumentParser(
        prog="python -m lib.photo_engraving",
        description="Engrave a photograph as pen strokes that follow its forms.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("photo", type=Path)
    ap.add_argument("output", type=Path, help="SVG to write; NAME-proof.png goes beside it")
    ap.add_argument("--page", default="a4",
                    help=f"{', '.join(PAGES)}, turned to suit the photograph unless -portrait "
                         "or -landscape is added, or WIDTHxHEIGHT in mm")
    ap.add_argument("--margin", type=float, default=d.margin, help="mm")
    ap.add_argument("--pen", type=float, default=d.pen, help="line width of the real pen, mm")
    ap.add_argument("--follow", type=float, default=d.follow,
                    help="0 straight hatching, 1 strokes follow the forms wherever they can")
    ap.add_argument("--grain", type=float, default=d.grain,
                    help="size in mm of the forms the strokes follow: small is lively, large calm")
    ap.add_argument("--angle", type=float, default=d.angle,
                    help="hatching direction in degrees where the photograph has none")
    ap.add_argument("--layers", type=int, choices=(1, 2, 3), default=d.layers,
                    help="sets of crossing lines")
    ap.add_argument("--darkness", type=float, default=d.darkness, help="above 1 uses more ink")
    ap.add_argument("--contrast", type=float, default=d.contrast, help="local contrast, 0 to 1")
    ap.add_argument("--outline", type=float, default=d.outline, help="0 none, 1 many")
    ap.add_argument("--inks", type=ink, nargs="+", default=list(d.inks), metavar="#RRGGBB",
                    help="one ink, or one for each set of lines")
    ap.add_argument("--seed", type=int, default=d.seed)
    ap.add_argument("--proof-pixels", type=int, default=1800, help="proof width")
    a = ap.parse_args()
    if a.output.suffix.lower() != ".svg":
        ap.error("the output must end in .svg")
    proof = a.output.with_name(a.output.stem + "-proof.png")
    if proof.resolve() == a.photo.resolve():
        ap.error(f"the proof would overwrite the photograph {a.photo}")
    try:
        tone = read_tone(a.photo)
        page = page_size(a.page)
        if a.page.lower() in PAGES and tone.shape[1] > tone.shape[0]:
            page = page[::-1]
        result = engrave(tone, Settings(
            page=page, margin=a.margin, pen=a.pen, angle=a.angle, follow=a.follow, grain=a.grain,
            layers=a.layers, darkness=a.darkness, contrast=a.contrast, outline=a.outline,
            seed=a.seed, inks=tuple(a.inks)))
    except (OSError, ValueError) as e:
        ap.error(str(e))
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(result.svg(a.photo.stem), encoding="utf-8")
    result.proof(a.proof_pixels).save(proof)
    down, up = result.lengths()
    count = sum(len(strokes) for _, _, strokes in result.layers)
    print(f"{a.output}: {page[0]:g} x {page[1]:g} mm, {count} strokes, "
          f"{down:.1f} m drawn, {up:.1f} m travelled between them")
    print(f"{proof}: proof")


if __name__ == "__main__":
    main()
