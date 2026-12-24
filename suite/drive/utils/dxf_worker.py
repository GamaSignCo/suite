"""Standalone Linux DXF converter. Read one drawing from stdin and emit WebP on stdout.

Run with a dedicated venv containing ezdxf, PyMuPDF and Pillow. Do not run
inside an ERP request. The caller must check the exit status before publishing.
"""

import io
import os
import socket
import subprocess
import sys
from pathlib import Path


def convert():
    command = [
        "/usr/bin/unshare", "-Urn", "/usr/bin/prlimit", "--cpu=10", "--as=1073741824",
        "/usr/bin/setpriv", "--no-new-privs", "--landlock-access", "fs",
    ]
    for path in {"/usr", sys.prefix, sys.base_prefix, str(Path(__file__).parent)}:
        command.extend(["--landlock-rule", f"path-beneath:execute,read-file,read-dir:{path}"])
    command.extend([sys.executable, "-IB", str(Path(__file__).resolve()), "--render"])
    try:
        result = subprocess.run(
            command, cwd="/", env={"HOME": "/nonexistent", "OPENBLAS_NUM_THREADS": "1"},
            stdout=subprocess.PIPE, timeout=15, check=True,
        )
    except (subprocess.SubprocessError, OSError):
        raise SystemExit("DXF conversion unavailable or resource limit reached") from None
    if result.stdout[:4] != b"RIFF" or result.stdout[8:12] != b"WEBP":
        raise SystemExit("No DXF preview")
    sys.stdout.buffer.write(result.stdout)


def render():
    if socket.if_nameindex() != [(1, "lo")] or os.getuid() != 0:
        raise SystemExit("Missing network or user namespace")
    import ezdxf
    from ezdxf import recover
    from ezdxf.addons.drawing import Frontend, RenderContext, config, layout, pymupdf
    from ezdxf.lldxf.tagger import binary_tags_loader
    from PIL import Image

    limit = 40 * 1024**2
    data = sys.stdin.buffer.read(limit + 1)
    if not data or len(data) > limit:
        raise SystemExit("Invalid DXF size")
    if data.startswith(b"AutoCAD Binary DXF"):
        doc = ezdxf.document.Drawing.load(binary_tags_loader(data))
        audit = doc.audit()
    else:
        doc, audit = recover.read(io.BytesIO(data))
    if audit.has_errors or not len(doc.modelspace()):
        raise SystemExit("Invalid or empty DXF")
    backend = pymupdf.PyMuPdfBackend()
    settings = config.Configuration(image_policy=config.ImagePolicy.IGNORE)
    frontend = Frontend(RenderContext(doc), backend, config=settings)
    frontend.draw_layout(doc.modelspace(), finalize=True)
    png = backend.get_pixmap_bytes(layout.Page(135, 100), dpi=96)
    with Image.open(io.BytesIO(png)) as image:
        image.thumbnail((512, 512))
        image.save(sys.stdout.buffer, format="WEBP")


if __name__ == "__main__":
    if sys.argv[1:] == ["--render"]:
        render()
    else:
        convert()
