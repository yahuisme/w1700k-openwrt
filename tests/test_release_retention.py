"""Execute the complete publish shell with local gh, real jq and no network."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts.release_retention import select
from test_cache_workflow import step, ROOT, MATRIX
from record_fixture import staged_images, acceptance, DRAFT_API, DRAFT_URL, DISCOVER_DRAFT, CURRENT_ID, API, PUBLIC

BLOCK = step('Publish firmware and prune releases')['run']
PREFIX = 'W1700K-ImmortalWrt-'
CURRENT = PREFIX + 'r8-26.01.03_08.00.00'
OLD = PREFIX + 'r999999-26.01.01_08.00.00'
PREVIOUS = PREFIX + 'r7-26.01.02_08.00.00'
NEWER = PREFIX + 'r9-26.01.04_08.00.00'
MAIN = ['api', 'repos/fixture/repo/git/ref/heads/main', '--jq', '.object.sha']
RELEASES = 'repos/fixture/repo/releases/'
RAW_SHA = 'c' * 40  # Annotated tag object, not its peeled commit ('a' * 40).


def tag_ref(tag):
    return ['api', 'repos/fixture/repo/git/ref/tags/' + tag, '--jq', '.object.sha']


def tag_delete(tag):
    return ['git', 'push', '--no-follow-tags', f'--force-with-lease=refs/tags/{tag}:{RAW_SHA}',
            'origin', f':refs/tags/{tag}']


GIT = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with Path('calls').open('a') as f:
    f.write(json.dumps(['git', *sys.argv[1:]]) + '\\n')
if os.environ['FAULT'] == 'lease-refused':
    print('fixture: stale tag lease', file=sys.stderr)
    sys.exit(31)
'''
GH = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
fault = os.environ['FAULT']
release_path = 'repos/fixture/repo/releases/'
''' + DRAFT_API + '''
with Path('calls').open('a') as f:
    f.write(json.dumps(args) + '\\n')
current_release_call(args, os.environ.get('MODE') or fault)
if args == ['api', 'repos/fixture/repo/git/ref/heads/main', '--jq', '.object.sha']:
    if ((Path('old-read').exists() and fault == 'main-error-after-read')
            or (Path('post-list').exists() and fault == 'main-error-after-delete')):
        sys.exit(19)
    stale = ((Path('listed').exists() and fault == 'advance-after-list')
             or (Path('old-read').exists() and fault == 'advance-after-read')
             or (Path('post-list').exists() and fault == 'advance-after-delete'))
    before_public = (fault == 'advance-before-public' and Path('draft-api.json').exists()
                     and json.loads(Path('draft-api.json').read_text()).get('draft_reads') == 2)
    print('b' * 40 if stale or before_public else os.environ['GITHUB_SHA'])
elif args == REST_API and fault == 'rest-omits-current':
    pages = json.loads(Path('pages.json').read_text())
    print(json.dumps([[row for row in pages[0] if row['id'] != CURRENT_ID]]))
    sys.exit(0)
elif args == GRAPHQL_API:
    again = Path('listed').exists()
    Path('listed').touch()
    deleted = Path('deleted')
    if deleted.exists():
        first_post_read = not Path('post-list').exists()
        Path('post-list').touch()
        if Path('after.json').exists():
            print_inventory_file(Path('after.json'))
        else:
            removed = set(map(int, deleted.read_text().splitlines()))
            rows = [row for page in json.loads(Path('pages.json').read_text()) for row in page
                    if row['id'] not in removed or (row['id'] == 1 and fault.startswith('stale-deleted-id'))]
            if fault == 'deleted-id-reappears-later':
                post_reads = Path('post-reads')
                count = int(post_reads.read_text()) + 1 if post_reads.exists() else 1
                post_reads.write_text(str(count))
                if count >= 3:
                    rows.append(dict(id=1, tag_name='unrelated-tag', published_at=None,
                                     draft=True, prerelease=False))
            if fault == 'tag-reused-after-delete':
                tag = next(row['tag_name'] for page in json.loads(Path('pages.json').read_text())
                           for row in page if row['id'] == 1)
                rows.append(dict(id=2000, tag_name=tag, published_at=None, draft=True, prerelease=False))
            if fault == 'same-count-post-list-drift' and not first_post_read:
                rows[0] = dict(id=2000, tag_name=os.environ['FIXTURE_OLD_TAG'], published_at=None,
                               draft=True, prerelease=False)
            print_inventory([rows[i:i+100] for i in range(0, len(rows), 100)])
        sys.exit(19 if fault == 'post-list-error' else 0)
    if again and fault in ('anchor-replaced-before-delete', 'candidate-replaced-before-delete'):
        replaced = 1000 if fault.startswith('anchor-') else 1
        pages = json.loads(Path('pages.json').read_text())
        for page in pages:
            for row in page:
                if row['id'] == replaced:
                    row['id'] = 2000
        print_inventory(pages)
        sys.exit(0)
    print_inventory_file(Path('pages.json'))
    sys.exit(19 if fault == 'list' else 0)

elif len(args) == 4 and args[0] == 'api' and '/git/ref/tags/' in args[1] and args[2:] == ['--jq', '.object.sha']:
    print('null' if fault == 'invalid-old-ref' else 'c' * 40)
    sys.exit(19 if fault in ('old-ref-error', 'stale-deleted-id-ref-error') else 0)
elif (len(args) == 2 and args[0] == 'api' and args[1].startswith(release_path)
      and args[1][len(release_path):].isdigit()):
    old_id = int(args[1][len(release_path):])
    rows = [row for page in json.loads(Path('pages.json').read_text()) for row in page]
    row = next(row for row in rows if row['id'] == old_id)
    Path('old-read').touch()
    if old_id == 1:
        if fault in ('replaced-before-read', 'replaced-after-read'):
            Path('replacement.json').write_text(json.dumps(dict(row, id=2001)))
            if fault == 'replaced-before-read':
                sys.exit(44)  # The old ID is gone although the tag still has a Release.
        changes = {'wrong-id': {'id': 2001}, 'string-id': {'id': '1'}, 'bool-id': {'id': True},
                   'wrong-tag': {'tag_name': 'another-tag'}, 'republished': {'published_at': '2026-01-02T00:00:00Z'},
                   'draft': {'draft': True}, 'prerelease': {'prerelease': True}, 'null-draft': {'draft': None}}
        row.update(changes.get(fault, {}))
        if fault == 'malformed-old':
            print('{'); sys.exit(0)
    print(json.dumps(row))
elif len(args) == 4 and args[:3] == ['api', '--method', 'DELETE'] and args[3].startswith(release_path):
    old_id = int(args[3][len(release_path):])
    if fault == 'delete' or (fault == 'replaced-after-read' and old_id == 1):
        sys.exit(23)  # No Release remains at the selected ID.
    with Path('deleted').open('a') as f:
        f.write(str(old_id) + '\\n')
else:
    sys.exit(99)
'''


def release(tag: str, day: int, *, id=None) -> dict:
    return dict(tag_name=tag, published_at=f'2026-01-{day:02d}T00:00:00Z',
                id=(1000 if tag == CURRENT else day) if id is None else id, draft=False, prerelease=False)


class RetentionTests(unittest.TestCase):
    def replay(self, pages, expected=(), fault='', success=True, checked=None, *, after=None, kept_tags=(), with_calls=False):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'scripts').symlink_to(ROOT / 'scripts')
            (base / 'firmware').mkdir()
            (base / 'firmware/version.txt').write_text(CURRENT + '\n')
            (base / 'firmware/release-notes.md').write_text('fixture')
            staged_images(base)
            (base / 'gh').write_text(GH)
            (base / 'gh').chmod(0o755)
            (base / 'git').write_text(GIT)
            (base / 'git').chmod(0o755)
            (base / 'pages.json').write_text(pages if isinstance(pages, str) else json.dumps(pages))
            if after is not None:
                (base / 'after.json').write_text(after if isinstance(after, str) else json.dumps(after))
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'],
                       GITHUB_SHA='a' * 40, GITHUB_REPOSITORY='fixture/repo', FAULT=fault,
                       SYSTEM=MATRIX['system'], FIXTURE_OLD_TAG=OLD)
            self.assertIn('${{ steps.stage.outputs.acceptance }}', BLOCK)
            block = BLOCK.replace('${{ steps.stage.outputs.acceptance }}', acceptance(base))
            result = subprocess.run(['bash', '-e', '-c', block],
                                    cwd=base, env=env, capture_output=True, text=True)
            calls = [json.loads(line) for line in (base / 'calls').read_text().splitlines()]
            log = result.stdout + result.stderr
            self.assertEqual(result.returncode == 0, success, log)
            deletes = [c for c in calls if c[:2] == ['release', 'delete']
                       or c[0] == 'api' and 'DELETE' in c]
            self.assertCountEqual(deletes, [['api', '--method', 'DELETE', RELEASES + str(i)] for i in expected], log)
            reads = [c for c in calls if len(c) == 2 and c[0] == 'api'
                     and c[1].startswith(RELEASES) and c[1][len(RELEASES):].isdigit()
                     and c[1] != RELEASES + '1000']
            if checked is not None:
                self.assertCountEqual(reads, [['api', RELEASES + str(i)] for i in checked], log)
            targets = []
            post_lists = 0
            rows = {} if isinstance(pages, str) else {row['id']: row['tag_name'] for page in pages for row in page}
            for delete in deletes:
                old_id = int(delete[3][len(RELEASES):])
                tag = rows[old_id]
                index = calls.index(delete)
                self.assertEqual(calls[index-4:index], [['api', delete[3]], tag_ref(tag), API, MAIN],
                                 'Expected raw tag SHA and a fresh inventory before DELETE: ' + log)
                if fault in ('delete', 'replaced-after-read'):
                    continue
                self.assertEqual(calls[index+1], API, calls)
                post_lists += 1
                if calls[index+2:index+3] == [API]:
                    post_lists += 1
                if fault in ('old-ref-error', 'invalid-old-ref'):
                    continue
                if tag not in kept_tags:
                    push = tag_delete(tag)
                    self.assertEqual(calls[index+2:index+5], [API, MAIN, push], calls)
                    targets.append(push)
            self.assertCountEqual([c for c in calls if c[0] == 'git'], targets, calls)
            if fault.startswith('replaced-'):
                replacement = json.loads((base / 'replacement.json').read_text())
                self.assertEqual(replacement, release(OLD, 1, id=2001))
                self.assertNotIn(['api', RELEASES + '2001'], calls)
                self.assertEqual(sum(c[:2] == ['api', RELEASES + 'tags/' + OLD] for c in calls), 0)
                self.assertEqual(tag_ref(OLD) in calls, fault == 'replaced-after-read')
            raw_ref_reads = sum(len(c) == 4 and c[:1] == ['api'] and '/git/ref/tags/' in c[1] for c in calls)
            creates = [c for c in calls if c[:2] == ['release', 'create']]
            if not creates:
                self.assertNotIn(PUBLIC, calls)
                return (result, calls) if with_calls else result
            create, = creates
            if PUBLIC in calls:
                current_read = ['api', RELEASES + '1000']
                publish_index = calls.index(PUBLIC)
                self.assertEqual(calls[:publish_index].count(current_read), 2)
                if fault != 'patch-error':
                    self.assertEqual(calls[publish_index+1], current_read)
                self.assertEqual(calls[publish_index-1], MAIN)
            if success and PUBLIC in calls:
                self.assertEqual(calls.count(API), 1 + raw_ref_reads + post_lists)
            self.assertEqual(create[2], CURRENT)
            expected_images = json.loads((ROOT / 'user/default/build.json').read_text())['images']
            self.assertEqual({Path(arg).name for arg in create if arg.endswith('.itb')}, set(expected_images))
            self.assertEqual(create[create.index('--target') + 1], 'a' * 40)
            self.assertEqual(create[create.index('--title') + 1], CURRENT)
            if API in calls:
                self.assertLess(calls.index(PUBLIC), calls.index(API))
            return (result, calls) if with_calls else result

    def test_zero_releases(self):
        self.assertIn('retaining all releases', self.replay([[]]).stdout)

    def test_one_release(self):
        self.replay([[release(CURRENT, 3)]])

    def test_publish_draft_omitted_from_rest_list(self):
        for fault, lookup in (('', DISCOVER_DRAFT), ('tag-url', ['api', RELEASES + 'tags/' + CURRENT])):
            with self.subTest(fault=fault):
                _, calls = self.replay([[release(CURRENT, 3)]], fault=fault, with_calls=True)
                self.assertEqual(calls.count(lookup), 1)
                self.assertLess(calls.index(lookup), calls.index(PUBLIC))
                self.assertNotIn(API, calls[:calls.index(PUBLIC)])

    def test_current_plus_one_old_deletes_exact_release_and_tag(self):
        self.replay([[release(OLD, 1), release(CURRENT, 3)]], [1], checked=[1])

    def test_rest_list_omitting_verified_publication_does_not_block_retention(self):
        self.replay([[release(OLD, 1), release(CURRENT, 3)]], [1], checked=[1], fault='rest-omits-current')

    def test_draft_and_public_readback_use_only_the_uploaded_attachment_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'firmware').mkdir()
            (base / 'firmware/version.txt').write_text(CURRENT)
            (base / 'firmware/release-notes.md').write_text('fixture')
            staged_images(base)
            (base / 'firmware/unselected.itb').write_bytes(b'not attached')
            paths = sorted((base / 'firmware').glob(f'{MATRIX["system"]}-*.itb'))
            self.assertEqual(len(paths), 3)
            (base / 'upload inputs').mkdir()
            uploaded = {p.name: b'\x00\xffuploaded-' + p.name.encode() for p in paths}
            for name, data in uploaded.items():
                (base / 'upload inputs' / name).write_bytes(data)
            stub = base / 'gh'
            stub.write_text(GH)
            stub.chmod(0o755)
            env = dict(os.environ, FAULT='', MODE='', GITHUB_SHA='a' * 40)

            def gh(*args):
                return subprocess.check_output([str(stub), *args], cwd=base, env=env)

            files = [f'upload inputs/{p.name}' for p in reversed(paths)]
            self.assertEqual(gh('release', 'create', CURRENT, *files, '--target', env['GITHUB_SHA'],
                                '--verify-tag', '--title', CURRENT, '--notes-file',
                                'firmware/release-notes.md', '--prerelease=false', '--draft').decode().strip(),
                             DRAFT_URL)
            for name in uploaded:
                (base / 'upload inputs' / name).unlink()
                (base / 'firmware' / name).write_bytes(b'changed staging')

            for draft in (True, False):
                with self.subTest(draft=draft):
                    if not draft:
                        gh(*PUBLIC)
                    row = json.loads(gh('api', RELEASES + str(CURRENT_ID)))
                    self.assertEqual(row['id'], CURRENT_ID)
                    self.assertIs(row['draft'], draft)
                    self.assertCountEqual([asset['name'] for asset in row['assets']], uploaded)
                    for asset in row['assets']:
                        data = uploaded[asset['name']]
                        self.assertEqual(asset['size'], len(data))
                        self.assertEqual(asset['digest'], 'sha256:' + hashlib.sha256(data).hexdigest())
                        self.assertEqual(gh('api', RELEASES + f'assets/{asset["id"]}',
                                            '-H', 'Accept: application/octet-stream'), data)

    def test_tag_is_checked_before_draft_and_created_only_when_absent(self):
        pages = [[release(OLD, 1), release(CURRENT, 3)]]
        create_tag = ['api', '--method', 'POST', 'repos/fixture/repo/git/refs',
                      '-f', 'ref=refs/tags/' + CURRENT, '-f', 'sha=' + 'a' * 40, '--silent']
        read_tag = ['api', 'repos/fixture/repo/git/ref/tags/' + CURRENT]
        for fault, diagnostic in (
            ('', ''), ('annotated', ''), ('missing-tag', ''),
            ('tag-create-race', 'fixture: tag already exists'), ('missing-tag-recheck', 'returned non-zero'),
            ('tag-commit', 'tag commit does not match'), ('wrong-ref-name', 'unexpected exact release tag'),
            ('ref-forbidden', 'Cannot determine exact release tag ref'),
            ('bad-ref-json', 'Malformed exact release tag ref'),
        ):
            with self.subTest(fault=fault):
                result, calls = self.replay(pages, [1] if not diagnostic else [], fault=fault,
                                            success=not diagnostic, with_calls=True)
                self.assertEqual(calls.count(create_tag), int(fault in (
                    'missing-tag', 'tag-create-race', 'missing-tag-recheck')))
                self.assertEqual(calls[1], read_tag + ['--include'])
                if diagnostic:
                    self.assertIn(diagnostic, result.stderr)
                    self.assertFalse(any(c[:2] == ['release', 'create'] for c in calls))
                else:
                    create = next(c for c in calls if c[:2] == ['release', 'create'])
                    self.assertLess(calls.index(read_tag), calls.index(create))
                    self.assertIn(PUBLIC, calls)

    def test_draft_identity_assets_and_freshness_block_publication(self):
        pages = [[release(OLD, 1), release(CURRENT, 3)]]
        for fault, diagnostic in (
            ('foreign-draft-url', 'Unexpected uploaded draft URL'),
            ('malformed-draft-url', 'Unexpected uploaded draft URL'),
            ('wrong-draft-url', 'Uploaded draft identity does not match'),
            ('wrong-discovery-tag', 'Uploaded draft identity does not match'),
            ('invalid-discovery-id', 'Uploaded draft identity does not match'),
            ('public-discovery', 'Uploaded draft identity does not match'),
            ('draft-lookup-error', 'fixture: exact draft lookup failed'),
            ('wrong-draft-id', 'Unexpected release identity/state'),
            ('invalid-draft-id', 'Unexpected release identity/state'),
            ('wrong-draft-tag', 'Unexpected release identity/state'),
            ('draft-prerelease', 'Unexpected release identity/state'),
            ('draft-replaced-assets', 'Draft assets changed during verification'),
            ('tag-moved-before-public', 'tag commit does not match'),
            ('advance-before-public', 'Obsolete build'),
        ):
            with self.subTest(fault=fault):
                stale = fault == 'advance-before-public'
                result, calls = self.replay(pages, fault=fault, success=stale, with_calls=True)
                self.assertTrue(any(c[:2] == ['release', 'create'] for c in calls))
                self.assertIn(diagnostic, result.stdout if stale else result.stderr)
                self.assertNotIn(PUBLIC, calls)
                self.assertNotIn(API, calls)
                discovery = [c for c in calls if len(c) > 1 and '/releases/tags/' in c[1]]
                self.assertEqual(discovery, [] if fault in ('foreign-draft-url', 'malformed-draft-url')
                                 else [DISCOVER_DRAFT])

    def test_public_readback_must_still_match_same_id_state_and_assets(self):
        pages = [[release(OLD, 1), release(CURRENT, 3)]]
        for fault in ('patch-error', 'wrong-public-id', 'public-still-draft', 'public-digest'):
            with self.subTest(fault=fault):
                result, calls = self.replay(pages, fault=fault, success=False, with_calls=True)
                self.assertIn(PUBLIC, calls)
                self.assertNotIn(API, calls, 'no retention inventory before public readback')
                if fault != 'patch-error':
                    self.assertIn('Release asset digest mismatch' if fault == 'public-digest'
                                  else 'Unexpected release identity/state', result.stderr)

    def test_missing_or_unusable_old_tag_ref_does_not_block_release_delete(self):
        for fault in ('old-ref-error', 'invalid-old-ref'):
            with self.subTest(fault=fault):
                result = self.replay([[release(OLD, 1), release(CURRENT, 3)]], [1], fault=fault)
                self.assertIn(f'::warning::Skipping tag {OLD}: could not read its ref SHA', result.stdout)

    def test_post_delete_inventory_protects_any_release_on_later_page(self):
        current = release(CURRENT, 3)
        others = [release(f'unrelated-{i}', 20, id=i + 100) for i in range(100)]
        for state in ({}, {'draft': True, 'published_at': None}, {'prerelease': True}):
            with self.subTest(state=state):
                replacement = dict(release(OLD, 1, id=2001), **state)
                result = self.replay([[release(OLD, 1), current]], [1],
                                     after=[others, [current, replacement]], kept_tags=(OLD,))
                self.assertIn(f'::warning::Keeping tag {OLD}: a Release still uses it', result.stdout)

    def test_post_delete_inventory_must_be_readable_complete_and_anchored(self):
        current = release(CURRENT, 3)
        for after, fault in (('[[{', ''), ([[current], [release('unrelated', 9)]], ''),
                             ([[current, dict(release('unrelated', 9), id='9')]], ''),
                             ([[dict(current, id=2000)]], ''), ([[current]], 'post-list-error')):
            with self.subTest(after=after, fault=fault):
                result = self.replay([[release(OLD, 1), current]], [1], fault=fault,
                                     after=after, kept_tags=(OLD,))
                self.assertIn(f'::warning::Keeping tag {OLD}: Release inventory unavailable', result.stdout)

    def test_main_rechecked_after_post_delete_inventory(self):
        for fault, diagnostic in (('advance-after-delete', '::notice::Obsolete build'),
                                  ('main-error-after-delete', f'::warning::Keeping tag {OLD}: could not verify main')):
            with self.subTest(fault=fault):
                result = self.replay([[release(OLD, 1), release(CURRENT, 3)]], [1], fault=fault,
                                     kept_tags=(OLD,))
                self.assertIn(diagnostic, result.stdout)

    def test_refused_lease_warns_without_failing_publication(self):
        result = self.replay([[release(OLD, 1), release(CURRENT, 3)]], [1], fault='lease-refused')
        self.assertIn('fixture: stale tag lease', result.stderr)
        self.assertIn(f'::warning::Failed to delete tag {OLD}', result.stdout)

    def test_same_tag_replacement_after_asset_verification_keeps_older_releases(self):
        result = self.replay([[release(OLD, 1), release(CURRENT, 3, id=2000)]], checked=[])
        self.assertIn('retaining all releases', result.stdout)

    def test_anchor_must_still_exist_before_deleting_any_candidate(self):
        current, old = release(CURRENT, 3), release(OLD, 1)
        result = self.replay([[old, current]], fault='anchor-replaced-before-delete', checked=[1])
        self.assertIn('Verified release missing or replaced in inventory', result.stderr)
        self.assertIn('stopping cleanup', result.stdout)

    def test_unavailable_post_delete_inventory_stops_further_release_deletion(self):
        current, old, previous = release(CURRENT, 3), release(OLD, 1), release(PREVIOUS, 2)
        result = self.replay([[old, previous, current]], [1], fault='post-list-error', kept_tags=(OLD,))
        self.assertIn('stopping cleanup', result.stdout)

    def test_same_count_post_delete_inventory_drift_keeps_tag_and_stops_cleanup(self):
        others = [release(f'unrelated-{i}', 20, id=i + 100) for i in range(100)]
        result = self.replay([others, [release(OLD, 1), release(PREVIOUS, 2), release(CURRENT, 3)]],
                             [1], fault='same-count-post-list-drift', kept_tags=(OLD,))
        self.assertIn('Release inventory changed before tag deletion', result.stdout)

    def test_deleted_id_still_listed_stops_cleanup(self):
        current, old, previous = release(CURRENT, 3), release(OLD, 1), release(PREVIOUS, 2)
        for fault in ('stale-deleted-id', 'stale-deleted-id-ref-error'):
            with self.subTest(fault=fault):
                result = self.replay([[old, previous, current]], [1], fault=fault, kept_tags=(OLD,))
                self.assertIn('Deleted Release ID still listed: 1', result.stderr)
                self.assertIn('stopping cleanup', result.stdout)
                if fault.endswith('-ref-error'):
                    self.assertIn('could not read its ref SHA', result.stdout)

    def test_deleted_id_reappearing_after_two_matching_reads_stops_cleanup(self):
        current, old, previous = release(CURRENT, 3), release(OLD, 1), release(PREVIOUS, 2)
        result, calls = self.replay([[old, previous, current]], [1],
                                    fault='deleted-id-reappears-later', checked=[1, 2], with_calls=True)
        deleted = calls.index(['api', '--method', 'DELETE', RELEASES + '1'])
        previous_read = calls.index(['api', RELEASES + '2'])
        self.assertEqual(calls[deleted + 1:previous_read], [API, API, MAIN, tag_delete(OLD)])
        self.assertEqual(calls[previous_read:], [['api', RELEASES + '2'], tag_ref(PREVIOUS), API])
        self.assertIn('Deleted Release ID still listed: 1', result.stderr)
        self.assertIn('stopping cleanup', result.stdout)

    def test_different_release_reusing_tag_only_protects_that_tag(self):
        current, old, previous = release(CURRENT, 3), release(OLD, 1), release(PREVIOUS, 2)
        result = self.replay([[old, previous, current]], [1, 2], fault='tag-reused-after-delete', kept_tags=(OLD,))
        self.assertIn(f'Keeping tag {OLD}: a Release still uses it', result.stdout)

    def test_candidate_replaced_in_fresh_inventory_keeps_replacement_and_prunes_other(self):
        current, old, previous = release(CURRENT, 3), release(OLD, 1), release(PREVIOUS, 2)
        result = self.replay([[old, previous, current]], [2], fault='candidate-replaced-before-delete',
                             checked=[1, 2], after=[[dict(old, id=2000), current]])
        self.assertIn(f'Release {OLD} (ID 1) is no longer eligible', result.stdout)

    def test_invalid_current_readback_id_prevents_listing_and_deletion(self):
        result = self.replay([[release(OLD, 1), release(CURRENT, 3)]], fault='invalid-current-id',
                             success=False, checked=[])
        self.assertIn('Unexpected release identity/state', result.stderr)

    def test_old_candidate_replaced_before_read_skips_only_that_id(self):
        result = self.replay([[release(OLD, 1), release(PREVIOUS, 2), release(CURRENT, 3)]],
                             [2], fault='replaced-before-read', checked=[1, 2])
        self.assertIn(f'::warning::Skipping release {OLD} (ID 1)', result.stdout)

    def test_old_candidate_replaced_after_read_never_deletes_replacement(self):
        result = self.replay([[release(OLD, 1), release(CURRENT, 3)]],
                             [1], fault='replaced-after-read', checked=[1])
        self.assertIn(f'::warning::Failed to delete release {OLD} (ID 1)', result.stdout)

    def test_old_candidate_readback_requires_exact_production_identity(self):
        for fault in ('wrong-id', 'string-id', 'bool-id', 'wrong-tag', 'republished',
                      'draft', 'prerelease', 'null-draft', 'malformed-old'):
            with self.subTest(fault=fault):
                result = self.replay([[release(OLD, 1), release(CURRENT, 3)]], fault=fault, checked=[1])
                self.assertIn(f'::warning::Skipping release {OLD} (ID 1)', result.stdout)

    def test_main_is_rechecked_after_old_candidate_read(self):
        for fault in ('advance-after-read', 'main-error-after-read'):
            with self.subTest(fault=fault):
                self.replay([[release(OLD, 1), release(CURRENT, 3)]], fault=fault,
                            success=fault == 'advance-after-read', checked=[1])

    def test_older_releases_deleted_regardless_of_revision(self):
        self.replay([[release(OLD, 1), release(CURRENT, 3), release(PREVIOUS, 2)]], [1, 2])

    def test_multiple_pages_keep_protected_series(self):
        others = [release(f'unrelated-{i}', 20, id=i + 100) for i in range(98)]
        self.replay([others + [release(OLD, 1), release(PREVIOUS, 2)], [release(CURRENT, 3)]], [1, 2])

    def test_other_series_retired_oc_draft_prerelease_protected(self):
        protected = [release(t, 1, id=i + 100) for i, t in enumerate((
            'unrelated', 'MX4200-ImmortalWrt-r9-old', 'W1700K-ubi2-oc_26.01.01-08.00.00_r1',
            'W1700K-ubi2_oc-r9-26.01.01_08.00.00', 'W1700K-ubi2-OC_26.01.01-08.00.00_r1', 'W1700K-ubi2_OC-r9-26.01.01_08.00.00',
            PREFIX[:-1] + '-OC_26.01.01-08.00.00_r1', PREFIX[:-1] + '-OC-r9-26.01.01_08.00.00',
            'W1700K-OC-Immortalwrt_old',
            'W1700K-OpenWrt_26.01.01-08.00.00_r1',
            'W1700K-OpenWrt-r122-26.01.01_08.00.00',
            'W1700K-OpenWrt-OC-r9-26.01.01_08.00.00',
            'W1700K-ubi2_26.01.01-08.00.00_r1', 'W1700K-ubi2-r1-26.01.01_08.00.00'))]
        draft = release(PREFIX + 'r14-26.01.01_08.00.00', 1, id=21)
        draft['draft'] = True
        pre = release(PREFIX + 'r15-26.01.01_08.00.00', 1, id=22)
        pre['prerelease'] = True
        self.replay([protected + [draft, pre, release(OLD, 1),
                                 release(PREVIOUS, 2), release(CURRENT, 3)]], [1, 2], checked=[1, 2])

    def test_legacy_standard_forms_still_pruned(self):
        tags = [PREFIX[:-1] + '_26.01.01-08.00.00_r1', PREFIX + 'r2-26.01.01-08.00.00']
        self.replay([[release(CURRENT, 3)] + [release(tag, 1, id=i + 10) for i, tag in enumerate(tags)]],
                    range(10, 10 + len(tags)))

    def test_retired_openwrt_is_not_an_allowed_retention_target(self):
        current = 'W1700K-OpenWrt-r8-26.01.03_08.00.00'
        older = 'W1700K-ubi2_26.01.01-08.00.00_r1'
        pages = [[release(current, 3), release(older, 1)]]
        with self.assertRaisesRegex(ValueError, 'unsupported distribution: openwrt'):
            select(pages, 'openwrt', current, 3)

    def test_preserves_newer_build_or_publication(self):
        self.replay([[release(NEWER, 1, id=10), release(PREVIOUS, 4),
                      release(CURRENT, 3), release(OLD, 1)]], [1])

    def test_abnormal_inventory_retains_all(self):
        current, old = release(CURRENT, 3), release(OLD, 1)
        for pages in ([[current], [old]], [[current, old, old]],
                      [[current, old, dict(old, id=10)]], [[current, old, dict(old, tag_name=PREVIOUS)]],
                      [[current, old, dict(release(PREVIOUS, 2), published_at='missing')]]):
            with self.subTest(pages=pages):
                self.assertIn('retaining all releases', self.replay(pages).stdout)

    def test_unknown_suffix_is_not_a_production_tag(self):
        self.replay([[release(PREFIX + 'r1-old', 1), release(PREFIX + 'r5-26.99.03_08.00.00', 2), release(CURRENT, 3)]])

    def test_main_advances_during_listing(self):
        self.replay([[release(OLD, 1), release(CURRENT, 3)]], fault='advance-after-list')

    def test_missing_current_skips_cleanup(self):
        result = self.replay([[release(PREFIX + f'r{i}-old', i) for i in range(1, 5)]])
        self.assertIn('retaining all releases', result.stdout)

    def test_create_failure_prevents_listing_and_deletion(self):
        self.replay([[release(CURRENT, 3), release(PREFIX + 'r2-previous', 2),
                      release(PREFIX + 'r1-old', 1)]], fault='create', success=False)

    def test_partial_listing_failure_cannot_delete(self):
        self.replay([[release(CURRENT, 3), release(PREFIX + 'r2-previous', 2),
                      release(PREFIX + 'r1-old', 1)]], fault='list')

    def test_malformed_listing_cannot_delete(self):
        self.replay('[[{')

    def test_equal_publication_or_build_time_does_not_prove_age(self):
        self.replay([[release(OLD, 3, id=4), release(CURRENT, 3),
                      release(PREFIX + 'r6-26.01.03_08.00.00', 2)]])

    def test_deletion_failure_warns_without_failing_publication(self):
        result = self.replay([[release(CURRENT, 4), release(PREVIOUS, 2), release(OLD, 1)]],
                             [2, 1], fault='delete')
        self.assertIn('::warning::Failed to delete release', result.stdout)