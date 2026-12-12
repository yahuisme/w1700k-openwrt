#!/usr/bin/env python3
"""Validate the final build, before staging any release payload.

Field contract: official ImmortalWrt scripts/json_add_image_info.py,
include/image.mk and target/linux/airoha/image/an7581.mk.
"""
import hashlib
import json
from pathlib import Path
import re
import sys

DEVICE = 'gemtek_w1700k-ubi'


def _require_selection(lines, name, value, label, prefix='CONFIG_'):
    symbol = prefix + name
    selections = [line for line in lines if line.startswith(symbol + '=')
                  or line == '# ' + symbol + ' is not set']
    if selections != [symbol + '=' + value]:
        raise ValueError(f'missing/duplicate required {label}: {name}')


def _require_enabled(lines, names, label, prefix='CONFIG_'):
    for name in names:
        _require_selection(lines, name, 'y', label, prefix)


def _require_packages(lines, packages, label):
    _require_enabled(lines, packages, label, prefix='CONFIG_PACKAGE_')


def _native_profile(lines, targets, distro):
    if distro != 'immortalwrt':
        raise ValueError('unsupported distribution: ' + distro)
    image_name = f'{distro}-airoha-an7581-{DEVICE}-squashfs-sysupgrade.itb'
    _require_enabled(lines, ('TARGET_airoha', 'TARGET_airoha_an7581',
                             f'TARGET_airoha_an7581_DEVICE_{DEVICE}'), 'final target')
    _require_selection(lines, 'TARGET_BOARD', '"airoha"', 'final target')
    _require_selection(lines, 'TARGET_SUBTARGET', '"an7581"', 'final target')
    apps = ('airoha-fancontrol', 'airoha-flowsense', 'airoha-npu', 'wifi7', 'wol', 'ttyd')
    _require_packages(lines, (package for app in apps
                              for package in (f'luci-app-{app}', f'luci-i18n-{app}-zh-cn')), 'application')
    manifest_dependencies = ('kmod-crypto-hw-eip93', 'kmod-crypto-cbc', 'kmod-br-netfilter')
    dependencies = ('curl', 'etherwake', 'ttyd', 'kmod-nft-tproxy', 'kmod-tun',
                    'kmod-inet-diag', 'kmod-netlink-diag', 'apk-openssl', 'wpad-openssl', *manifest_dependencies)
    _require_packages(lines, dependencies, 'dependency')
    tls_prefix = 'CONFIG_LIBCURL_OPENSSL'
    tls_selections = [line for line in lines if line.startswith(tls_prefix + '=')
                      or line == '# ' + tls_prefix + ' is not set'
                      or re.fullmatch(r'CONFIG_LIBCURL_(?:MBEDTLS|WOLFSSL|OPENSSL|GNUTLS|NOSSL)=[ym]', line)]
    if tls_selections != [tls_prefix + '=y']:
        raise ValueError('unexpected libcurl TLS backend: expected OPENSSL')
    for package in ('usteer', 'luci-app-usteer', 'luci-i18n-usteer-zh-cn'):
        if any('CONFIG_PACKAGE_' + package + '=' + state in lines for state in ('y', 'm')):
            raise ValueError('Forbidden package: ' + package)
    for symbol in ('CONFIG_KERNEL_DEVMEM', 'CONFIG_BUSYBOX_CONFIG_DEVMEM', 'CONFIG_BUSYBOX_DEFAULT_DEVMEM'):
        if symbol + '=y' in lines:
            raise ValueError('Forbidden option: ' + symbol)
    devices = [line for line in lines if re.match(r'CONFIG_TARGET_.*_DEVICE_.*=[ym]$', line)]
    if devices != [f'CONFIG_TARGET_airoha_an7581_DEVICE_{DEVICE}=y']:
        raise ValueError('final.config must select exactly the W1700K UBI device')
    images = sorted(targets.rglob('*sysupgrade*'))
    image = targets / 'airoha/an7581' / image_name
    profiles = targets / 'airoha/an7581/profiles.json'
    manifest = image.with_name(image_name.removesuffix('-squashfs-sysupgrade.itb') + '.manifest')
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size == 0:
        raise ValueError('missing regular device manifest: ' + ' / '.join(manifest_dependencies))
    packages = [line.split(' - ', 1)[0] for line in manifest.read_text().splitlines()
                if ' - ' in line]
    for package in manifest_dependencies:
        if packages.count(package) != 1:
            raise ValueError('missing/duplicate required manifest dependency: ' + package)
    if images != [image] or not image.is_file() or image.is_symlink() or image.stat().st_size == 0:
        raise ValueError('expected exactly one nonempty W1700K sysupgrade image')
    if sorted(targets.rglob('profiles.json')) != [profiles] or not profiles.is_file():
        raise ValueError('expected exactly one profiles.json for airoha/an7581')
    data = json.loads(profiles.read_text())
    if data['target'] != 'airoha/an7581' or set(data['profiles']) != {DEVICE}:
        raise ValueError('wrong target/device in profiles.json')
    profile = data['profiles'][DEVICE]
    if profile['supported_devices'] != ['gemtek,w1700k-ubi']:
        raise ValueError('wrong supported_devices')
    if not any(t.get('vendor') == 'Gemtek' and t.get('model') == 'W1700K'
               and t.get('variant') == 'UBI' for t in profile['titles']):
        raise ValueError('wrong device title')
    upgrades = [entry for entry in profile['images'] if entry.get('type') == 'sysupgrade'
                or 'sysupgrade' in entry.get('name', '')]
    if len(upgrades) != 1 or upgrades[0].get('name') != image_name or upgrades[0].get('type') != 'sysupgrade' or upgrades[0].get('filesystem') != 'squashfs':
        raise ValueError('wrong/duplicate sysupgrade metadata')
    if not re.fullmatch(r'r[0-9]+-[0-9a-f]+', data['version_code']):
        raise ValueError('invalid version_code')
    return image, profile, upgrades[0], data.get('git_commit')


