#!/usr/bin/env python3
"""Materialize a distro overlay at the existing runner/container profile path."""
from pathlib import Path
import json
import sys


def select(system, root):
    root = Path(root)
    if system not in ('openwrt', 'immortalwrt'):
        raise ValueError('unsupported distribution')
    profile = root / 'user/default'
    current = json.loads((profile / 'build.json').read_text())['system']
    if current == system:
        return
    if current != 'openwrt' or system != 'immortalwrt':
        raise ValueError('select the distribution from a fresh checkout')
    overlay = root / 'user/immortalwrt'
    inputs = {name: (overlay / name).read_bytes() for name in ('build.json', 'config.diff', 'settings.ini')}
    contract = json.loads(inputs['build.json'])
    if contract['system'] != system:
        raise ValueError('distribution overlay mismatch')
    installer = root / 'installer/files/installer/install.sh'
    script = installer.read_text()
    if script.count('/openwrt-airoha-an7581-') != 2:
        raise ValueError('unexpected installer payload paths')
    custom = profile / 'custom.sh'
    commands = custom.read_text()
    marker = 'mkdir -p package/firmware/wireless-regdb/patches\n'
    if commands.count(marker) != 1:
        raise ValueError('unexpected regdb customization')
    commands = commands.replace('official OpenWrt version', 'official ImmortalWrt version')
    commands = commands.replace(marker, marker +
        '# Shared 610 replaces the upstream CN/US customization.\n'
        'rm -f package/firmware/wireless-regdb/patches/600-custom-change-txpower-and-dfs.patch\n')
    commands += '''
# Refresh the ImmortalWrt FullCone patch for firewall4 3722eadc.
FW4_RECIPE=package/network/config/firewall4
FW4_TARGET="$FW4_RECIPE/patches/001-firewall4-add-support-for-fullcone-nat.patch"
FW4_PATCH="$DK_USER/immortalwrt/firewall4-fullcone.patch"
if [[ ! -f $FW4_PATCH || ! -s $FW4_PATCH || -L $FW4_PATCH ]]; then
    echo 'ERROR: missing, empty or linked FullCone refresh' >&2
    exit 1
fi
if [[ ! -f $FW4_TARGET || -L $FW4_TARGET ]] ||
   ! grep -Fxq 'PKG_SOURCE_VERSION:=3722eadc088c3ab81389596ca9796112b436583a' "$FW4_RECIPE/Makefile" ||
   ! grep -Fxq 'PKG_MIRROR_HASH:=a95c6cfe419c7d4e22bda5608aa6e46c67dadc9c7096879702d614cc498759d0' "$FW4_RECIPE/Makefile" ||
   [[ $(sha256sum "$FW4_TARGET") != "abdbf8cd38e10e0cbbfc7a4656918fb93fa88e4da422ceb06ce08615c9004da4  $FW4_TARGET" ]]; then
    echo 'ERROR: unreviewed firewall4 source; check FullCone refresh and upstream absorption' >&2
    exit 1
fi
cp -f "$FW4_PATCH" "$FW4_TARGET"
# End firewall4 patch refresh.
'''
    custom.write_text(commands)
    installer.write_text(script.replace('/openwrt-airoha-an7581-', '/immortalwrt-airoha-an7581-'))
    # Publish the selected identity last; interrupted writes cannot look selected.
    for name in ('config.diff', 'settings.ini', 'build.json'):
        (profile / name).write_bytes(inputs[name])


if __name__ == '__main__':
    select(sys.argv[1], Path(__file__).resolve().parents[1])
