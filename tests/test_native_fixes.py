"""Production caller + ordered exact source replay; no kernel C/hardware execution."""
import bz2
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
from typing import Any
import shutil
import subprocess
import tarfile
import tempfile
import unittest

from scripts.validate_firmware import validate, finalize

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/w1700k-native-fixes'
RESET = 'target/linux/airoha/patches-6.18/609-02-clk-en7523-add-support-for-dedicated-PCIe-PERSTOUT-r.patch'
MAILBOX = 'target/linux/airoha/patches-6.18/924-net-airoha-npu-use-coherent-mailbox-dma.patch'
MAILBOX_ORDER = 'target/linux/airoha/patches-6.18/925-net-airoha-npu-fix-mailbox-notification-ordering.patch'
PLATFORM = 'target/linux/airoha/an7581/base-files/lib/upgrade/platform.sh'
MT76 = 'package/kernel/mt76'
MT76_CHAIN = (
    '100-wifi-mt76-mt7996-Use-tx_power-from-default-fw-if-EEP.patch',
    '911-mt76-mt7996-refresh-power-limits-on-txpower-changes.patch',
    '913-mt76-mt7996-clean-up-truncated-txfree.patch',
    '914-mt76-mt7996-free-rro-drop-buffers.patch',
)
CBC_PATCH = '005-eip93-cbc-dependency.patch'
CLOCK_PREFIX = 'immortalwrt-clock/'


def apply(work, payload):
    result = subprocess.run(['patch', '-p1', '--batch', '--forward', '--fuzz=0',
                             '--no-backup-if-mismatch'], input=payload, cwd=work,
                            capture_output=True)
    if os.environ.get('NATIVE_FIX_REPLAY_LOG'):
        with open(os.environ['NATIVE_FIX_REPLAY_LOG'], 'a') as log:
            log.write(json.dumps({'work': str(work), 'patch_sha256': hashlib.sha256(payload).hexdigest(),
                                  'exit': result.returncode, 'stdout': result.stdout.decode(),
                                  'stderr': result.stderr.decode()}) + '\n')
    if result.returncode or b'fuzz' in result.stdout.lower():
        raise AssertionError(result.stdout.decode() + result.stderr.decode())
    if list(work.rglob('*.rej')) or list(work.rglob('*.orig')):
        raise AssertionError('patch reject/backup entered source tree')
    return result.stdout.decode()


class NativeFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = (FIXTURE / 'sources.tar.gz').read_bytes()
        cls.manifest = json.loads((FIXTURE / 'manifest.json').read_text())
        assert hashlib.sha256(raw).hexdigest() == cls.manifest['archive_sha256']
        with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
            cls.files = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
        assert set(cls.files) == set(cls.manifest['files'])
        for name, data in cls.files.items():
            assert hashlib.sha256(data).hexdigest() == cls.manifest['files'][name]['sha256']

    def populate(self, root, prefix):
        for name, data in self.files.items():
            if name.startswith(prefix + '/'):
                path = root / name[len(prefix) + 1:]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

    def recipe(self, base):
        recipe = base / 'recipe'
        shutil.copytree(ROOT / 'user', recipe / 'user')
        return recipe

    def production(self, source, recipe):
        script = (recipe / 'user/default/custom.sh').read_text()
        start = script.index('# Required patches')
        stop = script.index('patch -p1 --fuzz=0 --no-backup-if-mismatch < "$PATCH_DIR/patches/002-')
        # This is the verbatim production block, including preflight, guards,
        # native repairs, ttyd and overlay copy. No patch logic is mocked.
        result = subprocess.run(['bash', '-ec', script[start:stop]], cwd=source,
                                env=dict(os.environ, DK_USER=str(recipe / 'user')),
                                capture_output=True, text=True)
        if os.environ.get('NATIVE_FIX_REPLAY_LOG'):
            with open(os.environ['NATIVE_FIX_REPLAY_LOG'], 'a') as log:
                log.write(json.dumps({'production': str(recipe / 'user/default/custom.sh'),
                                      'exit': result.returncode, 'stdout': result.stdout,
                                      'stderr': result.stderr}) + '\n')
        return result

    def setup_source(self, base):
        work = base / 'source'
        self.populate(work, 'immortalwrt')
        self.populate(work, CLOCK_PREFIX.rstrip('/'))
        platform = work / PLATFORM
        platform.parent.mkdir(parents=True, exist_ok=True)
        original = (FIXTURE / 'platform.sh.fixture').read_bytes()
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         'ef1eca528ed6d56c1d1f6c89e3588db1426c1653164b370490e4cda627025d22')
        platform.write_bytes(original)
        (work / MAILBOX).write_bytes((FIXTURE / '924-mailbox.patch.fixture').read_bytes())
        ttyd = work / 'feeds/packages/utils/ttyd/Makefile'
        ttyd.parent.mkdir(parents=True)
        ttyd.write_text('PKG_VERSION:=1.7.7\nPKG_RELEASE:=1\nPKG_HASH:=039dd995229377caee919898b7bd54484accec3bba49c118e2d5cd6ec51e3650\n')
        return work

    def replay(self, base, work):
        mt = base / 'mt76'
        self.populate(mt, 'mt76')
        names = []
        for patch in sorted((work / MT76 / 'patches').glob('*.patch')):
            apply(mt, patch.read_bytes())
            names.append(patch.name)
        self.assertEqual(names, list(MT76_CHAIN))
        self.assertEqual((work / MT76 / 'patches' / names[0]).read_bytes(),
                         self.files[f'immortalwrt/{MT76}/patches/{names[0]}'])
        # The former 915–919 backports must come from native mt76 now.
        for name in ('npu.c', 'mt76.h', 'mac80211.c'):
            self.assertEqual((mt / name).read_bytes(), self.files['mt76/' + name])
        kernel = base / 'kernel'
        crypto = (work / 'package/kernel/linux/modules/crypto.mk').read_text()
        eip = crypto.split('define KernelPackage/crypto-hw-eip93\n')[1].split('\nendef')[0]
        self.assertEqual(eip.count('+kmod-crypto-cbc'), 1)
        # This input is the complete native NPU file after patch 924. Verify
        # the only change is the position of the notification, not a retry.
        npu_file = 'drivers/net/ethernet/airoha/airoha_npu.c'
        npu = kernel / npu_file
        npu.parent.mkdir(parents=True, exist_ok=True)
        original = self.files['airoha-npu-after-924/' + npu_file]
        npu.write_bytes(original)
        mailbox_patch = (work / MAILBOX_ORDER).read_bytes()
        self.assertEqual(hashlib.sha256(mailbox_patch).hexdigest(),
                         '0c273105ac905fe3fe5ca5cd4078f83d9fc04cddadae552cea87f6b4033fd23a')
        apply(kernel, mailbox_patch)
        notify = (b'\tregmap_read(npu->regmap, REG_CR_MBQ0_CTRL(2) + offset, &val);\n'
                  b'\tregmap_write(npu->regmap, REG_CR_MBQ0_CTRL(2) + offset, val + 1);\n')
        command = (b'\tval = FIELD_PREP(MBOX_MSG_FUNC_ID, func_id) | MBOX_MSG_WAIT_RSP;\n'
                   b'\tregmap_write(npu->regmap, REG_CR_MBQ0_CTRL(3) + offset, val);\n')
        self.assertEqual(original.count(notify + command), 1)
        self.assertEqual(npu.read_bytes(), original.replace(notify + command, command + notify, 1))
        return mt

    def test_default_profile_applies_exact_ordered_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            recipe = self.recipe(base)
            work = self.setup_source(base)
            result = self.production(work, recipe)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            mt = self.replay(base, work)
            self.check_source_models(mt)
            for filename, before, after in (
                ('npu.c', 'q->queued--;', 'q->queued -= 0;'),
                ('mt76.h', 'return skb_mac_header(skb);', 'return skb->data;'),
                ('mac80211.c', 'ether_addr_equal(subframe, rfc1042_header)',
                 'ether_addr_equal(skb->data, rfc1042_header)'),
            ):
                path = mt / filename
                original = path.read_text()
                self.assertIn(before, original)
                path.write_text(original.replace(before, after))
                with self.assertRaises(AssertionError):
                    self.check_source_models(mt)
                path.write_text(original)
            config = (recipe / 'user/default/config.diff').read_text()
            for package in ('kmod-crypto-hw-eip93', 'kmod-crypto-cbc'):
                self.assertEqual(config.splitlines().count('CONFIG_PACKAGE_' + package + '=y'), 1)
            # Exercise the workflow's actual profile -> builder config copy.
            from workflow_fixture import build_job
            block = next(step['run'] for step in build_job()['steps'] if step.get('id') == 'inputs')
            command = next(line.strip() for line in block.splitlines()
                           if line.strip() == 'cp $DK_PROFILE/config.diff .config')
            subprocess.run(['bash', '-ec', command], cwd=base,
                           env=dict(os.environ, DK_PROFILE=str(recipe / 'user/default')), check=True)
            self.assertEqual((base / '.config').read_text(), config)

    def test_immortalwrt_uses_native_reset_and_rejects_legacy_clock(self):
        prefix = CLOCK_PREFIX
        clock_files = sorted(name.removeprefix(prefix) for name in self.files if name.startswith(prefix))
        self.assertEqual(len(clock_files), 19)
        native_reset = next(path for path in clock_files if 'PERSTOUT' in path)
        clock_dir = Path(native_reset).parent
        crypto = 'package/kernel/linux/modules/crypto.mk'
        legacy_reset_controller = next(name for name in self.files if name.startswith('legacy-clock/600-12-'))
        for case in ('reviewed', 'legacy', 'missing', 'drift', 'extra', 'series', 'mixed',
                     'mixed-controller', 'mixed-gzip', 'mixed-bzip2', 'mixed-plaintext',
                     'extra-native-gzip', 'extra-followup-bzip2', 'mixed-symlink', 'cbc-drift'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                recipe = self.recipe(base)
                work = self.setup_source(base)
                if case in ('legacy', 'mixed'):
                    (work / RESET).write_bytes(self.files['legacy-clock/' + Path(RESET).name])
                if case == 'legacy':
                    for path in clock_files:
                        (work / path).unlink()
                elif case == 'missing':
                    (work / native_reset).unlink()
                elif case == 'drift':
                    (work / native_reset).write_bytes(b'unreviewed reset\n')
                elif case == 'extra':
                    (work / clock_dir / '259-09-unreviewed.patch').write_bytes(b'unreviewed successor\n')
                elif case == 'series':
                    (work / clock_dir / 'series').write_text(Path(native_reset).name + '\n')
                elif case == 'mixed-controller':
                    (work / clock_dir / Path(legacy_reset_controller).name).write_bytes(self.files[legacy_reset_controller])
                elif case in ('mixed-gzip', 'mixed-bzip2', 'mixed-plaintext'):
                    name = Path(legacy_reset_controller).name
                    old = self.files[legacy_reset_controller]
                    filename, data = {'mixed-gzip': (name + '.gz', gzip.compress(old)),
                                      'mixed-bzip2': (name + '.bz2', bz2.compress(old)),
                                      'mixed-plaintext': (name.removesuffix('.patch'), old)}[case]
                    (work / clock_dir / filename).write_bytes(data)
                elif case == 'extra-native-gzip':
                    (work / (native_reset + '.gz')).write_bytes(gzip.compress(self.files[prefix + native_reset]))
                elif case == 'extra-followup-bzip2':
                    followup = next(path for path in clock_files if Path(path).name.startswith('600-08-'))
                    (work / (followup + '.bz2')).write_bytes(bz2.compress(self.files[prefix + followup]))
                elif case == 'mixed-symlink':
                    (work / clock_dir / (Path(legacy_reset_controller).name + '.gz')).symlink_to('not-present')
                elif case == 'cbc-drift':
                    p = work / crypto
                    p.write_text(p.read_text().replace('  TITLE:=MTK EIP93 crypto module',
                                                       '  TITLE:=Changed EIP93 crypto module'))
                snapshot = {p.relative_to(work): p.read_bytes() for p in work.rglob('*') if p.is_file()}
                result = self.production(work, recipe)
                if case != 'reviewed':
                    self.assertNotEqual(result.returncode, 0)
                    diagnostic = 'unreviewed EIP93 package' if case == 'cbc-drift' else 'unreviewed Airoha reset'
                    self.assertIn(diagnostic, result.stderr)
                    self.assertEqual(snapshot, {p.relative_to(work): p.read_bytes()
                                                for p in work.rglob('*') if p.is_file()})
                    continue
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((work / RESET).exists())
                self.assertEqual({path: (work / path).read_bytes() for path in clock_files},
                                 {path: self.files[prefix + path] for path in clock_files})
                eip = (work / crypto).read_text().split('define KernelPackage/crypto-hw-eip93\n')[1].split('\nendef')[0]
                self.assertEqual(eip.count('+kmod-crypto-cbc'), 1)
                kernel = base / 'kernel'
                self.populate(kernel, 'linux-6.18.66')
                driver = 'drivers/clk/clk-en7523.c'
                for path in clock_files:
                    patch = (work / path).read_bytes()
                    if (b'--- a/' + driver.encode()) in patch:
                        # Replay the driver's part in native order. This fixture
                        # does not include unrelated files from these patches.
                        part = patch.split(b'--- a/' + driver.encode(), 1)[1]
                        part = part.split(b'\n--- a/', 1)[0].split(b'\ndiff --git ', 1)[0]
                        apply(kernel, b'--- a/' + driver.encode() + part.rstrip(b'\n') + b'\n')
                reset = (kernel / driver).read_text().split('static int en7523_reset_update(', 1)[1].split('\n}', 1)[0]
                self.assertIn('bool inverted = false;', reset)
                self.assertIn('if (offset == REG_NP_SCU_PCIC)\n\t\tinverted = true;', reset)
                self.assertIn('val = readl(addr);\n\tif (assert ^ inverted)\n'
                              '\t\tval |= BIT(id % RST_NR_PER_BANK);\n\telse\n'
                              '\t\tval &= ~BIT(id % RST_NR_PER_BANK);\n\twritel(val, addr);', reset)

    def test_w1700k_calls_native_fit_check(self):
        from installer_fit_fixture import make_fit
        from scripts.installer_payload import verify_fit
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            work = self.setup_source(base)
            result = self.production(work, self.recipe(base))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            make_fit(base, kernel=gzip.compress(b'normal test payload'))
            image = base / 'fixture.itb'
            verify_fit(image)
            program = r'''
. "$1"
board_name() { printf '%s\n' "$BOARD"; }
fit_check_image() { printf '%s\n' "$1"; return "$RESULT"; }
shift
platform_check_image "$@"
'''
            for board, status, args, expected, called in (
                    ('gemtek,w1700k-ubi', 0, [image], 0, True),
                    ('gemtek,w1700k-ubi', 74, [image], 74, True),
                    ('gemtek,w1700k-ubi', 0, [image, image], 1, False),
                    ('gemtek,xr1710g-ubi', 74, [image], 74, True),
                    ('other,board', 74, [image], 0, False)):
                with self.subTest(board=board, status=status, argc=len(args)):
                    result = subprocess.run(['busybox', 'ash', '-c', program, 'test', work / PLATFORM, *args],
                                            env=dict(os.environ, BOARD=board, RESULT=str(status)),
                                            text=True, capture_output=True)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (expected, str(image) + '\n' if called else '', ''))

    def check_source_models(self, mt):
        npu = (mt / 'npu.c').read_text()
        header = (mt / 'mt76.h').read_text()
        mac = (mt / 'mac80211.c').read_text()
        self.assertIn('int pending;', header)
        self.assertIn('q->pending = nframes;', npu)
        self.assertIn('q->rx_head = napi_build_skb', npu)
        self.assertIn('dev_kfree_skb(q->rx_head);', npu)
        self.assertLess(npu.index('dma_rmb();'), npu.index('info = desc[q->tail].info;'))
        # Full reached function hashes come from exact official fix commits,
        # also compared to the later upstream master; no textual-token-only pass.
        for name, identity in self.manifest['fixed_functions'].items():
            source = (mt / identity['file']).read_text()
            start = source.rfind('\n', 0, source.index(name)) + 1
            opening = source.index('{', source.index(name))
            depth = 0
            body = ''
            for index in range(opening, len(source)):
                depth += (source[index] == '{') - (source[index] == '}')
                if depth == 0:
                    body = source[start:index + 2]
                    break
            self.assertEqual(hashlib.sha256(body.encode()).hexdigest(), identity['sha256'], name)
        self.assertIn('mt76_rx_amsdu_flush(dev, wcid);', mac)
        self.assertIn('mt76_rx_amsdu_flush_phy(phy, NULL);', mac)
        # Complete official added lines further bind the model to applied C.
        official = self.files['official/a801adb009f70cde062de22976d4d6c7dc13daa8.patch'].decode()
        for line in official.splitlines():
            if line.startswith('+') and not line.startswith('+++') and line[1:].strip():
                self.assertIn(line[1:], npu + header)
        # Model the official queue ownership rules after full-function binding.
        class Queue:
            def __init__(self, start=0, count=2):
                self.tail, self.queued = start, count
                self.pending, self.skb = 0, []
                self.consumed, self.delivered, self.freed = [], [], []
                self.dma_idx = start

            def poll(self, ready, count=2, allocate=True):
                remaining = self.pending
                while True:
                    if not self.queued or not ready[len(self.consumed)]:
                        self.pending = remaining
                        return 'EBUSY'
                    if not remaining and remaining == self.pending:
                        remaining = max(count, 1)
                    if not self.skb and not allocate:
                        return 'ENOMEM'
                    buffer = len(self.consumed)
                    self.skb.append(buffer)
                    self.consumed.append(buffer)
                    self.tail = (self.tail + 1) % 4
                    self.queued -= 1
                    remaining -= 1
                    if not remaining:
                        self.delivered.append(self.skb)
                        self.skb, self.pending = [], 0
                        self.dma_idx = self.tail
                        return 'OK'

            def cleanup(self):
                # Queued buffers and the skb are disjoint owners; no reuse.
                self.freed += list(range(len(self.consumed), len(self.consumed) + self.queued))
                self.tail = (self.tail + self.queued) % 4
                self.queued = 0
                if self.skb:
                    self.freed += self.skb
                    self.skb, self.pending = [], 0

        for start in (0, 3):
            queue = Queue(start)
            self.assertEqual(queue.poll((False, False)), 'EBUSY')
            self.assertEqual((queue.tail, queue.queued, queue.skb, queue.pending), (start, 2, [], 0))
            self.assertEqual(queue.poll((True, False), allocate=False), 'ENOMEM')
            self.assertEqual((queue.tail, queue.queued, queue.skb), (start, 2, []))
            self.assertEqual(queue.poll((True, False)), 'EBUSY')
            self.assertEqual((queue.tail, queue.queued, queue.pending, queue.delivered),
                             ((start + 1) % 4, 1, 1, []))
            self.assertEqual(queue.dma_idx, start)
            self.assertEqual(queue.poll((True, False)), 'EBUSY')
            self.assertEqual(queue.consumed, [0])
            self.assertEqual(queue.poll((True, True)), 'OK')
            self.assertEqual((queue.consumed, queue.delivered, queue.queued, queue.pending),
                             ([0, 1], [[0, 1]], 0, 0))
            self.assertEqual(queue.dma_idx, (start + 2) % 4)
        queue = Queue()
        self.assertEqual(queue.poll((True, False)), 'EBUSY')
        queue.cleanup()
        self.assertEqual((sorted(queue.freed), queue.skb, queue.pending, queue.queued), ([0, 1], [], 0, 0))
        queue.cleanup()
        self.assertEqual(sorted(queue.freed), [0, 1])
        self.assertEqual(queue.poll(()), 'EBUSY')
        queue = Queue(count=1)
        self.assertEqual(queue.poll((True,), count=0), 'OK')
        self.assertEqual(queue.delivered, [[0]])
        self.assertIn('if (!q->rx_head)\n\t\t\t\treturn -ENOMEM;', npu)
        cleanup = npu[npu.index('void mt76_npu_queue_cleanup'):npu.index('static int mt76_npu_rx_process_entry')]
        self.assertIn('q->rx_head = NULL;\n\t\tq->pending = 0;', cleanup)
        self.assertIn('return skb_mac_header(skb);', header)
        self.assertIn('struct ieee80211_hdr *hdr = mt76_skb_get_hdr(skb);', mac)
        self.assertIn('ether_addr_equal(subframe, rfc1042_header)', mac)
        # Radiotap/802.11/IV boundaries: plain, HE, HE-MU, EHT; raw 802.3.
        rfc = bytes.fromhex('aaaa03000000')
        def hdr_offset(*, he=False, he_mu=False, eht=False, mac_header=0):
            # Source-bound mt76_skb_get_hdr branch order; EHT must win even if
            # HE flags are also present. The original helper fails this case.
            if eht and 'return skb_mac_header(skb);' in header:
                return mac_header
            return 12 * he + 12 * he_mu

        def rejected(packet, *, flags, mac_header=0, ethernet=False,
                     decrypted=False, stripped=False, fragments=True):
            if not fragments:
                return False
            if ethernet:
                offset = 0
            else:
                offset = hdr_offset(**flags, mac_header=mac_header)
                # 0x0088 QoS data has a 26-byte header. Real ieee80211_hdrlen
                # uses the actual returned header's frame_control.
                fc = int.from_bytes(packet[offset:offset + 2], 'little')
                length = 26 if fc & 0x00fc == 0x0088 else 24
                offset += length + (8 if decrypted and not stripped else 0)
            return packet[offset:offset + 6] == rfc

        for flags, prefix in (({}, 0), ({'he': True}, 12),
                              ({'he': True, 'he_mu': True}, 24),
                              ({'eht': True}, 40),
                              ({'eht': True, 'he': True}, 40)):
            for decrypted, stripped in ((False, False), (True, False), (True, True)):
                iv = 8 if decrypted and not stripped else 0
                data = (b'\x21\0' + b'\0' * (prefix - 2)) if prefix else b''
                packet = data + b'\x88\0' + b'\0' * 24 + b'\0' * iv + rfc
                options: dict[str, Any] = dict(flags=flags, mac_header=prefix, decrypted=decrypted, stripped=stripped)
                self.assertEqual(hdr_offset(**flags, mac_header=prefix), prefix)
                self.assertTrue(rejected(packet, **options))
                self.assertFalse(rejected(packet[:-6] + b'normal', **options))
                self.assertFalse(rejected(packet, fragments=False, **options))
        self.assertTrue(rejected(rfc, flags={}, ethernet=True))
        self.assertFalse(rejected(b'normal', flags={}, ethernet=True))

    def test_source_drift_absorption_and_conflicts_stop_before_copy(self):
        for fault in ('version', 'mirror', 'native-patch', 'native-extra', 'series', 'series-link', 'cbc-absorbed',
                      'collision', 'symlink', 'mailbox-drift', 'mailbox-collision',
                      'mailbox-symlink', 'patch-reject-cbc'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                recipe = self.recipe(base)
                work = self.setup_source(base)
                target = work / MT76 / 'Makefile'
                if fault == 'version':
                    target.write_text(target.read_text().replace(self.manifest['mt76'], '0' * 40))
                if fault == 'mirror':
                    target.write_text(target.read_text().replace(self.manifest['mt76_source_archive_sha256'], '0' * 64))
                if fault == 'native-patch':
                    next((work / MT76 / 'patches').glob('*.patch')).write_text('unexpected\n')
                if fault == 'native-extra':
                    (work / MT76 / 'patches/900-unreviewed.patch.gz').write_bytes(b'extra input\n')
                if fault in ('series', 'series-link'):
                    series = work / MT76 / 'patches/series'
                    if fault == 'series':
                        series.touch()
                    else:
                        series.symlink_to('missing')
                if fault == 'cbc-absorbed':
                    p = work / 'package/kernel/linux/modules/crypto.mk'
                    p.write_text(p.read_text().replace('+kmod-crypto-authenc \\\n', '+kmod-crypto-authenc \\\n\t+kmod-crypto-cbc \\\n'))
                if fault in ('collision', 'symlink'):
                    p = work / MT76 / 'patches/913-upstream.patch'
                    p.symlink_to('/dev/null') if fault == 'symlink' else p.write_text('upstream owner\n')
                if fault == 'mailbox-drift':
                    (work / MAILBOX).write_text('new upstream predecessor\n')
                if fault in ('mailbox-collision', 'mailbox-symlink'):
                    p = (work / MAILBOX_ORDER).with_name('925-upstream.patch')
                    if fault == 'mailbox-symlink':
                        p.symlink_to('absent')
                    else:
                        p.write_text('upstream owner\n')
                if fault == 'patch-reject-cbc':
                    payload = recipe / 'user/w1700k-patches/patches' / CBC_PATCH
                    original = payload.read_text()
                    before_line = ' \t+kmod-crypto-authenc \\'
                    self.assertIn(before_line, original)
                    payload.write_text(original.replace(before_line, before_line + ' unreviewed'))
                before = {str(p.relative_to(work)): p.read_bytes() for p in work.rglob('*') if p.is_file()}
                result = self.production(work, recipe)
                self.assertNotEqual(result.returncode, 0, 'unreviewed/absorbed source silently accepted')
                if fault == 'patch-reject-cbc':
                    self.assertIn('FAILED', result.stdout)
                else:
                    diagnostic = ('conflicting mt76 backport' if fault in ('collision', 'symlink') else
                                  'unreviewed Airoha NPU mailbox predecessor' if fault == 'mailbox-drift' else
                                  'conflicting Airoha NPU backport' if fault.startswith('mailbox-') else
                                  'unreviewed mt76 source' if fault in ('version', 'mirror') else
                                  'unreviewed mt76 native patches' if fault.startswith('native-') else
                                  'unreviewed mt76 patch series' if fault.startswith('series') else
                                  'unreviewed EIP93 package')
                    self.assertIn('ERROR: ' + diagnostic, result.stderr)
                after = {str(p.relative_to(work)): p.read_bytes() for p in work.rglob('*') if p.is_file()}
                self.assertEqual(before, after)


class RequiredKmodAcceptance(unittest.TestCase):
    def test_final_config_and_device_manifest(self):
        from test_release_safety import ReleaseTests, MATRIX
        for package in ('kmod-crypto-hw-eip93', 'kmod-crypto-cbc', 'kmod-br-netfilter'):
            for fault in ('valid', 'absent', 'module', 'disabled', 'duplicate', 'conflict', 'conflict-disabled',
                          'manifest-missing', 'manifest-duplicate', 'manifest-absent', 'manifest-empty', 'manifest-symlink'):
                with self.subTest(package=package, fault=fault), tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    output, _ = ReleaseTests().fixture(base)
                    config = base / '.config'
                    selected = 'CONFIG_PACKAGE_' + package + '=y\n'
                    text = config.read_text()
                    self.assertEqual(text.count(selected), 1)
                    if fault == 'absent': text = text.replace(selected, '')
                    if fault == 'module': text = text.replace(selected, selected.replace('=y', '=m'))
                    disabled = '# CONFIG_PACKAGE_' + package + ' is not set\n'
                    if fault == 'disabled': text = text.replace(selected, disabled)
                    if fault == 'duplicate': text += selected
                    if fault == 'conflict': text += selected.replace('=y', '=m')
                    if fault == 'conflict-disabled': text += disabled
                    config.write_text(text)
                    image = MATRIX['system'] + '-airoha-an7581-gemtek_w1700k-ubi'
                    manifest = output / (image + '.manifest')
                    entries = manifest.read_text().splitlines()
                    if fault == 'manifest-missing': entries = [x for x in entries if not x.startswith(package + ' - ')]
                    if fault == 'manifest-duplicate': entries += [next(x for x in entries if x.startswith(package + ' - '))]
                    manifest.write_text('\n'.join(entries) + '\n')
                    if fault == 'manifest-absent': manifest.unlink()
                    if fault == 'manifest-empty': manifest.write_text('')
                    if fault == 'manifest-symlink':
                        manifest.rename(output / 'other.manifest')
                        manifest.symlink_to('other.manifest')
                    for checker in (validate, finalize):
                        if fault == 'valid':
                            self.assertTrue(checker(config, base / 'openwrt_bin/targets', MATRIX['system'])['images'])
                        else:
                            with self.assertRaisesRegex(ValueError, package):
                                checker(config, base / 'openwrt_bin/targets', MATRIX['system'])
                    result = ReleaseTests().stage(base)
                    self.assertEqual(result.returncode == 0, fault == 'valid', result.stderr)
                    if fault != 'valid':
                        self.assertIn(package, result.stderr)
                        self.assertFalse((base / 'firmware').exists())


if __name__ == '__main__':
    unittest.main()