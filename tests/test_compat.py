"""Single-test paths stay byte-identical to release 1.3.3 (see compat_snapshot.py)."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compat_snapshot  # noqa: E402


class CompatibilityTests(unittest.TestCase):
    def test_single_test_artifacts_unchanged(self):
        saved = json.loads(compat_snapshot.SNAPSHOT.read_text())
        current = compat_snapshot.digests()
        self.assertEqual(sorted(saved), sorted(current))
        changed = sorted(name for name in saved if saved[name] != current[name])
        self.assertEqual(changed, [], 'artifacts differ from 1.3.3')
        # every level and both entry points are covered
        for prefix in ('request/L-b', 'request/L-c', 'request/L-e', 'request/L-c-mco', 'request/L-e-mco',
                       'design-lab/L-b', 'design-lab/L-c', 'design-lab/L-e', 'design-lab/L-c-mco',
                       'design-lab/L-e-mco', 'design-lab/legacy', 'isf/L-d'):
            self.assertTrue(any(name.startswith(prefix + '/') for name in saved), prefix)


if __name__ == '__main__':
    unittest.main()
