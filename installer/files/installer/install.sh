#!/bin/sh
# OpenWrt /bin/sh is BusyBox ash; local variables are intentional.
# shellcheck disable=SC3043
set -e

rc=0
STAGE="preflight"
trap '
  rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ]; then
    printf "[installer] ERROR: stage=%s exit=%s. Stop; preserve the serial log.\n" "$STAGE" "$rc" >&2
    if [ "$STAGE" = "read factory data" ]; then
      printf "[installer] If calibration data is damaged, recovery requires an original backup from this device; calibration cannot be recreated without it.\n" >&2
    fi
  fi
  exit "$rc"
' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
stage() { STAGE="$*"; log "Stage: $STAGE"; }

INSTALLER_DIR="/installer"
RECOVERY_IMAGE="${INSTALLER_DIR}/immortalwrt-airoha-an7581-gemtek_w1700k-ubi-initramfs-recovery.itb"
SYSUPGRADE_IMAGE="${INSTALLER_DIR}/immortalwrt-airoha-an7581-gemtek_w1700k-ubi-squashfs-sysupgrade.itb"
PAYLOAD_MANIFEST="${INSTALLER_DIR}/payload.sha256"

# ---- Factory layout offsets ----
FACTORY_BASE_OFF=$((0x00401000))
EEPROM_REL_OFF=$((0x4000))
EEPROM_LEN=$((0x1e00))
EEPROM_ABS_OFF=$((FACTORY_BASE_OFF + EEPROM_REL_OFF))
DSD_OFF=$((0x00400000))
DSD_LEN=$((0x00001000))

# ---- Temp paths ----
FACTORY_TMP="/tmp/factory-build"
EEPROM_DUMP="${FACTORY_TMP}/eeprom.bin"
DSD_BIN="${FACTORY_TMP}/dsd.bin"
DSD_STR="${FACTORY_TMP}/dsd.strings"
FACTORY_BLOB="${FACTORY_TMP}/factory.bin"

log() {
  printf '[installer] %s\n' "$*"
}

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_file() {
  if [ ! -f "$1" ]; then
    die "Missing required file: $1"
  fi
  [ -s "$1" ] || die "Empty required file: $1"
}

verify_payloads() {
  require_file "$PAYLOAD_MANIFEST"
  # Accept exactly one digest for each fixed image, never arbitrary paths.
  awk -v recovery="${RECOVERY_IMAGE##*/}" -v upgrade="${SYSUPGRADE_IMAGE##*/}" '
    NF != 2 || length($1) != 64 || $1 ~ /[^0-9a-f]/ { bad=1 }
    $2 == recovery { r++; next }
    $2 == upgrade { u++; next }
    { bad=1 }
    END { if (bad || NR != 2 || r != 1 || u != 1) exit 1 }
  ' "$PAYLOAD_MANIFEST" || die "Invalid payload manifest"
  # No pipeline: preserve the digest tool failure even if it prints output.
  (cd "$INSTALLER_DIR" && sha256sum -c "$PAYLOAD_MANIFEST") || die "Payload digest verification failed"
}

check_readback_tool() (
  # Exercise the same cmp -n used on the NAND readback, on private RAM files.
  local scratch status=0
  scratch="$(mktemp -d /tmp/installer-cmp.XXXXXX)" || exit 1
  trap 'rm -rf "$scratch"' EXIT
  printf 'ab' > "$scratch/expected" && printf 'abd' > "$scratch/readback" || exit 1
  cmp -n 2 "$scratch/expected" "$scratch/readback" >/dev/null 2>&1 || exit 1
  printf 'axd' > "$scratch/readback" || exit 1
  cmp -n 2 "$scratch/expected" "$scratch/readback" >/dev/null 2>&1 || status=$?
  [ "$status" -eq 1 ]
)

