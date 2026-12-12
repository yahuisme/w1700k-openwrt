"""Run the real installer in a disposable chroot with BusyBox ash.

Requires root, busybox and its dynamic libraries; never exposes host /dev or
/sys. Hardware commands, sync, reboot and sleep are scripts, not applets.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SYSTEM = 'immortalwrt'
VENDOR_ECC = 'sys/class/mtd/mtd0/ecc_failures'
FACTORY_BLOB = 'tmp/factory-build/factory.bin'


class InstallerSourceTest(unittest.TestCase):
    def test_installer_overlay_is_self_contained(self):
        for name in ["installer/install.sh", "lib/preinit/00_installer"]:
            path = ROOT / "installer/files" / name
            self.assertTrue(path.is_file(), f"Missing migrated installer overlay: {path}")
            self.assertGreater(path.stat().st_size, 0)


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="installer-test-", dir=os.environ["TMPDIR"])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # Optional native ARM64 Installer BusyBox plus its musl from that
        # same image, already extracted into a private fixture directory.
        if target := os.environ.get('W1700K_INSTALLER_BUSYBOX_ROOT'):
            target = Path(target)
            for name in ('bin/busybox', 'lib/libc.so', 'lib/libgcc_s.so.1'):
                self.put(name, (target / name).read_bytes(), 0o755)
            (self.root / 'lib/ld-musl-aarch64.so.1').symlink_to('libc.so')
        else:
            self.put("bin/busybox", Path("/usr/bin/busybox").read_bytes(), 0o755)
            libs = subprocess.check_output(["ldd", "/usr/bin/busybox"], text=True)
            for token in libs.split():
                if token.startswith("/") and Path(token).is_file():
                    self.put(token, Path(token).read_bytes(), 0o755)
        for cmd in "sh ash head cat basename mkdir mktemp hexdump dd strings grep cut tr sed wc cp printf cmp rm awk sha256sum".split():
            (self.root / "bin" / cmd).symlink_to("busybox")
        # Ubuntu ash has a sleep builtin which bypasses PATH stubs. Override
        # it only in the private scripts, never in the shipped installer.
        sleep_stub = b'sleep() { /bin/sleep "$@"; }\n'
        installer = (ROOT / "installer/files/installer/install.sh").read_bytes()
        self.put("installer/install.sh", installer.replace(b'#!/bin/sh\n', b'#!/bin/sh\n' + sleep_stub, 1), 0o755)
        self.put("preinit", sleep_stub + (ROOT / "installer/files/lib/preinit/00_installer").read_bytes())
        self.put("dev/null", b"")
        self.put("dev/zero", bytes(65536))
        raw = bytearray(0x600000)
        dsd = b"wan_mac=02:11:22:33:44:55\nlan_mac=02:11:22:33:44:66\nfan_id=FAN\nserial_number=SERIAL\n"
        raw[0x400000:0x400000+len(dsd)] = dsd
        raw[0x405000:0x406e00] = b"\x90\x79" + b"E" * (0x1e00-2)
        self.put("dev/mtd0", raw)
        for n, name, size, off in [(0,"vendor",0x600000,0),(1,"chainloader",0x100000,0x600000),(2,"ubi",0x1b700000,0x700000)]:
            for k,v in {"name":name,"size":size,"offset":off,"erasesize":131072}.items():
                self.put(f"sys/class/mtd/mtd{n}/{k}", str(v)+"\n")
        self.put('sys/class/mtd/mtd2/writesize', '2048\n')
        self.put(VENDOR_ECC, '0\n')
        self.put("proc/device-tree/compatible", b"gemtek,w1700k-ubi\0airoha,an7581\0")
        self.put("sys/class/ubi/ubi0/mtd_num", "2\n")
        for n in range(5):
            self.put(f"dev/ubi0_{n}", b"")
        self.put("dev/ubi0", b"")
        for suffix in ["initramfs-recovery", "squashfs-sysupgrade"]:
            self.put(f"installer/{SYSTEM}-airoha-an7581-gemtek_w1700k-ubi-{suffix}.itb", (suffix.encode()+b"\0")*100)
        images = sorted((self.root / "installer").glob("*.itb"))
        self.manifest = ''.join(hashlib.sha256(image.read_bytes()).hexdigest() +
                                '  ' + image.name + '\n' for image in images)
        self.put("installer/payload.sha256", self.manifest)
        for cmd in "sync reboot sleep ubidetach ubiformat ubiattach ubimkvol mknod".split():
            self.stub(cmd, 'echo "'+cmd+' $*" >> /calls\nexit 0\n')
        self.stub("ubinfo", "exit 1\n")
        self.stub("ubiupdatevol", 'echo "ubiupdatevol $*" >> /calls\ncp "$2" "$1"\n')
        for p in ["functions.sh", "upgrade/common.sh", "upgrade/fit.sh"]:
            self.put("lib/"+p, "\n")
        self.put("lib/upgrade/nand.sh", '''nand_upgrade_fit() {
  echo nand_upgrade_fit >> /calls
  cp "$1" /dev/ubi0_4
}
nand_find_ubi() { echo ubi0; }
nand_find_volume() { [ "$2" = fit ] && echo ubi0_4 || echo "$2"; }
''')
        (self.root / "tmp").mkdir()

    def put(self, p, data, mode=0o644):
        p = self.root / str(p).lstrip("/")
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.is_symlink():
            p.unlink()
        p.write_bytes(data.encode() if isinstance(data, str) else data)
        p.chmod(mode)

    def stub(self, cmd, body):
        self.put("bin/"+cmd, "#!/bin/sh\n"+body, 0o755)

    def real_upgrade_helpers(self):
        for name, target in [("functions.sh", "functions.sh"), ("common.sh", "upgrade/common.sh"),
                             ("nand.sh", "upgrade/nand.sh"), ("fit.sh", "upgrade/fit.sh"),
                             ("uci.sh", "config/uci.sh")]:
            self.put("lib/" + target, (ROOT / 'tests/installer/fixtures' / SYSTEM / name).read_bytes())
        self.put("proc/mtd", 'mtd0: 00600000 00020000 "vendor"\nmtd1: 00100000 00020000 "chainloader"\nmtd2: 1b700000 00020000 "ubi"\n')
        self.stub("fw_printenv", "exit 1\n")  # Fresh env has no rootfs_data_max.
        self.stub("ubidetach", 'echo "ubidetach $*" >> /calls\nrm -rf /sys/class/ubi/ubi0*\n')
        self.stub("ubiattach", 'echo "ubiattach $*" >> /calls\nmkdir -p /sys/class/ubi/ubi0\necho 2 > /sys/class/ubi/ubi0/mtd_num\n')
        self.stub("ubirmvol", '''echo "ubirmvol $*" >> /calls
for vol in /sys/class/ubi/ubi0_*; do
  if [ "$(cat "$vol/name")" = "$3" ]; then rm -rf "$vol"; fi
done
''')
        self.stub("ubimkvol", '''echo "ubimkvol $*" >> /calls
shift
id= name=
while [ "$#" -gt 0 ]; do
  case "$1" in -n) id="$2"; shift;; -N) name="$2"; shift;; esac
  shift
done
if [ -z "$id" ]; then
  id=0
  while [ -d "/sys/class/ubi/ubi0_$id" ]; do id=$((id + 1)); done
fi
mkdir -p "/sys/class/ubi/ubi0_$id"
echo "$name" > "/sys/class/ubi/ubi0_$id/name"
: > "/dev/ubi0_$id"
''')
        self.stub("ubiupdatevol", '''echo "ubiupdatevol $*" >> /calls
if [ "$2" = -s ]; then cat > "$1"; else cp "$2" "$1"; fi
''')

    def test_real_helpers_first_migration_and_ttl_recovery_without_fit_sh(self):
        self.real_upgrade_helpers()
        (self.root / 'lib/upgrade/fit.sh').unlink()
        # Prior failures do not invalidate reads whose counter stays unchanged.
        self.put(VENDOR_ECC, '4294967295\n')

        # No existing volume is required: first migration, damaged/unattached
        # UBI and attached layouts all reach the same rebuild path.
        for scenario in ["existing", "first-migration", "damaged-unattached", "attached-empty", "missing-fit"]:
            with self.subTest(scenario=scenario):
                for path in (self.root / "sys/class/ubi").glob("ubi0*"):
                    shutil.rmtree(path)
                attached = scenario in ["existing", "attached-empty", "missing-fit"]
                if attached:
                    self.put("sys/class/ubi/ubi0/mtd_num", "2\n")
                self.stub('ubinfo', f'exit {0 if scenario == "existing" else 1}\n')
                if scenario == "missing-fit":
                    self.put("sys/class/ubi/ubi0_2/name", "factory\n")
                self.put("calls", "")
                p = self.run_installer()
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("reboot returned", p.stdout)
                self.assertIn("stage=reboot", p.stdout)
                self.assertIn("reboot", self.calls)
                self.assertIn("Sync complete", p.stdout)
                self.assertEqual("Existing UBI layout detected" in p.stdout, scenario == "existing")
                self.assertIn("ubiformat /dev/mtd2 -y", self.calls)
                self.assertIn("ubiupdatevol /dev/ubi0_4 -s", self.calls)
                self.assertEqual("ubidetach" in self.calls, attached)
                image = self.root / f"installer/{SYSTEM}-airoha-an7581-gemtek_w1700k-ubi-squashfs-sysupgrade.itb"
                self.assertEqual((self.root / "dev/ubi0_4").read_bytes(), image.read_bytes())
                self.assertEqual((self.root / "sys/class/ubi/ubi0_4/name").read_text().strip(), "fit")
                self.assertEqual((self.root / "sys/class/ubi/ubi0_5/name").read_text().strip(), "rootfs_data")
                # On freshly formatted UBI, native nand_upgrade_fit creates the
                # actual FIT volume. A temporary create/remove pair is unnecessary.
                fit_creates = [line for line in self.calls.splitlines()
                               if line.startswith("ubimkvol ") and "-N fit" in line]
                self.assertEqual(fit_creates, [f"ubimkvol /dev/ubi0 -N fit -s {image.stat().st_size}"])
                self.assertNotIn("ubirmvol /dev/ubi0 -N fit", self.calls)

    def test_upgrade_helpers_must_load_before_confirmation_or_ubi_mutation(self):
        self.real_upgrade_helpers()
        p = self.run_installer('no\n')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('User aborted', p.stdout)
        self.assertEqual(self.calls, '')
        cases = (
            ('lib/functions.sh', None, 'functions.sh'),
            ('lib/upgrade/common.sh', None, 'common.sh'),
            ('lib/upgrade/common.sh', b'broken() {\n', 'common.sh'),
            ('lib/upgrade/nand.sh', b'return 7\n', 'exit=7'),
            ('lib/upgrade/nand.sh', b'nand_upgrade_fit() { :; }\n', 'nand_find_volume'),
            ('lib/upgrade/nand.sh', b'nand_find_volume() { :; }\n', 'nand_upgrade_fit'),
        )
        for path, replacement, diagnostic in cases:
            with self.subTest(path=path, diagnostic=diagnostic):
                self.real_upgrade_helpers()
                if replacement is None:
                    (self.root / path).unlink()
                else:
                    self.put(path, replacement)
                self.put('calls', '')
                p = self.run_installer()
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertEqual(self.calls, '', p.stdout)
                self.assertIn('stage=load upgrade helpers', p.stdout)
                self.assertIn(diagnostic, p.stdout)
                self.assertNotIn('Initialize/reinstall', p.stdout)
                self.assertFalse((self.root / 'tmp/factory-build').exists())

    def test_real_helpers_fit_write_failure_stops_before_reboot(self):
        self.real_upgrade_helpers()
        self.stub("ubiupdatevol", '''echo "ubiupdatevol $*" >> /calls
[ "$2" != -s ] || exit 8
cp "$2" "$1"
''')
        p = self.run_installer()
        self.assertEqual(p.returncode, 8, p.stdout)
        self.assertIn("stage=write fit", p.stdout)
        self.assertNotIn("reboot", self.calls)

    def test_confirmed_recovery_does_not_prompt_again_in_ubiformat(self):
        self.stub("ubiformat", '''echo "ubiformat $*" >> /calls
case " $* " in *" -y "*) exit 0;; esac
echo SECOND_FORMAT_PROMPT
read -r answer
[ "$answer" = y ]
''')
        p = self.run_installer("yes\n")
        self.assertIn("Sync complete", p.stdout)
        self.assertNotIn("SECOND_FORMAT_PROMPT", p.stdout)

    def test_failed_ubinfo_still_requires_confirmation(self):
        # Failed probe can mean corrupt or unattached UBI, not first install.
        shutil.rmtree(self.root / "sys/class/ubi/ubi0")
        for answer in ["no\n", ""]:
            with self.subTest(answer=answer):
                p = self.run_installer(answer)
                self.assertIn("User aborted", p.stdout)
                self.assertEqual(p.returncode, 0, p.stdout)
                self.assertNotIn("ubiformat", self.calls)

    def run_installer(self, answer="yes\n", preinit=False):
        def isolate():
            os.chroot(self.root)
            os.chdir("/")
        script = ". /preinit; echo NORMAL_BOOT" if preinit else "/installer/install.sh"
        p = subprocess.run(["/bin/ash", "-c", script], preexec_fn=isolate,
                           env={"PATH":"/bin", "LC_ALL":"C"}, input=answer,
                           text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
        calls = self.root / "calls"
        self.calls = calls.read_text() if calls.exists() else ""
        return p

    def assert_payload_rejected(self):
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("stage=verify payload", p.stdout)
        self.assertEqual(self.calls, "", p.stdout)
        self.assertFalse((self.root / FACTORY_BLOB).exists())

    def test_cmp_capability_is_proved_before_any_ubi_mutation(self):
        for body in ('[ "$1" != -n ] || exit 2\nexec /bin/busybox cmp "$@"\n',
                     'shift 2\nexec /bin/busybox cmp "$@"\n', 'exit 0\n'):
            with self.subTest(body=body):
                self.stub('cmp', body)
                self.put('calls', '')
                result = self.run_installer()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn('stage=verify readback tool', result.stdout)
                self.assertIn('cmp -n capability check failed', result.stdout)
                self.assertEqual(self.calls, '', result.stdout)
                self.assertEqual(list((self.root / 'tmp').iterdir()), [])
                self.assertFalse((self.root / FACTORY_BLOB).exists())
        (self.root / 'bin/cmp').unlink()
        (self.root / 'bin/cmp').symlink_to('busybox')
        result = self.run_installer('no\n')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('User aborted', result.stdout)
        self.assertEqual(self.calls, '')
        self.assertEqual(list((self.root / 'tmp').iterdir()), [])

    def test_invalid_factory_mac_stops_before_ubi_mutation(self):
        raw = (self.root / "dev/mtd0").read_bytes()
        for key, original in (("wan", b"02:11:22:33:44:55"), ("lan", b"02:11:22:33:44:66")):
            for invalid in (b"00:00:00:00:00:00", b"01:00:5E:00:00:01", b"FF:FF:FF:FF:FF:FF"):
                with self.subTest(key=key, invalid=invalid):
                    self.put("dev/mtd0", raw.replace(original, invalid, 1))
                    self.put("calls", "")
                    result = self.run_installer()
                    self.assertIn(f"{key}_mac invalid", result.stdout)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertEqual(self.calls, "", result.stdout)
                    self.assertFalse((self.root / FACTORY_BLOB).exists())

    def test_missing_payload_manifest_stops_before_erase(self):
        (self.root / "installer/payload.sha256").unlink()
        self.assert_payload_rejected()

    def test_bad_payload_manifests_stop_before_erase(self):
        first = self.manifest.splitlines()[0]
        for manifest in ('', first + '\n', self.manifest + first + '\n',
                         self.manifest.replace(first[:64], '0' * 63, 1),
                         self.manifest.replace(first[:64], 'z' * 64, 1),
                         self.manifest + 'garbage\n'):
            with self.subTest(manifest=manifest):
                self.put("installer/payload.sha256", manifest)
                self.assert_payload_rejected()

    def test_missing_corrupt_or_truncated_payloads_stop_before_erase(self):
        for image in sorted((self.root / "installer").glob("*.itb")):
            original = image.read_bytes()
            for damage in ('missing', 'corrupt', 'truncated'):
                with self.subTest(image=image.name, damage=damage):
                    if damage == 'missing':
                        image.unlink()
                    elif damage == 'corrupt':
                        image.write_bytes(b'X' + original[1:])
                    else:
                        image.write_bytes(original[:-1])
                    self.assert_payload_rejected()
                    image.write_bytes(original)

    def test_digest_tool_failures_stop_before_erase(self):
        for tool in ('sha256sum', 'awk'):
            with self.subTest(tool=tool):
                # Plausible stdout must not hide the producer's nonzero exit.
                self.stub(tool, 'echo "' + self.manifest.splitlines()[0] + '"\nexit 8\n')
                self.assert_payload_rejected()
                (self.root / 'bin' / tool).unlink()
                (self.root / 'bin' / tool).symlink_to('busybox')

    def test_empty_payload_stops_before_erase(self):
        self.put(f"installer/{SYSTEM}-airoha-an7581-gemtek_w1700k-ubi-initramfs-recovery.itb", b"")
        p = self.run_installer()
        self.assertNotIn("ubiformat", self.calls, p.stdout)
        self.assertIn("Empty required file", p.stdout)

    def test_cancel_and_eof_never_write(self):
        self.stub("ubinfo", "exit 0\n")
        for answer in ["no\n", "", "yes"]:
            with self.subTest(answer=answer):
                p = self.run_installer(answer)
                self.assertEqual(p.returncode, 0, p.stdout)
                self.assertIn("User aborted", p.stdout)
                self.assertEqual(self.calls, "")
                self.assertFalse((self.root / FACTORY_BLOB).exists())

    def test_reboot_failure_stage(self):
        self.stub("reboot", "exit 9\n")
        p = self.run_installer()
        self.assertEqual(p.returncode, 9)
        self.assertIn("stage=reboot", p.stdout)

    def test_dynamic_volume_padding_is_ignored(self):
        # Padding is valid, but copying each volume into tmpfs is not needed.
        raw = (self.root / 'dev/mtd0').read_bytes()
        self.put('dev/mtd0', raw.replace(b'02:11:22:33:44:55', b'02:aB:Cd:Ef:00:55'))
        self.stub("head", "exit 77\n")
        self.stub("ubiupdatevol", 'cp "$2" "$1"\nprintf "\\377\\377" >> "$1"\n')
        p = self.run_installer()
        self.assertIn("Install complete", p.stdout)
        self.assertNotIn("readback failed", p.stdout)
        self.assertFalse((self.root / 'tmp/factory-build/readback.bin').exists())
        factory = (self.root / FACTORY_BLOB).read_bytes()
        self.assertFalse((self.root / 'installer/factory.bin').exists())
        self.assertEqual(len(factory), 0x10000)
        expected = bytearray(0x10000)
        expected[:0x1e00] = b"\x90\x79" + b"E" * (0x1e00 - 2)
        expected[0x5000:0x5006] = bytes.fromhex('02abcdef0055')
        expected[0x6000:0x6006] = bytes.fromhex('021122334466')
        expected[0x7000:0x7003] = b'FAN'
        expected[0x8000:0x8006] = b'SERIAL'
        self.assertEqual(factory, expected)
        self.assertEqual((self.root / 'dev/ubi0_2').read_bytes(), factory + b'\xff\xff')

    def test_hex_conversion_failure_stops_before_erase(self):
        self.stub("sed", "exit 8\n")
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertNotIn("ubiformat", self.calls, p.stdout)
        self.assertIn("stage=read factory data", p.stdout)

    def test_string_conversion_failure_stops_before_erase(self):
        self.stub("hexdump", '''case " $* " in
  *" -n "*|*" -s "*) exec /bin/busybox hexdump "$@";;
  *) exit 8;;
esac
''')
        p = self.run_installer()
        self.assertEqual(p.returncode, 8, p.stdout)
        self.assertNotIn("ubiformat", self.calls, p.stdout)
        self.assertIn("stage=read factory data", p.stdout)

    def test_factory_read_io_failure_reports_backup_conditionally(self):
        for offset, what in ((0x405000, 'EEPROM data'), (0x400000, 'DSD data')):
            with self.subTest(what=what):
                self.stub("dd", f'''case " $* " in
  *" if=/dev/mtd0 "*" skip={offset} "*) exit 7;;
esac
exec /bin/busybox dd "$@"
''')
                p = self.run_installer()
                self.assertEqual(p.returncode, 7, p.stdout)
                self.assertIn("stage=read factory data exit=7", p.stdout)
                self.assertIn(f"{what} read failed at /dev/mtd0 offset 0x{offset:08x}", p.stdout)
                self.assertNotIn("factory partition not found", p.stdout)
                self.assertEqual(self.calls, '', p.stdout)
                self.assertIn("If calibration data is damaged", p.stdout)
                self.assertIn("original backup from this device", p.stdout)
                self.assertNotIn("Factory data could not be validated.", p.stdout)

    def test_factory_ecc_snapshot_rejects_unreadable_or_malformed_counter(self):
        self.stub('hexdump', 'echo probe >> /vendor-reads\nexec /bin/busybox hexdump "$@"\n')
        for when in ('before', 'after'):
            for value in (None, '', '-1\n', ' 4\n', '04\n', '4', '4\n\n', '4\n5\n', '4\0\n'):
                with self.subTest(when=when, value=value):
                    self.put('calls', '')
                    self.put('vendor-reads', '')
                    (self.root / FACTORY_BLOB).unlink(missing_ok=True)
                    self.put(VENDOR_ECC, '4\n')
                    if when == 'before':
                        if value is None:
                            (self.root / VENDOR_ECC).unlink()
                        else:
                            self.put(VENDOR_ECC, value)
                    if value is not None:
                        self.put('next-ecc', value)
                    corrupt = f'rm /{VENDOR_ECC}' if value is None else f'cp /next-ecc /{VENDOR_ECC}'
                    self.stub('dd', f'''if [ "$1" = if=/dev/mtd0 ] && [ "$2" = of=/tmp/factory-build/dsd.bin ]; then
  /bin/busybox dd "$@" || exit $?
  {corrupt if when == 'after' else ':'}
  exit 0
fi
exec /bin/busybox dd "$@"
''')
                    result = self.run_installer()
                    counter = self.root / VENDOR_ECC
                    self.assertEqual(counter.read_text() if counter.exists() else None, value, result.stdout)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn('stage=read factory data', result.stdout)
                    self.assertIn('mtd0/ecc_failures', result.stdout)
                    self.assertEqual(self.calls, '', result.stdout)
                    self.assertFalse((self.root / FACTORY_BLOB).exists())
                    self.assertEqual((self.root / 'vendor-reads').read_text(), 'probe\n' if when == 'after' else '')

    def test_factory_ecc_changes_stop_even_when_vendor_reads_succeed(self):
        for read, count in (('probe', 5), ('eeprom', 5), ('dsd', 5), ('dsd', 0)):
            with self.subTest(read=read, count=count):
                self.put(VENDOR_ECC, '4\n')
                self.put('calls', '')
                (self.root / FACTORY_BLOB).unlink(missing_ok=True)
                self.stub('hexdump', f'''/bin/busybox hexdump "$@" || exit $?
if [ "{read}" = probe ] && [ "$2" = -s ]; then echo {count} > /{VENDOR_ECC}; fi
''')
                self.stub('dd', f'''/bin/busybox dd "$@" || exit $?
case " {read} $* " in
  *" eeprom if=/dev/mtd0 "*" skip={0x405000} "*|*" dsd if=/dev/mtd0 "*" skip={0x400000} "*)
    echo {count} > /{VENDOR_ECC};;
esac
''')
                result = self.run_installer()
                self.assertEqual((self.root / VENDOR_ECC).read_text(), f'{count}\n', result.stdout)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('stage=read factory data', result.stdout)
                self.assertIn('mtd0/ecc_failures changed', result.stdout)
                self.assertIn('original backup from this device', result.stdout)
                self.assertEqual(self.calls, '', result.stdout)
                self.assertFalse((self.root / FACTORY_BLOB).exists())

    def test_probe_io_error_is_not_a_magic_miss_and_does_not_skip(self):
        with (self.root / "dev/mtd0").open("r+b") as f:
            f.seek(0x405000)
            f.write(b"XX")
            f.seek(0x425000)
            f.write(b"\x90\x79" + b"E" * (0x1e00 - 2))
        self.stub("hexdump", '''if [ "$1" = -v ] && [ "$2" = -s ] && [ "$8" = /dev/mtd0 ]; then
  echo "$3" >> /probes
  if [ "$3" = 4214784 ]; then
    case "$(cat /probe_fault)" in
      io) exit 7;;
      short) printf '90'; exit 0;;
    esac
  fi
fi
exec /bin/busybox hexdump "$@"
''')
        probes = self.root / 'probes'
        for fault, status in (('io', 7), ('short', 1)):
            with self.subTest(fault=fault):
                self.put('probe_fault', fault)
                self.put('probes', '')
                failed = self.run_installer()
                self.assertEqual(failed.returncode, status, failed.stdout)
                self.assertEqual(probes.read_text().splitlines(), [str(0x405000)])
                self.assertEqual(self.calls, '', failed.stdout)
                self.assertFalse((self.root / FACTORY_BLOB).exists())
                self.assertIn('EEPROM probe read failed at /dev/mtd0 offset 0x00405000', failed.stdout)
                self.assertNotIn('factory partition not found', failed.stdout)
        self.put('probe_fault', '')
        self.put('probes', '')
        control = self.run_installer()
        self.assertEqual(probes.read_text().splitlines(), [str(0x405000), str(0x425000)])
        self.assertIn('found factory partition at offset 00425000', control.stdout)
        self.assertIn('Install complete', control.stdout)
        self.assertIn('ubiformat /dev/mtd2 -y', self.calls)
        factory = (self.root / FACTORY_BLOB).read_bytes()
        self.assertEqual(factory[:0x1e00], b"\x90\x79" + b"E" * (0x1e00 - 2))

    def test_bad_magic_never_erases(self):
        with (self.root / "dev/mtd0").open("r+b") as f:
            f.seek(0x405000)
            f.write(b"XX")
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.calls, '', p.stdout)
        self.assertIn("factory partition not found", p.stdout)
        self.assertNotIn("read failed at", p.stdout)
        self.assertIn("original backup from this device", p.stdout)

    def test_reboot_return_is_not_success(self):
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Sync complete", p.stdout)
        self.assertIn("reboot returned", p.stdout)
        self.assertIn("Install complete", p.stdout)

    def test_preinit_cancel_shell_exit_does_not_retry(self):
        self.stub("ubinfo", "echo prompt >> /calls\nexit 0\n")
        self.put("bin/sh", '''#!/bin/busybox sh
if [ "$1" = -i ]; then
  if [ -f /shell_seen ]; then kill -TERM "$PPID"; else
    printf seen > /shell_seen
  fi
  exit 0
fi
exec /bin/busybox sh "$@"
''', 0o755)
        p = self.run_installer("no\n", preinit=True)
        self.assertIn("Installer stopped (exit 0)", p.stdout)
        self.assertIn("Still stopped", p.stdout)
        self.assertNotIn("NORMAL_BOOT", p.stdout)
        self.assertEqual(self.calls.count("prompt"), 1)
        self.assertNotIn("ubiformat", self.calls)

    def test_preinit_failure_does_not_boot_normally(self):
        self.put("installer/install.sh", "#!/bin/sh\nexit 7\n", 0o755)
        self.stub("sh", '''if [ "$1" = -i ]; then
  echo DIAGNOSTIC_SHELL
  kill -TERM "$PPID"
  exit 0
fi
exec /bin/busybox sh "$@"
''')
        # Avoid recursive shebang in this one interpreter wrapper.
        p = self.root / "bin/sh"
        p.write_text(p.read_text().replace("#!/bin/sh", "#!/bin/busybox sh", 1))
        p = self.run_installer(preinit=True)
        self.assertIn("Installer stopped (exit 7)", p.stdout)
        self.assertIn("DIAGNOSTIC_SHELL", p.stdout)
        self.assertNotIn("NORMAL_BOOT", p.stdout)

    def test_erase_size_is_bounded_before_shell_arithmetic(self):
        path = 'sys/class/mtd/mtd0/erasesize'
        for value in (None, '', 'invalid', '0', '010', '9999999',
                      '9223372036854775807', '6148914691236517205', '9' * 100):
            with self.subTest(value=value):
                self.put('calls', '')
                (self.root / FACTORY_BLOB).unlink(missing_ok=True)
                if value is None:
                    (self.root / path).unlink()
                else:
                    self.put(path, value + '\n')
                result = self.run_installer()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn('Invalid erase size', result.stdout)
                self.assertIn('stage=read factory data', result.stdout)
                self.assertEqual(self.calls, '', result.stdout)
                self.assertFalse((self.root / FACTORY_BLOB).exists())
        self.put(path, '131072\n')
        for _ in range(2):
            self.put('calls', '')
            result = self.run_installer()
            self.assertIn('Sync complete', result.stdout)
            self.assertIn('reboot returned', result.stdout)
            self.assertIn('ubiformat /dev/mtd2 -y', self.calls)

    def test_erase_geometry_bounds(self):
        self.put("sys/class/mtd/mtd0/erasesize", str(0x200000))
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("EEPROM search exceeds vendor", p.stdout)
        self.assertNotIn("ubiformat", self.calls)

    def test_dsd_short_read(self):
        # Retain EEPROM at the usual offset but expose an input ending one
        # byte early solely for the DSD dd, which must not pad the short read.
        raw = (self.root / 'dev/mtd0').read_bytes()
        self.put('dev/short-dsd', raw[:0x401000 - 1])
        self.stub("dd", '''case " $* " in
  *" of=/tmp/factory-build/dsd.bin "*) shift; set -- if=/dev/short-dsd "$@";;
esac
exec /bin/busybox dd "$@"
''')
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("DSD length", p.stdout)
        self.assertEqual((self.root / 'tmp/factory-build/dsd.bin').read_bytes(), raw[0x400000:0x401000 - 1])
        self.assertEqual(self.calls, '', p.stdout)

    def test_short_factory_blob_stops_before_ubi_mutation(self):
        # A short final block can make dd exit successfully, even with fullblock.
        self.put('dev/zero', bytes(65535))
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('Factory blob length must be 65536 bytes', result.stdout)
        self.assertEqual(self.calls, '', result.stdout)
        self.assertEqual((self.root / FACTORY_BLOB).stat().st_size, 65535)

    def test_short_factory_inputs_stop_before_ubi_mutation(self):
        for name, diagnostic in (('eeprom', 'EEPROM copy mismatch'), ('field', 'Factory field mismatch')):
            with self.subTest(name=name):
                self.stub('dd', f'''if [ "$1" = if=/tmp/factory-build/{name}.bin ]; then
  head -c 2 "${{1#if=}}" > /tmp/short && cat /tmp/short > "${{1#if=}}" || exit 9
fi
exec /bin/busybox dd "$@"
''')
                result = self.run_installer()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(diagnostic, result.stdout)
                self.assertEqual(self.calls, '', result.stdout)

    def test_vendor_reads_are_byte_exact_and_take_one_bounded_block_each(self):
        raw = bytearray((self.root / 'dev/mtd0').read_bytes())
        pattern = bytes(range(256)) * 48
        raw[0x405002:0x406e00] = pattern[:0x1e00 - 2]
        raw[0x400100:0x401000] = pattern[:0xf00]
        self.put('dev/mtd0', raw)
        self.stub('dd', '''case " $* " in
  *" if=/dev/mtd0 "*) printf '%s\\n' "$*" >> /vendor-reads;;
esac
case "$1:$2" in
  if=/dev/zero:of=/tmp/factory-build/factory.bin|if=/tmp/factory-build/eeprom.bin:of=/tmp/factory-build/factory.bin)
    printf '%s\\n' "$*" >> /bulk-writes;;
esac
exec /bin/busybox dd "$@"
''')
        p = self.run_installer()
        self.assertIn('Install complete', p.stdout)
        self.assertEqual((self.root / 'tmp/factory-build/eeprom.bin').read_bytes(), raw[0x405000:0x406e00])
        self.assertEqual((self.root / 'tmp/factory-build/dsd.bin').read_bytes(), raw[0x400000:0x401000])
        self.assertEqual((self.root / 'dev/ubi0_2').read_bytes()[:0x1e00], raw[0x405000:0x406e00])
        reads = [dict(token.split('=', 1) for token in line.split())
                 for line in (self.root / 'vendor-reads').read_text().splitlines()]
        self.assertEqual(reads, [dict(iflag='skip_bytes,fullblock', bs='7680', skip=str(0x405000),
                                     count='1', **{'if': '/dev/mtd0', 'of': '/tmp/factory-build/eeprom.bin'}),
                                 dict(iflag='skip_bytes,fullblock', bs='4096', skip=str(0x400000),
                                     count='1', **{'if': '/dev/mtd0', 'of': '/tmp/factory-build/dsd.bin'})])
        bulk = [dict(token.split('=', 1) for token in line.split())
                for line in (self.root / 'bulk-writes').read_text().splitlines()]
        self.assertEqual([(row['bs'], row['count'], row['iflag']) for row in bulk],
                         [('65536', '1', 'fullblock'), ('7680', '1', 'fullblock')])
        self.assertEqual((self.root / 'dev/ubi0_2').stat().st_size, 65536)

    def test_wrong_layout_stops_before_raw_read(self):
        self.put("sys/class/mtd/mtd2/name", "firmware\n")
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("Unsupported MTD layout", p.stdout)
        self.assertNotIn("ubiformat", self.calls)

    def test_unsupported_ubi_geometry_stops_before_confirmation(self):
        # An incompatible NAND can expose the same partition names and offsets.
        # Keep payloads valid and use the real BusyBox shell with inert devices.
        base = {'erasesize': '131072', 'writesize': '2048'}
        for sizes in ({'erasesize': '262144', 'writesize': '4096'},
                      {'erasesize': '262144'}, {'writesize': '4096'},
                      {'writesize': None}, {'erasesize': 'unknown'}):
            with self.subTest(sizes=sizes):
                for name, value in (base | sizes).items():
                    path = f'sys/class/mtd/mtd2/{name}'
                    if value is None:
                        (self.root / path).unlink()
                    else:
                        self.put(path, value + '\n')
                self.put('calls', '')
                p = self.run_installer('no\n')
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn('Unsupported UBI NAND geometry', p.stdout)
                self.assertIn('stage=validate layout', p.stdout)
                self.assertNotIn('Initialize/reinstall', p.stdout)
                self.assertFalse((self.root / 'tmp/factory-build').exists())
                self.assertEqual(self.calls, '')
        for name, value in base.items():
            self.put(f'sys/class/mtd/mtd2/{name}', value + '\n')
        p = self.run_installer('no\n')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('Initialize/reinstall', p.stdout)
        self.assertEqual(self.calls, '')

    def test_mtd_numeric_fields_must_be_valid(self):
        for field, value in [("size", ""), ("offset", "invalid")]:
            with self.subTest(field=field):
                self.put("sys/class/mtd/mtd2/size", str(0x1b700000) + "\n")
                self.put("sys/class/mtd/mtd2/offset", str(0x700000) + "\n")
                self.put("calls", "")
                self.put(f"sys/class/mtd/mtd2/{field}", value + "\n")
                p = self.run_installer()
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("Unsupported MTD layout", p.stdout)
                self.assertNotIn("ubiformat", self.calls)

    def test_overflowing_mtd_numbers_never_erase(self):
        for field in ["size", "offset"]:
            with self.subTest(field=field):
                self.put("sys/class/mtd/mtd2/size", str(0x1b700000) + "\n")
                self.put("sys/class/mtd/mtd2/offset", str(0x700000) + "\n")
                self.put("calls", "")
                self.put(f"sys/class/mtd/mtd2/{field}", "9" * 100 + "\n")
                p = self.run_installer()
                self.assertNotIn("ubiformat", self.calls, p.stdout)
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("Unsupported MTD layout: mtd2", p.stdout)

    def test_recovery_readback(self):
        for damage, command in (
            ('mismatch', 'printf X | dd of="$1" bs=1 conv=notrunc'),
            ('short', 'head -c $(($(wc -c < "$2") - 1)) "$2" > "$1"'),
            ('io', 'rm "$1" && mkdir "$1"'),  # cmp can open it, but read() fails.
        ):
            with self.subTest(damage=damage):
                volume = self.root / 'dev/ubi0_3'
                if volume.is_dir():
                    volume.rmdir()
                self.put('dev/ubi0_3', b'')
                self.put('calls', '')
                self.stub('ubiupdatevol', f'''echo "ubiupdatevol $1" >> /calls
cp "$2" "$1" || exit $?
[ "$1" = /dev/ubi0_3 ] || exit 0
{command}
''')
                p = self.run_installer()
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn('UBI readback failed: /dev/ubi0_3', p.stdout)
                self.assertRegex(p.stdout, {'mismatch': 'differ', 'short': 'EOF',
                                             'io': 'I/O error|Is a directory'}[damage])
                self.assertIn('stage=write recovery', p.stdout)
                self.assertIn('ubiupdatevol /dev/ubi0_3', self.calls)
                self.assertNotIn('nand_upgrade_fit', self.calls)
                self.assertNotIn('reboot', self.calls)

    def test_fit_readback_uses_discovered_volume(self):
        self.put("lib/upgrade/nand.sh", '''nand_upgrade_fit() { printf bad > /dev/ubi0_7; }
nand_find_ubi() { echo ubi0; }
nand_find_volume() { echo ubi0_7; }
''')
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("UBI readback failed: /dev/ubi0_7", p.stdout)

    def test_corrupt_readback_stops(self):
        self.stub("ubiupdatevol", 'echo update >> /calls\nprintf bad > "$1"\n')
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("UBI readback failed: /dev/ubi0_2", p.stdout)
        self.assertNotIn("nand_upgrade_fit", self.calls)

    def test_write_failure_reports_stage(self):
        self.stub("ubiupdatevol", 'exit 7\n')
        p = self.run_installer()
        self.assertEqual(p.returncode, 7)
        self.assertIn("stage=write factory", p.stdout)
        self.assertNotIn("nand_upgrade_fit", self.calls)
        self.assertNotIn("Install complete", p.stdout)

    def test_valid_magic_reaches_write(self):
        p = self.run_installer()
        self.assertIn("ubiupdatevol", self.calls, p.stdout)
        self.assertIn("sleep 5", self.calls, p.stdout)
        self.assertIn("reboot returned", p.stdout)

    def test_short_eeprom_stops_before_erase(self):
        raw = (self.root / 'dev/mtd0').read_bytes()
        with (self.root / "dev/mtd0").open("r+b") as f:
            f.truncate(0x406e00 - 1)
        p = self.run_installer()
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("EEPROM length", p.stdout)
        self.assertEqual((self.root / 'tmp/factory-build/eeprom.bin').read_bytes(), raw[0x405000:0x406e00 - 1])
        self.assertEqual(self.calls, '', p.stdout)


if __name__ == "__main__":
    unittest.main()
