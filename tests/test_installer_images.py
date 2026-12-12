"""Exact three-image contract; fixtures are bytes, not flashable firmware."""
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from firmware_images import collect




class InstallerAcceptance(unittest.TestCase):
    def test_conflicting_targets_rejected_at_both_gates(self):
        from validate_firmware import DEVICE, finalize, validate
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.fixture(base)
            config = base / '.config'
            original = config.read_text()
            for line in ('# CONFIG_TARGET_airoha is not set', '# CONFIG_TARGET_airoha_an7581 is not set',
                         f'# CONFIG_TARGET_airoha_an7581_DEVICE_{DEVICE} is not set',
                         'CONFIG_TARGET_BOARD="wrong"', 'CONFIG_TARGET_SUBTARGET="wrong"'):
                config.write_text(original + '\n' + line + '\n')
                for gate in (validate, finalize):
                    with self.subTest(line=line, gate=gate), self.assertRaisesRegex(ValueError, 'final target'):
                        gate(config, base / 'openwrt_bin/targets', 'immortalwrt')

    def test_native_installer_configuration_requires_one_explicit_selection(self):
        from validate_firmware import finalize
        system = json.loads((ROOT / 'user/default/build.json').read_text())['system']
        for symbol in ('TARGET_ROOTFS_INITRAMFS', 'PACKAGE_u-boot-an7581_gemtek_w1700k',
                       'PACKAGE_ubi-utils', 'PACKAGE_fitblk'):
            name = 'CONFIG_' + symbol
            selected = name + '=y\n'
            disabled = '# ' + name + ' is not set\n'
            for selection in ('', name + '=m\n', disabled, selected * 2, selected + disabled):
                with self.subTest(symbol=symbol, selection=selection), tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    self.fixture(base)
                    config = base / '.config'
                    config.write_text(config.read_text().replace(selected, selection))
                    with self.assertRaisesRegex(ValueError, symbol):
                        finalize(config, base / 'openwrt_bin/targets', system)

    def fixture(self, base):
        from test_release_safety import ReleaseTests, IMAGE
        target, data = ReleaseTests().fixture(base)
        return target, data, IMAGE

    def test_finalize_measures_each_live_image_once(self):
        from scripts.validate_firmware import finalize
        system = json.loads((ROOT / 'user/default/build.json').read_text())['system']
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, _, _ = self.fixture(base)
            measured = Counter()
            file_digest = hashlib.file_digest

            def measure(stream, algorithm):
                measured[Path(stream.name)] += 1
                return file_digest(stream, algorithm)

            with patch.object(hashlib, 'file_digest', side_effect=measure):
                accepted = finalize(base / '.config', base / 'openwrt_bin/targets', system)
            images = accepted['images']
            assert isinstance(images, list)
            paths = [target / row['name'] for row in images]
            self.assertEqual(len(paths), 3)
            self.assertEqual(measured, Counter(paths))

    def test_finalize_cli_and_staged_binding_cover_every_image(self):
        import hashlib
        import os
        import subprocess
        system = json.loads((ROOT / 'user/default/build.json').read_text())['system']
        for corrupt in ('', 'sysupgrade', 'installer', 'chainload-uboot', 'record', 'partial'):
            with self.subTest(corrupt=corrupt), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                target, _, _ = self.fixture(base)
                record = base / 'accepted.json'
                command = [sys.executable, str(ROOT / 'scripts/validate_firmware.py'),
                           str(base / '.config'), str(base / 'openwrt_bin/targets'), system,
                           str(record), '--installer']
                result = subprocess.run(command, capture_output=True, text=True,
                                        env=dict(os.environ, DK_PROFILE='/bld/user/default'))
                self.assertEqual(result.returncode, 0, result.stderr)
                raw = record.read_bytes()
                accepted = json.loads(raw)
                self.assertIsInstance(accepted, dict)
                self.assertEqual(accepted['version'], 1)
                entries = accepted['images']
                self.assertEqual({row['name'] for row in entries},
                                 set(json.loads((ROOT / 'user/default/build.json').read_text())['images']))
                binding = hashlib.sha256(raw).hexdigest()

                stage = base / 'firmware'
                stage.mkdir()
                for row in entries:
                    (stage / row['name']).write_bytes((target / row['name']).read_bytes())
                if corrupt in ('sysupgrade', 'installer', 'chainload-uboot'):
                    path = next(p for p in stage.iterdir() if corrupt in p.name)
                    raw_image = path.read_bytes()
                    path.write_bytes(bytes([raw_image[0] ^ 1]) + raw_image[1:])
                elif corrupt == 'record':
                    record.write_bytes(raw + b' ')
                elif corrupt == 'partial':
                    entries.pop()
                    record.write_text(json.dumps(accepted))
                    binding = hashlib.sha256(record.read_bytes()).hexdigest()
                    next(stage.iterdir()).unlink()
                verify = [sys.executable, str(ROOT / 'scripts/verify_staged.py'),
                          str(stage), str(record), binding]
                checked = subprocess.run(verify, capture_output=True, text=True,
                                         env=dict(os.environ, DK_PROFILE='/bld/user/default'))
                self.assertEqual(checked.returncode == 0, not corrupt, checked.stderr)

    def test_finalize_requires_matching_native_source_commit(self):
        from scripts.validate_firmware import finalize
        system = json.loads((ROOT / 'user/default/build.json').read_text())['system']
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, data, _ = self.fixture(base)
            args = (base / '.config', base / 'openwrt_bin/targets', system)
            images = finalize(*args)['images']
            assert isinstance(images, list)
            self.assertEqual(len(images), 3)
            native = target / 'profiles.json'
            metadata = target / 'installer.json'
            original = json.loads(metadata.read_text())
            different = ('0' if original['source'][0] != '0' else '1') + original['source'][1:]
            metadata.write_text(json.dumps(dict(original, source=different)))
            with self.assertRaisesRegex(ValueError, 'installer source commit differs from native profiles.json'):
                finalize(*args)
            metadata.write_text(json.dumps(original))
            for invalid in (None, '0' * 39, 10**39):
                with self.subTest(invalid=invalid):
                    changed = dict(data, git_commit=invalid)
                    if invalid is None:
                        changed.pop('git_commit')
                    native.write_text(json.dumps(changed))
                    with self.assertRaisesRegex(ValueError, 'missing/invalid native source commit'):
                        finalize(*args)

    def test_finalize_rejects_unproven_installer_and_chainloader(self):
        from validate_firmware import finalize
        import copy
        system = json.loads((ROOT / 'user/default/build.json').read_text())['system']
        cases = ('chain-missing', 'chain-type', 'chain-name', 'chain-duplicate',
                 'chain-size', 'chain-digest', 'chain-no-digest', 'chain-oversize',
                 'chain-corrupt', 'installer-corrupt', 'sysupgrade-corrupt',
                 'record-missing', 'record-symlink', 'record-json', 'record-version',
                 'record-image', 'record-duplicate', 'record-payload', 'record-source',
                 'record-recovery', 'record-recovery-name', 'record-recovery-size',
                 'extra-installer', 'extra-chainloader')
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                target, data, image_name = self.fixture(base)
                native = data['profiles']['gemtek_w1700k-ubi']['images']
                chain = native[1]
                metadata = target / 'installer.json'
                record = json.loads(metadata.read_text())
                if case == 'chain-missing': native.pop()
                if case == 'chain-type': chain['type'] = 'kernel'
                if case == 'chain-name': chain['name'] = 'other-chainload-uboot.itb'
                if case == 'chain-duplicate': native.append(copy.deepcopy(chain))
                if case == 'chain-size': chain['size'] += 1
                if case == 'chain-digest': chain['sha256'] = '0' * 64
                if case == 'chain-no-digest': chain.pop('sha256')
                if case == 'chain-oversize':
                    import hashlib
                    path = target / chain['name']
                    path.write_bytes(b'x' * (0x100000 + 1))
                    chain.update(size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                if case in ('chain-corrupt', 'installer-corrupt', 'sysupgrade-corrupt'):
                    name = chain['name'] if case == 'chain-corrupt' else record['images'][0]['name'] if case == 'installer-corrupt' else image_name
                    path = target / name
                    raw = path.read_bytes()
                    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
                if case == 'record-version': record['version'] = True
                if case == 'record-image': record['images'][0]['digest'] = 'sha256:' + '0' * 64
                if case == 'record-duplicate': record['images'] *= 2
                if case == 'record-payload': record['payload']['digest'] = 'sha256:' + '0' * 64
                if case == 'record-source': record['source'] = '0' * 39
                if case == 'record-recovery': record.pop('recovery')
                if case == 'record-recovery-name': record['recovery']['name'] = '../recovery.itb'
                if case == 'record-recovery-size': record['recovery']['size'] = True
                if case == 'extra-installer': (target / 'extra-installer.itb').write_bytes(b'extra')
                if case == 'extra-chainloader': (target / 'extra-chainload-uboot.itb').write_bytes(b'extra')
                (target / 'profiles.json').write_text(json.dumps(data))
                metadata.write_text(json.dumps(record))
                if case == 'record-missing': metadata.unlink()
                if case == 'record-json': metadata.write_text('{')
                if case == 'record-symlink':
                    metadata.rename(target / 'metadata')
                    metadata.symlink_to('metadata')
                with self.assertRaises((ValueError, OSError)):
                    finalize(base / '.config', base / 'openwrt_bin/targets', system)


class InstallerImages(unittest.TestCase):
    def test_profile_and_collection_include_exact_three_images(self):
        profile = json.loads((ROOT / 'user/default/build.json').read_text())
        prefix = profile['system'] + '-airoha-an7581-gemtek_w1700k-ubi-'
        expected = {prefix + suffix + '.itb' for suffix in (
            'squashfs-sysupgrade', 'initramfs-installer', 'chainload-uboot')}
        self.assertEqual(set(profile['images']), expected)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / profile['target']
            directory.mkdir(parents=True)
            for name in expected:
                (directory / name).write_bytes(b'fixture')
            self.assertEqual({r['name'] for r in collect(tmp, profile)}, expected)
            # Native recovery is embedded, never an additional Release asset.
            (directory / (prefix + 'initramfs-recovery.itb')).write_bytes(b'recovery')
            self.assertEqual({r['name'] for r in collect(tmp, profile)}, expected)
            for extra in ('other-sysupgrade.itb', 'other-installer.itb', 'other-chainload-uboot.itb'):
                with self.subTest(extra=extra):
                    path = directory / extra
                    path.write_bytes(b'extra')
                    with self.assertRaises(ValueError):
                        collect(tmp, profile)
                    path.unlink()

    def test_each_release_image_is_required_and_regular(self):
        profile = json.loads((ROOT / 'user/default/build.json').read_text())
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / profile['target']
            directory.mkdir(parents=True)
            for name in profile['images']:
                (directory / name).write_bytes(b'fixture')
            for name in profile['images']:
                for fault in ('missing', 'empty', 'symlink'):
                    with self.subTest(name=name, fault=fault):
                        path = directory / name
                        path.unlink()
                        if fault == 'empty':
                            path.touch()
                        elif fault == 'symlink':
                            path.symlink_to(directory / profile['images'][0] if name != profile['images'][0] else '/dev/null')
                        with self.assertRaises(ValueError):
                            collect(tmp, profile)
                        if path.exists() or path.is_symlink():
                            path.unlink()
                        path.write_bytes(b'fixture')
