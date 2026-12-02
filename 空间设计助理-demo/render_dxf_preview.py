import sys
from pathlib import Path

import ezdxf
from ezdxf.math import BoundingBox2d
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing import layout as drawing_layout
from ezdxf.addons.drawing.pymupdf import PyMuPdfBackend


source = Path(sys.argv[1])
target = Path(sys.argv[2])
doc = ezdxf.readfile(source)
msp = doc.modelspace()
backend = PyMuPdfBackend()
context = RenderContext(doc)
context.current_layout_properties.set_colors("#ffffff", "#000000")
frontend = Frontend(context, backend)
skip_for_overview = {"HATCH", "IMAGE", "WIPEOUT", "DIMENSION", "LEADER", "MLEADER", "TABLE"}
frontend.draw_layout(
    msp,
    finalize=True,
    filter_func=lambda entity: entity.dxftype() not in skip_for_overview,
)
page = drawing_layout.Page(1600, 1000, drawing_layout.Units.px)
# Exclude isolated off-sheet CAD markers so the actual plan sheet fills the preview.
render_box = BoundingBox2d([(790000, -20000), (890000, 90000)])
image = backend.get_pixmap_bytes(
    page, fmt="png", dpi=96, alpha=False, render_box=render_box
)
if not image:
    raise RuntimeError("DXF rendering returned an empty image")
target.parent.mkdir(parents=True, exist_ok=True)
target.write_bytes(image)
print(f"Rendered {len(msp)} modelspace entities to {target} ({len(image)} bytes)")
