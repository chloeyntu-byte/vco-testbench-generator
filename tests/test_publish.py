"""The public export is the committed tree; only the personal files named by the manifest are missing."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import publish_public  # noqa: E402
sys.path.insert(0, str(ROOT))
from vco_tbgen.blocks import BLOCKS  # noqa: E402


def committed():
    try:
        return Path(publish_public._git('rev-parse', '--show-toplevel').strip()).resolve() == ROOT and bool(publish_public.tree())
    except (OSError, subprocess.CalledProcessError):
        return False


@unittest.skipUnless(committed(), 'needs a git checkout with a commit')
class PublishTests(unittest.TestCase):
    def test_export_differs_only_by_the_personal_files(self):
        tree, patterns = publish_public.tree(), publish_public.excludes()
        with tempfile.TemporaryDirectory() as work:
            out = Path(work) / 'public'
            files = publish_public.export(out)
            self.assertEqual(set(files), publish_public.files_of(out))
            self.assertEqual(set(files) - set(tree), set())
            left_out = set(tree) - set(files)
            for name in left_out:
                self.assertTrue(publish_public.excluded(name, patterns), name)
            for name in files:                                   # copied as they are
                path = out / name
                data = os.readlink(str(path)).encode() if path.is_symlink() else path.read_bytes()
                self.assertEqual(data, publish_public._git('show', 'HEAD:' + name, binary=True), name)
                self.assertEqual(path.is_symlink(), tree[name] == '120000', name)
                self.assertEqual(not path.is_symlink() and bool((out / name).stat().st_mode & 0o100), tree[name] == '100755', name)
            for pattern in patterns[1:]:                         # no stale entry in the manifest
                self.assertTrue(any(publish_public.excluded(name, [pattern]) for name in left_out), pattern)
            # code, tools, schema, tests and documentation are never personal; only a whole block can be left out
            blocks = [p for name in BLOCKS for p in publish_public.block_files(name)]
            left_out = {name for name in left_out if not publish_public.excluded(name, blocks)}
            shared = ('vco_tbgen/', 'tools/', 'schema/', 'tests/', 'docs/')
            self.assertEqual([name for name in left_out if name.startswith(shared) or '/' not in name], [])

    def test_commit_to_replaces_a_clean_checkout(self):
        with tempfile.TemporaryDirectory() as work:
            out, target = Path(work) / 'public', Path(work) / 'checkout'
            publish_public.export(out)
            target.mkdir()
            publish_public._git('init', '-q', cwd=target)
            (target / 'old.txt').write_text('old')
            with self.assertRaisesRegex(SystemExit, 'uncommitted'):
                publish_public.commit_to(out, target, 'm', 'n', 'n@example.com')
            publish_public._git('add', '-A', '.', cwd=target)
            publish_public._git('-c', 'user.name=n', '-c', 'user.email=n@example.com', 'commit', '-q', '-m', 'old', cwd=target)
            self.assertEqual(publish_public.compare(out, target)['only_other'], ['old.txt'])
            self.assertTrue(publish_public.commit_to(out, target, 'm', 'n', 'n@example.com'))
            self.assertEqual(publish_public.compare(out, target), {'only_export': [], 'only_other': [], 'changed': []})
            self.assertIsNone(publish_public.commit_to(out, target, 'm', 'n', 'n@example.com'))


if __name__ == '__main__':
    unittest.main()
