# Engrave a photograph

Turn your own photograph into a pen drawing: strokes that run along its forms, crossing in the
shadows and leaving bare paper in the lights.

![Two photographs and their engravings: a cup as crossed form lines, straight hatching and two inks; a cat](../../examples/previews/photo-engraving/contact-sheet.jpg)

```sh
python -m pip install -r requirements-process-art.txt
python -m lib.photo_engraving photo.jpg examples/out/photo.svg
```

This writes the SVG in millimetres, with one layer for each set of lines and one for the
outlines, and `photo-proof.png` beside it, drawn at the real pen width. It prints the number of
strokes, the metres of line and the metres travelled with the pen up. An A4 drawing for a
0.3 mm pen takes a few seconds; a very fine pen on a large sheet can take minutes.

| Control | Effect |
| --- | --- |
| `--page a5`, `--page a4-portrait`, `--page 300x200` | Sheet; a named size turns to suit the photograph unless you say which way |
| `--pen .2` | Width of the pen you will use. Spacing is worked out from it, so change this and not the SVG's stroke width |
| `--follow 0` … `1` | Straight hatching, through to strokes that follow the forms wherever they can |
| `--grain 1` … `6` | Size in mm of the forms followed: small is lively, large is calm |
| `--angle 35` | Hatching direction where the photograph suggests none |
| `--layers 1` … `3` | Sets of crossing lines. One set cannot go fully dark |
| `--darkness`, `--contrast`, `--outline` | Total ink, local contrast and how many edges are drawn |
| `--inks "#24465c" "#b0492c"` | One ink for each set of lines; the last one repeats |

From Python, `engrave()` takes a path, a PIL image or a reflectance array (0 black, 1 paper), so
other generators can be drawn this way too:

```python
from lib.photo_engraving import Settings, engrave
drawing = engrave(tone, Settings(page=(177.8, 254), pen=.2, follow=1))
drawing.svg(); drawing.proof(); drawing.layers   # (name, ink, [Nx2 arrays in mm])
```

## How it works

A pen of width *w* in lines *s* apart covers *w/s* of the paper, so tone becomes spacing. Light
tones use the first set of lines; the second and third join where it can no longer get darker.
Direction comes from the photograph's smoothed structure tensor, which runs along edges, fur and
grain. Strokes are placed with Jobard and Lefer's evenly spaced streamlines (1997), with the
separation read from the tone at each point. Outlines are the steep parts of a band-passed edge
contour.

Photographs with clear light and shade work best. Small or heavily compressed files give loose
outlines. The two photographs in the preview are CC0: the cup by Rachel Michetti and the cat by
Stefan van der Walt, both distributed with scikit-image.

[Start here](../../docs/GETTING_STARTED.md) · [Recipes](../../docs/RECIPES.md) · [Full catalog](../../CATALOG.md)
