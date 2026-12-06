"""Check the single active patch inventory against independently pinned bytes."""
from hashlib import sha256
from pathlib import Path
import unittest

TESTS = Path(__file__).resolve().parent
USER = TESTS.parents[1]


class PatchIntegrity(unittest.TestCase):
    def test_immortalwrt_patch_inventory_and_bytes(self):
        expected = {}
        for line in (TESTS / 'fixtures/immortalwrt-patches.sha256').read_text().splitlines():
            if line.startswith('#'):
                continue
            digest, name = line.split('  ', 1)
            self.assertRegex(digest, r'\A[0-9a-f]{64}\Z')
            self.assertNotIn(name, expected)
            expected[name] = digest
        self.assertTrue(expected)
        paths = {p.relative_to(USER).as_posix(): p
                 for directory in ('w1700k-patches/patches', 'w1700k-patches/tree', 'default')
                 for p in (USER / directory).rglob('*.patch')}
        self.assertSetEqual(set(paths), set(expected))
        for name, digest in expected.items():
            with self.subTest(patch=name):
                self.assertFalse(paths[name].is_symlink())
                self.assertEqual(sha256(paths[name].read_bytes()).hexdigest(), digest,
                                 'patch bytes differ from the reviewed inventory')


if __name__ == '__main__':
    unittest.main()
