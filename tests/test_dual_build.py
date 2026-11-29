"""Single-entry dual-distribution build and isolation contracts."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import yaml
from workflow_fixture import WORKFLOW, build_job, distribution_inputs

ROOT = Path(__file__).resolve().parents[1]


class DualBuildTests(unittest.TestCase):
    def test_explicit_distributions_run_serially_without_failure_cascade(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/W1700K.yaml').read_text())
        self.assertEqual(list(workflow['jobs']), ['openwrt', 'immortalwrt'])
        first, second = workflow['jobs'].values()
        self.assertNotIn('needs', first)
        self.assertNotIn('if', first)
        self.assertEqual(second['needs'], 'openwrt')
        self.assertEqual(second['if'], "${{ !cancelled() && needs.openwrt.result != 'cancelled' }}")
        for system, job in workflow['jobs'].items():
            self.assertNotIn('uses', job)
            self.assertEqual(job['env']['SYSTEM'], system)
            self.assertNotIn('strategy', job)
        self.assertEqual(workflow['concurrency'], {'group': 'w1700k-cache', 'cancel-in-progress': False})

    def test_single_workflow_has_flat_job_names_and_shared_steps(self):
        entry = yaml.safe_load((ROOT / '.github/workflows/W1700K.yaml').read_text())
        self.assertEqual(entry['name'], 'W1700K Firmware')
        self.assertEqual(set(entry.get('on', entry.get(True))), {'workflow_dispatch', 'schedule'})
        self.assertFalse((ROOT / '.github/workflows/build-firmware.yaml').exists())
        first, second = entry['jobs'].values()
        self.assertIs(first['steps'], second['steps'], 'one native YAML anchor, not copied build logic')
        for system, job in entry['jobs'].items():
            title = {'openwrt': 'OpenWrt', 'immortalwrt': 'ImmortalWrt'}[system]
            self.assertEqual(job['name'], title + ' build firmware')
            self.assertNotIn('/', job['name'])
            self.assertEqual(job['env']['DISTRO_TITLE'], title)
            self.assertEqual(job['runs-on'], 'ubuntu-24.04-arm')
            self.assertEqual(job['steps'][0]['uses'], 'actions/checkout@v7')
            self.assertNotIn('ref', job['steps'][0].get('with', {}))

    def test_failure_and_cancellation_conditions(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/W1700K.yaml').read_text())
        expression = workflow['jobs']['immortalwrt']['if']
        self.assertTrue(expression.startswith('${{ ') and expression.endswith(' }}'))
        expression = expression[4:-3]
        for cancelled in (False, True):
            for result in ('success', 'failure', 'cancelled', 'skipped'):
                with self.subTest(cancelled=cancelled, result=result):
                    condition = expression.replace('!cancelled()', str(not cancelled))
                    condition = condition.replace('needs.openwrt.result', repr(result)).replace('&&', ' and ')
                    # Evaluate only the checked-in condition with fixed local values.
                    actual = eval(condition, {'__builtins__': {}})
                    self.assertEqual(actual, not cancelled and result != 'cancelled')

    def test_immortal_profile_and_installer_are_selected_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('user', 'installer', 'scripts'):
                shutil.copytree(ROOT / name, root / name)
            before = (root / 'user/default/files').readlink() if (root / 'user/default/files').is_symlink() else None
            result = subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', 'immortalwrt'],
                                    cwd=root, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            profile = json.loads((root / 'user/default/build.json').read_text())
            self.assertEqual(profile['system'], 'immortalwrt')
            self.assertTrue(all(name.startswith('immortalwrt-') for name in profile['images']))
            self.assertEqual((root / 'user/default/config.diff').read_bytes(),
                             (root / 'user/immortalwrt/config.diff').read_bytes())
            script = (root / 'installer/files/installer/install.sh').read_text()
            self.assertIn('/immortalwrt-airoha-an7581-', script)
            self.assertNotIn('/openwrt-airoha-an7581-', script)
            self.assertIn('REPO_BRANCH="master"', (root / 'user/default/settings.ini').read_text())
            self.assertTrue((root / 'user/default/files/etc/uci-defaults/99-w1700k-defaults').is_file())
            self.assertIsNone(before)


    def test_selected_cache_namespaces_match_inputs_and_protect_peer(self):
        rows = distribution_inputs()
        namespaces = []
        for row in rows:
            with self.subTest(system=row['system']), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in ('user', 'installer', 'scripts'):
                    shutil.copytree(ROOT / name, root / name)
                subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', row['system']],
                               cwd=root, check=True)
                profile = json.loads((root / 'user/default/build.json').read_text())
                for tier in ('tc', 'cc', 'dl'):
                    self.assertEqual(profile['cache_prefix'][tier], row[tier])
                    namespaces.append(row[tier])
                program = "import scripts.cache_helper as h; import json; print(json.dumps(list(h.SLOTS)))"
                got = subprocess.check_output(['/usr/bin/python3', '-c', program], cwd=root, text=True)
                self.assertEqual(set(json.loads(got)), {row[tier] for tier in ('tc', 'cc', 'dl', 'tb')})
        self.assertEqual(len(namespaces), len(set(namespaces)))
        self.assertFalse(any(a.startswith(b) for a in namespaces for b in namespaces if a != b))


    def test_selection_preserves_migrated_runtime_payloads(self):
        # Frozen from the final standalone ImmortalWrt recipe, not a live sibling checkout.
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('user', 'installer', 'scripts'):
                shutil.copytree(ROOT / name, root / name)
            subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', 'immortalwrt'],
                           cwd=root, check=True)
            script = (root / 'user/default/custom.sh').read_text()
            # Exclude only the separately replayed distro-local firewall4 block.
            start = '\n# Refresh the ImmortalWrt FullCone patch for firewall4 3722eadc.\n'
            end = '# End firewall4 patch refresh.\n'
            self.assertEqual(script.count(start), 1)
            self.assertEqual(script.count(end), 1)
            script = script[:script.index(start)] + script[script.index(end) + len(end):]
            local_patches = ('# Required patches are versioned with the firmware workflow.\n'
                             'PATCH_DIR="$DK_USER/w1700k-patches"\n')
            self.assertEqual(script.count(local_patches), 1)
            script = script.replace(local_patches,
                                    '# Required patches share the applications\' exact packages checkout.\n'
                                    'PATCH_DIR="$PKG_REPO/w1700k-patches"\n', 1)
            script = script.replace('# Shared 610 replaces the upstream CN/US customization.',
                                    '# Shared 610 covers the CN/US customization previously provided by 600.')
            # Normalize only explicitly reviewed post-migration additions.
            # Remove only the independently replayed native-fix integration.
            native_start = '# The backports are reviewed only'
            native_end = '# Backport the reviewed ttyd event loop fix.\n'
            native = script[script.index(native_start):script.index(native_end)]
            self.assertEqual(script.count(native), 1)
            script = script.replace(native, '', 1)
            ttyd_start = '# Backport the reviewed ttyd event loop fix.\n'
            overlay_start = '# Preserve buildroot ownership when copying the patch overlay.\n'
            self.assertEqual(script.count(ttyd_start), 1)
            hook = script.split(ttyd_start, 1)[1].split(overlay_start, 1)[0]
            script = script.replace(ttyd_start + hook + overlay_start, overlay_start, 1)
            for payload in (
                'patches/003-airoha-fan-init.patch',
                'patches/004-airoha-reset-initialize-value.patch',
                'patches/005-eip93-cbc-dependency.patch',
                'tree/package/kernel/mt76/patches/915-mt76-npu-rx-packet-reassembly.patch',
                'tree/package/kernel/mt76/patches/916-mt76-radiotap-tlv-header.patch',
                'tree/package/kernel/mt76/patches/917-mt76-amsdu-subframe-header.patch',
                'tree/package/kernel/mt76/patches/918-mt76-amsdu-station-cleanup.patch',
                'tree/package/kernel/mt76/patches/919-mt76-amsdu-phy-cleanup.patch',
                'tree/target/linux/airoha/patches-6.18/925-net-airoha-npu-fix-mailbox-notification-ordering.patch',
                'patches/921-wifi-fractional-txpower.patch',
                'patches/110-run-libuv-loop.patch',
                'tree/package/kernel/mt76/patches/914-mt76-mt7996-free-rro-drop-buffers.patch',
                'tree/package/network/utils/iwinfo/patches/998-fix-multi-radio-scan.patch',
                'tree/package/system/procd/patches/001-watchdog-reconcile-timeout.patch',
            ):
                # The last preflight member owns the shell loop delimiter.
                last = '    ' + payload + '; do\n'
                continued = '    ' + payload + ' \\\n'
                self.assertEqual(script.count(last) + script.count(continued), 1, payload)
                if last in script:
                    script = script.replace(' \\\n' + last, '; do\n', 1)
                else:
                    script = script.replace(continued, '', 1)
            fan_apply = ('patch -p1 --fuzz=0 --no-backup-if-mismatch '
                         '< "$PATCH_DIR/patches/003-airoha-fan-init.patch"\n')
            self.assertEqual(script.count(fan_apply), 1)
            script = script.replace(fan_apply, '', 1)
            fractional_apply = fan_apply.replace('003-airoha-fan-init', '921-wifi-fractional-txpower')
            self.assertEqual(script.count(fractional_apply), 1)
            script = script.replace(fractional_apply, '', 1)
            # The later shared-DTSI adaptation has its own tests. Restore
            # only the independently reviewed LED block for this old digest.
            led_start = '# Status LED colors: upgrade green, running white; keep native boot/failsafe.\n'
            led_end = '# End status LED colors\n'
            self.assertEqual(script.count(led_start), 1)
            self.assertEqual(script.count(led_end), 1)
            led = script.split(led_start, 1)[1].split(led_end, 1)[0]
            self.assertEqual(hashlib.sha256((led_start + led + led_end).encode()).hexdigest(),
                             '3865024fd5d56d586b325383702ef1cb37698dae491e4bcc6de5696244caa8ce')
            historical_led = r'''DTS=target/linux/airoha/dts/an7581-w1700k-ubi.dts
for alias in 'boot red' 'failsafe blue' 'upgrade green' 'running white'; do
    read -r state color <<< "$alias"
    if [ "$state" = upgrade ]; then
        sed -i 's/led-upgrade = &led_status_blue;/led-upgrade = \&led_status_green;/' "$DTS"
    elif [ "$state" = running ]; then
        sed -i 's/led-running = &led_status_green;/led-running = \&led_status_white;/' "$DTS"
    fi
    grep -qF "led-$state = &led_status_$color;" "$DTS" || {
        echo "ERROR: LED alias mismatch: $state" >&2
        exit 1
    }
done
'''
            script = script.replace(led_start + led + led_end, led_start + historical_led + led_end, 1)
            # Reconstruct the one explicitly retired migration input; do not
            # refresh the immutable baseline digest to hide unrelated drift.
            anchor = '    tree/package/kernel/mt76/patches/913-mt76-mt7996-clean-up-truncated-txfree.patch'
            self.assertEqual(script.count(anchor), 1)
            retired = '    tree/package/kernel/mt76/patches/912-mt76-mt7996-use-mcu-station-statistics.patch \\\n'
            script = script.replace(anchor, retired + anchor, 1)
            self.assertEqual(hashlib.sha256(script.encode()).hexdigest(), '91a1f09c268b6e0dfbb29c7cb8528a73dfdd9acc985ef82fce3f9776e1207247')
            installer = (root / 'installer/files/installer/install.sh').read_text()
            # Compare the migrated script to the current canonical overlay
            # after exactly the distro-specific filename substitution.
            canonical = (ROOT / 'installer/files/installer/install.sh').read_text()
            self.assertEqual(installer, canonical.replace('/openwrt-airoha-an7581-', '/immortalwrt-airoha-an7581-'))
            # Reverse independently tested changes before the historical digest check.
            helpers = (
                '  . /lib/functions.sh\n  . /lib/upgrade/common.sh\n'
                '  . /lib/upgrade/nand.sh\n  . /lib/upgrade/fit.sh\n')
            preflight = (
                'load_upgrade_helpers() {\n'
                '  # Source the native definitions without calling any upgrade operation.\n'
                '  # Call directly under errexit so a failing source cannot be masked.\n'
                + helpers +
                '  command -v nand_upgrade_fit >/dev/null || die "Missing upgrade helper: nand_upgrade_fit"\n'
                '  command -v nand_find_volume >/dev/null || die "Missing upgrade helper: nand_find_volume"\n'
                '}\n\n')
            for current, historical in (
                (preflight, ''),
                ('stage "load upgrade helpers"\nload_upgrade_helpers\n', ''),
                ('  local erase_size write_size\n', ''),
                ('  # Both native image recipes use 128 KiB blocks and 2 KiB pages. Partition\n'
                 '  # labels/offsets alone do not establish compatibility with this UBI layout.\n'
                 '  erase_size="$(cat /sys/class/mtd/mtd2/erasesize)" || die "Unsupported UBI NAND geometry: unreadable erase size"\n'
                 '  write_size="$(cat /sys/class/mtd/mtd2/writesize)" || die "Unsupported UBI NAND geometry: unreadable page size"\n'
                 '  if [ "$erase_size" != 131072 ] || [ "$write_size" != 2048 ]; then\n'
                 '    die "Unsupported UBI NAND geometry: expected 128 KiB erase blocks and 2 KiB pages"\n'
                 '  fi\n', ''),
                ('  # Match Linux\'s nonzero unicast requirement, including locally assigned MACs.\n'
                 '  [ "$1" != \'00:00:00:00:00:00\' ] &&\n'
                 '    printf \'%s\' "$1" | grep -Eq \'^[0-9A-Fa-f][02468AaCcEe](:[0-9A-Fa-f]{2}){5}$\'\n',
                 '  echo "$1" | grep -Eq \'^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$\'\n'),
                ('  local answer\n', ''),
                ('  IFS= read -r answer || return 1\n', '  read -r answer\n'),
                ('  cmp -n "$length" "$image" "$dev" || die "UBI readback failed: $dev"\n',
                 '  head -c "$length" "$dev" > "$FACTORY_TMP/readback.bin"\n'
                 '  cmp -s "$image" "$FACTORY_TMP/readback.bin" || die "UBI readback mismatch: $dev"\n'
                 '  rm -f "$FACTORY_TMP/readback.bin"\n'),
                ('  # On freshly formatted UBI, nand_upgrade_fit creates the full-size fit\n'
                 '  # volume after ubootenv, ubootenv2, factory and recovery (IDs 0 through 3).\n',
                 '  ubimkvol /dev/ubi0 -n 4 -s 126976 -N fit\n'
                 '  ubi_mknod ubi0_4\n\n'),
                ('  export CI_KERNPART=fit CI_UBIPART=ubi\n',
                 '  # Load OpenWrt upgrade helpers only when needed\n' + helpers +
                 '\n  export CI_KERNPART=fit CI_UBIPART=ubi\n'),
            ):
                self.assertEqual(installer.count(current), 1, repr(current))
                installer = installer.replace(current, historical, 1)
            self.assertEqual(installer.count('installer_ubi_mknod'), 6)
            installer = installer.replace('installer_ubi_mknod', 'ubi_mknod')
            bounded = (
                '  ebs="$(cat "/sys/class/mtd/$(basename /dev/mtd0)/erasesize")" || die "Invalid erase size"\n'
                '  # Bound canonical decimal before multiplication; ash arithmetic can wrap.\n'
                '  case "$ebs" in ""|0*|*[!0-9]*|????????*) die "Invalid erase size";; esac\n'
                '  [ "$ebs" -le $((0x600000)) ] || die "Invalid erase size"\n')
            self.assertEqual(installer.count(bounded), 1)
            installer = installer.replace(bounded,
                '  ebs="$(cat "/sys/class/mtd/$(basename /dev/mtd0)/erasesize")"\n'
                '  case "$ebs" in ""|*[!0-9]*) die "Invalid erase size";; esac\n'
                '  [ "$ebs" -gt 0 ] || die "Invalid erase size"\n', 1)
            installer = installer.replace('  # No pipeline: preserve the digest tool failure even if it prints output.\n', '')
            self.assertEqual(hashlib.sha256(installer.encode()).hexdigest(), '053bd7f7079aae75bd35ea6e339724ccc10ba42645775a18eaf26142c9d280ff')

    def test_selection_is_idempotent_and_rejects_invalid_or_reverse_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('user', 'installer', 'scripts'):
                shutil.copytree(ROOT / name, root / name)
            command = ['/usr/bin/python3', 'scripts/select_distribution.py']
            def snapshot():
                return {str(path.relative_to(root)): path.read_bytes() for folder in ('user', 'installer')
                        for path in (root / folder).rglob('*') if path.is_file()}
            before = snapshot()
            result = subprocess.run(command + ['invalid'], cwd=root, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(snapshot(), before)
            subprocess.run(command + ['openwrt'], cwd=root, check=True)
            self.assertEqual(snapshot(), before)
            subprocess.run(command + ['immortalwrt'], cwd=root, check=True)
            selected = snapshot()
            subprocess.run(command + ['immortalwrt'], cwd=root, check=True)
            self.assertEqual(snapshot(), selected)
            result = subprocess.run(command + ['openwrt'], cwd=root, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(snapshot(), selected)


    def test_workflow_selects_profile_before_any_consumer(self):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        steps = build_job(workflow)['steps']
        names = [step['name'] for step in steps]
        self.assertLess(names.index('Select distribution'), names.index('Restore compiler cache'))
        upload = next(step for step in steps if step.get('id') == 'record_upload')
        self.assertIn('env.SYSTEM', upload['with']['name'])
        self.assertEqual(upload['with']['retention-days'], 30)
        for step in steps:
            if step.get('id') in ('formal', 'stage'):
                self.assertIn('openwrt_bin/targets "$SYSTEM"', step['run'])
        self.assertEqual(workflow['env']['DK_PROFILE'], '/bld/user/default')

    def test_missing_overlay_input_fails_before_profile_mutation(self):
        for missing in ('build.json', 'config.diff', 'settings.ini'):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in ('user', 'installer', 'scripts'):
                    shutil.copytree(ROOT / name, root / name)
                (root / 'user/immortalwrt' / missing).unlink()
                paths = [root / 'user/default' / name for name in ('build.json', 'config.diff', 'custom.sh', 'settings.ini')]
                paths.append(root / 'installer/files/installer/install.sh')
                before = {path: path.read_bytes() for path in paths}
                result = subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', 'immortalwrt'],
                                        cwd=root, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual({path: path.read_bytes() for path in paths}, before)


    def test_cache_cleanup_and_capacity_protect_the_other_distribution(self):
        from test_cache_helper import GH, entry
        for system, peer in (('openwrt', 'immortalwrt'), ('immortalwrt', 'openwrt')):
            with self.subTest(system=system), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in ('user', 'installer', 'scripts'):
                    shutil.copytree(ROOT / name, root / name)
                subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', system], cwd=root, check=True)
                rows = distribution_inputs()
                own = next(row for row in rows if row['system'] == system)
                other = next(row for row in rows if row['system'] == peer)
                entries = [entry(1, own['cc'] + 'old', 300_000_000),
                           entry(2, own['cc'] + 'new', 320_000_000)]
                # Both sets of retained tiers share one real repository budget.
                entries += [entry(i + 10, other[tier] + 'peer', size) for i, (tier, size) in
                            enumerate((('tc', 1_570_000_000), ('cc', 330_000_000),
                                       ('dl', 1_350_000_000), ('tb', 220_000_000)))]
                state = root / 'state.json'
                state.write_text(json.dumps(dict(entries=entries, calls=[], reads=0)))
                gh = root / 'gh'
                gh.write_text(GH)
                gh.chmod(0o755)
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'],
                           MOCK_STATE=str(state), GITHUB_REF='refs/heads/main', GITHUB_OUTPUT=str(root / 'output'))
                result = subprocess.run(['/usr/bin/python3', 'scripts/cache_helper.py', 'cleanup', own['cc'], own['cc'] + 'new'],
                                        cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                after = json.loads(state.read_text())
                self.assertEqual({row['id'] for row in after['entries']}, {2, 10, 11, 12, 13})
                # A full budget must deny new data, not evict the peer's tiers.
                after['entries'].append(entry(99, 'unowned', 10_000_000_000))
                state.write_text(json.dumps(after))
                archive = root / 'candidate.tar.gz'
                archive.write_bytes(b'candidate')
                result = subprocess.run(['/usr/bin/python3', 'scripts/cache_helper.py', 'admit', own['dl'],
                                         str(archive), own['dl'] + 'new', '--replace-download'],
                                        cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / 'output').read_text(), 'save=false\n')
                self.assertEqual(json.loads(state.read_text())['entries'], after['entries'])


    def test_fixture_uses_selected_profile_without_extra_test_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('user', 'installer', 'scripts', 'tests', '.github'):
                shutil.copytree(ROOT / name, root / name)
            subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', 'immortalwrt'], cwd=root, check=True)
            # The selected profile, not a test-only or inherited distro override,
            # must choose the native job and its production environment.
            env = dict(os.environ, PYTHONPATH='tests', SYSTEM='openwrt', DISTRO_TITLE='OpenWrt')
            env.pop('TEST_SYSTEM', None)
            result = subprocess.check_output(['/usr/bin/python3', '-c',
                "import test_cache_workflow as fixture; "
                "print(fixture.MATRIX['system'], fixture.JOB['env']['SYSTEM'], "
                "fixture.WORKFLOW_ENV['TC_PREFIX'])"],
                cwd=root, env=env, text=True)
            self.assertEqual(result.strip(), 'immortalwrt immortalwrt tc-v3-immortalwrt-')


if __name__ == '__main__':
    unittest.main()
