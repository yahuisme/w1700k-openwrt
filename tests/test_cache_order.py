"""Execute complete cache-tail YAML blocks with local gh/save fixtures only."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import yaml
from test_cache_helper import GH, entry
from test_cache_workflow import STEPS, MATRIX

ROOT = Path(__file__).resolve().parents[1]
TC, CC, DL, TB = (MATRIX[tier] for tier in ('tc', 'cc', 'dl', 'tb'))

# Reconstructed from run 34728875877 inventory total and the three recorded
# upload sizes (34706572059, 34711268819, current API). IDs are fixture-only.
REAL = [entry(1, TC + 'a8b702', 1564072318),
        entry(2, CC + '34706572059.1', 534728921),
        entry(3, CC + '34711268819.1', 534835080)]


class CacheOrderTests(unittest.TestCase):
    def test_historical_inventory_admits_compact_tc_without_pruning_retired_tiers(self):
        # 2026-11-24 inventory (API outer sizes). Candidate 1.45 GB is an
        # admission target, not a claimed measured production zstd size.
        sizes = {'tc-v3-ubi2-': 1_609_000_717, 'tc-v3-immortalwrt-': 1_568_135_145,
                 'cc-v3-ubi2.': 961_532_048, 'cc-v3-immortalwrt.': 733_206_924,
                 'dl-v3.': 1_683_659_384, 'dl-v3-immortalwrt.': 1_429_370_102,
                 'tb-v1-ubi2-': 217_072_858, 'tb-v1-immortalwrt-': 217_061_499}
        inventory = [entry(i, prefix + 'old', size)
                     for i, (prefix, size) in enumerate(sizes.items(), 1)]
        for size, expected in ((sizes[TC], []), (1_450_000_000, ['tc'])):
            with self.subTest(size=size):
                saves, state, log = self.run_tail(inventory, cc=None, tc=size, dl=0)
                self.assertEqual(saves, expected, log)
                self.assertEqual({e['key'] for e in state['entries']},
                                 {e['key'] for e in inventory if not expected or e['key'] != TC + 'old'}
                                 | ({TC + 'new'} if expected else set()))

    def test_rolling_updates_reserve_room_for_active_toolchain_only(self):
        for tier, prefix in (('cc', CC), ('dl', DL)):
            entries = [entry(1, TC + 'old', 1_450_000_000),
                       entry(2, 'tc-v3-ubi2-old', 1_565_000_000),
                       entry(3, prefix + 'old', 1_200_000_000),
                       entry(4, TC + 'oc-protected', 2_000_000_000),
                       entry(5, TC + 'other', 1_690_000_000, 'refs/heads/other'),
                       entry(6, TC + 'smaller', 10_000_000)]
            # Both uploads fit the 10 GB hard limit. The 1.65 GB projection
            # leaves room for the largest active TC but not the retired OP/OC
            # or other-ref sizes; 1.75 GB consumes the active reserve itself.
            for size, expected in ((1_650_000_000, [tier]), (1_750_000_000, [])):
                with self.subTest(tier=tier, size=size):
                    saves, state, log = self.run_tail(entries, warm=True,
                        cc=size if tier == 'cc' else None, dl=size if tier == 'dl' else 0)
                    self.assertEqual(saves, expected, log)
                    if expected:
                        self.assertEqual([row for row in state['entries'] if row['id'] <= 6],
                                         [row for row in entries if row['id'] != 3])
                    else:
                        self.assertIn('toolchain replacement reserve', log)
                        self.assertEqual(state['entries'], entries)
                        self.assertFalse(any(c[:2] == ['cache', 'delete'] for c in state['calls']))

    def test_no_reserve_without_a_positive_current_ref_active_toolchain(self):
        # The historical OP/OC entries, a larger active TC on another ref, and
        # the zero-byte current-ref TC all remain counted/preserved, but none
        # can establish the reserve. With no rolling seed, the budget boundary
        # is the same for CC and DL, and neither may evict the retired entries.
        from scripts.cache_helper import BUDGET, HEADROOM
        size = 1_500_000_000
        entries = [entry(1, TC + 'empty', 0),
                   entry(2, 'tc-v3-ubi2-old', 1_565_000_000),
                   entry(3, TC + 'oc-protected', 2_000_000_000),
                   entry(4, TC + 'other', 1_690_000_000, 'refs/heads/other')]
        retired_dl = BUDGET - size - HEADROOM - sum(int(e['size_in_bytes']) for e in entries)
        for tier in ('cc', 'dl'):
            for extra in (0, 1):
                with self.subTest(tier=tier, extra=extra):
                    inventory = entries + [entry(5, 'dl-v3.old', retired_dl + extra)]
                    saves, state, log = self.run_tail(inventory, warm=True,
                        cc=size if tier == 'cc' else None, dl=size if tier == 'dl' else 0)
                    self.assertEqual(saves, [] if extra else [tier], log)
                    self.assertEqual([row for row in state['entries'] if row['id'] <= 5], inventory)
                    self.assertFalse(any(c[:2] == ['cache', 'delete'] for c in state['calls']))
                    self.assertNotIn('toolchain replacement reserve', log)
                    if extra:
                        self.assertIn('repository budget exceeded' if tier == 'cc'
                                      else 'download replacement cannot fit', log)

    def run_tail(self, entries, warm=False, cc: int | None = 535453831,
                 tc: int | None = 1575367741, fault='', fail_reads=(), delay=0, dl=100, tb=None,
                 restore_warning: bool = False):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'scripts').symlink_to(ROOT / 'scripts')
            state = base / 'state.json'
            state.write_text(json.dumps(dict(entries=entries, calls=[], reads=0,
                                             fail_reads=list(fail_reads), fail_delete=2 if fault == 'delete' else -1)))
            # Keep actual helper/retry execution; expose pending save after N reads.
            gh = GH.replace("entries = s['entries']", """if s.get('pending') and s['reads'] >= s['visible_at']:
        s['entries'].append(s.pop('pending'))
        p.write_text(json.dumps(s))
    entries = s['entries']""")
            (base / 'gh').write_text(gh)
            (base / 'gh').chmod(0o755)
            paths = {'cc': 'ccarchive/ccache.tar.gz', 'tc': 'tcarchive/toolchain.tar.zst',
                     'dl': 'dlarchive/dl.tar.gz', 'tb': 'tbarchive/bootstrap.tar.gz'}
            for kind, size in [('cc', cc), ('tc', tc), ('dl', dl), ('tb', tb)]:
                p = base / paths[kind]
                p.parent.mkdir()
                if size is not None:
                    with p.open('wb') as f:
                        f.truncate(size)
            values = {'steps.tc_restore.outputs.hit': 'true' if warm else 'false',
                      'steps.inputs.outputs.key': TC + 'new',
                      'steps.gh.outputs.cache-primary-key': CC + 'new',
                      'steps.dl.outputs.cache-primary-key': DL + 'new',
                      'steps.dl_changed.outputs.save': 'true',
                      'steps.tb_restore.outputs.hit': 'false',
                      'steps.tc_restore.outputs.poisoned': 'false',
                          'steps.tb_restore.outputs.poisoned': 'false',
                          'steps.tb_inputs.outputs.key': TB + 'new'}
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'],
                       MOCK_STATE=str(state), GITHUB_REF='refs/heads/main', GITHUB_OUTPUT=str(base / 'output'))
            if restore_warning:
                # A v6 transfer/extract warning can return success without a matched key.
                result = subprocess.run(['python3', 'scripts/cache_recovery.py', 'restore',
                                         'toolchain', 'source', 'raw-restore', TC + 'new',
                                         '--restored', '', '--outcome', 'success'],
                                        cwd=base, env=env, text=True, capture_output=True, check=True)
                self.assertEqual(result.stdout, 'hit=false\nmatched-key=\npoisoned=false\n')
                for line in result.stdout.splitlines():
                    k, v = line.split('=', 1)
                    values[f'steps.tc_restore.outputs.{k}'] = v
            def resolve(expr):
                if expr.startswith('hashFiles('):
                    return 'present' if (base / expr.split("'")[1]).exists() else ''
                return values.get(expr, '')
            def condition(expr):
                expr = re.sub(r"hashFiles\('[^']+'\)|steps\.[\w.-]+", lambda m: repr(resolve(m[0])), expr)
                # Only trusted repository YAML comparisons and repr-quoted fixture
                # literals reach eval; no event input or network text is evaluated.
                return eval(expr.replace('&&', ' and '), {'__builtins__': {}})
            start = next(i for i, s in enumerate(STEPS) if s.get('id') in ('tc_budget', 'cc_budget'))
            successful = True
            saves, logs = [], []
            end = next(i for i, s in enumerate(STEPS) if s.get('name') == 'Prune old download caches')
            # Publication is independently tested; this harness covers caches only.
            for step in STEPS[start:end + 1]:
                if not successful or not condition(step.get('if', 'True')):
                    continue
                if 'run' in step:
                    text = re.sub(r'\$\{\{\s*(.*?)\s*\}\}', lambda m: resolve(m[1]), step['run'])
                    # Archives are sparse fixtures; run the real admission/cleanup.
                    text = '''docker_exec() {
  if [ "$FAULT" = "pack-$4" ]; then
    echo "fixture $4 pack rejection" >&2
    return 42
  fi
}; sudo() { if [ "$1" = rm ]; then shift; command rm "$@"; fi; };\n''' + text
                    step_env = dict(env, **{k: re.sub(r'\$\{\{\s*(.*?)\s*\}\}', lambda m: resolve(m[1]), v)
                                            for k, v in step.get('env', {}).items()})
                    result = subprocess.run(['bash', '-e', '-c', text], cwd=base,
                                            env=dict(step_env, FAULT=fault), text=True, capture_output=True)
                    logs.append(step['name'] + '\n' + result.stdout + result.stderr)
                    successful = result.returncode == 0
                    if step.get('id') and (base / 'output').exists():
                        for line in (base / 'output').read_text().splitlines():
                            k, v = line.split('=', 1)
                            values[f"steps.{step['id']}.outputs.{k}"] = v
                        (base / 'output').unlink()
                else:
                    key = re.sub(r'\$\{\{\s*(.*?)\s*\}\}', lambda m: resolve(m[1]), step['with']['key'])
                    kind = step['with']['path'][:2]
                    saves.append(kind)
                    if fault == 'action_failure':
                        successful = False
                        continue
                    s = json.loads(state.read_text())
                    if fault not in ('warning', 'warning-' + kind):
                        size = ((535186562 if cc == 535453831 else cc) if kind == 'cc'
                                else tc if kind == 'tc' else tb if kind == 'tb' else dl)
                        assert size is not None
                        new = entry(100 + len(saves), key, size)
                        if fault == 'zero': new['size_in_bytes'] = 0
                        if fault == 'wrong_ref': new['ref'] = 'refs/heads/other'
                        if delay:
                            s.update(pending=new, visible_at=s['reads'] + delay + 1)
                        else:
                            s['entries'].append(new)
                    state.write_text(json.dumps(s))
            return saves, json.loads(state.read_text()), '\n'.join(logs)

    def test_measured_download_replacement_order_and_upload_failure(self):
        entries = [entry(1, TC + 'new', 1_566_850_926),
                   entry(2, CC + 'old', 1_079_492_879),
                   entry(3, TB + 'old', 216_817_510),
                   entry(4, DL + 'old', 3_738_752_266)]
        saves, state, log = self.run_tail(entries, warm=True, cc=1_079_492_879,
                                          tc=None, dl=3_738_752_266)
        self.assertEqual(saves, ['cc', 'dl'], log)
        self.assertIn('download replacement verified', log)
        calls = state['calls']
        self.assertLess(calls.index(['cache', 'delete', '2']),
                        calls.index(['cache', 'delete', '4']))
        self.assertEqual({e['key'] for e in state['entries']},
                         {TC + 'new', CC + 'new', TB + 'old', DL + 'new'})
        # Only the download upload is pending here. A failed save may leave no
        # old download seed, but never removes compiler/toolchain/bootstrap.
        for fault in ('action_failure', 'warning'):
            with self.subTest(fault=fault):
                protected = [e for e in entries if e['id'] != 4]
                saves, state, log = self.run_tail(entries, warm=True, cc=None,
                                                  tc=None, dl=3_738_752_266, fault=fault)
                self.assertEqual(saves, ['dl'], log)
                self.assertIn('download replacement verified', log)
                self.assertEqual(state['entries'], protected)
                self.assertEqual([c for c in state['calls'] if c[:2] == ['cache', 'delete']],
                                 [['cache', 'delete', '4']])

    def test_bootstrap_tail_saves_and_confirms_before_download(self):
        entries = [entry(1, TC + 'old', 1566625575),
                   entry(2, CC + 'old', 1110777262),
                   entry(3, DL + 'old', 3073244832),
                   entry(4, TB + 'old', 900000000)]
        saves, state, log = self.run_tail(entries, cc=1110777262, tc=1566625575,
                                          dl=3073244832, tb=900000000)
        self.assertEqual(saves, ['cc', 'tc', 'tb', 'dl'], log)
        self.assertEqual({e['key'] for e in state['entries']},
                         {CC + 'new', TC + 'new', TB + 'new', DL + 'new'})
        for fault in ('warning', 'wrong_ref', 'zero', 'action_failure'):
            with self.subTest(fault=fault):
                saves, state, log = self.run_tail(entries, warm=False, cc=None, tc=None,
                                                  dl=100, tb=900000000, fault=fault)
                self.assertEqual(saves, ['tb'], log)
                self.assertNotIn('Check download cache budget', log)
                self.assertTrue({1, 2, 3, 4} <= {e['id'] for e in state['entries']})

    def test_measured_download_tail_preserves_retired_oc(self):
        # Historical OC entries still count toward the standard writer's budget.
        entries = [entry(1, TC + 'old', 1568383907),
                   entry(2, CC + 'old', 548162862),
                   entry(3, 'tc-v3-ubi2-oc-old', 1568156316),
                   entry(4, 'cc-v3-ubi2-oc.old', 547492660),
                   entry(5, DL + 'old', 1941241977)]
        for warm in (False, True):
            with self.subTest(warm=warm):
                saves, state, log = self.run_tail(entries, warm=warm,
                    cc=548360578, tc=1579480024, dl=1941714961)
                self.assertEqual(saves, ['cc'] + ([] if warm else ['tc']) + ['dl'], log)
                self.assertTrue({3, 4} <= {e['id'] for e in state['entries']})

    def test_recorded_inventory_seeds_caches_after_cc_retention(self):
        self.assertEqual(sum(e['size_in_bytes'] for e in REAL), 2633636319)
        saves, state, log = self.run_tail(REAL)
        self.assertEqual(saves, ['cc', 'tc', 'dl'], log)
        self.assertIn('inventory=2099258880 candidate+margin=1642476605', log)
        self.assertEqual({e['key'] for e in state['entries']}, {CC + 'new', TC + 'new', DL + 'new'})

    def test_unconfirmed_upload_blocks_later_admission(self):
        saves, state, log = self.run_tail(REAL, fault='warning')
        self.assertEqual(saves, ['cc'], log)
        self.assertNotIn('Check toolchain cache budget', log)
        self.assertEqual(state['entries'], REAL)

    def test_cold_and_warm_standard_caches(self):
        for warm in (False, True):
            with self.subTest(warm=warm):
                saves, _, log = self.run_tail([], warm=warm)
                self.assertEqual(saves, ['cc'] + ([] if warm else ['tc']) + ['dl'], log)

    def test_unavailable_bootstrap_keeps_other_cache_saves(self):
        for size in (None, 0, 1_000_000_001):
            with self.subTest(size=size):
                saves, state, log = self.run_tail([], tb=size)
                self.assertEqual(saves, ['cc', 'tc', 'dl'], log)
                self.assertEqual({row['key'] for row in state['entries']},
                                 {CC + 'new', TC + 'new', DL + 'new'})

    def test_failed_pack_only_skips_that_tiers_candidate(self):
        for pack, tier in (('ccache', 'cc'), ('toolchain', 'tc')):
            with self.subTest(pack=pack):
                prefix = MATRIX[tier]
                saves, state, log = self.run_tail([entry(1, prefix + 'old')],
                                                  fault='pack-' + pack, tb=100)
                self.assertIn(f'fixture {pack} pack rejection', log)
                self.assertEqual(saves, [k for k in ('cc', 'tc', 'tb', 'dl') if k != tier], log)
                self.assertIn(1, {e['id'] for e in state['entries']}, log)
                self.assertFalse(any(c[:2] == ['cache', 'delete'] for c in state['calls']), log)

    def test_budget_denial_allows_smaller_later_candidate(self):
        saves, _, log = self.run_tail([entry(1, 'legacy', 8600000000)], cc=1500000000, tc=100)
        self.assertEqual(saves, ['tc', 'dl'], log)
        for legacy in (2600000000, 8600000000):
            with self.subTest(legacy=legacy):
                saves, _, log = self.run_tail([entry(1, 'legacy', legacy)], cc=100, tc=2000000001)
                self.assertEqual(saves, ['cc', 'dl'], log)

    def test_missing_archive_and_admission_api_failure_can_continue(self):
        for cc, fail_reads in ((None, ()), (535453831, (1,))):
            saves, _, log = self.run_tail([], cc=cc, fail_reads=fail_reads)
            self.assertEqual(saves, ['tc', 'dl'], log)

    def test_upload_and_cleanup_failures_fail_closed(self):
        for fault, fail_reads in (('zero', ()), ('wrong_ref', ()), ('action_failure', ()),
                                  ('', (2,)), ('', (3,)), ('delete', ())):
            with self.subTest(fault=fault, fail_reads=fail_reads):
                saves, _, log = self.run_tail(REAL, fault=fault, fail_reads=fail_reads)
                self.assertEqual(saves, ['cc'], log)
                self.assertNotIn('Check toolchain cache budget', log)

    def test_delayed_confirmation_then_prune_allows_toolchain(self):
        saves, state, log = self.run_tail(REAL, delay=2)
        self.assertEqual(saves, ['cc', 'tc', 'dl'], log)
        self.assertEqual(len(state['entries']), 3)

    def test_toolchain_unconfirmed_blocks_download_after_cc_denial(self):
        saves, state, log = self.run_tail([], cc=None, fault='warning')
        self.assertEqual(saves, ['tc'], log)
        self.assertNotIn('Check download cache budget', log)
        self.assertEqual(state['entries'], [])

    def test_warning_only_restore_with_existing_exact_key_denies_attempt_without_pruning(self):
        seed = entry(1, TC + 'old')
        exact_other_version = dict(entry(2, TC + 'new'), version='older-wrapper-version')
        for existing in (None, exact_other_version):
            with self.subTest(existing=existing):
                entries = [seed] + ([existing] if existing else [])
                saves, state, log = self.run_tail(entries, fault='warning-tc',
                                                  restore_warning=True, tb=100)
                self.assertEqual(saves, ['cc', 'tb', 'dl'] if existing else ['cc', 'tc'], log)
                self.assertTrue({e['id'] for e in entries} <= {e['id'] for e in state['entries']})
                self.assertFalse(any(c[:2] == ['cache', 'delete'] for c in state['calls']), log)
                self.assertIn('candidate key already exists' if existing else 'cleanup unverified', log)

    def test_warm_inventory_preserves_retired_oc_and_other_refs(self):
        entries = [entry(1, TC + 'new', 1564072318),
                   entry(2, CC + 'old', 534835080),
                   entry(3, 'cc-v3-ubi2-oc.peer', 100),
                   entry(4, CC + 'other', 100, 'refs/heads/other')]
        saves, state, log = self.run_tail(entries, warm=True)
        self.assertEqual(saves, ['cc', 'dl'], log)
        self.assertTrue({1, 3, 4} <= {e['id'] for e in state['entries']})
        self.assertNotIn(2, {e['id'] for e in state['entries']})


if __name__ == '__main__':
    unittest.main()
