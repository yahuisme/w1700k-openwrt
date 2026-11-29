"""Private FIT probes; dtc/mkimage create test containers, not firmware."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).parent / 'installer'))


class InstallerFit(unittest.TestCase):
    def test_outer_installer_must_not_select_a_separate_ramdisk(self):
        from installer_payload import verify_fit
        from installer_fit_fixture import make_fit
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'image.itb'
            image.write_bytes(make_fit(tmp, external=False, kind='recovery'))
            verify_fit(image, kind='installer')
            for external in (False, True):
                with self.subTest(external=external):
                    image.write_bytes(make_fit(tmp, external=external, kind='recovery', ramdisk=True))
                    verify_fit(image, kind='recovery')
                    with self.assertRaisesRegex(ValueError, 'FIT.*ramdisk'):
                        verify_fit(image, kind='installer')

    def test_temporary_and_chainloader_fit_roles(self):
        import installer_payload as helper
        import libfdt
        from installer_fit_fixture import make_fit
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'image.itb'
            data = make_fit(Path(tmp), external=False)
            image.write_bytes(make_fit(Path(tmp)))
            helper.verify_fit(image)
            for role in ('chainloader', 'recovery'):
                with self.subTest(role=role), self.assertRaisesRegex(ValueError, 'FIT.*(configuration|loadables|compression)'):
                    helper.verify_fit(image, kind=role)
            tree = libfdt.Fdt(data)
            tree.resize(len(data) + 1024)
            config = tree.path_offset('/configurations/config-1')
            tree.delprop(config, 'loadables')
            tree.setprop_str(config, 'ramdisk', 'rootfs-1')
            tree.setprop_str(tree.path_offset('/images/rootfs-1'), 'type', 'ramdisk')
            tree.setprop_str(tree.path_offset('/images/kernel-1'), 'compression', 'lzma')
            image.write_bytes(tree.as_bytearray())
            helper.verify_fit(image, kind='recovery')
            with self.assertRaises(ValueError):
                helper.verify_fit(image)
            tree.delprop(tree.path_offset('/configurations/config-1'), 'ramdisk')
            tree.del_node(tree.path_offset('/images/rootfs-1'))
            image.write_bytes(tree.as_bytearray())
            helper.verify_fit(image, kind='recovery')
            # The first-stage vendor U-Boot uses the Chainloader's default,
            # but the Chainloader asks for config-1 on both Linux initramfs FITs.
            configs = tree.path_offset('/configurations')
            tree.setprop_str(configs, 'default', 'conf-uboot')
            tree.set_name(tree.path_offset('/configurations/config-1'), 'conf-uboot')
            image.write_bytes(tree.as_bytearray())
            helper.verify_fit(image, kind='chainloader')
            with self.assertRaisesRegex(ValueError, 'FIT.*configuration'):
                helper.verify_fit(image, kind='recovery')
            tree.setprop_str(tree.path_offset('/configurations/conf-uboot'), 'ramdisk', 'kernel-1')
            image.write_bytes(tree.as_bytearray())
            with self.assertRaisesRegex(ValueError, 'FIT.*ramdisk'):
                helper.verify_fit(image, kind='chainloader')

    def test_selected_kernel_compression_matches_native_role(self):
        from installer_payload import verify_fit
        from installer_fit_fixture import make_fit
        import libfdt
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'image.itb'
            for role, declaration in (('sysupgrade', 'gzip'), ('recovery', 'lzma'),
                                      ('installer', 'lzma'), ('chainloader', 'lzma')):
                with self.subTest(role=role):
                    raw = make_fit(tmp, kind=role, external=role == 'sysupgrade')
                    tree = libfdt.Fdt(raw)
                    self.assertEqual(bytes(tree.getprop(tree.path_offset('/images/kernel-1'), 'compression')),
                                     declaration.encode() + b'\0')
                    image.write_bytes(raw)
                    verify_fit(image, kind=role)
                    # Switch the declaration without shifting external components.
                    image.write_bytes(raw.replace(declaration.encode() + b'\0', b'none\0', 1))
                    with self.assertRaisesRegex(ValueError, 'FIT.*compression'):
                        verify_fit(image, kind=role)
                    # Use an identically-sized property name, leaving the tree layout intact.
                    image.write_bytes(raw.replace(b'compression\0', b'comp-missed\0'))
                    with self.assertRaisesRegex(ValueError, 'FIT.*compression'):
                        verify_fit(image, kind=role)

    def test_linux_fit_defaults_match_the_chainloader_requested_config(self):
        from installer_payload import verify_fit
        from installer_fit_fixture import make_fit
        import libfdt
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'image.itb'
            data = make_fit(Path(tmp), external=False)
            tree = libfdt.Fdt(data)
            tree.resize(len(data) + 1024)
            tree.setprop_str(tree.path_offset('/configurations'), 'default', 'other')
            tree.set_name(tree.path_offset('/configurations/config-1'), 'other')
            image.write_bytes(tree.as_bytearray())
            with self.assertRaisesRegex(ValueError, 'FIT.*configuration'):
                verify_fit(image)
            tree.delprop(tree.path_offset('/configurations/other'), 'loadables')
            image.write_bytes(tree.as_bytearray())
            with self.assertRaisesRegex(ValueError, 'FIT.*configuration'):
                verify_fit(image, kind='recovery')

    def test_existing_payload_validator_is_locally_owned(self):
        self.assertTrue((ROOT / 'scripts/installer_payload.py').is_file())
        spec = importlib.util.spec_from_file_location('installer_payload', ROOT / 'scripts/installer_payload.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        from installer_fit_fixture import make_fit
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'image.itb'
            image.write_bytes(make_fit(Path(tmp)))
            helper.verify_fit(image)
            bad = bytearray(image.read_bytes()); bad[-1] ^= 1
            image.write_bytes(bad)
            with self.assertRaises(ValueError):
                helper.verify_fit(image)