check_mtd() {
  local node="/sys/class/mtd/$1"
  local name size offset

  name="$(cat "$node/name")" || die "Unsupported MTD layout: $1"
  size="$(cat "$node/size")" || die "Unsupported MTD layout: $1"
  offset="$(cat "$node/offset")" || die "Unsupported MTD layout: $1"
  case "$size" in
    ''|*[!0-9]*) die "Unsupported MTD layout: $1";;
  esac
  case "$offset" in
    ''|*[!0-9]*) die "Unsupported MTD layout: $1";;
  esac
  # Sysfs and the expected constants are canonical decimal strings. Numeric
  # tests can overflow in BusyBox and fail open inside this OR condition.
  if [ "$name" != "$2" ] || [ "$size" != "$3" ] || [ "$offset" != "$4" ]; then
    die "Unsupported MTD layout: $1"
  fi
}

validate_layout() {
  local erase_size write_size
  # OpenWrt target/linux/airoha/dts/an7581-w1700k-ubi.dts.
  # Validate the running installer DT, not existing UBI volume health.
  tr '\000' '\n' < /proc/device-tree/compatible | grep -qx 'gemtek,w1700k-ubi' || die "Unsupported board"
  check_mtd mtd0 vendor $((0x600000)) 0
  check_mtd mtd1 chainloader $((0x100000)) $((0x600000))
  check_mtd mtd2 ubi $((0x1b700000)) $((0x700000))
  # Both native image recipes use 128 KiB blocks and 2 KiB pages. Partition
  # labels/offsets alone do not establish compatibility with this UBI layout.
  erase_size="$(cat /sys/class/mtd/mtd2/erasesize)" || die "Unsupported UBI NAND geometry: unreadable erase size"
  write_size="$(cat /sys/class/mtd/mtd2/writesize)" || die "Unsupported UBI NAND geometry: unreadable page size"
  if [ "$erase_size" != 131072 ] || [ "$write_size" != 2048 ]; then
    die "Unsupported UBI NAND geometry: expected 128 KiB erase blocks and 2 KiB pages"
  fi
  if [ -d /sys/class/ubi/ubi0 ]; then
    [ "$(cat /sys/class/ubi/ubi0/mtd_num)" = 2 ] || die "ubi0 is not attached to mtd2"
  fi
}

prompt_confirm() {
  local answer
  # A failed ubinfo probe cannot distinguish first install from damaged UBI.
  if ubinfo /dev/ubi0 >/dev/null 2>&1; then
    log "Existing UBI layout detected."
  else
    log "UBI is absent, unattached or unreadable; existing data may remain."
  fi
  printf 'Initialize/reinstall UBI2 on mtd2 and erase its contents? (yes/no)\n'
  IFS= read -r answer || return 1
  [ "$answer" = "yes" ]
}

installer_ubi_mknod() {
  local dev="$1"
  dev="${dev##*/}"

  # If device node already exists, no need to create it
  [ -e "/dev/$dev" ] && return 0

  [ -e "/sys/class/ubi/$dev/uevent" ] || return 2
  # Runtime UBI uevent files are device-provided and cannot be statically followed.
  # shellcheck disable=SC1090
  . "/sys/class/ubi/$dev/uevent"
  mknod "/dev/$dev" c "$MAJOR" "$MINOR"
}

mac_valid() {
  # Match Linux's nonzero unicast requirement, including locally assigned MACs.
  [ "$1" != '00:00:00:00:00:00' ] &&
    printf '%s' "$1" | grep -Eq '^[0-9A-Fa-f][02468AaCcEe](:[0-9A-Fa-f]{2}){5}$'
}

mac_to_hex() {
  echo "$1" | sed 's/://g;y/ABCDEF/abcdef/'
}

str_to_hex() {
  # ASCII string to hex (no separators)
  printf '%s' "$1" | hexdump -v -e '1/1 "%02x"'
}

hex_to_bytes() {
  # hex string -> binary bytes
  echo "$1" | sed 's/../\\x&/g'
}

