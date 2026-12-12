#!/usr/bin/env python3
"""Budgeted admission with verified retention and optional download replacement.

Only an explicitly requested W1700K download replacement may remove old seeds
before upload. Other tiers retain save/readback/prune ordering within 10 GB.
Workflow concurrency excludes overlapping runs; inventory must be complete.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

try:
    from .build_profile import load
except ImportError:
    try:
        from scripts.build_profile import load
    except ImportError:
        from build_profile import load

PROFILE = load(Path(__file__).resolve().parents[1] / 'user/default')
SLOTS = {PROFILE['cache_prefix'][kind]: limit for kind, limit in
         [('tc', 2_000_000_000), ('cc', 3_000_000_000), ('dl', 4_000_000_000)]}
# Independent bootstrap tier; keep the build_profile tc/cc/dl contract intact.
BOOTSTRAP_PREFIX = 'tb-v1-immortalwrt-'
SLOTS[BOOTSTRAP_PREFIX] = 1_000_000_000
BUDGET = 10_000_000_000
HEADROOM = 64 * 1024 * 1024


def archive_reserve(size):
    return size + max(HEADROOM, (size + 99) // 100)


class InventoryChanged(ValueError):
    """A paginated cache snapshot is not yet internally consistent."""


def readback():
    # Retry reads only: never replay deletion when the API list lags it.
    for delay in (2, 4):
        try:
            return inv()
        except InventoryChanged:
            time.sleep(delay)
    return inv()


def inv():
    raw = subprocess.check_output(['gh', 'api', '--paginate', '--slurp',
                                  'repos/{owner}/{repo}/actions/caches?per_page=100'], text=True)
    pages = json.loads(raw)
    if not isinstance(pages, list) or not pages:
        raise ValueError('missing cache inventory pages')
    entries = []
    seen = set()
    total = None
    for page in pages:
        if (not isinstance(page, dict) or type(page.get('total_count')) is not int
                or page['total_count'] < 0 or not isinstance(page.get('actions_caches'), list)):
            raise ValueError('invalid cache inventory page')
        if total is not None and page['total_count'] != total:
            raise InventoryChanged('cache inventory changed during pagination')
        total = page['total_count']
        for e in page['actions_caches']:
            if (type(e['id']) is not int or e['id'] <= 0 or type(e['size_in_bytes']) is not int
                    or e['size_in_bytes'] < 0 or not isinstance(e['key'], str)
                    or not isinstance(e['ref'], str) or e['id'] in seen):
                raise ValueError('invalid or duplicate cache inventory entry')
            seen.add(e['id'])
            entries.append(e)
    if len(entries) != total:
        raise InventoryChanged('incomplete cache inventory')
    return entries


def owner(key):
    # Retired toolchain keys share the standard prefix; charge as legacy,
    # never restore/save/prune them as standard generations.
    if any(key.startswith(prefix) for prefix in PROFILE.get('retired_cache_prefix', [])):
        return None
    return next((p for p in sorted(SLOTS, key=len, reverse=True)
                 if key.startswith(p)), None)


def warn(message):
    print('::warning::Cache safety: ' + str(message).replace('\n', ' '))


def validate(prefix, key):
    if prefix not in SLOTS or owner(key) != prefix or key == prefix:
        raise ValueError('cache key ownership mismatch')
    ref = os.environ['GITHUB_REF']
    if not ref.startswith('refs/heads/'):
        raise ValueError('cache writes require a current branch ref')
    return ref


def preserve_toolchain_room(entries, prefix, key, ref, reserve):
    # Budget for one more active TC; retired entries still count as used space.
    toolchains = [e for e in entries if e['ref'] == ref
                  and owner(e['key']) == PROFILE['cache_prefix']['tc']
                  and e['size_in_bytes'] > 0]
    if not toolchains:
        return
    used = sum(e['size_in_bytes'] for e in entries)
    old = sum(e['size_in_bytes'] for e in entries if e['ref'] == ref
              and e['key'] != key and owner(e['key']) == prefix)
    next_tc = archive_reserve(max(e['size_in_bytes'] for e in toolchains))
    # This is the post-prune projection only; admission also requires actual
    # upload coexistence below. At a pre-existing deficit, only allow recovery.
    if used - old + reserve > max(used, BUDGET - next_tc):
        raise ValueError('rolling replacement would consume toolchain replacement reserve')


def require_unused_key(entries, key, ref):
    # Cache versions can differ under the same key, including empty entries.
    if any(e['key'] == key and e['ref'] == ref for e in entries):
        raise ValueError('candidate key already exists on the current ref')


def replace_download(entries, prefix, key, ref, reserve):
    """Free only this branch's old download seeds, after a complete preflight."""
    require_unused_key(entries, key, ref)
    used = sum(e['size_in_bytes'] for e in entries)
    if used + reserve <= BUDGET:
        return entries
    old = sorted((e for e in entries if owner(e['key']) == prefix
                  and e['ref'] == ref and e['key'] != key and e['size_in_bytes'] > 0),
                 key=lambda e: (-e['size_in_bytes'], e['id']))
    if used - sum(e['size_in_bytes'] for e in old) + reserve > BUDGET:
        raise ValueError('download replacement cannot fit; no caches deleted')
    selected = []
    for entry in old:
        selected.append(entry)
        used -= entry['size_in_bytes']
        if used + reserve <= BUDGET:
            break
    removed = {e['id'] for e in selected}
    protected = {e['id'] for e in entries} - removed
    for entry in selected:
        subprocess.run(['gh', 'cache', 'delete', str(entry['id'])], check=True)
    after = readback()
    remaining = {e['id'] for e in after}
    if removed & remaining or not protected <= remaining:
        raise ValueError('download replacement deletion/protected readback failed')
    if sum(e['size_in_bytes'] for e in after) + reserve > BUDGET:
        raise ValueError('download replacement budget changed after deletion')
    require_unused_key(after, key, ref)
    print(f'download replacement verified: removed {len(removed)} old seeds before upload')
    return after


