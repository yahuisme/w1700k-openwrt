#!/usr/bin/env python3
"""Exact OpenWrt host artifacts; rolling caches are deliberately separate."""
import hashlib
import inspect
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

try:
    from . import cache_config, toolchain_archive
except ImportError:
    try:
        from scripts import cache_config, toolchain_archive
    except ImportError:
        import cache_config
        import toolchain_archive

try:
    from .build_profile import load
except ImportError:
    try:
        from scripts.build_profile import load
    except ImportError:
        from build_profile import load

BOARD, SUBTARGET = load(Path(__file__).resolve().parents[1] / 'user/default')["target"].split("/")
EPOCH = 946684800
INPUTS = ('tools', 'toolchain', 'include', 'scripts', 'config', 'target/linux/generic', 'target/linux/' + BOARD,
          'rules.mk', 'Makefile', 'Config.in', '.config')
# Compressed archive caps; oversized output is declined, never forced through.
# dl covers current ~3.75 GB archives; total admission stays separate.
LIMITS = {'toolchain': 2_000_000_000, 'ccache': 3_000_000_000, 'dl': 4_000_000_000}


class PackRejected(ValueError):
    """No upload candidate after a checked pack failure."""


def key_policy_source():
    """Fingerprint current compatibility logic, excluding diagnostics only.

    Diagnostics are standalone marked lines; serialization has no source-string
    rewrites. The shared hash-only algorithm is separately locked in key().
    This is a new generation, not a reconstruction of the legacy v8 digest.
    """
    return ''.join(line for line in inspect.getsource(key).splitlines(keepends=True)
                   if not line.endswith('  # cache diagnostic\n'))


def record_input_group(groups, name, record):
    # Consume the exact bytes already sent to the full key, in the same order.
    group = next(base for base in INPUTS if name == base or name.startswith(base + '/'))
    groups[group].update(record)


def key(root, builder):
    # Final defconfig; ignore only hash-only canonical unselected-package noise.
    # Separate zstd writers from old gzip-only workflow revisions.
    digest = hashlib.sha256(json.dumps(['tc-inputs-v11', builder, os.uname().machine,
                                      str(root), EPOCH, INPUTS,
                                      key_policy_source(),
                                      hashlib.sha256(cache_config.policy_bytes()).hexdigest()]).encode())
    groups = {'environment': digest.copy(), **{name: hashlib.sha256() for name in INPUTS}}  # cache diagnostic
    if not (root / '.config').is_file():
        raise ValueError('missing input: .config')
    config = (root / '.config').read_text()
    if re.search(r'^CONFIG_(EXTERNAL_TOOLCHAIN|SRC_TREE_OVERRIDE)=y|^CONFIG_EXTERNAL_KERNEL_TREE="[^"]+', config, re.M):
        raise ValueError('external compiler/kernel/source tree is outside the input lock')
    # target.mk loads the platform Makefile and subtarget target.mk before
    # kernel-version.mk. Retain every declared normal/testing version (even
    # unselected subtargets); unknown expressions keep the full generic tree.
    versions = set()
    normal_version = False
    platform = root / 'target/linux' / BOARD
    for p in [platform / 'Makefile', *sorted(platform.glob('*/target.mk'))]:
        if p.is_symlink():
            raise ValueError('unsupported linked input: ' + str(p.relative_to(root)))
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            line = line.split('#', 1)[0].strip()
            if re.match(r'-?include\s', line) and line not in (
                    'include $(TOPDIR)/rules.mk', 'include $(INCLUDE_DIR)/target.mk'):
                versions.add('unknown')
            if not re.search(r'\bKERNEL_(?:TESTING_)?PATCHVER\b', line):
                continue
            match = re.fullmatch(r'KERNEL_(?:TESTING_)?PATCHVER\s*:?=\s*([0-9]+\.[0-9]+)', line)
            if match:
                versions.add(match[1])
                normal_version |= line.startswith('KERNEL_PATCHVER')
            else:
                versions.add('unknown')
    if not normal_version:
        versions.clear()
    files = {}
    modes = {}
    for name in INPUTS:
        base = root / name
        if not base.exists():
            raise ValueError('missing input: ' + name)
        for p in sorted(base.rglob('*')) if base.is_dir() else [base]:
            rel = p.relative_to(root)
            # Runtime rootfs overlays, consumed by package/base-files/install;
            # not kernel files/patches. Keep base-files.mk and all target.mk.
            if any(rel.is_relative_to(Path('target/linux') / overlay) for overlay in (
                    'generic/base-files', f'{BOARD}/base-files', f'{BOARD}/{SUBTARGET}/base-files')):
                continue
            # Only direct, recognized generic version roots are version-scoped
            # by target.mk/kernel-version.mk. Shared and unfamiliar names stay.
            if versions and 'unknown' not in versions and rel.parts[:3] == ('target', 'linux', 'generic'):
                versioned = re.fullmatch(r'(backport|pending|hack|files|config|kernel)-([0-9]+\.[0-9]+)', rel.parts[3])
                if versioned and versioned[2] not in versions:
                    version_root = root.joinpath(*rel.parts[:4])
                    if not version_root.is_symlink() and (
                            versioned[1] in ('backport', 'pending', 'hack', 'files') and version_root.is_dir()
                            or versioned[1] in ('config', 'kernel') and version_root.is_file()):
                        continue
            # Generated Kconfig binaries must not fingerprint the previous host.
            if rel.parts[:2] == ('scripts', 'config') and subprocess.run(
                    ['git', 'check-ignore', '-q', str(rel)], cwd=root).returncode == 0:
                continue
            if p.is_symlink():
                raise ValueError('unsupported linked input: ' + str(rel))
            if p.is_file():
                files[str(rel)] = p.read_bytes()
                modes[str(rel)] = p.stat().st_mode
                os.utime(p, (EPOCH, EPOCH))
    for name, data in sorted(files.items()):
        if name == '.config':
            data = cache_config.fingerprint_bytes(data)
        record = json.dumps([name, modes[name], hashlib.sha256(data).hexdigest()]).encode()
        digest.update(record)
        record_input_group(groups, name, record)  # cache diagnostic
    print('cache-inputs sha256/16 ' + ' '.join(f'{name}={value.hexdigest()[:16]}' for name, value in groups.items()), file=sys.stderr)  # cache diagnostic
    return digest.hexdigest()


