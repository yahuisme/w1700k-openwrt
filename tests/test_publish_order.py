"""Per-step failure and cancellation replay of the actual publication tail."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
from test_cache_workflow import STEPS, step, render, render_env, MATRIX
import test_release_safety as release
from test_cache_workflow import ROOT
from test_cache_helper import GH, entry
from record_fixture import prepare, DRAFT_API, CURRENT_ID, PUBLIC
from test_release_retention import tag_delete


PUBLISH_GATE = "${{ !cancelled() && github.ref == 'refs/heads/main' && steps.stage.outcome == 'success' }}"


def release_deletes(calls):
    return [call for call in calls if call[:2] == ['release', 'delete'] or call[0] == 'api' and 'DELETE' in call]


class PublishOrderTests(unittest.TestCase):
    fixture = release.ReleaseTests.fixture
    def run_block(self, base, name, **extra):
        env = dict(os.environ, DK_OPENWRT=str(base), RUNNER_TEMP=str(base),
                   GITHUB_SHA='a' * 40, GITHUB_REPOSITORY='fixture/repo',
                   LOG=str(base / 'calls'), PATH=str(base / 'bin') + ':' + os.environ['PATH'])
        env.update(extra)
        block = render(step(name)['run'], {})
        return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c',
                               'sudo() { :; }; docker_exec() { shift; "$@"; };\n' + block],
                              cwd=base, env=env, capture_output=True, text=True)

    def test_publication_after_cache_tail_and_failure_isolation(self):
        stage = step('Validate and stage firmware')
        publish = step('Publish firmware and prune releases')
        cache_tail = STEPS[STEPS.index(step('Prepare build caches')):
                           STEPS.index(step('Prune old download caches')) + 1]
        self.assertEqual(stage.get('id'), 'stage')
        self.assertEqual(publish.get('if'), PUBLISH_GATE)
        self.assertLess(STEPS.index(step('Validate formal firmware')), STEPS.index(cache_tail[0]))
        self.assertLess(STEPS.index(cache_tail[-1]), STEPS.index(step('Build installer')))
        self.assertLess(STEPS.index(step('Build installer')), STEPS.index(stage))
        self.assertLess(STEPS.index(cache_tail[-1]), STEPS.index(publish))
        self.assertEqual(publish['env'], {'GH_TOKEN': '${{ secrets.RELEASE_TOKEN }}'})
        cases = ['', 'other-branch', 'tag-ref', 'environment', 'Validate formal firmware', 'Build installer', 'Download sources', 'Compile firmware', stage['name'], publish['name'], 'cancel_before_compile',
                 'cancel_after_stage', 'Collect build record', 'Upload build record'] + [s['name'] for s in cache_tail]
        for fault in cases:
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                target, data = self.fixture(base)
                (target / 'profiles.json').write_text(json.dumps(data))
                if fault in (stage['name'], 'Validate formal firmware'):
                    (base / '.config').write_text('invalid target\n')
                (base / 'bin').mkdir()
                gh = base / 'bin/gh'
                gh.write_text('#!/usr/bin/env python3\nimport json, os, sys\nfrom pathlib import Path\n'
                              'args = sys.argv[1:]\n'
                              'with Path(os.environ["LOG"]).open("a") as f: f.write(" ".join(args) + "\\n")\n'
                              + DRAFT_API + '''
current_release_call(args, os.environ['FAULT'])
if args == API:
    print_inventory([[dict(id=CURRENT_ID, tag_name=Path('firmware/version.txt').read_text().strip(),
                           draft=False, prerelease=False, published_at='2026-01-01T00:00:00Z')]])
elif args[-2:] == ['--jq', '.object.sha']:
    print(os.environ['GITHUB_SHA'])
else:
    sys.exit(99)
''')
                gh.chmod(0o755)
                cc = base / 'staging_dir/host/bin/ccache'
                cc.parent.mkdir(parents=True)
                cc.write_text('#!/bin/bash\nexit 0\n')
                cc.chmod(0o755)
                bootstrap = base / 'tbarchive/bootstrap.tar.gz'
                bootstrap.parent.mkdir()
                bootstrap.write_bytes(b'fixture bootstrap archive')
                # Execute actual YAML shell blocks, mocking only external build,
                # cache, sudo and GitHub commands. Never invoke a host compiler.
                stubs = '''
sudo() { if [ "$1" = python3 ]; then "$@"; fi; }
nproc() { printf '1\\n'; }
make() { if [ "$1" = download ]; then [ "$FAULT" != 'Download sources' ]; else [ "$FAULT" != 'Compile firmware' ]; fi; }
git() { [ "$*" = 'config --global tar.umask 0022' ]; }
python3() {
  # Installer build is an external build boundary; fixture already contains all three members.
  if [ "$1" = /cache-scripts/build_installer.py ]; then [ "$FAULT" != 'Build installer' ]; return; fi
  [ "$STEP_NAME" != "$FAULT" ] || [ "$STEP_NAME" = 'Publish firmware and prune releases' ] || return 23
  case "$1" in
    scripts/validate_firmware.py|scripts/verify_staged.py|scripts/verify_release.py|scripts/release_inventory.py|scripts/release_retention.py) command python3 "$@"; return;;
  esac
  [ "$STEP_NAME" != "$FAULT" ] || [ "$STEP_NAME" = 'Publish firmware and prune releases' ] || return 23
  if [ "$2" = admit ]; then printf 'save=true\\n' >> "$GITHUB_OUTPUT"; else printf 'save=true\\n'; fi
}
docker_exec() {
  shift
  [ "$STEP_NAME" != 'Prepare build caches' ] || [ "$FAULT" != "$STEP_NAME" ] || return 23
  "$@"
}
export -f sudo nproc make python3 docker_exec git
'''
                env = dict(os.environ, DK_OPENWRT=tmp, RUNNER_TEMP=tmp,
                           GITHUB_OUTPUT=str(base / 'output'), GITHUB_SHA='a' * 40,
                           GITHUB_REPOSITORY='fixture/repo', LOG=str(base / 'calls'),
                           IMAGE_ID='sha256:'+'a'*64, BUILDER_FINGERPRINT='b'*64,
                           BOOTSTRAP_KEY=MATRIX['tb'] + 'new',
                           PATH=str(base / 'bin') + ':' + os.environ['PATH'], FAULT=fault)
                values = {'secrets.RELEASE_TOKEN': 'fixture-token',
                          'steps.tc_restore.outputs.hit': 'false',
                          'steps.environment.outcome': 'failure' if fault == 'environment' else 'success',
                          'steps.tb_restore.outputs.hit': 'false',
                          'steps.tc_restore.outputs.poisoned': 'false',
                          'steps.tb_restore.outputs.poisoned': 'false',
                          'steps.tb_inputs.outputs.key': MATRIX['tb'] + 'new'}
                successful = fault != 'environment'
                cancelled = fault == 'cancel_before_compile'
                executed, saved, outcomes = [], [], {}
                for current in STEPS[STEPS.index(step('Download sources')):]:
                    # Evaluate the real if expression, including GitHub's implicit
                    # success() when no status function appears. No copied gate.
                    expr = current.get('if', 'True').removeprefix('${{').removesuffix('}}').strip()
                    has_status = re.search(r'\b(success|failure|cancelled|always)\(', expr)
                    for name, value in {'success()': successful and not cancelled,
                                        'failure()': not successful, 'cancelled()': cancelled,
                                        'always()': True}.items():
                        expr = expr.replace(name, repr(value))
                    expr = re.sub(r"hashFiles\('[^']+'\)", "'fixture-archive'", expr)
                    ref = {'other-branch': 'refs/heads/preview', 'tag-ref': 'refs/tags/preview'}.get(fault, 'refs/heads/main')
                    expr = expr.replace('github.ref', repr(ref))
                    expr = re.sub(r'steps\.[\w.-]+', lambda m: repr(values.get(m[0], '')), expr)
                    expr = re.sub(r'!(?!=)', 'not ', expr).replace('&&', ' and ').replace('||', ' or ')
                    # Trusted local YAML and repr-quoted fixture values only;
                    # no event/network input or builtins reach this evaluator.
                    eligible = (bool(has_status) or (successful and not cancelled)) and eval(
                        expr, {'__builtins__': {}})
                    name = current['name']
                    outcome = 'skipped'
                    if eligible:
                        executed.append(name)
                        if 'run' in current:
                            result = subprocess.run(['bash', '-eo', 'pipefail', '-c',
                                                     stubs + render(current['run'], values)],
                                                    cwd=base, env=dict(env, STEP_NAME=name, **render_env(current, values)),
                                                    text=True, capture_output=True)
                            outcome = 'success' if result.returncode == 0 else 'failure'
                            if current.get('id') and (base / 'output').exists():
                                for line in (base / 'output').read_text().splitlines():
                                    key, value = line.split('=', 1)
                                    values[f"steps.{current['id']}.outputs.{key}"] = value
                                (base / 'output').unlink()
                        else:
                            self.assertIn(current['uses'], ('actions/cache/save@v6', 'actions/upload-artifact@v7'))
                            outcome = 'failure' if name == fault else 'success'
                            if outcome == 'success' and current['uses'] == 'actions/cache/save@v6':
                                saved.append(current['with']['path'])
                        conclusion = 'success' if outcome == 'failure' and current.get('continue-on-error') else outcome
                        successful = successful and conclusion == 'success'
                    outcomes[name] = outcome
                    if current.get('id'):
                        values[f"steps.{current['id']}.outcome"] = outcome
                        values[f"steps.{current['id']}.conclusion"] = (
                            'success' if outcome == 'failure' and current.get('continue-on-error') else outcome)
                    if name == stage['name'] and fault == 'cancel_after_stage':
                        cancelled = True
                should_publish = fault not in ('environment', 'Validate formal firmware', 'Build installer', 'Download sources', 'Compile firmware', stage['name'],
                                               'cancel_before_compile', 'cancel_after_stage', 'other-branch', 'tag-ref')
                self.assertEqual(publish['name'] in executed, should_publish, (fault, outcomes))
                if fault in ('other-branch', 'tag-ref'):
                    self.assertEqual(outcomes[stage['name']], 'success')
                calls = (base / 'calls').read_text() if (base / 'calls').exists() else ''
                self.assertEqual('release create' in calls, should_publish)
                for name in ('Collect build record', 'Upload build record'):
                    self.assertEqual(name in executed, not (fault == 'environment' or fault.startswith('cancel_')),
                                     (fault, outcomes))
                if fault in ('', publish['name'], 'Collect build record', 'Upload build record'):
                    self.assertEqual(saved, ['ccarchive', 'tcarchive', 'tbarchive', 'dlarchive'])
                if fault in [s['name'] for s in cache_tail]:
                    self.assertEqual(outcomes[fault], 'failure')
                    self.assertEqual(outcomes[publish['name']], 'success')
                    after = cache_tail.index(step(fault)) + 1
                    self.assertTrue(all(outcomes[s['name']] == 'skipped' for s in cache_tail[after:]))
                self.assertEqual(successful, fault in ('', 'other-branch', 'tag-ref', 'Collect build record', 'Upload build record') or fault.startswith('cancel_'))


class CachePublicationIntegrationTests(unittest.TestCase):
    def test_record_preparation_preserves_device_manifest(self):
        for exists in (True, False):
            with self.subTest(exists=exists), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                output, _ = release.ReleaseTests().fixture(base)
                manifest = output / (release.IMAGE.removesuffix('-squashfs-sysupgrade.itb') + '.manifest')
                if exists:
                    if not manifest.exists():
                        manifest.write_bytes(b'fixture-package - 2\n')
                    expected = manifest.read_bytes()
                else:
                    manifest.unlink(missing_ok=True)
                    expected = b'fixture-package - 1\n'
                prepare(base)
                self.assertEqual(manifest.read_bytes(), expected)

    def test_stage_status_gate_after_complete_cache_tail(self):
        publish = step('Publish firmware and prune releases')
        self.assertEqual(step('Validate and stage firmware').get('id'), 'stage')
        self.assertEqual(publish.get('if'), PUBLISH_GATE)
        self.assertEqual(publish['env'], {'GH_TOKEN': '${{ secrets.RELEASE_TOKEN }}'})
        self.assertEqual(STEPS[-1], publish)
        self.assertLess(STEPS.index(step('Prune old download caches')), STEPS.index(publish))
        for item in STEPS[STEPS.index(step('Prepare build caches')):STEPS.index(step('Prune old download caches')) + 1]:
            self.assertNotRegex(item.get('if', ''), r'\b(always|failure|cancelled)\(')
            self.assertFalse(item.get('continue-on-error', False))

    def replay(self, fault, tc_hit='false', tb_hit='true'):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            release.ReleaseTests().fixture(base)
            prepare(base)
            if fault == 'metadata-feed':
                (base / 'feeds.conf').write_text(
                    'src-git packages https://example.invalid/packages\n'
                    'src-git-full luci https://example.invalid/luci\n')
            if fault == 'metadata':
                (base / '.custom-revisions.tsv').unlink()
            if fault == 'metadata-external':
                (base / '.external-packages/provenance.json').unlink()
            if fault == 'metadata-external-invalid':
                (base / '.external-packages/provenance.json').write_text('{')
            if fault == 'validation':
                (base / '.config').write_text('CONFIG_TARGET_wrong=y\n')
            if fault == 'missing-curl' or fault.startswith('missing-kmod-'):
                config = base / '.config'
                config.write_text(config.read_text().replace('CONFIG_PACKAGE_' + fault[8:] + '=y\n', ''))
            if fault == 'pre-stage-corruption':
                image = next((base / 'openwrt_bin').rglob('*sysupgrade.itb'))
                raw = image.read_bytes()
                image.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
            cc = base / 'staging_dir/host/bin/ccache'
            cc.parent.mkdir(parents=True)
            cc.write_text('#!/bin/sh\nexit 0\n')
            cc.chmod(0o755)
            for directory in ('ccarchive', 'tcarchive', 'dlarchive', 'dlcache'):
                (base / directory).mkdir()
            state = base / 'state.json'
            old = [entry(i, MATRIX[tier] + 'old') for i, tier in enumerate(('cc', 'tc', 'dl'), 1)]
            state.write_text(json.dumps(dict(entries=old, calls=[], reads=0,
                                             fail_reads=[2] if fault == 'readback' else [])))
            gh = GH.replace("if a == ['api', '--paginate'", DRAFT_API + """
