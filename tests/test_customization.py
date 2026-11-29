"""Exercise Aurora defaults through native boot and UCI in a private chroot."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_defaults_cleanup import CALLER, JOURNAL_ORDER, MKDIR_STUB, RECORD_JOURNAL_RENAME, SYNC_STUB

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ROOT / 'user/default/files/etc/uci-defaults'
AURORA = '99-w1700k-aurora'
MAIN = '99-w1700k-defaults'
NAV = 'aurora.theme.nav_type'
RADIUS = 'aurora.theme.struct_radius_base'


class AuroraDefaultsTests(unittest.TestCase):
    def run_boot(self, *, retained=None, section='aurora', fault='', main=False, already=False,
                 edit_after_failure=False, interrupt_retirement=False, early_reboot=None,
                 initialize_later=False):
        self.assertEqual(os.geteuid(), 0, 'isolated chroot requires root')
        uci = os.environ.get('DEFAULTS_UCI') or shutil.which('uci')
        if not uci:
            self.fail('source /opt/test-tools/env.sh (native UCI required)')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('bin', 'sbin', 'etc/config', 'etc/uci-defaults', 'lib/functions',
                         'tmp/.uci', 'var/run/uci', 'dev'):
                (root / name).mkdir(parents=True)
            for binary, destination in (('/usr/bin/busybox', 'bin/busybox'), (uci, 'sbin/uci-real')):
                shutil.copy2(binary, root / destination)
                for token in subprocess.check_output(['ldd', binary], text=True).split():
                    if token.startswith('/') and Path(token).is_file():
                        target = root / token.lstrip('/')
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(token, target)
            for applet in ('sh', 'ls', 'basename', 'rm', 'sed', 'mktemp', 'cp', 'cat', 'ln', 'sha256sum'):
                (root / 'bin' / applet).symlink_to('busybox')
            for name in ('dev/null', 'lib/functions/system.sh'):
                (root / name).touch()
            for name, text in {
                'bin/sync': SYNC_STUB,
                'bin/mkdir': MKDIR_STUB,
                'bin/mv': '#!/bin/sh\n' + RECORD_JOURNAL_RENAME + '''if [ "$3" = /tmp/.uci/aurora ]; then
    case "$FAULT" in
        publish|missing-source)
            echo "$FAULT" >> /faults
            [ "$FAULT" = missing-source ] || exit 1
            rm "$2" || exit 1;;
        before-*)
            echo "$FAULT" >> /faults
            kill -"${FAULT#before-}" "$PPID"
            exit 1;;
        after-*|nonzero-after)
            /bin/busybox mv "$@" || exit $?
            echo "$FAULT" >> /faults
            [ "$FAULT" != nonzero-after ] || exit 1
            kill -"${FAULT#after-}" "$PPID"
            exit 0;;
    esac
fi
exec /bin/busybox mv "$@"
''',
                'sbin/uci': '''#!/bin/sh
printf '%s\\n' "$*" >> /calls
# Fail just the targeted set; all real changes (and native boot's commit)
# otherwise go through the installed UCI binary and its delta directories.
if [ "$FAULT" = commit-aurora ]; then
    case "$*" in
        'commit aurora') echo "$FAULT" >> /faults; exit 1;;
        'commit') exec /sbin/uci-real commit system;;
    esac
fi
for arg; do
    if [ -n "$FAULT" ] && [ "${arg%%=*}" = "$FAULT" ]; then
        printf '%s\\n' "$FAULT" >> /faults
        exit 1
    fi
done
exec /sbin/uci-real "$@"
''',
            }.items():
                path = root / name
                path.write_text(text)
                path.chmod(0o755)
            configs = {
                'aurora': (f"config {section} 'theme'\n"
                           "option nav_type 'mega-menu'\noption struct_radius_base '0.5rem'\n"
                           "option light_brand '#0086bf'\noption toolbar_enabled '1'\n") if section else '',
                'system': "config system 'main'\noption hostname 'operator'\n",
                'network': "config interface 'lan'\noption ipaddr '192.168.1.1'\n",
                'wireless': ''.join(f"config wifi-device 'radio{n}'\noption band '{band}'\n"
                                    for n, band in enumerate(('2g', '5g', '6g'))),
                'dhcp': "config dhcp 'lan'\n", 'luci': "config core 'main'\n",
                'firewall': "config defaults\noption flow_offloading_hw '0'\n",
            }
            if already:
                configs['aurora'] = (configs['aurora'].replace("'mega-menu'", "'sidebar'")
                                     .replace("'0.5rem'", "'0.125rem'"))
            for name, text in configs.items():
                (root / 'etc/config' / name).write_text(text)
            if section:
                (root / 'tmp/.uci/aurora').write_text("aurora.theme.toolbar_enabled='0'\n")
            (root / 'tmp/.uci/system').write_text("system.main.description='earlier-default'\n")
            scripts = root / 'etc/uci-defaults'
            shutil.copy2(DEFAULTS / AURORA, scripts)
            if main:
                shutil.copy2(DEFAULTS / MAIN, scripts)
            if retained:
                (root / retained.lstrip('/')).touch()
            caller = CALLER
            if os.environ.get('DEFAULTS_BOOT_SOURCE'):
                source = Path(os.environ['DEFAULTS_BOOT_SOURCE']).read_text()
                caller = source[source.index('uci_apply_defaults() {'):source.index('\nboot() {')]
            caller = '''rm() {
    if [ "$INTERRUPT_RETIREMENT" = 1 ]; then
        case "$*" in
            '-f /etc/uci-defaults/99-w1700k-aurora'|'-f 99-w1700k-aurora') return 1;;
        esac
    fi
    command rm "$@"
}
''' + caller
            (root / 'boot-caller').write_text(caller + '\nuci_apply_defaults\n')
            env = dict(os.environ, PATH='/sbin:/bin', FAULT=fault)

            def sh(code):
                return subprocess.run(['/usr/sbin/chroot', str(root), '/bin/sh', '-c', code],
                                      env=env, capture_output=True, text=True, check=True).stdout

            before = sh('/sbin/uci-real show')
            sh('. /boot-caller')
            if not retained and not fault and section == 'aurora' and not already:
                self.assertEqual((root / 'journal-order').read_text().splitlines()[:len(JOURNAL_ORDER)],
                                 JOURNAL_ORDER)
            after = sh('/sbin/uci-real show')
            calls = (root / 'calls').read_text().splitlines()
            exists = (scripts / AURORA).exists()
            if initialize_later:
                self.assertTrue(exists, calls)
                self.assertEqual(after, before)
                sh("uci set aurora.theme=aurora && uci commit aurora")
                sh('. /boot-caller')
                self.assertEqual(sh(f'uci get {RADIUS}').strip(), '0.125rem')
                self.assertFalse((scripts / AURORA).exists())
                return
            if early_reboot is not None:
                self.assertEqual(exists, bool(fault and fault != 'origin-mkdir'), calls)
                if fault:
                    self.assertEqual(after, before)
                    events = 'fault-events' if fault in ('origin-sync', 'origin-mkdir') else 'faults'
                    self.assertEqual((root / events).read_text().splitlines(), [fault])
                if fault == 'origin-sync':
                    self.assertEqual(calls, ['-q get aurora.theme', '-q -N export aurora', 'commit'])
                if fault == 'origin-mkdir':
                    self.assertEqual(calls, ['-q get aurora.theme', 'commit'])
                shutil.rmtree(root / 'tmp/.uci')
                (root / 'tmp/.uci').mkdir()
                env['FAULT'] = ''
                if early_reboot in ('committed', 'live'):
                    sh(f"uci set {RADIUS}='0.75rem'")
                    if early_reboot == 'committed':
                        sh('uci commit aurora')
                    else:
                        self.assertIn('0.75rem', sh('uci changes aurora'))
                sh('. /boot-caller')
                radius = {'unchanged': '0.125rem', 'incomplete': '0.5rem'}.get(early_reboot, '0.75rem')
                self.assertEqual(sh(f'uci get {RADIUS}').strip(), radius)
                self.assertEqual(sh('uci get aurora.theme.toolbar_enabled').strip(), '0')
                self.assertFalse((scripts / AURORA).exists())
                self.assertFalse((root / 'etc/.w1700k-aurora-origin').exists())
                return
            if fault == 'commit-aurora':
                self.assertTrue(exists, calls)
                self.assertIn('commit aurora', calls)
                self.assertIn("option nav_type 'mega-menu'", (root / 'etc/config/aurora').read_text())
                shutil.rmtree(root / 'tmp/.uci')
                (root / 'tmp/.uci').mkdir()
                env['FAULT'] = ''
                if edit_after_failure:
                    sh("uci set aurora.theme.struct_radius_base='0.75rem' && uci commit aurora")
                saved = (root / 'etc/config/aurora').read_bytes()
                if interrupt_retirement:
                    env['INTERRUPT_RETIREMENT'] = '1'
                    sh('. /boot-caller || :')
                    self.assertTrue((scripts / AURORA).exists())
                    self.assertTrue((root / 'etc/.w1700k-aurora-retry').is_dir())
                    env['INTERRUPT_RETIREMENT'] = '0'
                sh('. /boot-caller')
                if edit_after_failure:
                    self.assertEqual((root / 'etc/config/aurora').read_bytes(), saved)
                else:
                    self.assertIn("option nav_type 'sidebar'", (root / 'etc/config/aurora').read_text())
                self.assertFalse((scripts / AURORA).exists())
                self.assertFalse((root / 'etc/.w1700k-aurora-retry').exists())
            self.assertEqual(sh('/sbin/uci-real changes'), '')
            self.assertEqual(list((root / 'tmp').glob('w1700k-aurora.*')), [])
            if fault:
                faults = root / 'faults'
                self.assertTrue(faults.exists(), f'fault not reached: {fault}')
                self.assertEqual(faults.read_text().splitlines(), [fault])
            if not exists:
                # An already applied script must not run again on later boots.
                sh('. /boot-caller')
                self.assertEqual(sh('/sbin/uci-real show'), after)
                self.assertEqual((root / 'calls').read_text().splitlines(), calls)
            return before, after, calls, exists

    def test_after_package_initialization_only_two_defaults_change(self):
        self.assertGreater(AURORA, '80_aurora')
        before, after, _, exists = self.run_boot()
        self.assertEqual(after, before.replace("nav_type='mega-menu'", "nav_type='sidebar'")
                         .replace("struct_radius_base='0.5rem'", "struct_radius_base='0.125rem'"))
        self.assertIn("aurora.theme.toolbar_enabled='0'", after)
        self.assertIn("system.main.description='earlier-default'", after)
        self.assertFalse(exists)

    def test_retained_upgrade_is_untouched_before_any_uci_access(self):
        for marker in ('/sysupgrade.tgz', '/tmp/sysupgrade.tar'):
            with self.subTest(marker=marker):
                before, after, calls, exists = self.run_boot(retained=marker, main=True)
                self.assertEqual(after, before)
                self.assertEqual(calls, ['commit'])
                self.assertFalse(exists)

    def test_missing_or_unknown_section_is_not_created_or_overwritten(self):
        for section in ('', 'unknown'):
            with self.subTest(section=section):
                before, after, calls, exists = self.run_boot(section=section)
                self.assertEqual(after, before)
                self.assertTrue(exists)
                self.assertFalse(any(' set ' in call for call in calls))

    def test_failed_writes_are_not_committed_and_script_is_retained(self):
        for key in (NAV, RADIUS):
            with self.subTest(key=key):
                before, after, _, exists = self.run_boot(fault=key)
                self.assertEqual(after, before)
                self.assertTrue(exists)

    def test_early_failure_retries_only_untouched_aurora(self):
        for fault, state in (('', 'committed'), (RADIUS, 'committed'), (RADIUS, 'unchanged'),
                             ('publish', 'committed'), ('publish', 'unchanged'), (RADIUS, 'live'),
                             ('origin-sync', 'incomplete'), ('origin-mkdir', 'committed')):
            with self.subTest(fault=fault, state=state):
                self.run_boot(fault=fault, early_reboot=state)

    def test_uninitialized_aurora_can_initialize_on_later_boot(self):
        self.run_boot(section='', initialize_later=True)

    def test_failed_aurora_commit_retains_defaults_for_retry(self):
        for edited in (False, True):
            with self.subTest(edited=edited):
                self.run_boot(fault='commit-aurora', edit_after_failure=edited)

    def test_interrupted_retirement_does_not_regenerate_aurora_defaults(self):
        self.run_boot(fault='commit-aurora', edit_after_failure=True, interrupt_retirement=True)

    def test_main_defaults_preserve_aurora_publication_or_failed_transaction(self):
        for fault in ('', RADIUS):
            with self.subTest(fault=fault):
                _, after, _, exists = self.run_boot(fault=fault, main=True)
                self.assertIn("system.main.hostname='W1700K'", after)
                self.assertIn("network.lan.ipaddr='192.168.8.1/24'", after)
                self.assertIn("aurora.theme.toolbar_enabled='0'", after)
                self.assertIn("system.main.description='earlier-default'", after)
                self.assertIn(f"{NAV}='{'mega-menu' if fault else 'sidebar'}'", after)
                self.assertIn(f"{RADIUS}='{'0.5rem' if fault else '0.125rem'}'", after)
                self.assertEqual(exists, bool(fault))

    def test_failed_publication_keeps_earlier_deltas_and_script(self):
        for fault in ('publish', 'missing-source', 'before-HUP', 'before-INT', 'before-TERM'):
            with self.subTest(fault=fault):
                before, after, _, exists = self.run_boot(fault=fault)
                self.assertEqual(after, before)
                self.assertTrue(exists)

    def test_report_success_if_publication_happened_before_signal_or_mv_error(self):
        for fault in ('after-HUP', 'after-INT', 'after-TERM', 'nonzero-after'):
            with self.subTest(fault=fault):
                _, after, _, exists = self.run_boot(fault=fault)
                self.assertIn(f"{NAV}='sidebar'", after)
                self.assertIn(f"{RADIUS}='0.125rem'", after)
                self.assertIn("aurora.theme.toolbar_enabled='0'", after)
                self.assertFalse(exists)

    def test_already_correct_settings_do_not_require_a_delta_file(self):
        before, after, _, exists = self.run_boot(already=True)
        self.assertEqual(after, before)
        self.assertFalse(exists)


if __name__ == '__main__':
    unittest.main()