def _check_native_upgrade(measured, native):
    if native.get('size') != measured['size']:
        raise ValueError('image size differs from profiles.json')
    digest = native.get('sha256')
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', digest):
        raise ValueError('missing/invalid native image sha256')
    if measured['digest'] != 'sha256:' + digest.lower():
        raise ValueError('image digest differs from profiles.json')


def validate(config, targets, distro):
    image, _, native, _ = _native_profile(config.read_text().splitlines(), targets, distro)
    with image.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    measured = dict(name=image.name, size=image.stat().st_size, digest='sha256:' + actual)
    _check_native_upgrade(measured, native)
    return dict(version=1, images=[measured])


def finalize(config, targets, distro):
    """Accept all release bytes against native and installer-builder evidence."""
    try:
        from .firmware_images import collect
    except ImportError:
        from firmware_images import collect
    lines = config.read_text().splitlines()
    _require_enabled(lines, ('TARGET_ROOTFS_INITRAMFS', 'PACKAGE_u-boot-an7581_gemtek_w1700k',
                             'PACKAGE_ubi-utils', 'PACKAGE_fitblk'), 'native installer dependency')
    image, profile, native_upgrade, native_commit = _native_profile(lines, targets, distro)
    prefix = f'{distro}-airoha-an7581-{DEVICE}-'
    names = [prefix + suffix + '.itb' for suffix in (
        'squashfs-sysupgrade', 'initramfs-installer', 'chainload-uboot')]
    entries = collect(targets, dict(target='airoha/an7581', images=names))
    accepted = {row['name']: row for row in entries}
    # Bind one measurement from the live inventory to both independent records.
    upgrade = accepted[image.name]
    _check_native_upgrade(upgrade, native_upgrade)
    chains = [row for row in profile['images']
              if row.get('type') == 'chainload-uboot.itb' or 'chainload-uboot' in row.get('name', '')]
    chain = accepted[names[2]]
    if (len(chains) != 1 or chains[0].get('name') != names[2]
            or chains[0].get('type') != 'chainload-uboot.itb'
            or type(chains[0].get('size')) is not int
            or chains[0]['size'] != chain['size'] or chain['size'] > 0x100000
            or not isinstance(chains[0].get('sha256'), str)
            or not re.fullmatch(r'[0-9a-fA-F]{64}', chains[0]['sha256'])
            or 'sha256:' + chains[0]['sha256'].lower() != chain['digest']):
        raise ValueError('chainloader differs from native profiles.json or exceeds 1 MiB')
    metadata = image.with_name('installer.json')
    if metadata.is_symlink() or not metadata.is_file():
        raise ValueError('missing regular installer.json')
    record = json.loads(metadata.read_text())
    if (not isinstance(record, dict) or type(record.get('version')) is not int
            or record['version'] != 1 or record.get('images') != [accepted[names[1]]]
            or record.get('payload') != upgrade):
        raise ValueError('installer metadata image/payload differs from accepted bytes')
    # Both records identify the firmware source, not the runner's recipe checkout.
    installer_commit = record.get('source')
    if not isinstance(installer_commit, str) or not re.fullmatch(r'[0-9a-f]{40}', installer_commit):
        raise ValueError('invalid installer source commit')
    if not isinstance(native_commit, str) or not re.fullmatch(r'[0-9a-f]{40}', native_commit):
        raise ValueError('missing/invalid native source commit in profiles.json')
    if installer_commit != native_commit:
        raise ValueError('installer source commit differs from native profiles.json')
    recovery = record.get('recovery')
    recovery_name = prefix + 'initramfs-recovery.itb'
    if (not isinstance(recovery, dict) or set(recovery) != {'name', 'size', 'digest'}
            or recovery.get('name') != recovery_name
            or type(recovery.get('size')) is not int or recovery['size'] <= 0
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', str(recovery.get('digest')))):
        raise ValueError('invalid embedded recovery evidence')
    # The builder verifies embedded recovery and outer native recovery->installer
    # mapping before writing this record. Native recovery is not a release asset.
    return dict(version=1, images=entries)


if __name__ == '__main__':
    installer = '--installer' in sys.argv
    if installer:
        sys.argv.remove('--installer')
    validator = finalize if installer else validate
    accepted = validator(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    if len(sys.argv) == 5:
        Path(sys.argv[4]).write_text(json.dumps(accepted, indent=2) + '\n')
