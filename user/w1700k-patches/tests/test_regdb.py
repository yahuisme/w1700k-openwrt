"""Replay the active ImmortalWrt regdb chain against its historical output."""
import gzip
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CUSTOM = ROOT.parent / 'default/custom.sh'
RECIPE = Path('package/firmware/wireless-regdb')
NAME = '610-w1700k-power-30.patch'
NATIVE_OVERRIDE = '600-custom-change-txpower-and-dfs.patch'
HISTORICAL = Path(__file__).parent / 'fixtures/immortalwrt-610-regdb.patch.gz'


class ImmortalWrtRegdb(unittest.TestCase):
    def test_complete_database_matches_historical_immortalwrt(self):
        archive_path = os.environ.get('REGDB_ARCHIVE')
        source = os.environ.get('REGDB_SOURCE_IMMORTALWRT')
        if not archive_path and not source:
            self.skipTest('requires REGDB_ARCHIVE and REGDB_SOURCE_IMMORTALWRT')
        if not archive_path or not source:
            self.fail('set both REGDB_ARCHIVE and REGDB_SOURCE_IMMORTALWRT')
        archive = Path(archive_path)
        recipe = Path(source) / RECIPE
        expected = re.search(r'^PKG_HASH:=([0-9a-f]{64})$', (recipe / 'Makefile').read_text(), re.M)
        if expected is None:
            self.fail('regdb recipe lacks an exact archive checksum')
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), expected[1])
        historical = gzip.decompress(HISTORICAL.read_bytes())
        self.assertEqual(hashlib.sha256(historical).hexdigest(),
                         'd5be1acd56980d3e2c13b77a45fc05ece07fd721390a29e60143ec8850ac0db8')
        with tarfile.open(archive) as tf:
            members = [m for m in tf if m.isfile() and re.fullmatch(r'[^/]+/db\.txt', m.name)]
            self.assertEqual(len(members), 1, 'expected a single upstream db.txt')
            stream = tf.extractfile(members[0])
            if stream is None:
                self.fail('upstream db.txt is not extractable')
            with stream:
                database = stream.read()

        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            patches = work / RECIPE / 'patches'
            shutil.copytree(recipe / 'patches', patches)
            original = {p.name: p.read_bytes() for p in patches.glob('*.patch')}
            self.assertIn('500-world-regd-5GHz.patch', original)
            self.assertIn(NATIVE_OVERRIDE, original, 'use pristine ImmortalWrt source')
            self.assertNotIn(NAME, original, 'use pristine ImmortalWrt source')

            # Exercise the actual guard and copy, using the pinned native bytes.
            custom = CUSTOM.read_text()
            start = custom.index('REGDB_NATIVE=')
            end = custom.index('\necho "=============================================="', start)
            def customize():
                return subprocess.run(['bash', '-ec', custom[start:end]], cwd=work,
                                      env=dict(os.environ, PATCH_DIR=str(ROOT)), text=True, capture_output=True)

            native = patches / NATIVE_OVERRIDE
            for fault in ('missing', 'changed'):
                with self.subTest(native=fault):
                    if fault == 'missing':
                        native.unlink()
                    else:
                        native.write_bytes(original[NATIVE_OVERRIDE] + b'\n')
                    before = {p.name: p.read_bytes() for p in patches.glob('*.patch')}
                    result = customize()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('unreviewed native regdb patch', result.stderr)
                    self.assertEqual({p.name: p.read_bytes() for p in patches.glob('*.patch')}, before)
            native.write_bytes(original[NATIVE_OVERRIDE])
            result = customize()
            self.assertEqual(result.returncode, 0, result.stderr)
            expected_patches = {**original, NAME: (ROOT / 'patches' / NAME).read_bytes()}
            self.assertEqual({p.name for p in patches.glob('*.patch')}, set(expected_patches))
            for name, data in expected_patches.items():
                self.assertEqual((patches / name).read_bytes(), data, name)

            old, new = work / 'old', work / 'new'
            for target in (old, new):
                target.mkdir()
                (target / 'db.txt').write_bytes(database)
            historical_patch = work / 'historical.patch'
            historical_patch.write_bytes(historical)
            self.apply(old, [*sorted((recipe / 'patches').glob('*.patch')), historical_patch])
            self.apply(new, sorted(patches.glob('*.patch')))
            self.assertEqual((new / 'db.txt').read_bytes(), (old / 'db.txt').read_bytes())

    def apply(self, root, patches):
        for patch in patches:
            result = subprocess.run(['patch', '-p1', '--fuzz=0', '--batch', '--forward',
                                     '--no-backup-if-mismatch', '-i', str(patch.resolve())],
                                    cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, f'{patch.name}: {result.stdout}{result.stderr}')
            self.assertFalse((root / 'db.txt.rej').exists() or (root / 'db.txt.orig').exists())


if __name__ == '__main__':
    unittest.main()