p.write_text(json.dumps(s))
current_release_call(a, os.environ['FAULT'])
if a[:2] == ['api', 'repos/fixture/repo/git/ref/heads/main']:
    print(os.environ['GITHUB_SHA']); sys.exit(0)
elif len(a) == 4 and a[0] == 'api' and '/git/ref/tags/' in a[1] and a[2:] == ['--jq', '.object.sha']:
    print('c'*40); sys.exit(0)
elif a == GRAPHQL_API:
    current = Path('firmware/version.txt').read_text().strip()
    old = current.rsplit('-r', 1)[0] + '-r1-24.01.01_08.00.00'
    if 'releases' not in s:
        s['releases'] = [dict(tag_name=tag, id=1000 if tag == current else i, draft=False,
                              prerelease=False, published_at=f'2024-01-0{i}T00:00:00Z')
                         for i,tag in enumerate([old,current],1)]
    p.write_text(json.dumps(s)); print_inventory([s['releases']]); sys.exit(0)
elif a == ['api', 'repos/fixture/repo/releases/1']:
    p.write_text(json.dumps(s)); print(json.dumps(s['releases'][0])); sys.exit(0)
elif a == ['api', '--method', 'DELETE', 'repos/fixture/repo/releases/1']:
    s['releases'] = [row for row in s['releases'] if row['id'] != 1]
    p.write_text(json.dumps(s)); sys.exit(0)
