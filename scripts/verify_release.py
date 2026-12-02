#!/usr/bin/env python3
"""Bind a draft and its public readback to the recipe commit and accepted images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

try:
    from .verify_staged import load_acceptance
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_staged import load_acceptance


def expected_commit():
    workflow_sha = os.environ.get('GITHUB_SHA', '')
    if not re.fullmatch(r'[0-9a-f]{40}', workflow_sha):
        raise ValueError('GITHUB_SHA must be an explicit full commit SHA')
    return workflow_sha


def tag_ref(endpoint, allow_missing):
    args = ['gh', 'api', endpoint]
    if not allow_missing:
        return json.loads(subprocess.check_output(args))
    # Only an explicit API 404 means absent; never create on an auth,
    # transport or malformed response. gh --include emits HTTP headers.
    response = subprocess.run([*args, '--include'], stdout=subprocess.PIPE)
    headers, separator, body = response.stdout.partition(b'\r\n\r\n')
    status = re.fullmatch(rb'HTTP/\d(?:\.\d)? (\d{3})(?: [^\r\n]*)?',
                          headers.splitlines()[0] if headers else b'')
    if separator and status and response.returncode == 1 and status[1] == b'404':
        error = json.loads(body)
        if isinstance(error, dict) and error.get('message') == 'Not Found':
            return None
    if response.returncode or not separator or not status or status[1] != b'200':
        raise ValueError('Cannot determine exact release tag ref: ' + endpoint)
    ref = json.loads(body)
    if not isinstance(ref, dict):
        raise ValueError('Malformed exact release tag ref: ' + endpoint)
    return ref


def verify_tag(tag, repository, workflow_sha, *, allow_missing=False):
    ref = tag_ref(f'repos/{repository}/git/ref/tags/{quote(tag, safe="")}', allow_missing)
    if ref is None and allow_missing:
        return False
    if not isinstance(ref, dict) or ref.get('ref') != f'refs/tags/{tag}':
        raise ValueError('Missing or unexpected exact release tag ref: ' + tag)
    target = ref.get('object')
    seen = set()
    # At most ten annotated tag objects; never follow a cycle or a non-tag object.
    for _ in range(11):
        if (not isinstance(target, dict) or not isinstance(target.get('sha'), str)
                or not re.fullmatch(r'[0-9a-f]{40}', target['sha'])):
            raise ValueError('Missing or malformed release tag object')
        sha = target['sha']
        if target.get('type') == 'commit':
            if sha != workflow_sha:
                raise ValueError('Release tag commit does not match GITHUB_SHA')
            return True
        if target.get('type') != 'tag' or sha in seen:
            raise ValueError('Unexpected release tag object type or cycle')
        seen.add(sha)
        if len(seen) > 10:
            raise ValueError('Release tag chain exceeds dereference limit')
        target = json.loads(subprocess.check_output([
            'gh', 'api', f'repos/{repository}/git/tags/{sha}'])).get('object')


def positive_id(value):
    return type(value) is int and value > 0


def find_draft(pages, url, tag):
    if (not isinstance(pages, list) or not pages or not url
            or any(not isinstance(page, list) or not 1 <= len(page) <= 100
                   or (i < len(pages) - 1 and len(page) != 100) for i, page in enumerate(pages))):
        raise ValueError('Missing draft URL or incomplete Release inventory')
    matches = []
    ids = set()
    for page in pages:
        for row in page:
            if not isinstance(row, dict) or not positive_id(row.get('id')) or row['id'] in ids:
                raise ValueError('Invalid or duplicate Release ID in inventory')
            ids.add(row['id'])
            if row.get('tag_name') == tag:
                matches.append(row)
    if len(matches) != 1 or matches[0].get('html_url') != url or matches[0].get('draft') is not True:
        raise ValueError('Could not identify exactly one uploaded draft for ' + tag)
    return matches[0]['id']


def read_release(repository, release_id, tag, draft):
    release = json.loads(subprocess.check_output([
        'gh', 'api', f'repos/{repository}/releases/{release_id}']))
    if (release.get('tag_name') != tag or release.get('name') != tag
            or not positive_id(release.get('id')) or release['id'] != release_id
            or release.get('draft') is not draft or release.get('prerelease') is not False):
        raise ValueError('Unexpected release identity/state')
    return release


def verify(tag, accepted, binding, release_id, *, draft=False):
    expected = {entry['name']: entry for entry in load_acceptance(accepted, binding)}
    workflow_sha = expected_commit()
    repository = os.environ['GITHUB_REPOSITORY']
    if not positive_id(release_id):
        raise ValueError('Expected a positive numeric Release ID')
    release = read_release(repository, release_id, tag, draft)
    assets = release['assets']
    if len(assets) != len(expected):
        raise ValueError('Release asset count mismatch')
    if {asset['name'] for asset in assets} != set(expected):
        raise ValueError('Release asset names mismatch')
    for asset in assets:
        name = asset['name']
        row = expected[name]
        if asset['state'] != 'uploaded' or type(asset.get('size')) is not int or asset['size'] != row['size']:
            raise ValueError('Release asset state/size mismatch: ' + name)
        digest = row['digest']
        if asset.get('digest'):
            if asset['digest'] != digest:
                raise ValueError('Release asset digest mismatch: ' + name)
        else:
            # Older GitHub assets may lack digest metadata. Stream a readback,
            # avoiding another firmware-sized allocation or temporary artifact.
            if not positive_id(asset.get('id')):
                raise ValueError('Invalid Release asset ID: ' + name)
            with subprocess.Popen(['gh', 'api', f'repos/{repository}/releases/assets/{asset["id"]}',
                                   '-H', 'Accept: application/octet-stream'], stdout=subprocess.PIPE) as proc:
                assert proc.stdout is not None
                downloaded = hashlib.sha256()
                for chunk in iter(lambda: proc.stdout.read(1024 * 1024), b''):
                    downloaded.update(chunk)
                actual = 'sha256:' + downloaded.hexdigest()
                if proc.wait() or actual != digest:
                    raise ValueError('Release asset download mismatch: ' + name)
    if draft:
        # Downloads may take time. Recheck the draft and its bound asset set,
        # ignoring mutable counters such as download_count.
        def asset_identity(rows):
            keys = ('id', 'name', 'state', 'size', 'digest', 'updated_at')
            return sorted((tuple(row.get(key) for key in keys) for row in rows), key=lambda row: row[1])

        latest = read_release(repository, release_id, tag, draft)
        if asset_identity(latest['assets']) != asset_identity(assets):
            raise ValueError('Draft assets changed during verification')
    verify_tag(tag, repository, workflow_sha)
    print('Verified release title, tag commit, image names, count, sizes, uploaded state and SHA-256', file=sys.stderr)
    return release_id


def main():
    if len(sys.argv) == 3 and sys.argv[1] in ('--check-tag', '--require-tag'):
        option, tag = sys.argv[1:]
        if not verify_tag(tag, os.environ['GITHUB_REPOSITORY'], expected_commit(),
                          allow_missing=option == '--check-tag'):
            print(tag)
        return
    if len(sys.argv) == 4 and sys.argv[1] == '--find-draft':
        print(find_draft(json.load(sys.stdin), *sys.argv[2:]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    ids = parser.add_mutually_exclusive_group(required=True)
    ids.add_argument('--draft-id', type=int)
    ids.add_argument('--public-id', type=int)
    parser.add_argument('tag')
    parser.add_argument('accepted')
    parser.add_argument('binding')
    args = parser.parse_args()
    draft = args.draft_id is not None
    result = verify(args.tag, args.accepted, args.binding, args.draft_id if draft else args.public_id, draft=draft)
    if not draft:
        print(result)


if __name__ == '__main__':
    main()
