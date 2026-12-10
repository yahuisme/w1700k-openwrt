# Exact native-fix source fixtures

Source-only archive, deterministic gzip/tar; every member and the archive itself are SHA256-bound in `manifest.json`. No compiled binaries or generated Kconfig are included.

- Legacy OpenWrt core `fb742de8e5126809fddf16fa2b5e82b016be0edb`, Linux `v6.18.64`.
- `openwrt-clock-refresh/`: the full 19 selected native clock patches from core `9fdf81defe107103244874a1fda6f8c7ed5070e1`, also Linux `v6.18.64`. The new caller leaves these patches unchanged; the test replays their clock driver hunks in native order.
- ImmortalWrt core `73bc086a62f951d96e5d7404f04c4d73e141cad2`, Linux `v6.18.60`.
- The active mt76 recipe and sole native EEPROM patch come from ImmortalWrt core `3fa0682adfb7909da58c5e5431b56f884b7575a0`. The mt76 members are complete files from the recipe's hash-verified `e64dbfa64ab35b700e0ebe27f94bcf8392fa0d97` archive, limited to files reached by `100`, `911`, `913`, `914` and the native fix checks. Platform and crypto controls above retain their original source identities.
- The remaining entries preserve full crypto package definitions, the legacy native reset patch and the ordered clock-driver patch inputs. The Linux clock base file is complete; unrelated files in multi-file native kernel patches are excluded.

Former patches `915–919` are native in the selected mt76 archive. The five existing fixed-function hashes remain unchanged; they were derived from the exact official changes and compared with mt76 `acb7b1c85c22400e1b737ce6efc36d2519482ebd`. The replay also checks that the native STA/PHY A-MSDU cleanup remains and that all three files carrying the absorbed fixes are unchanged by the local chain. Official commit patch fixtures are historical references, not production payloads.

`tests/test_native_fixes.py` executes the default production preflight/guards/native repairs/overlay-copy block, then replays every mt76 predecessor in order and rebuilds the full reached clock file using zero fuzz. Its Python dataflow models are admitted only after exact official function identity checks and include source mutation negatives. They do not execute kernel C, DMA, packet IO, or router hardware. Final-config and device-manifest acceptance tests use labeled non-firmware release fixtures and the real staging shell.

To refresh: resolve each selected recipe/core, check upstream absorption and successors, retrieve original blobs at exact refs, regenerate member/archive hashes and independently derive fixed-function hashes from formal upstream sources. Do not change hashes merely to make an incompatible replay pass; preserve historical fixtures when they remain valid controls.
