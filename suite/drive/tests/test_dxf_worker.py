import subprocess
import sys
import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

WORKER = Path(__file__).resolve().parents[1] / "utils/dxf_worker.py"


@unittest.skipUnless(find_spec("ezdxf") and sys.platform == "linux", "requires the isolated DXF environment")
class TestDxfWorker(unittest.TestCase):
    def convert(self, payload):
        return subprocess.run(
            [sys.executable, "-IB", str(WORKER)], input=payload, capture_output=True, timeout=20
        )

    def test_ascii_and_binary_modelspace(self):
        import ezdxf

        drawing = ezdxf.new()
        drawing.modelspace().add_circle((2, 3), 2)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "drawing.dxf"
            for fmt in ("asc", "bin"):
                drawing.saveas(path, fmt=fmt)
                result = self.convert(path.read_bytes())
                self.assertEqual(result.returncode, 0, result.stderr)
                with Image.open(BytesIO(result.stdout)) as image:
                    self.assertEqual(image.format, "WEBP")
                    self.assertLessEqual(max(image.size), 512)
                    low, high = image.convert("L").getextrema()
                    self.assertGreater(high - low, 50)

    def test_invalid_input_publishes_nothing(self):
        result = self.convert(b"invalid drawing")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
