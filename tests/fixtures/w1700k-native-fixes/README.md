# Exact native-fix source fixtures

Source-only archive, deterministic gzip/tar; every member and the archive itself are SHA256-bound in `manifest.json`. No compiled binaries or generated Kconfig are included.

- Legacy OpenWrt core `fb742de8e5126809fddf16fa2b5e82b016be0edb`, Linux `v6.18.64`.
- `openwrt-clock-refresh/`: the full 19 selected native clock patches from core `9fdf81defe107103244874a1fda6f8c7ed5070e1`, also Linux `v6.18.64`. The new caller leaves these patches unchanged; the test replays their clock driver hunks in native order.
- ImmortalWrt core `73bc086a62f951d96e5d7404f04c4d73e141cad2`, Linux `v6.18.60`.
- mt76 `0936617dc529ff9da0385221d3fa6de732231177`: complete files reached by every selected native and local mt76 patch. Other mt76 files are not reconstructed or compiled.
- Original native mt76 patches, full mt76 recipes, full crypto package definitions, full native reset patch, and all ordered native clock-file touching patch sections. The Linux clock base file is complete; unrelated files in multi-file native kernel patches are deliberately excluded.
- Unchanged official mt76 commit patches `a801adb009f70cde062de22976d4d6c7dc13daa8`, `1a519350810083fce4ae1ab00ff58f02b716f6e0`, `6145ff0b02f315f8e80af01345cb3bd6caa62b84`. Production payloads must match them byte-for-byte.

Five fixed-function hashes are derived from those exact official commit sources and compared with later mt76 `acb7b1c85c22400e1b737ce6efc36d2519482ebd`. The original mt76 fixture is unchanged: it predates the station/WCID and PHY cleanup fixes. Current production replays both official backports `918` (`6a2f14547f724e6c4f882cfb44e81f04e6e82357`) and `919` (`9a5227284c5ab94788eb41c2f1474e4111cc9708`) after the header fix. The zero-fuzz regression applies those real patches before checking the full reached functions; the cleanup is no longer only an oracle normalization. This does not import subsequent A-MSDU marking/replay or PN changes.

`tests/test_native_fixes.py` executes the default production preflight/guards/native repairs/overlay-copy block, then replays every mt76 predecessor in order and rebuilds the full reached clock file using zero fuzz. Its Python dataflow models are admitted only after exact official function identity checks and include source mutation negatives. They do not execute kernel C, DMA, packet IO, or router hardware. Final-config and device-manifest acceptance tests use labeled non-firmware release fixtures and the real staging shell.

To refresh: resolve each selected recipe/core, check upstream absorption and successors, retrieve original blobs at exact refs, regenerate member/archive hashes and independently derive fixed-function hashes from formal upstream sources. Do not change hashes merely to make an incompatible replay pass; preserve historical fixtures when they remain valid controls.