write_hex() {
  local bytes actual
  # Check conversion separately: printf with a command substitution hides errors.
  bytes="$(hex_to_bytes "$1")" || die "Factory hex conversion failed"
  printf '%b' "$bytes" > "$FACTORY_TMP/field.bin"
  dd if="$FACTORY_TMP/field.bin" of="$FACTORY_BLOB" bs=1 seek="$2" conv=notrunc 2>/dev/null
  actual="$(hexdump -v -s "$2" -n "$((${#1} / 2))" -e '1/1 "%02x"' "$FACTORY_BLOB")"
  if [ -z "$1" ] || [ "$actual" != "$1" ]; then
    die "Factory field mismatch at $2"
  fi
}

get_dsd_value() {
  key="$1"
  src="$2"
  grep -m1 "^${key}=" "$src" | cut -d= -f2-
}

read_factory_ecc_failures() {
  local path=/sys/class/mtd/mtd0/ecc_failures count newline='
'
  # ash drops NUL bytes and trailing newlines in substitutions; preserve
  # both as validation inputs rather than silently accepting bad bytes.
  count="$(tr '\000' '?' < "$path" && printf '.')" || die "Cannot read $path"
  count="${count%"$newline."}"
  case "$count" in
    ''|0[0-9]*|*[!0-9]*) die "Invalid counter in $path";;
  esac
  printf '%s\n' "$count"
}

factory_read_failed() {
  printf 'ERROR: %s read failed at /dev/mtd0 offset 0x%08x\n' "$2" "$3" >&2
  exit "$1"
}

get_factory_eeprom() {
  local init_off="$1"
  local eeprom_len="$2"
  local magic="$3"
  local eeprom_dump="$4"
  local ebs
  local off
  local found
  local magic_read

  [ -d "$FACTORY_TMP" ] || mkdir -p "$FACTORY_TMP"

  ebs="$(cat "/sys/class/mtd/$(basename /dev/mtd0)/erasesize")" || die "Invalid erase size"
  # Bound canonical decimal before multiplication; ash arithmetic can wrap.
  case "$ebs" in ""|0*|*[!0-9]*|????????*) die "Invalid erase size";; esac
  [ "$ebs" -le $((0x600000)) ] || die "Invalid erase size"
  [ $((init_off + 3 * ebs + eeprom_len)) -le $((0x600000)) ] || die "EEPROM search exceeds vendor boundary"
  off="$init_off"

  while [ $((off)) -lt $((init_off + 4 * ebs)) ]; do
    magic_read="$(hexdump -v -s "$off" -n 2 -e '1/1 "%02x"' /dev/mtd0)" ||
      factory_read_failed "$?" "EEPROM probe" "$off"
    # BusyBox hexdump can report a read error without returning nonzero.
    [ "${#magic_read}" -eq 4 ] || factory_read_failed 1 "EEPROM probe" "$off"
    if [ "$magic_read" = "$magic" ]; then
      found=1
      break
    fi
    off=$((off + ebs))
  done

  if [ "$found" != "1" ]; then
    die "factory partition not found on raw flash offset"
  fi

  log "found factory partition at offset $(printf %08x $((off)))"
  # Seek in bytes and read at most one field, without padding a short read.
  dd if=/dev/mtd0 iflag=skip_bytes,fullblock bs="$eeprom_len" skip="$off" count=1 of="$eeprom_dump" ||
    factory_read_failed "$?" "EEPROM data" "$off"
}

get_factory_macs() {
  local dsd_off="$1"
  local dsd_len="$2"

  [ -d "$FACTORY_TMP" ] || mkdir -p "$FACTORY_TMP"

  dd if=/dev/mtd0 of="$DSD_BIN" iflag=skip_bytes,fullblock bs="$dsd_len" skip="$dsd_off" count=1 2>/dev/null ||
    factory_read_failed "$?" "DSD data" "$dsd_off"
  [ "$(wc -c < "$DSD_BIN")" -eq "$dsd_len" ] || die "DSD length mismatch"
  strings "$DSD_BIN" > "$DSD_STR"

  WAN_MAC="$(get_dsd_value wan_mac "$DSD_STR")"
  LAN_MAC="$(get_dsd_value lan_mac "$DSD_STR")"
  FAN_ID="$(get_dsd_value fan_id "$DSD_STR")"
  SERIAL_NUMBER="$(get_dsd_value serial_number "$DSD_STR")"
}

build_factory_volume() {
  local eeprom_bin="$1"
  local eeprom_size

  log "Rebuild factory volume as UBI"

  # ---- New factory blob layout ----
  FACTORY_SIZE=$((0x10000))
  WAN_MAC_OFF=$((0x5000))
  LAN_MAC_OFF=$((0x6000))
  FAN_ID_OFF=$((0x7000))
  SERIAL_OFF=$((0x8000))

  require_file "$eeprom_bin"

  [ -n "$WAN_MAC" ] || die "wan_mac missing"
  [ -n "$LAN_MAC" ] || die "lan_mac missing"
  [ -n "$FAN_ID" ] || die "fan_id missing"
  [ -n "$SERIAL_NUMBER" ] || die "serial_number missing"

  mac_valid "$WAN_MAC" || die "wan_mac invalid: $WAN_MAC"
  mac_valid "$LAN_MAC" || die "lan_mac invalid: $LAN_MAC"

  log "DSD validation OK:"
  log "  wan_mac       = $WAN_MAC"
  log "  lan_mac       = $LAN_MAC"
  log "  fan_id        = $FAN_ID"
  log "  serial_number = $SERIAL_NUMBER"

  eeprom_size="$(wc -c < "$eeprom_bin")"
  [ "$eeprom_size" -eq "$EEPROM_LEN" ] || die "EEPROM length must be $EEPROM_LEN bytes"
  # MT7996 chip ID 0x7990 is stored little-endian: bytes 90 79.
  [ "$(hexdump -v -n 2 -e '1/1 "%02x"' "$eeprom_bin")" = "9079" ] || die "EEPROM magic mismatch"

  log "Creating empty factory blob (${FACTORY_SIZE} bytes)..."
  # Bulk transfers here stay in RAM, unlike the separately checked NAND reads.
  dd if=/dev/zero of="$FACTORY_BLOB" iflag=fullblock bs="$FACTORY_SIZE" count=1 2>/dev/null

  log "Copying EEPROM (len 0x$(printf %x "$eeprom_size")) -> blob @0x0..."
  dd if="$eeprom_bin" of="$FACTORY_BLOB" iflag=fullblock bs="$eeprom_size" count=1 conv=notrunc 2>/dev/null

  log "Writing WAN/LAN MACs as hex bytes..."
  WAN_HEX="$(mac_to_hex "$WAN_MAC")"
  LAN_HEX="$(mac_to_hex "$LAN_MAC")"
  write_hex "$WAN_HEX" "$WAN_MAC_OFF"
  write_hex "$LAN_HEX" "$LAN_MAC_OFF"

  log "Writing fan_id and serial_number as hex bytes..."
  FAN_HEX="$(str_to_hex "$FAN_ID")"
  SER_HEX="$(str_to_hex "$SERIAL_NUMBER")"
  write_hex "$FAN_HEX" "$FAN_ID_OFF"
  write_hex "$SER_HEX" "$SERIAL_OFF"

  log "Factory volume built at $FACTORY_BLOB."
}

install_prepare_ubi() {
  mtddev="$1"

  log "Formatting NAND and creating UBI volumes on $mtddev..."
  [ -e /sys/class/ubi/ubi0 ] && ubidetach -p "$mtddev"

  # The installer already obtained explicit consent, including damaged UBI.
  ubiformat "$mtddev" -y
  ubiattach -p "$mtddev"
  sync
  sleep 1

  [ -e /dev/ubi0 ] || installer_ubi_mknod ubi0

  ubimkvol /dev/ubi0 -n 0 -s 126976 -N ubootenv
  installer_ubi_mknod ubi0_0
  ubimkvol /dev/ubi0 -n 1 -s 126976 -N ubootenv2
  installer_ubi_mknod ubi0_1
}

verify_volume() {
  local image="$1" dev="$2" length
  length="$(wc -c < "$image")"
  [ "$length" -gt 0 ] || die "Empty image: $image"
  log "Readback verification: $dev ($length bytes)"
  # Dynamic UBI volumes are LEB-rounded; compare only the written bytes.
  cmp -n "$length" "$image" "$dev" || die "UBI readback failed: $dev"
}

install_write_factory() {
  local factory_bin_path="$1"

  ubimkvol /dev/ubi0 -n 2 -t static -s "$(wc -c < "$factory_bin_path")" -N factory
  installer_ubi_mknod ubi0_2
  ubiupdatevol /dev/ubi0_2 "$factory_bin_path"
  verify_volume "$factory_bin_path" /dev/ubi0_2
  sync
  sleep 1
}

install_write_recovery() {
  local recovery_image="$1"

  ubimkvol /dev/ubi0 -n 3 -s "$(wc -c < "$recovery_image")" -N recovery
  installer_ubi_mknod ubi0_3
  ubiupdatevol /dev/ubi0_3 "$recovery_image"
  verify_volume "$recovery_image" /dev/ubi0_3
  sync
  sleep 1
}

load_upgrade_helpers() {
  # Source the native definitions without calling any upgrade operation.
  # Call directly under errexit so a failing source cannot be masked.
  . /lib/functions.sh
  . /lib/upgrade/common.sh
  . /lib/upgrade/nand.sh
  command -v nand_upgrade_fit >/dev/null || die "Missing upgrade helper: nand_upgrade_fit"
  command -v nand_find_volume >/dev/null || die "Missing upgrade helper: nand_find_volume"
}

install_write_fit() {
  # On freshly formatted UBI, nand_upgrade_fit creates the full-size fit
  # volume after ubootenv, ubootenv2, factory and recovery (IDs 0 through 3).
  export CI_KERNPART=fit CI_UBIPART=ubi

  log "Installing sysupgrade image via nand_upgrade_fit..."
  nand_upgrade_fit "$1" cat
  local fit_volume
  fit_volume="$(nand_find_volume ubi0 fit)"
  [ -n "$fit_volume" ] || die "FIT volume missing after upgrade"
  verify_volume "$1" "/dev/$fit_volume"
}

stage "validate layout"
validate_layout
stage "verify payload"
require_file "$RECOVERY_IMAGE"
require_file "$SYSUPGRADE_IMAGE"
verify_payloads
stage "load upgrade helpers"
load_upgrade_helpers
stage "verify readback tool"
check_readback_tool || die "cmp -n capability check failed"

if ! prompt_confirm; then
  log "User aborted."
  exit 0
fi

stage "read factory data"
log "Generating factory.bin on device..."
# A successful NAND read can still return bytes with uncorrectable ECC.
ecc_before="$(read_factory_ecc_failures)"
get_factory_eeprom "$EEPROM_ABS_OFF" "$EEPROM_LEN" "9079" "$EEPROM_DUMP"
get_factory_macs "$DSD_OFF" "$DSD_LEN"
ecc_after="$(read_factory_ecc_failures)"
[ "$ecc_before" = "$ecc_after" ] || die "mtd0/ecc_failures changed during factory reads ($ecc_before -> $ecc_after)"
build_factory_volume "$EEPROM_DUMP"
factory_size="$(wc -c < "$FACTORY_BLOB")"
[ "$factory_size" -eq "$FACTORY_SIZE" ] || die "Factory blob length must be $FACTORY_SIZE bytes"
# A short dd input can leave a full-length but zero-padded factory volume.
cmp -n "$EEPROM_LEN" "$EEPROM_DUMP" "$FACTORY_BLOB" || die "EEPROM copy mismatch"

stage "prepare UBI"
install_prepare_ubi /dev/mtd2
stage "write factory"
install_write_factory "$FACTORY_BLOB"
stage "write recovery"
install_write_recovery "$RECOVERY_IMAGE"
stage "write fit"
install_write_fit "$SYSUPGRADE_IMAGE"

stage "final sync"
log "Sync starting; do not power off."
sync
log "Sync complete; all three images passed readback verification."
sleep 5

log "Install complete. Rebooting..."
stage "reboot"
reboot
sleep 5
die "reboot returned but the system is still running; no automatic retry or reflash"
