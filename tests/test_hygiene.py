"""AIM-5: the tests leave no temporary folder behind (/tmp is a tmpfs with a file-count limit, and the leftovers
of every run and every mutation run filled it once)."""
import re
import unittest
from pathlib import Path

from tests.helpers import temp_dir


class TempDirTest(unittest.TestCase):
    def test_a_temp_dir_is_removed_when_its_test_ends(self):
        t = unittest.TestCase()
        d = temp_dir(t)
        (d / "sub").mkdir()
        (d / "sub" / "x").write_text("1")
        t.doCleanups()
        self.assertFalse(d.exists())

    def test_tests_make_temporary_folders_only_through_temp_dir(self):
        here = Path(__file__).parent
        raw = re.compile(r"\b(mkdtemp|mkstemp|TemporaryDirectory|NamedTemporaryFile)\b")
        offenders = [f"{f.name}:{n}" for f in sorted(here.glob("*.py")) if f.name != "helpers.py"
                     for n, line in enumerate(f.read_text().splitlines(), 1)
                     if raw.search(line) and not line.lstrip().startswith(("#", '"', "raw ="))]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