def admit(prefix, archive, key, replace=False):
    ok = False
    before_ids = set()
    try:
        ref = validate(prefix, key)
        if replace and (PROFILE['device'] != 'W1700K' or prefix != PROFILE['cache_prefix']['dl']):
            raise ValueError('pre-upload replacement is download-only for W1700K')
        path = Path(archive)
        if path.is_symlink() or not path.is_file():
            raise ValueError('replacement archive missing or linked')
        size = path.stat().st_size
        if not 0 < size <= SLOTS[prefix]:
            raise ValueError('replacement archive empty or oversized')
        entries = inv()
        if not replace:
            require_unused_key(entries, key, ref)
        # Bind cleanup to the complete pre-save inventory, without wall clocks.
        before_ids.update(e['id'] for e in entries)
        # Include wrapper tar/compression expansion and metadata, not just the
        # inner archive. Never deduct an old generation from upload occupancy
        # before it is deleted; the reserve check only projects steady state.
        reserve = archive_reserve(size)
        if prefix in (PROFILE['cache_prefix']['cc'], PROFILE['cache_prefix']['dl']):
            preserve_toolchain_room(entries, prefix, key, ref, reserve)
        if replace:
            entries = replace_download(entries, prefix, key, ref, reserve)
            before_ids.update(e['id'] for e in entries)
        used = sum(e['size_in_bytes'] for e in entries)
        ok = used + reserve <= BUDGET
        print(f'cache budget: inventory={used} candidate+margin={reserve} cap={BUDGET}')
        if not ok:
            warn('repository budget exceeded; retaining old caches')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        warn(f'admission denied; no further deletion: {exc}')
    with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
        if ok:
            f.write('before-ids=' + json.dumps(sorted(before_ids), separators=(',', ':')) + '\n')
        f.write('save=' + str(ok).lower() + '\n')
    return ok


def saved_ids(entries, keep, ref):
    return {e['id'] for e in entries if e['key'] == keep
            and e['ref'] == ref and e['size_in_bytes'] > 0}


def cleanup(prefix, keep, before):
    deleted = []
    try:
        ref = validate(prefix, keep)
        before_ids = json.loads(before)
        if not isinstance(before_ids, list) or any(type(i) is not int or i <= 0 for i in before_ids):
            raise ValueError('invalid admission cache IDs')
        before_ids = set(before_ids)
        entries = inv()
        # The cache list can briefly lag a completed upload.
        for delay in (2, 4):
            if saved_ids(entries, keep, ref) - before_ids:
                break
            time.sleep(delay)
            entries = inv()
        confirmed = saved_ids(entries, keep, ref) - before_ids
        if not confirmed:
            raise ValueError('no new positive-size cache ID for the saved key and branch')
        # Only prune IDs seen before the save; a later writer may share this tier.
        owned = {e['id'] for e in entries if owner(e['key']) == prefix}
        old = [e['id'] for e in entries if e['id'] in before_ids and e['id'] in owned
               and e['ref'] == ref and e['key'] != keep]
        protected = owned.difference(old)
        for cache_id in old:
            subprocess.run(['gh', 'cache', 'delete', str(cache_id)], check=True)
            deleted.append(cache_id)
        after = readback()
        remaining = {e['id'] for e in after}
        if not confirmed & saved_ids(after, keep, ref) or not protected <= remaining:
            raise ValueError('new/protected cache retention readback failed')
        if not remaining.isdisjoint(old):
            raise ValueError('old generation deletion not confirmed')
        print(f'cache cleanup verified: removed {len(deleted)} old generations; new/protected retained')
        return True
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        state = ('no further deletion; already deleted IDs=' + repr(deleted)
                 if deleted else 'retaining old caches')
        warn(f'cleanup unverified; {state}: {exc}')
        return False


if __name__ == '__main__':
    if (len(sys.argv) in (5, 6) and sys.argv[1] == 'admit'
            and (len(sys.argv) == 5 or sys.argv[5] == '--replace-download')):
        admit(*sys.argv[2:5], replace=len(sys.argv) == 6)
    elif len(sys.argv) == 5 and sys.argv[1] == 'cleanup':
        # Admission denial may continue to a smaller tier.
        # An attempted upload must be confirmed before later admissions.
        sys.exit(0 if cleanup(*sys.argv[2:]) else 1)
    else:
        sys.exit('usage: cache_helper.py admit PREFIX ARCHIVE KEY [--replace-download] | cleanup PREFIX KEY BEFORE_IDS')
