"""Local-only metadata fixtures for publication shell replay."""
import hashlib
import json
from pathlib import Path
import subprocess

from release_inventory_fixture import GRAPHQL_API, GRAPHQL_STUB


def external_provenance(base):
    """Schema-only metadata fixture; no network, APK or signature verification."""
    record = dict(version=1, architecture='aarch64_cortex-a53',
                  repositories=[dict(name='eamonxg',
                      url='https://openwrt.eamonxg.fun/snapshots/apk',
                      index_sha256='1' * 64, key_sha256='2' * 64)],
                  packages=[dict(name=name, version='1.0-r1', arch='noarch',
                      repository='eamonxg', filename=name + '-1.0-r1.apk', sha256='3' * 64)
                      for name in ('luci-theme-aurora', 'luci-app-aurora-config', 'luci-i18n-aurora-config-zh-cn')])
    directory = base / '.external-packages'
    directory.mkdir(exist_ok=True)
    (directory / 'provenance.json').write_text(json.dumps(record) + '\n')
    return record


def installer_fixture(base, target, image):
    """Complete three-member evidence fixture, not a FIT/content test."""
    subprocess.run(['git', 'init', '-q', str(base)], check=True)
    subprocess.run(['git', '-C', str(base), '-c', 'user.name=fixture', '-c',
                    'user.email=fixture@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'fixture'], check=True)
    prefix = image.removesuffix('squashfs-sysupgrade.itb')
    installer = target / (prefix + 'initramfs-installer.itb')
    chain = target / (prefix + 'chainload-uboot.itb')
    recovery = target / (prefix + 'initramfs-recovery.itb')
    installer.write_bytes(b'fixture-installer')
    chain.write_bytes(b'fixture-chainloader')
    recovery.write_bytes(b'fixture-inner-recovery')
    def row(path):
        return dict(name=path.name, size=path.stat().st_size,
                    digest='sha256:' + hashlib.sha256(path.read_bytes()).hexdigest())
    record = dict(version=1, source=subprocess.check_output(
        ['git', '-C', str(base), 'rev-parse', 'HEAD'], text=True).strip(),
        images=[row(installer)], payload=row(target / image), recovery=row(recovery))
    (target / 'installer.json').write_text(json.dumps(record))
    return record['source'], dict(name=chain.name, type='chainload-uboot.itb', size=chain.stat().st_size,
                                  sha256=hashlib.sha256(chain.read_bytes()).hexdigest())


def staged_images(base):
    """Materialize every exact publish member for shell-only fixtures."""
    profile = json.loads((Path(__file__).resolve().parents[1] / 'user/default/build.json').read_text())
    for name in profile['images']:
        path = base / 'firmware' / name
        if not path.exists():
            path.write_bytes(('fixture-' + name).encode())


def acceptance(base):
    """Freeze private staged fixture bytes for the production publish gate."""
    images = sorted((base / 'firmware').glob('*.itb'))
    raw = (json.dumps(dict(version=1, images=[
        dict(name=p.name, size=p.stat().st_size,
             digest='sha256:' + hashlib.sha256(p.read_bytes()).hexdigest())
        for p in images]), sort_keys=True) + '\n').encode()
    (base / 'firmware/accepted-images.json').write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def prepare(base):
    """Use real local Git objects; no clone/fetch or remote call."""
    for path in (base, base / 'feeds/packages'):
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'init', '-q', str(path)], check=True)
        subprocess.run(['git', '-C', str(path), '-c', 'user.name=fixture', '-c',
                        'user.email=fixture@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'fixture'], check=True)
        subprocess.run(['git', '-C', str(path), 'remote', 'add', 'origin', 'https://example.invalid/local'], check=True)
    (base / '.custom-revisions.tsv').write_text(''.join(
        f'{name}\thttps://example.invalid/{name}\t' + 'a' * 40 + '\n'
        for name in ('yahuisme/packages',)))
    external_provenance(base)
    (base / 'bin').mkdir(exist_ok=True)
    (base / 'bin/targets').symlink_to(base / 'openwrt_bin/targets')
    target = base / 'openwrt_bin/targets/airoha/an7581'
    image, = target.glob('*-squashfs-sysupgrade.itb')
    manifest = target / (image.name.removesuffix('-squashfs-sysupgrade.itb') + '.manifest')
    # The firmware fixture may already supply a distro-specific device manifest.
    if not manifest.exists():
        manifest.write_text('fixture-package - 1\n')
    metadata = target / 'installer.json'
    if metadata.exists():
        record = json.loads(metadata.read_text())
        record['source'] = subprocess.check_output(['git', '-C', str(base), 'rev-parse', 'HEAD'], text=True).strip()
        metadata.write_text(json.dumps(record))
        profiles = target / 'profiles.json'
        native = json.loads(profiles.read_text())
        native['git_commit'] = record['source']
        profiles.write_text(json.dumps(native))


DRAFT_SLUG = 'untagged-17f572b6a54d80e6ef59'
DRAFT_URL = 'https://github.com/fixture/repo/releases/tag/' + DRAFT_SLUG
DISCOVER_DRAFT = ['api', 'repos/fixture/repo/releases/tags/' + DRAFT_SLUG]
CURRENT_ID = 1000
API = GRAPHQL_API
PUBLIC = ['api', '--method', 'PATCH', 'repos/fixture/repo/releases/1000',
          '-F', 'draft=false', '-f', 'make_latest=true', '-f', 'target_commitish=' + 'a' * 40, '--silent']

# Interpolate this in local gh executables after importing Path/json/os/sys.
DRAFT_API = f'''
DRAFT_URL = {DRAFT_URL!r}
DISCOVER_DRAFT = {DISCOVER_DRAFT!r}
CURRENT_ID = {CURRENT_ID!r}
API = {API!r}
PUBLIC = {PUBLIC!r}
''' + GRAPHQL_STUB + r'''
def current_release_call(args, fault):
    version_path = Path('firmware/version.txt')
    if not version_path.exists():
        return
    tag = version_path.read_text().strip()
    repo = 'repos/fixture/repo'
    ref = 'refs/tags/' + tag
    state_path = Path('draft-api.json')
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    draft_key = str(CURRENT_ID)
    snapshot = Path('draft-assets') / draft_key
    uploaded = state.get('uploads', {}).get(draft_key)
    commit = os.environ['GITHUB_SHA']
    endpoint = repo + '/git/ref/tags/' + tag
    lookup = ['api', repo + '/releases/tags/' + tag] if fault == 'tag-url' else DISCOVER_DRAFT
    draft_url = DRAFT_URL.rsplit('/', 1)[0] + '/' + tag if fault == 'tag-url' else DRAFT_URL

    def save():
        state_path.write_text(json.dumps(state))

    if args in (['api', endpoint], ['api', endpoint, '--include']):
        missing = fault in ('missing-tag', 'tag-create-race', 'missing-tag-recheck') and not state.get('tag_created')
        status = 404 if missing else 403 if fault == 'ref-forbidden' else 200
        if fault == 'tag-ref-failure':
            sys.exit(17)
        if '--include' in args:
            sys.stdout.write(f'HTTP/2.0 {status} Fixture\r\n\r\n')
        elif status != 200:
            sys.exit(1)
        if status != 200:
            print(json.dumps({'message': 'Not Found' if status == 404 else 'Forbidden'}))
            sys.exit(1)
        if fault == 'bad-ref-json':
            print('null'); sys.exit(0)
        moved = fault == 'tag-moved-before-public' and state.get('draft_reads', 0) >= 2
        annotated = fault == 'annotated'
        print(json.dumps(dict(ref=ref if fault != 'wrong-ref-name' else ref + '-other', object=dict(
            type='tag' if annotated else 'commit', sha='c'*40 if annotated else
            'b'*40 if moved or fault == 'tag-commit' else commit))))
        sys.exit(0)
    if args == ['api', repo + '/git/tags/' + 'c'*40] and fault == 'annotated':
        print(json.dumps(dict(object=dict(type='commit', sha=commit))))
        sys.exit(0)
    if args == ['api', '--method', 'POST', repo + '/git/refs', '-f', 'ref=' + ref, '-f', 'sha=' + commit, '--silent']:
        if fault == 'tag-create-race' or state.get('tag_created'):
            print('fixture: tag already exists', file=sys.stderr)
            sys.exit(17)
        state['tag_created'] = fault != 'missing-tag-recheck'; save(); sys.exit(0)
    if args[:2] == ['release', 'create']:
        if fault in ('create', 'create-error', 'publish', 'Publish firmware and prune releases'):
            sys.exit(17)
        # The workflow passes the three attachment paths between tag and flags.
        if args[2:3] != [tag] or args[6:] != [
                '--target', commit, '--verify-tag', '--title', tag, '--notes-file',
                'firmware/release-notes.md', '--prerelease=false', '--draft'] or uploaded:
            sys.exit(19)
        attachments = [Path(arg) for arg in args[3:6]]
        names = sorted(path.name for path in attachments)
        if len(set(names)) != 3 or any(path.suffix != '.itb' or not path.is_file() for path in attachments):
            sys.exit(19)
        snapshot.mkdir(parents=True)
        for path in attachments:
            (snapshot / path.name).write_bytes(path.read_bytes())
        if fault == 'post-create-corruption':
            image = snapshot / next(name for name in names if name.endswith('sysupgrade.itb'))
            raw = image.read_bytes()
            image.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        state.setdefault('uploads', {})[draft_key] = names
        urls = {'foreign-draft-url': draft_url.replace('/fixture/repo/', '/other/repo/'),
                'malformed-draft-url': draft_url + '?query=1'}
        save(); print(urls.get(fault, draft_url)); sys.exit(0)
    if args == API and uploaded and not state.get('public'):
        sys.exit('Unexpected inventory read before publication')
    if args == lookup and uploaded and not state.get('public'):
        row = dict(id=CURRENT_ID, tag_name=tag, draft=True, html_url=draft_url)
        changes = {'wrong-draft-url': {'html_url': draft_url + '-different'},
                   'wrong-discovery-tag': {'tag_name': 'another-tag'},
                   'invalid-discovery-id': {'id': '1000'}, 'public-discovery': {'draft': False}}
        row.update(changes.get(fault, {}))
        if fault == 'draft-lookup-error':
            print('fixture: exact draft lookup failed', file=sys.stderr)
            sys.exit(17)
        print(json.dumps(row)); sys.exit(0)
    if args == PUBLIC and uploaded and not state.get('public'):
        if fault == 'patch-error':
            sys.exit(17)
        state['public'] = True; save(); sys.exit(0)
    assets_endpoint = repo + '/releases/assets/'
    if len(args) >= 2 and args[0] == 'api' and args[1].startswith(assets_endpoint):
        asset_id = args[1].removeprefix(assets_endpoint)
        names_by_id = {str(i): name for i, name in enumerate(uploaded or (), 1)}
        if asset_id not in names_by_id or args[2:] != ['-H', 'Accept: application/octet-stream']:
            sys.exit(19)
        if fault == 'download-failure':
            sys.exit(17)
        data = (snapshot / names_by_id[asset_id]).read_bytes()
        sys.stdout.buffer.write(b'wrong' if fault == 'download-wrong' else data)
        sys.exit(0)
    if args == ['api', repo + '/releases/' + draft_key]:
        if not uploaded:
            sys.exit(19)
        import hashlib
        draft = not state.get('public')
        if draft:
            state['draft_reads'] = 1 + state.get('draft_reads', 0); save()
        assets = []
        for i, name in enumerate(uploaded, 1):
            data = (snapshot / name).read_bytes()
            assets.append(dict(id=i, name=name, size=len(data), state='uploaded',
                               digest='sha256:' + hashlib.sha256(data).hexdigest()))
        row = dict(id=CURRENT_ID, tag_name=tag, name=tag, draft=draft, prerelease=False, assets=assets)
        if draft:
            changes = {'title': ('name', 'wrong-title'), 'already-public': ('draft', False),
                       'wrong-draft-tag': ('tag_name', 'wrong-tag'), 'draft-prerelease': ('prerelease', True),
                       'wrong-draft-id': ('id', 2000), 'invalid-draft-id': ('id', True)}
            if fault in changes:
                key, value = changes[fault]; row[key] = value
        else:
            if fault in ('invalid-current-id', 'wrong-public-id'):
                row['id'] = '1000' if fault == 'invalid-current-id' else 2000
            if fault == 'public-still-draft':
                row['draft'] = True
        if fault == 'bad-json':
            print('{'); sys.exit(0)
        if fault == 'api-failure':
            sys.exit(17)
        if fault == 'state':
            assets[0]['state'] = 'new'
        if fault == 'size':
            assets[0]['size'] += 1
        if fault == 'extra':
            assets.append(dict(assets[0], name='extra.itb'))
        if fault == 'missing':
            assets.pop()
        if fault == 'name':
            assets[0]['name'] = 'wrong.itb'
        if fault in ('digest', 'digest-installer', 'digest-chainloader', 'public-digest', 'draft-replaced-assets'):
            suffix = {'digest-installer': 'installer', 'digest-chainloader': 'chainload-uboot'}.get(fault)
            asset = next(a for a in assets if suffix in a['name']) if suffix else assets[0]
            if fault == 'draft-replaced-assets':
                if draft and state['draft_reads'] > 1:
                    asset['id'] += 10
            elif fault != 'public-digest' or not draft:
                asset['digest'] = 'sha256:' + '0'*64
        if fault.startswith('download'):
            assets[0]['digest'] = None
        print(json.dumps(row)); sys.exit(0)
'''