def artifacts(root):
    return [p for pattern in ('build_dir/host', 'build_dir/toolchain-*',
                             'staging_dir/host', 'staging_dir/toolchain-*')
            for p in sorted(root.glob(pattern))]


def validate_artifacts(root):
    paths = artifacts(root)
    roots = {'build_dir': {}, 'staging_dir': {}}
    for path in paths:
        roots[path.parent.name][path.name] = not path.is_symlink() and path.is_dir()
    toolchain_archive.validate_roots(roots)
    binary = root / 'staging_dir/host/bin/ccache'
    if (binary.is_symlink() or not binary.is_file() or not binary.stat().st_size
            or not os.access(binary, os.X_OK)):
        raise ValueError('missing, empty or nonexecutable host ccache')
    return paths


def restore(root, cache, expected):
    # Never merge an image's staging or target objects with another generation.
    for name in ('build_dir', 'staging_dir'):
        p = root / name
        if p.is_symlink():
            p.unlink()
        elif p.exists():
            shutil.rmtree(p)
    archive = toolchain_archive.candidate(cache)
    if archive is None:
        print('cold toolchain')
        return False
    if (cache / 'key').read_text().strip() != expected:
        raise ValueError('toolchain key mismatch')
    toolchain_archive.extract(archive, root)
    print('exact toolchain restored')
    return True


def pack(root, cache, kind, expected):
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / (toolchain_archive.PACKED if kind == 'toolchain' else kind + '.tar.gz')
    archive.unlink(missing_ok=True)
    if kind == 'toolchain':
        (cache / toolchain_archive.LEGACY).unlink(missing_ok=True)
    exact = kind == 'toolchain'
    keyfile = cache / 'key'
    if exact:
        keyfile.unlink(missing_ok=True)
        try:
            paths = validate_artifacts(root)
        except ValueError as exc:
            raise PackRejected(str(exc)) from exc
        names = [str(p.relative_to(root)) for p in paths]
    else:
        names = ['.']
    compressor = ('zstd -6 -T2' if kind == 'toolchain' else
                  ('pigz -1' if shutil.which('pigz') else 'gzip -1'))
    try:
        try:
            subprocess.run(['tar', '--format=posix', '-I', compressor, '-cf', str(archive),
                            '-C', str(root), *names], check=True)
        except subprocess.CalledProcessError as exc:
            # GNU tar -c uses 1 for input changed during packing. Its fatal
            # exits can indicate I/O or misconfiguration and must propagate.
            if exc.returncode != 1:
                raise
            raise PackRejected('tar input changed while packing') from exc
        if exact:
            try:
                toolchain_archive.validate_archive(archive, root)
            except (ValueError, EOFError, tarfile.TarError) as exc:
                raise PackRejected(str(exc)) from exc
        size = archive.stat().st_size
        print(f'{kind}: measured compressed bytes={size}, cap={LIMITS[kind]}')
        if size > LIMITS[kind]:
            archive.unlink()
            print('cache upload declined: over per-entry budget')
        elif exact:
            keyfile.write_text(expected + '\n')
    except Exception:
        archive.unlink(missing_ok=True)
        if exact:
            keyfile.unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    mode, root, cache, value = sys.argv[1:5]
    root, cache = Path(root).resolve(), Path(cache).resolve()
    if mode == 'key':
        print(key(root, value))
    elif mode == 'restore':
        restore(root, cache, value)
    elif mode in LIMITS:
        try:
            pack(root, cache, mode, value)
        except PackRejected as exc:
            print(f'{mode} pack rejected: {exc}', file=sys.stderr)
            # Only this status may be treated as no candidate by the workflow.
            sys.exit(42)
    else:
        raise ValueError('unknown cache command: ' + mode)
