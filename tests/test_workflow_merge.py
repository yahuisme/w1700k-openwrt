"""Execute both complete merged steps; no Docker, network or host writes."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from test_cache_workflow import ROOT, STEPS, step, render, MATRIX


ENV_STUB = r'''
record() { printf '%s\n' "$1" >> "$LOG"; [ "$FAIL" != "$1" ]; }
tar() { record "extract:$3"; }
sudo() {
    case "$1" in
        python3) record snapshot;;
        *) return 99;;
    esac
}
docker() {
    record "$1" || return 19
    case "$1" in
        image) printf 'sha256:%064d\n' 1;;
        exec) printf '%064d\n' 2;;
        run) [[ "${*: -3}" = "sha256:$(printf '%064d' 1) sleep infinity" ]];;
        build) :;;
        *) return 99;;
    esac
}
install() { record install; command cat > "$RUNNER_TEMP/docker_exec"; }
'''
CACHE_STUB = r'''
record() { printf '%s\n' "$1" >> "$LOG"; [ "$FAIL" != "$1" ]; }
docker_exec() {
    record "$4" || return 23
    [ "$REJECT" != "$4" ] || return 42
}
sudo() {
    case "$1" in
        chown) record chown;;
        rm) record cleanup;;
        *) return 1;;
    esac
}
python3() {
    record admit || return 1
    [ "$#" = 5 ] && [ "$1" = scripts/cache_helper.py ] && [ "$2" = admit ] &&
    [ "$3" = "$CC_PREFIX" ] && [ "$4" = ccarchive/ccache.tar.gz ] &&
    [ "$5" = "${CC_PREFIX}new" ] || return 1
    printf 'save=%s\n' "$ADMIT" >> "$GITHUB_OUTPUT"
}
'''


class WorkflowMergeTests(unittest.TestCase):
    def test_step_boundaries_and_failure_policy(self):
        self.assertEqual(len({s['name'] for s in STEPS}), len(STEPS))
        for name in ('Prepare build environment', 'Prepare build caches'):
            merged = step(name)
            self.assertNotIn('if', merged)
            self.assertFalse(merged.get('continue-on-error', False))
        self.assertEqual(step('Prepare build caches')['id'], 'cc_budget')
        self.assertEqual(STEPS.index(step('Prepare build caches')) + 1,
                         STEPS.index(step('Save compiler cache')))
        for name in ('Compile firmware', 'Validate and stage firmware',
                     'Publish firmware and prune releases'):
            self.assertIn(step(name), STEPS)

    def test_build_does_not_install_runner_test_dependencies(self):
        for item in STEPS:
            block = item.get('run', '')
            self.assertNotIn('apt-get', block, item['name'])
            self.assertNotIn('-m unittest', block, item['name'])

    def test_cache_save_uses_existing_archive_admission(self):
        for item in STEPS:
            if item.get('uses') == 'actions/cache/save@v6':
                self.assertNotIn('hashFiles(', item['if'], item['name'])
                self.assertIn("outputs.save == 'true'", item['if'], item['name'])
        bootstrap = step('tb_budget')
        self.assertNotIn('hashFiles(', bootstrap['if'])
        self.assertLess(bootstrap['run'].index('[ ! -s tbarchive/bootstrap.tar.gz ]'),
                        bootstrap['run'].index('cache_helper.py admit'))

    def test_complete_environment_success_and_early_failures(self):
        expected = ['snapshot', 'build', 'image', 'run', 'exec', 'install']
        for fail in ['', *expected, 'missing-config']:
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                for name in ('ccarchive/ccache.tar.gz', 'dlarchive/dl.tar.gz',
                             'user/default/config.diff'):
                    p = base / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.touch()
                if fail == 'missing-config':
                    (base / 'user/default/config.diff').unlink()
                env = dict(os.environ, FAIL=fail, LOG=str(base/'calls'), RUNNER_TEMP=tmp,
                           GITHUB_ENV=str(base/'env'), DK_USER='/bld/user', DK_BIN='/bld/bin')
                env.pop('IMAGE_ID', None)
                env.pop('BUILDER_FINGERPRINT', None)
                result = subprocess.run(['bash', '-eo', 'pipefail', '-c',
                                         ENV_STUB + step('Prepare build environment')['run']],
                                        cwd=base, env=env, text=True, capture_output=True)
                calls = (base/'calls').read_text().splitlines()
                want = expected if not fail else expected[:1] if fail == 'missing-config' else expected[:expected.index(fail)+1]
                self.assertEqual(calls, want, result.stderr)
                self.assertEqual(result.returncode == 0, not fail, result.stderr)
                if not fail:
                    self.assertEqual((base/'env').read_text(),
                                     f'IMAGE_ID=sha256:{1:064d}\nBUILDER_FINGERPRINT={2:064d}\n')
                    self.assertIn('exec docker exec', (base/'docker_exec').read_text())

    def test_complete_environment_recovers_bad_download_cache_before_docker(self):
        for broken in (False, True):
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                (base / 'scripts').symlink_to(ROOT / 'scripts', target_is_directory=True)
                profile = base / 'user/default'
                profile.mkdir(parents=True)
                (profile / 'config.diff').touch()
                cache = base / 'dlcache'
                cache.mkdir()
                (cache / 'source.tar').write_bytes(b'restored')
                if broken:
                    (cache / 'bad').symlink_to('missing')
                env = dict(os.environ, FAIL='', LOG=str(base / 'calls'), RUNNER_TEMP=tmp,
                           GITHUB_ENV=str(base / 'env'), DK_USER='/bld/user', DK_BIN='/bld/bin')
                block = ENV_STUB + '\nsudo() { "$@"; };\n' + step('Prepare build environment')['run']
                result = subprocess.run(['bash', '-eo', 'pipefail', '-c', block], cwd=base,
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('build\nimage\nrun\nexec\ninstall\n', (base / 'calls').read_text())
                self.assertEqual([p.name for p in cache.iterdir()], [] if broken else ['source.tar'])

    def test_cache_stub_rejects_wrong_admission_arguments(self):
        arguments = ['scripts/cache_helper.py', 'admit', MATRIX['cc'],
                     'ccarchive/ccache.tar.gz', MATRIX['cc'] + 'new']
        cases = [('valid', arguments, '')]
        for index in range(len(arguments)):
            wrong = arguments.copy()
            wrong[index] = 'unexpected'
            cases.append((f'argument-{index}', wrong, ''))
        cases += [('missing', arguments[:-1], ''), ('extra', arguments + ['extra'], ''),
                  ('record-failure', arguments, 'admit')]
        for name, actual, failure in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                # The conditional suppresses errexit inside functions: checks
                # must return their own failure rather than rely on bash -e.
                result = subprocess.run(['bash', '-eo', 'pipefail', '-c', CACHE_STUB +
                                         '\nstatus=0; python3 "$@" || status=$?; exit "$status"',
                                         'fixture', *actual], cwd=base, capture_output=True, text=True,
                                        env=dict(os.environ, FAIL=failure, ADMIT='true',
                                                 CC_PREFIX=MATRIX['cc'], LOG=str(base / 'calls'),
                                                 GITHUB_OUTPUT=str(base / 'output')))
                self.assertEqual(result.returncode == 0, name == 'valid', result.stderr)
                self.assertEqual((base / 'output').exists(), name == 'valid')

    def test_complete_cache_success_denial_and_early_failures(self):
        for warm in (False, True):
            for changed in (False, True):
                expected = ['ccache'] + ([] if warm else ['toolchain']) + (['dl'] if changed else []) + ['chown', 'admit']
                cases = [('', 'true', ''), ('', 'false', '')] + [(p, 'true', '') for p in expected]
                cases += [(fail, 'true', rejected) for rejected in expected[:-2] for fail in ('', 'cleanup')]
                for fail, admit, rejected in cases:
                    with self.subTest(warm=warm, changed=changed, fail=fail, admit=admit, rejected=rejected), tempfile.TemporaryDirectory() as tmp:
                        base = Path(tmp)
                        values = {'steps.tc_restore.outputs.hit': str(warm).lower(),
                                  'steps.dl_changed.outputs.save': str(changed).lower(),
                                  'steps.inputs.outputs.key': MATRIX['tc'] + 'new',
                                  'steps.tc_restore.outputs.poisoned': 'false',
                                  'steps.gh.outputs.cache-primary-key': MATRIX['cc'] + 'new'}
                        result = subprocess.run(['bash', '-e', '-c', CACHE_STUB + render(step('cc_budget')['run'], values)],
                                                cwd=base, env=dict(os.environ, FAIL=fail, ADMIT=admit, REJECT=rejected,
                                                DK_OPENWRT='/build', CC_PREFIX=MATRIX['cc'],
                                                LOG=str(base/'calls'), GITHUB_OUTPUT=str(base/'output')),
                                                text=True, capture_output=True)
                        self.assertEqual(result.returncode == 0, not fail, result.stderr)
                        calls = expected.copy()
                        if rejected:
                            calls.insert(calls.index(rejected) + 1, 'cleanup')
                        self.assertEqual((base/'calls').read_text().splitlines(), calls if not fail else calls[:calls.index(fail)+1])
                        self.assertEqual((base/'output').exists(), not fail)
                        if not fail:
                            self.assertEqual((base/'output').read_text(), f'save={admit}\n')
