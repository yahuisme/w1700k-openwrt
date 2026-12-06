"""Shared profile injection/defaults contract, executed in isolated directories."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from test_defaults_cleanup import CALLER
from workflow_fixture import build_job

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / 'user/default'
from patch_source import PATCHES


class ProfileContract(unittest.TestCase):
    def test_overlay_and_regdb_copy(self):
        text = (PROFILE / 'custom.sh').read_text()
        commands = [line for line in text.splitlines()
                    if line.startswith('cp ') and ('$PATCH_DIR/tree/.' in line or '610-' in line)]
        self.assertEqual(len(commands), 2)
        self.assertIn('--no-preserve=ownership', commands[0])
        self.assertIn('610-w1700k-power-30.patch', commands[1])
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'package/firmware/wireless-regdb/patches').mkdir(parents=True)
            subprocess.run(['bash', '-ec', '\n'.join(commands)], cwd=work,
                           env=dict(os.environ, DK_PROFILE=str(PROFILE), PATCH_DIR=str(PATCHES)), check=True)
            for source in (PATCHES / 'tree').rglob('*'):
                if source.is_file():
                    self.assertEqual(source.read_bytes(), (work / source.relative_to(PATCHES / 'tree')).read_bytes())
            self.assertEqual((PATCHES / 'patches/610-w1700k-power-30.patch').read_bytes(),
                             (work / 'package/firmware/wireless-regdb/patches/610-w1700k-power-30.patch').read_bytes())

    def test_no_unimplemented_fq_override(self):
        self.assertFalse((PROFILE / 'files/etc/sysctl.d/10-bbr.conf').exists())
        self.assertIn('CONFIG_PACKAGE_kmod-tcp-bbr=y', (PROFILE / 'config.diff').read_text().splitlines())

    def test_workflow_installs_rootfs_overlay(self):
        block = next(s['run'] for s in build_job()['steps']
                     if s.get('id') == 'inputs')
        commands = [line.strip() for line in block.splitlines()
                    if line.strip().startswith('cp ') and '$DK_PROFILE/files/' in line]
        self.assertEqual(len(commands), 1)
        self.assertNotIn('$DK_PROFILE/tree/', block)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['bash', '-ec', commands[0]], cwd=tmp,
                           env=dict(os.environ, DK_PROFILE=str(PROFILE)), check=True)
            for source in (PROFILE / 'files').rglob('*'):
                if source.is_file():
                    copied = Path(tmp) / 'files' / source.relative_to(PROFILE / 'files')
                    self.assertEqual(source.read_bytes(), copied.read_bytes())

    def test_defaults_policy(self):
        text = (PROFILE / 'files/etc/uci-defaults/99-w1700k-defaults').read_text()
        self.assertIn("wuci -q set dhcp.lan.dhcpv6='disabled'", text)
        self.assertIn("wuci -q set dhcp.lan.ra='server'", text)
        self.assertIn('wuci() { uci -P "$STAGE" "$@" || exit 1; }', text)
        self.assertNotIn('wuci -q delete wireless.${IFACE_', text)

    def test_migration_failure_is_not_marked_applied_by_boot(self):
        script = PROFILE / 'files/etc/uci-defaults/90-bridge-hw-offload'
        for failure in ('read', 'delete', 'commit', 'fsync', 'remove'):
            with self.subTest(failure=failure):
                # Only inert functions are invoked: never change the host's UCI/files.
                wrapper = '''
uci() {
    case "$*" in
        '-q show firewall')
            [ "$FAILURE" != read ] || return 7
            printf '%s\\n' 'firewall.bridge_flow_offload=include'
            ;;
        '-q delete firewall.bridge_flow_offload')
            [ "$FAILURE" != delete ] || return 7
            ;;
        'commit firewall') [ "$FAILURE" != commit ] ;;
        *) return 9 ;;
    esac
}
rm() { [ "$FAILURE" != remove ]; }
sync() { :; }
fsync() { [ "$*" = '/etc/config/firewall /etc/config' ] && [ "$FAILURE" != fsync ]; }
if ( . "$1" ); then
    printf '%s\\n' APPLIED
else
    printf '%s\\n' RETRY
fi
'''
                result = subprocess.run(['busybox', 'ash', '-c', wrapper, 'boot', str(script)],
                                        env=dict(os.environ, FAILURE=failure), capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, 'RETRY\n', result.stderr)

    def test_migration_without_legacy_section_succeeds(self):
        script = PROFILE / 'files/etc/uci-defaults/90-bridge-hw-offload'
        wrapper = '''
uci() {
    case "$*" in
        '-q show firewall') printf '%s\\n' 'firewall.defaults=defaults' ;;
        'commit firewall') return 0 ;;
        *) return 9 ;;
    esac
}
rm() { return 0; }
fsync() { [ "$*" = '/etc/config/firewall /etc/config' ]; }
if ( . "$1" ); then echo APPLIED; else echo RETRY; fi
'''
        result = subprocess.run(['busybox', 'ash', '-c', wrapper, 'boot', str(script)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'APPLIED\n', result.stderr)

    def test_bridge_migration_retries_durability_after_named_commit(self):
        script = PROFILE / 'files/etc/uci-defaults/90-bridge-hw-offload'
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            target = work / script.name
            target.write_bytes(script.read_bytes())
            # A commit can be visible to UCI before the file and rename are durable.
            caller = CALLER.replace(' . /lib/functions/system.sh\n', '').replace('/etc/uci-defaults', '.')
            wrapper = r'''
uci() {
    case "$*" in
        '-q show firewall')
            if [ -f staged ] || [ -f committed ]; then echo 'firewall.defaults=defaults'
            else echo 'firewall.bridge_flow_offload=include'; fi ;;
        '-q delete firewall.bridge_flow_offload') : > staged ;;
        'commit firewall')
            [ "$FAILURE" != commit ] || return 7
            [ ! -f staged ] || { : > committed; command rm -f staged; } ;;
        commit) return 0 ;;  # Bulk commit can mask a package failure.
        *) return 9 ;;
    esac
}
sync() { :; }
fsync() {
    [ "$*" = '/etc/config/firewall /etc/config' ] && [ -f committed ] || return 9
    [ "$FAILURE" != fsync-file ] || return 7
    : > file-flushed
    [ "$FAILURE" != fsync-dir ] || return 7
    : > durable
}
ls() { [ ! -f "$SCRIPT" ] || printf '%s\n' "$SCRIPT"; }
rm() {
    case "$*" in
        "-f $SCRIPT") command rm -f -- "$SCRIPT" ;;
        '-f /usr/share/bridge-flow-offload/apply-rules.sh '*)
            [ -f durable ] || return 7
            : > cleaned ;;
    esac
}
''' + caller + '\nuci_apply_defaults\n'
            for failure in ('commit', 'fsync-file', 'fsync-dir', ''):
                result = subprocess.run(['busybox', 'ash', '-c', wrapper], cwd=work,
                                        env=dict(os.environ, FAILURE=failure, SCRIPT=target.name),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((work / 'committed').exists(), failure != 'commit')
                self.assertEqual(target.exists(), bool(failure))
                self.assertEqual((work / 'file-flushed').exists(), failure in ('fsync-dir', ''))
                self.assertEqual((work / 'durable').exists(), not failure)
                self.assertEqual((work / 'cleaned').exists(), not failure)

    def test_union_migration_cleanup(self):
        text = (PROFILE / 'files/etc/uci-defaults/90-bridge-hw-offload').read_text()
        paths = ['/usr/share/bridge-flow-offload/apply-rules.sh',
                 '/etc/hotplug.d/iface/51-bridge-flow-offload',
                 '/etc/hotplug.d/iface/51-bridge-hw-offload',
                 '/etc/hotplug.d/net/50-bridge-hw-offload',
                 '/usr/share/nftables.d/ruleset-post/30-bridge-offload.nft']
        with tempfile.TemporaryDirectory() as tmp:
            for name in paths:
                self.assertIn(name, text)
                target = Path(tmp + name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch()
                text = text.replace(name, tmp + name)
            wrapper = r'''
uci() {
    case "$*" in
        '-q show firewall') printf '%s\n' 'firewall.bridge_flow_offload=include' ;;
        '-q delete firewall.bridge_flow_offload') printf '%s\n' "$*" ;;
        'commit firewall') return 0 ;;
        *) return 9 ;;
    esac
}
fsync() { [ "$*" = '/etc/config/firewall /etc/config' ]; }
'''
            for _ in range(2):
                result = subprocess.run(['busybox', 'ash', '-c', wrapper + text], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('-q delete firewall.bridge_flow_offload', result.stdout)
                self.assertTrue(all(not Path(tmp + name).exists() for name in paths))


if __name__ == '__main__':
    unittest.main()