elif a == ['api', '--paginate'""")
            (base / 'gh').write_text(gh)
            (base / 'gh').chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'],
                       MOCK_STATE=str(state), GITHUB_REF='refs/heads/main',
                       GITHUB_SHA='a'*40, GITHUB_REPOSITORY='fixture/repo',
                       GITHUB_OUTPUT=str(base / 'output'), RUNNER_TEMP=tmp,
                       DK_OPENWRT=tmp, FAULT=fault, IMAGE_ID='sha256:'+'a'*64, BUILDER_FINGERPRINT='b'*64)
            # Real nested compile shell and stage; compiler, Docker and archive
            # compressor are external boundaries. No firmware build/network occurs.
            prefix = '''
make() { if [ "$1" = download ]; then [ "$FAULT" != download ]; else [ "$FAULT" != compile ]; fi; }
git() {
    if [ "$1" = push ]; then
        python3 -c '
import json, os, sys
from pathlib import Path
p = Path(os.environ["MOCK_STATE"])
s = json.loads(p.read_text())
s["calls"].append(["git", *sys.argv[1:]])
p.write_text(json.dumps(s))' "$@"
    else
        [ "$*" = 'config --global tar.umask 0022' ]
    fi
}
docker_exec() {
    shift
    if [ "$1" = python3 ] && [ "$2" = /cache-scripts/build_record.py ]; then
        python3 scripts/build_record.py "$DK_OPENWRT" build-record
    elif [ "$1" = python3 ] && [ "$2" = /cache-scripts/build_installer.py ]; then
        # No make/firmware build: complete fixture bytes and evidence preexist.
        [ "$FAULT" != installer ]
    elif [ "$1" = python3 ] && [ "$2" = /cache-scripts/cache.py ]; then
        [ "$FAULT" != package ] || return 17
        mkdir -p "${5#/}"
        suffix=tar.gz; [ "$3" != toolchain ] || suffix=tar.zst
        truncate -s 100 "${5#/}/$3.$suffix" || return
        if [ "$FAULT" = "pack-$3" ]; then
            if [ "$3" = toolchain ]; then touch tcarchive/key tcarchive/toolchain.tar.gz || return; fi
            return 42
        fi
    else
        "$@"
    fi
}
sudo() { "$@"; }
export -f make docker_exec sudo git
'''
            subprocess.run(['python3', str(ROOT/'scripts/dlcache.py'), 'snapshot',
                            str(base/'dlcache'), str(base/'dlcache-before.json')], check=True,
                           capture_output=True)
            (base/'dlcache/new-download').write_bytes(b'fixture download')
            if fault == 'fingerprint':
                (base / 'dlcache/broken').symlink_to('missing')
            values = {'secrets.RELEASE_TOKEN': 'fixture-token',
                      'steps.tc_restore.outputs.hit': tc_hit,
                      'steps.environment.outcome': 'success',
                      'steps.tb_restore.outputs.hit': tb_hit,
                      'steps.tc_restore.outputs.poisoned': 'false',
                      'steps.tb_restore.outputs.poisoned': 'false',
                      'steps.tb_inputs.outputs.key': MATRIX['tb'] + 'new',
                      'steps.inputs.outputs.key': MATRIX['tc'] + 'new',
                      'steps.gh.outputs.cache-primary-key': MATRIX['cc'] + 'new',
                      'steps.dl.outputs.cache-primary-key': MATRIX['dl'] + 'new',
                      'steps.dl.outputs.cache-matched-key': '',
                      'steps.stage.outcome': 'skipped'}
            successful, cancelled = True, False
            outcomes, executed, logs = {}, [], []
            self.conclusions = {}
            def condition(expr):
                expression = expr.removeprefix('${{').removesuffix('}}').strip()
                status = re.search(r'\b(success|failure|cancelled|always)\(', expression)
                if not status and (not successful or cancelled):
                    return False  # Actions implicit success(), not just expression truth.
                for token, value in [('!cancelled()', not cancelled), ('cancelled()', cancelled),
                                     ('success()', successful), ('failure()', not successful), ('always()', True)]:
                    expression = expression.replace(token, repr(value))
                expression = re.sub(r"hashFiles\('([^']+)'\)",
                                    lambda m: repr('present' if (base/m[1]).exists() else ''), expression)
                expression = expression.replace('github.ref', repr(env['GITHUB_REF']))
                expression = re.sub(r'steps\.[\w.-]+', lambda m: repr(values.get(m[0], '')), expression)
                # Only trusted repository comparisons and repr-quoted local
                # fixture values are evaluated, never external/event input.
                return eval(expression.replace('&&', ' and '), {'__builtins__': {}})
            for item in STEPS[STEPS.index(step('Download sources')):]:
                name = item['name']
                if fault == 'cancel' and name == 'Prepare build caches':
                    cancelled = True
                if not condition(item.get('if', 'True')):
                    outcomes[name] = 'skipped'
                    continue
                executed.append(name)
                if 'run' in item:
                    publishing = name == 'Publish firmware and prune releases'
                    shell = ['bash', '-e']
                    staged = ({p: p.read_bytes() for p in (base / 'firmware').glob('*.itb')}
                              if publishing and fault == 'post-create-corruption' else None)
                    result = subprocess.run(shell + ['-c', prefix + render(item['run'], values)],
                                            cwd=base, env=dict(env, **render_env(item, values)), text=True, capture_output=True)
                    rc = result.returncode
                    logs.append(name + '\n' + result.stdout + result.stderr)
                    if staged is not None:
                        snapshot = base / 'draft-assets' / str(CURRENT_ID)
                        self.assertCountEqual([p.name for p in snapshot.iterdir()], [p.name for p in staged])
                        for path, original in staged.items():
                            self.assertEqual(path.read_bytes(), original, path.name)
                            expected = (bytes([original[0] ^ 1]) + original[1:]
                                        if path.name == release.IMAGE else original)
                            self.assertEqual((snapshot / path.name).read_bytes(), expected, path.name)
                else:
                    self.assertIn(item['uses'], ('actions/cache/save@v6', 'actions/upload-artifact@v7'))
                    rc = 23 if ((fault == 'save' and item['uses'] == 'actions/cache/save@v6') or
                                   (fault == 'upload' and item['uses'] == 'actions/upload-artifact@v7')) else 0
                    if not rc and item['uses'] == 'actions/cache/save@v6':
                        inventory = json.loads(state.read_text())
                        inventory['entries'].append(entry(100+len(executed), render(item['with']['key'], values)))
                        state.write_text(json.dumps(inventory))
                outcome = 'success' if rc == 0 else 'failure'
                if name == 'Validate and stage firmware' and rc == 0 and fault in ('post-stage-corruption', 'record-and-image-corruption'):
                    image = next((base / 'firmware').glob('*sysupgrade.itb'))
                    raw = image.read_bytes()
                    image.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
                    if fault == 'record-and-image-corruption':
                        import hashlib
                        path = base / 'firmware/accepted-images.json'
                        record = json.loads(path.read_text())
                        record['images'][0]['digest'] = 'sha256:' + hashlib.sha256(image.read_bytes()).hexdigest()
                        path.write_text(json.dumps(record))
                outcomes[name] = outcome
                if item.get('id'):
                    values[f"steps.{item['id']}.outcome"] = outcome
                    output = base/'output'
                    if output.exists():
                        for line in output.read_text().splitlines():
                            k, v = line.split('=', 1)
                            values[f"steps.{item['id']}.outputs.{k}"] = v
                        output.unlink()
                conclusion = 'success' if outcome == 'failure' and item.get('continue-on-error') else outcome
                self.conclusions[name] = conclusion
                if item.get('id'):
                    values[f"steps.{item['id']}.conclusion"] = conclusion
                logs.append(f'{name}: outcome={outcome} conclusion={conclusion}')
                successful = successful and conclusion == 'success'
            return outcomes, executed, json.loads(state.read_text()), '\n'.join(logs)

    def test_download_failure_never_compiles_stages_or_publishes(self):
        for tc, tb in (('true', ''), ('false', 'true'), ('false', 'false')):
            with self.subTest(tc=tc, tb=tb):
                outcomes, _, inventory, log = self.replay('download', tc_hit=tc, tb_hit=tb)
                self.assertEqual(outcomes['Download sources'], 'failure', log)
                for name in ('Compile firmware', 'Validate and stage firmware',
                             'Publish firmware and prune releases'):
                    self.assertEqual(outcomes[name], 'skipped', log)
                self.assertFalse(any(call[:2] == ['release', 'create']
                                     for call in inventory['calls']), log)

    def test_failed_pack_preserves_publication_and_only_skips_its_tier(self):
        tiers = [('ccache', 'compiler', 'cc'), ('toolchain', 'toolchain', 'tc'), ('dl', 'download', 'dl')]
        for i, (pack, _, tier) in enumerate(tiers, 1):
            with self.subTest(pack=pack):
                outcomes, _, inventory, log = self.replay('pack-' + pack)
                for name in ('Check download cache changes', 'Prepare build caches',
                             'Validate and stage firmware', 'Publish firmware and prune releases'):
                    self.assertEqual(outcomes[name], 'success', log)
                for _, label, candidate in tiers:
                    expected = 'skipped' if tier == candidate else 'success'
                    self.assertEqual(outcomes['Save ' + label + ' cache'], expected, log)
                    self.assertEqual(outcomes['Prune old ' + label + ' caches'], expected, log)
                self.assertEqual({item['id'] for item in inventory['entries'] if item['id'] <= 3}, {i}, log)
                self.assertIn(f'{pack} cache archive unavailable', log)

    def test_full_compile_stage_cache_publish_failure_matrix(self):
        for fault in ('none', 'download', 'compile', 'validation', 'cancel', 'package', 'save', 'readback', 'publish', 'metadata', 'metadata-feed', 'metadata-external', 'metadata-external-invalid', 'upload'):
            with self.subTest(fault=fault):
                outcomes, executed, inventory, log = self.replay(fault)
                published = fault not in ('download', 'compile', 'validation', 'cancel')
                if fault == 'download':
                    self.assertEqual(outcomes['Download sources'], 'failure', log)
                    self.assertEqual(outcomes['Compile firmware'], 'skipped', log)
                    self.assertEqual(outcomes['Validate and stage firmware'], 'skipped', log)
                creates = [call for call in inventory['calls'] if call[:2] == ['release', 'create']]
                self.assertEqual(bool(creates), published, log)
                self.assertEqual(PUBLIC in inventory['calls'], published and fault != 'publish', log)
                self.assertEqual(release_deletes(inventory['calls']),
                                 [['api', '--method', 'DELETE', 'repos/fixture/repo/releases/1']]
                                 if published and fault != 'publish' else [], log)
                old_tag = f"W1700K-{MATRIX['title']}-r1-24.01.01_08.00.00"
                self.assertEqual([c for c in inventory['calls'] if c[0] == 'git'],
                                 [tag_delete(old_tag)] if published and fault != 'publish' else [], log)
                self.assertEqual(outcomes['Publish firmware and prune releases'],
                                 'failure' if fault == 'publish' else 'success' if published else 'skipped', log)
                if fault in ('metadata', 'metadata-feed', 'metadata-external', 'metadata-external-invalid'):
                    self.assertEqual(outcomes['Collect build record'], 'failure', log)
                    self.assertEqual(outcomes['Upload build record'], 'success', log)
                    self.assertEqual(self.conclusions['Collect build record'], 'success', log)
                if fault == 'upload':
                    self.assertEqual(outcomes['Upload build record'], 'failure', log)
                    self.assertEqual(self.conclusions['Upload build record'], 'success', log)
                if fault in ('none', 'publish', 'metadata', 'metadata-feed', 'metadata-external', 'metadata-external-invalid', 'upload'):
                    self.assertEqual({item['key'] for item in inventory['entries']},
                                     {MATRIX[tier] + 'new' for tier in ('cc', 'tc', 'dl')}, log)
                    self.assertLess(executed.index('Prune old download caches'),
                                    executed.index('Publish firmware and prune releases'))
                else:
                    self.assertTrue({1, 2, 3} <= {item['id'] for item in inventory['entries']}, log)
                if fault in ('save', 'readback'):
                    self.assertEqual(outcomes['Check toolchain cache budget'], 'skipped', log)
                if fault == 'package':
                    self.assertEqual(outcomes['Prepare build caches'], 'failure', log)
                    self.assertEqual(outcomes['Save compiler cache'], 'skipped', log)

    def test_missing_required_dependencies_never_stage_or_publish(self):
        for package in ('curl', 'kmod-nft-tproxy', 'kmod-tun', 'kmod-inet-diag', 'kmod-netlink-diag'):
            with self.subTest(package=package):
                outcomes, _, inventory, log = self.replay('missing-' + package)
                self.assertEqual(outcomes['Validate formal firmware'], 'failure', log)
                self.assertIn('required dependency: ' + package, log)
                self.assertEqual(outcomes['Build installer'], 'skipped', log)
                self.assertEqual(outcomes['Validate and stage firmware'], 'skipped', log)
                self.assertEqual(outcomes['Publish firmware and prune releases'], 'skipped', log)
                self.assertFalse(any(call[:2] == ['release', 'create'] for call in inventory['calls']), log)
                self.assertFalse(release_deletes(inventory['calls']), log)

    def test_native_and_staged_corruption_never_mutate_releases(self):
        for fault in ('pre-stage-corruption', 'post-stage-corruption', 'record-and-image-corruption'):
            with self.subTest(fault=fault):
                outcomes, _, inventory, log = self.replay(fault)
                self.assertFalse(any(call[:2] == ['release', 'create'] for call in inventory['calls']), log)
                self.assertFalse(release_deletes(inventory['calls']), log)
                if fault == 'pre-stage-corruption':
                    self.assertEqual(outcomes['Validate formal firmware'], 'failure', log)
                    self.assertEqual(outcomes['Validate and stage firmware'], 'skipped', log)
                else:
                    self.assertEqual(outcomes['Validate and stage firmware'], 'success', log)
                    self.assertEqual(outcomes['Publish firmware and prune releases'], 'failure', log)

    def test_same_size_uploaded_mutation_fails_frozen_digest_before_retention(self):
        outcomes, _, inventory, log = self.replay('post-create-corruption')
        create, = (call for call in inventory['calls'] if call[:2] == ['release', 'create'])
        self.assertIn('--draft', create, log)
        self.assertFalse(any(call[:3] == ['api', '--method', 'PATCH']
                             for call in inventory['calls']), log)
        self.assertFalse(release_deletes(inventory['calls']), log)
        self.assertEqual(outcomes['Publish firmware and prune releases'], 'failure', log)
        self.assertIn('Release asset digest mismatch', log)

    def test_real_fingerprint_failure_preserves_good_release_and_denies_download_save(self):
        outcomes, _, inventory, log = self.replay('fingerprint')
        self.assertEqual(outcomes['Validate and stage firmware'], 'success', log)
        self.assertEqual(outcomes['Check download cache changes'], 'success', log)
        self.assertIn('unsupported linked download', log)
        self.assertIn('Download cache comparison failed; skipping its save.', log)
        for name in ('Check download cache budget', 'Save download cache', 'Prune old download caches'):
            self.assertEqual(outcomes[name], 'skipped', log)
        for name in ('Save compiler cache', 'Save toolchain cache'):
            self.assertEqual(outcomes[name], 'success', log)
        self.assertIn(3, {item['id'] for item in inventory['entries']}, log)
        self.assertEqual(outcomes['Publish firmware and prune releases'], 'success', log)
        self.assertTrue(any(call[:2] == ['release', 'create'] for call in inventory['calls']), log)
