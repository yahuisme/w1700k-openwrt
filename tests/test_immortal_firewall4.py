"""Replay the selected ImmortalWrt FullCone patch against exact upstream sources."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = json.loads((ROOT / 'user/default/build.json').read_text())['system']
PATCH = 'package/network/config/firewall4/patches/001-firewall4-add-support-for-fullcone-nat.patch'
START = '# Refresh the ImmortalWrt FullCone patch for firewall4 3722eadc.\n'
END = '# End firewall4 patch refresh.\n'


def assert_selection(test, custom, system):
    test.assertEqual(custom.count(START), int(system == 'immortalwrt'))
    test.assertEqual(custom.count(END), int(system == 'immortalwrt'))
    if system == 'immortalwrt':
        test.assertIn('"$DK_USER/immortalwrt/firewall4-fullcone.patch"', custom)


class PristineFullConeSelection(unittest.TestCase):
    """Cross-distribution selector coverage belongs to the pristine group."""

    @unittest.skipUnless(SYSTEM == 'openwrt', 'cross-distribution selector requires a pristine checkout')
    def test_refresh_is_selected_only_for_immortalwrt(self):
        for system in ('openwrt', 'immortalwrt'):
            with self.subTest(system=system), tempfile.TemporaryDirectory() as tmp:
                assert_selection(self, materialize(Path(tmp), system), system)


def materialize(root, system):
    for folder in ('user', 'installer', 'scripts'):
        shutil.copytree(ROOT / folder, root / folder)
    subprocess.run(['/usr/bin/python3', 'scripts/select_distribution.py', system],
                   cwd=root, check=True)
    return (root / 'user/default/custom.sh').read_text()


class ImmortalFirewall4(unittest.TestCase):
    def test_refresh_matches_materialized_profile(self):
        assert_selection(self, (ROOT / 'user/default/custom.sh').read_text(), SYSTEM)

    @unittest.skipUnless(os.environ.get('FIREWALL4_SOURCE'),
                         'set FIREWALL4_SOURCE to exact firewall4 3722eadc source')
    def test_selected_refresh_applies_without_fuzz_and_preserves_fullcone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = materialize(root, 'immortalwrt')
            self.assertIn(START, custom)
            refresh = custom[custom.index(START):custom.index(END) + len(END)]
            tree = root / 'firewall4'
            shutil.copytree(os.environ['FIREWALL4_SOURCE'], tree)
            destination = tree / PATCH
            destination.parent.mkdir(parents=True)
            recipe = destination.parent.parent / 'Makefile'
            native = Path(os.environ['FIREWALL4_NATIVE_PATCH']).read_bytes()
            recipe_text = Path(os.environ['FIREWALL4_NATIVE_RECIPE']).read_text()
            replacement = root / 'user/immortalwrt/firewall4-fullcone.patch'
            local = replacement.read_bytes()
            for fault in ('empty', 'recipe', 'native'):
                with self.subTest(fault=fault):
                    replacement.write_bytes(b'' if fault == 'empty' else local)
                    recipe.write_text(recipe_text.replace('3722eadc', '00000000') if fault == 'recipe' else recipe_text)
                    original = native + b'\n' if fault == 'native' else native
                    destination.write_bytes(original)
                    result = subprocess.run(['bash', '-ec', refresh], cwd=tree,
                                            env=dict(os.environ, DK_USER=str(root / 'user')),
                                            capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('FullCone refresh', result.stderr)
                    self.assertEqual(destination.read_bytes(), original)
            replacement.write_bytes(local)
            recipe.write_text(recipe_text)
            destination.write_bytes(native)
            result = subprocess.run(['bash', '-ec', refresh], cwd=tree,
                                    env=dict(os.environ, DK_USER=str(root / 'user')),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(destination.read_bytes(),
                             (root / 'user/immortalwrt/firewall4-fullcone.patch').read_bytes())
            result = subprocess.run(['patch', '-p1', '--fuzz=0', '--no-backup-if-mismatch'],
                                    cwd=tree, input=destination.read_text(),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn('fuzz', result.stdout)
            self.assertFalse(list(tree.rglob('*.rej')))
            self.assertFalse(list(tree.rglob('*.orig')))
            config = (tree / 'root/etc/config/firewall').read_text()
            for option, value in (('flow_offloading', 1), ('flow_offloading_hw', 1),
                                  ('fullcone', 1), ('fullcone6', 0)):
                self.assertRegex(config, rf'option {option}\s+{value}\n')
            fw4 = (tree / 'root/usr/share/ucode/fw4.uc').read_text()
            self.assertIn('zone.related_l3devs = related_l3devs;', fw4)
            self.assertIn('function nft_try_fullcone()', fw4)
            for family in ('IPv4', 'IPv6'):
                self.assertIn(f"{family} fullcone enabled for zone '", fw4)
            rules = (tree / 'root/usr/share/firewall4/templates/ruleset.uc').read_text()
            self.assertEqual(rules.count('include("zone-fullcone.uc"'), 4)
            self.assertTrue((tree / 'root/usr/share/firewall4/templates/zone-fullcone.uc').is_file())
            # A missing refresh input must stop customization, not retain stale upstream patches.
            (root / 'user/immortalwrt/firewall4-fullcone.patch').unlink()
            result = subprocess.run(['bash', '-ec', refresh + '\ntouch reached'], cwd=tree,
                                    env=dict(os.environ, DK_USER=str(root / 'user')),
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((tree / 'reached').exists())

    @unittest.skipUnless(os.environ.get('FIREWALL4_SOURCE'),
                         'set FIREWALL4_SOURCE to exact firewall4 3722eadc source')
    def test_fullcone_probe_and_fallback_for_both_families(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / 'firewall4'
            shutil.copytree(os.environ['FIREWALL4_SOURCE'], tree)
            result = subprocess.run(['patch', '-p1', '--fuzz=0', '--batch', '--no-backup-if-mismatch',
                                     '-i', str(ROOT / 'user/immortalwrt/firewall4-fullcone.patch')],
                                    cwd=tree, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fw4 = tree / 'root/usr/share/ucode/fw4.uc'
            # Load the patched native parser unchanged. Stub module loading and
            # the external capability probe so the test cannot run nft or UCI.
            harness = r'''
global.require = function(name) { return {}; };
let probes = 0;
let status = 0;
global.system = function(cmd) {
    assert(index(cmd, "/usr/sbin/nft -c ") == 0, "unexpected shell command");
    probes++;
    return status;
};
let fw4 = loadfile(FW4)();
for (let flags in [["0", "0"], ["1", "0"], ["0", "1"], ["1", "1"]]) {
    let enabled = flags[0] == "1" || flags[1] == "1";
    for (status in [1, 0]) {
        fw4.state = {};
        probes = 0;
        fw4.parse_defaults({fullcone: flags[0], fullcone6: flags[1]});
        assert(!!fw4.default_option("fullcone") == (!status && flags[0] == "1"),
               "IPv4 FullCone must fall back on a failed probe");
        assert(!!fw4.default_option("fullcone6") == (!status && flags[1] == "1"),
               "IPv6 FullCone must fall back on a failed probe");
        assert(probes == (enabled ? 1 : 0), "only probe when FullCone is requested");
    }
}
'''
            result = subprocess.run(['ucode', '-D', f'FW4={fw4}', '-e', harness],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    @unittest.skipUnless(os.environ.get('FIREWALL4_SOURCE'), 'requires exact firewall4 source')
    def test_restricted_zones_use_masquerade_and_keep_native_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / 'firewall4'
            shutil.copytree(os.environ['FIREWALL4_SOURCE'], tree)
            subprocess.run(['patch', '-p1', '--fuzz=0', '--batch', '--no-backup-if-mismatch',
                            '-i', str(ROOT / 'user/immortalwrt/firewall4-fullcone.patch')], cwd=tree, check=True)
            templates = tree / 'root/usr/share/firewall4/templates'
            text = (templates / 'ruleset.uc').read_text()
            start = text.rindex('{% for (let zone in fw4.zones()): %}', 0, text.index('chain dstnat_{{'))
            end = text.index('\n{% endfor %}', text.index("'chain-append', `srcnat_${zone.name}`", start))
            (templates / 'test-nat.uc').write_text(text[start:end] + '\n{% endfor %}\n')
            runner = templates / 'test-driver.uc'
            runner.write_text(r'''
global.require = function(name) { return {}; };
global.system = function() { return 0; };
let fw4 = loadfile(FW4)();
fw4.cursor = { get_all: function() { return {}; } };
fw4.state = { zones: [], networks: {}, helpers: [{ name: 'ftp', available: true, proto: ['tcp'], port: { min: 21, max: 21 } }] };
fw4.parse_defaults({ fullcone: '1', fullcone6: '1' });
let make_zone = function(name, options) {
    fw4.parse_zone({ '.name': name, name, device: ['eth0'], ...options });
    return fw4.state.zones[-1];
};
let plain = make_zone('plain', { masq: '1', masq6: '1' });
let source = make_zone('source', { masq: '1', masq_src: ['192.0.2.0/24'] });
let dest = make_zone('dest', { masq6: '1', masq_dest: ['!2001:db8::/32'] });
let helper = make_zone('helper', {});
assert(plain.dflags.dnat && source.dflags.snat && !source.dflags.dnat);
assert(dest.dflags.snat && !dest.dflags.dnat);
assert(helper.dflags.helper, 'global FullCone must not suppress native helper selection');
fw4.includes = function() {};
print(render('test-nat.uc', { fw4 }));
''')
            result = subprocess.run(['ucode', '-D', f'FW4={tree / "root/usr/share/ucode/fw4.uc"}', str(runner)],
                                    cwd=templates, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.count(' fullcone comment'), 4, result.stdout)
            self.assertRegex(result.stdout, r'ip saddr[^\n]*192\.0\.2\.0/24[^\n]*masquerade')
            self.assertRegex(result.stdout, r'ip6 daddr[^\n]*2001:db8::/32[^\n]*masquerade')


if __name__ == '__main__':
    unittest.main()
