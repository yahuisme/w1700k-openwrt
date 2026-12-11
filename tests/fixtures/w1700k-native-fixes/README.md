# Exact native-fix source fixtures

Source-only deterministic gzip/tar. The archive and each member are SHA-256-bound in `manifest.json`.

- `immortalwrt-clock/`: 19 native clock patches from ImmortalWrt `3fa0682adfb7909da58c5e5431b56f884b7575a0`; the reached driver is replayed against pristine Linux `v6.18.66`. Two historical `legacy-clock/` inputs cover refusal of old or mixed patch sets.
- The same ImmortalWrt core supplies the mt76 recipe and native EEPROM patch. The mt76 files come from its hash-verified `e64dbfa64ab35b700e0ebe27f94bcf8392fa0d97` archive. Historical upstream fix blobs and function hashes still verify the fixes formerly carried by `915–919`.
- The crypto package definition is byte-identical to the current source; the post-924 NPU file retains its recorded source identity.
- `platform.sh.fixture` is the unmodified AN7581 `target/linux/airoha/an7581/base-files/lib/upgrade/platform.sh` from the same `3fa0682…` core. The test pins its SHA-256 and runs the prepared platform check with a normal FIT and a read-only helper stub; no sysupgrade is executed.

`tests/test_native_fixes.py` runs the production guards and replays the reached native and local patches with zero fuzz. It does not run kernel code, hardware I/O or a firmware build. Refresh only from exact reviewed upstream inputs; do not update hashes to accept an unexplained change.
