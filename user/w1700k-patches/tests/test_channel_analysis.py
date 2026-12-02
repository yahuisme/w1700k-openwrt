"""Replay the patched view and immutable LuCI RPC/request/network scan path."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'patches/998-single-wiphy.patch'


FIXTURES = ROOT / 'tests/fixtures/scan-rpc'


class ScanRPCFixtureTests(unittest.TestCase):
    def test_immutable_modules_match_tree_blobs(self):
        manifest = json.loads((FIXTURES / 'manifest.json').read_text())
        for name, identity in manifest['files'].items():
            with self.subTest(name=name):
                raw = gzip.decompress((FIXTURES / (name + '.gz')).read_bytes())
                self.assertEqual(hashlib.sha256(raw).hexdigest(), identity['sha256'])
                self.assertEqual(hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(),
                                 identity['blob'])



# Minimal DOM boundaries, while render(), graph generation and refresh all execute
# the caller-selected trusted LuCI module. RPC data never enters Function().
VIEW_RUNNER = r"""
const fs = require('fs');
const fixture = JSON.parse(process.argv[2]), calls = [];
String.prototype.format = function(...args) {
 let i = 0; return this.replace(/%[sdh]/g, () => String(args[i++]));
};
class Node {
 constructor(tag, attrs = {}, children = []) {
  this.tag = tag; this.attrs = {...attrs}; this.style = {};
  this.childNodes = []; this.offsetHeight = 400; this.offsetWidth = 1000;
  for (const child of (Array.isArray(children) ? children : [children]))
   if (child != null) this.appendChild(child);
 }
 appendChild(child) {
  if (!(child instanceof Node)) child = new Node('#text', {text: String(child)});
  child.remove(); // DOM appendChild moves an existing node rather than cloning it.
  this.childNodes.push(child); child.parentNode = this; return child;
 }
 insertBefore(child, reference) {
  child.remove();
  const index = this.childNodes.indexOf(reference);
  if (index < 0) throw new Error('reference is not a child');
  this.childNodes.splice(index, 0, child); child.parentNode = this; return child;
 }
 removeChild(child) {
  this.childNodes.splice(this.childNodes.indexOf(child), 1); child.parentNode = null;
 }
 remove() { this.parentNode?.removeChild(this); }
 setAttribute(key, value) { this.attrs[key] = String(value); }
 addEventListener() {}
 get firstElementChild() { return this.childNodes[0]; }
 get lastElementChild() { return this.childNodes.at(-1); }
 get textContent() {
  return (this.attrs.text || '') + this.childNodes.map(c => c.textContent).join('');
 }
 set textContent(value) {
  while (this.childNodes.length) this.childNodes[0].remove();
  this.attrs.text = String(value);
 }
 cloneNode() { return new Node(this.tag, this.attrs, this.childNodes.map(c=>c.cloneNode())); }
}
global._ = text => text;
global.E = (tag, attrs = {}, children = []) => new Node(tag, attrs, children);
global.document = {
 createElementNS: (ns, tag) => new Node(tag),
 createTextNode: text => new Node('#text', {text: String(text)})
};
global.requestAnimationFrame = fn => fn();
global.cbi_update_table = (table, rows) => { table.rows = rows; };
const radioName = fixture.radio || 'radio2', configuredBand = fixture.band || '6g';
fixture.radios ||= [{radio:radioName,band:configuredBand}];
// Shared wiphy freqlist: overlapping channels 1 and 5 must not imply 2/6GHz identity.
const freqs = fixture.freqs || [
 ...Array.from({length:14}, (_,i) => ({band:2,channel:i+1,mhz:i==13?2484:2412+i*5})),
 ...[36,40,44,48,52,56,60,64,149,153,157,161,165].map(channel=>({band:5,channel,mhz:5000+5*channel})),
 {band:6,channel:2,mhz:5935},
 ...Array.from({length:59}, (_,i) => ({band:6,channel:1+4*i,mhz:5955+20*i}))
];
fixture.freqs = freqs;
let frame;
const runtime = require(process.argv[3]).createRuntime(fixture,calls,()=>frame);
const view = new Function('view','poll','request','network','ui','rpc','random','L',
 fs.readFileSync(process.argv[1], 'utf8'))(
 {extend: value => value}, {stop() {}, add() {}}, {},
 {getWifiDevices: () => Promise.resolve(runtime.devices)},
 {createHandlerFn: () => () => {}, tabs: {initTabGroup() {}}},
 runtime.rpc, {derive_color: () => '#888888'}, runtime.L);
view.loadSVG = () => Promise.resolve(new Node('svg', {}, [new Node('g')]));
const flatten = value => value instanceof Node ? value.textContent :
 Array.isArray(value) ? value.map(flatten).join('') : String(value);
(async () => {
 const loaded = await runtime.run(view.load());
 view.render(loaded);
 view.active_tab = radioName + configuredBand.replace('g', '');
 const radio = view.radios[view.active_tab], snapshots = [];
 const nodeIds = new WeakMap();
 const nodeId = node => {
  if (!nodeIds.has(node)) nodeIds.set(node, ++nodeId.next);
  return nodeIds.get(node);
 };
 nodeId.next = 0;
 if (fixture.holdScan) {
  frame = {};
  let completed = false, infoDone = false;
  const callInfo = view.callInfo;
  view.callInfo = function(...args) {
   return callInfo.apply(this,args).then(value=>{infoDone=true;return value;});
  };
  const refresh = view.handleScanRefresh().then(()=>{completed=true;});
  await runtime.pump();
  runtime.respond({holdScan:true});
  await runtime.pump();
  const before = {settled:[...runtime.settled],infoDone,completed,wire:runtime.wire()};
  await runtime.run(refresh);
  console.log(JSON.stringify({before,completed}));
  return;
 }
 for (frame of fixture.frames) {
  await runtime.run(view.handleScanRefresh());
  const groups = radio.graph.graph.firstElementChild.childNodes.filter(n => n.tag == 'g');
  snapshots.push({
   rows: radio.table.rows.map(row => row.map(flatten)),
   cache: Object.fromEntries(Object.entries(radio.scanCache).map(([key, value]) =>
    [key, {data: structuredClone(value.data), hasGraph: !!value.graph,
     hasMain: Object.hasOwn(value.graph || {}, 'main')}])),
   groups: groups.map(n => n.textContent),
   mainOwners: groups
    .flatMap(n => n.childNodes.filter(c => c.attrs.style === 'fill:url(#GradientVerticalCenteredBlack)')
     .map(() => n.textContent)),
   points: groups.flatMap(n => n.childNodes.filter(c => c.tag == 'polyline').map(c => c.attrs.points)),
   ...(fixture.trackNodes && {nodes: groups.map(g => [nodeId(g),
    ...g.childNodes.map(c => [c.tag, nodeId(c)])])})
  });
 }
 console.log(JSON.stringify({calls, enumerations:runtime.enumerations(),
  tabs:Object.keys(view.radios), snapshots}));
})().catch(error => {console.error(error);process.exitCode = 1;});
"""


class RealChannelAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Validate every evaluated upstream module before starting Node.
        manifest = json.loads((FIXTURES / 'manifest.json').read_text())
        for name, identity in manifest['files'].items():
            data = gzip.decompress((FIXTURES / (name + '.gz')).read_bytes())
            if hashlib.sha256(data).hexdigest() != identity['sha256']:
                raise AssertionError('immutable LuCI module changed: ' + name)
        source = os.environ.get('LUCI_CHANNEL_SOURCE')
        relative = Path('htdocs/luci-static/resources/view/status/channel_analysis.js')
        directory = tempfile.TemporaryDirectory(prefix='channel-analysis-')
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.target = root / relative
        cls.target.parent.mkdir(parents=True)
        raw = (Path(source) / relative).read_bytes() if source else gzip.decompress(
            (FIXTURES / 'channel_analysis.js.gz').read_bytes())
        identity = json.loads((FIXTURES / 'manifest.json').read_text())['files']['channel_analysis.js']
        if hashlib.sha256(raw).hexdigest() != identity['sha256']:
            raise AssertionError('LuCI view does not match the verified immutable source')
        cls.target.write_bytes(raw)
        result = subprocess.run(['patch', '-p1', '--forward', '--batch', '--fuzz=0',
                                 '--no-backup-if-mismatch', '-i', str(PATCH)],
                                cwd=root, capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        if list(root.rglob('*.rej')) or list(root.rglob('*.orig')):
            raise AssertionError('LuCI patch left reject/backup files')

    def replay(self, **fixture):
        result = subprocess.run(['node', '-e', VIEW_RUNNER, str(self.target), json.dumps(fixture),
                                 str(FIXTURES / 'runtime.cjs.fixture')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_scan_transport_does_not_hold_same_frame_info_reply(self):
        result = self.replay(holdScan=True)
        before = result['before']
        self.assertIn('info', before['settled'])
        self.assertTrue(before['infoDone'], 'the actual info promise must resolve before scan')
        self.assertNotIn('scan', before['settled'])
        self.assertFalse(before['completed'], 'refresh must still await scan')
        self.assertTrue(result['completed'])
        # Inspect actual XHR payloads, not mocked rpc.declare option metadata.
        wire = before['wire'][1:]
        self.assertEqual(len(wire), 2)
        scan = next(payload for payload in wire if isinstance(payload, dict))
        self.assertEqual(scan['params'][2:], ['scan', {'device': 'radio2'}])
        info = next(payload for payload in wire if isinstance(payload, list))
        self.assertEqual([msg['params'][2] for msg in info], ['info'])

    def test_disabled_6g_cross_band_info_keeps_scan_and_valid_neighbors(self):
        neighbor = dict(bssid='02:00:00:00:06:01', ssid='Neighbor 6GHz', band=6,
                        channel=5, frequency=5975, signal=-67, mode='Master')
        wrong_band = dict(bssid='02:00:00:00:02:01', ssid='Neighbor 2GHz', band=2,
                          channel=1, frequency=2412, signal=-44, mode='Master')
        result = self.replay(radios=[dict(radio='radio2',band='6g',disabled=True)], frames=[{
            'scan': [neighbor, wrong_band],
            'info': dict(bssid='00:58:28:0E:47:BA', channel=1, frequency=2412,
                         center_chan1=1, htmode='EHT20', mode='Master')}])
        self.assertEqual(result['enumerations'], 0)
        self.assertEqual(result['tabs'], ['radio26'])
        self.assertEqual(result['calls'], [dict(method='freqlist', name='radio2'),
                         dict(method='scan', name='radio2'), dict(method='info', name='radio2')])
        snapshot = result['snapshots'][0]
        self.assertEqual([row[1] for row in snapshot['rows']], ['⬤ Neighbor 6GHz'])
        self.assertEqual(snapshot['groups'], ['Neighbor 6GHz'])
        self.assertNotIn('00:58:28:0E:47:BA', snapshot['cache'])
        self.assertNotIn('undefined', snapshot['cache'])

    def test_malformed_info_and_ubus_errors_remove_local_but_keep_neighbors(self):
        local = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                     center_chan1=1, htmode='HE20', mode='Master')
        neighbor = dict(bssid='02:00:00:00:06:01', ssid='Neighbor', band=6,
                        channel=5, frequency=5975, signal=-67, mode='Master')
        for bad in ({'info': None}, {'info': []}, {'info': 'invalid'},
                    {'infoStatus': 4}, {'infoStatus': 6}):
            with self.subTest(bad=bad):
                result = self.replay(frames=[{'info': local, 'scan': [neighbor]}, bad])
                snapshot = result['snapshots'][1]
                self.assertEqual(snapshot['groups'], ['Neighbor'])
                self.assertEqual(list(snapshot['cache']), [neighbor['bssid']])
                self.assertEqual([row[1] for row in snapshot['rows']], ['⬤ Neighbor'])

    def test_info_without_bssid_is_not_a_local_interface(self):
        for bssid in (None, ''):
            with self.subTest(bssid=bssid):
                result = self.replay(frames=[{'info': dict(bssid=bssid, channel=1,
                    frequency=5955, center_chan1=1, htmode='HE20', mode='Master')}])
                snapshot = result['snapshots'][0]
                self.assertEqual(snapshot['rows'], [])
                self.assertEqual(snapshot['groups'], [])
                self.assertEqual(snapshot['cache'], {})

    def test_incomplete_local_info_is_ignored_without_breaking_refresh(self):
        complete = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                        center_chan1=1, htmode='HE20', mode='Master')
        for missing in ('center_chan1', 'htmode'):
            with self.subTest(missing=missing):
                info = {key: value for key, value in complete.items() if key != missing}
                result = self.replay(frames=[{'info': info}])
                snapshot = result['snapshots'][0]
                self.assertEqual(snapshot['rows'], [])
                self.assertEqual(snapshot['groups'], [])
                self.assertEqual(snapshot['cache'], {})

    def test_empty_and_unknown_frequency_info_do_not_create_local_cache(self):
        base = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                    center_chan1=1, htmode='HE20', mode='Master')
        infos = [{}, {key: value for key, value in base.items() if key != 'frequency'},
                 {**base, 'frequency': None}, {**base, 'frequency': 0},
                 {**base, 'frequency': 2412}, {**base, 'frequency': 5975},
                 {**base, 'channel': 0}, {**base, 'channel': 234}]
        result = self.replay(frames=[{'info': info} for info in infos])
        self.assertEqual(len(result['snapshots']), len(infos))
        for snapshot in result['snapshots']:
            self.assertEqual(snapshot['rows'], [])
            self.assertEqual(snapshot['groups'], [])
            self.assertEqual(snapshot['cache'], {})

    def test_native_radio_queries_do_not_require_interface_enumeration(self):
        for radio, band in (('radio0', '2g'), ('radio1', '5g'), ('radio2', '6g')):
            for disabled in (False, True):
                with self.subTest(radio=radio, disabled=disabled):
                    result = self.replay(radio=radio, band=band,
                        radios=[dict(radio=radio, band=band, disabled=disabled)], frames=[{}])
                    self.assertEqual(result['enumerations'], 0)
                    self.assertEqual(result['tabs'], [radio + band[0]])
                    self.assertEqual(result['calls'], [dict(method='freqlist', name=radio),
                        dict(method='scan', name=radio), dict(method='info', name=radio)])

    def test_http_info_failure_still_rejects_refresh(self):
        fixture = dict(frames=[dict(infoHttpError=True)])
        result = subprocess.run(['node', '-e', VIEW_RUNNER, str(self.target), json.dumps(fixture),
                                 str(FIXTURES / 'runtime.cjs.fixture')], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('RPCError', result.stderr)

    def test_shared_wiphy_radios_only_build_their_own_band_tabs(self):
        result = self.replay(radios=[dict(radio='radio0', band='2g'),
                                    dict(radio='radio1', band='5g'),
                                    dict(radio='radio2', band='6g', disabled=True)], frames=[{}])
        self.assertEqual(result['tabs'], ['radio02', 'radio15', 'radio26'])
        self.assertEqual(result['enumerations'], 0)
        self.assertEqual(result['calls'][-2:], [dict(method='scan', name='radio2'),
                                              dict(method='info', name='radio2')])

    def test_normal_local_interfaces_keep_native_signal_width_and_graph(self):
        cases = [
            ('radio0', '2g', 1, 2412, 1, 'HT20', '20 MHz'),
            ('radio0', '2g', 14, 2484, 14, 'HT20', '20 MHz'),
            ('radio1', '5g', 36, 5180, 42, 'VHT80', '80 MHz'),
            ('radio2', '6g', 1, 5955, 1, 'HE20', '20 MHz'),
            ('radio2', '6g', 2, 5935, 2, 'HE20', '20 MHz'),
            ('radio2', '6g', 37, 6135, 31, 'EHT320', '320 MHz')]
        for radio, band, channel, frequency, center, htmode, width in cases:
            with self.subTest(band=band, channel=channel, htmode=htmode):
                bssid = '02:00:00:00:00:01'
                result = self.replay(radio=radio, band=band,
                    frames=[{'info': dict(
                        bssid=bssid, channel=channel, frequency=frequency,
                        center_chan1=center, htmode=htmode, mode='Master')}])
                snapshot = result['snapshots'][0]
                self.assertEqual(snapshot['rows'], [['-10\u00a0dBm', '⬤ Local Interface',
                    str(channel), width, 'Master', bssid]])
                self.assertEqual(snapshot['groups'], ['Local Interface'])
                self.assertEqual(list(snapshot['cache']), [bssid])
                self.assertTrue(snapshot['cache'][bssid]['hasGraph'])
                self.assertTrue(snapshot['points'])
                self.assertNotRegex(' '.join(snapshot['points']), r'NaN|undefined')

    def test_unknown_local_width_removes_only_local_graph_and_can_recover(self):
        local = dict(bssid='02:00:00:00:02:00', channel=6, frequency=2437,
                     center_chan1=8, htmode='HT40', mode='Master')
        neighbor = dict(bssid='02:00:00:00:02:01', ssid='Neighbor', band=2,
                        channel=11, frequency=2462, signal=-67, mode='Master')
        frames = [{'info': local, 'scan': [neighbor]}]
        frames.extend({'info': {**local, 'htmode': mode, 'center_chan1': 6}}
                      for mode in ('NOHT', 'HT20-invalid'))
        frames.append({'info': local})
        before, noht, malformed, restored = self.replay(
            radio='radio0', band='2g', trackNodes=True, frames=frames)['snapshots']
        self.assertEqual(before['rows'][0][3], '40 MHz')
        self.assertEqual(before['mainOwners'], ['Local Interface'])
        for snapshot in (noht, malformed):
            self.assertEqual(snapshot['rows'][0][2:4], ['6', 'Unknown'])
            self.assertEqual(snapshot['groups'], ['Neighbor'])
            self.assertEqual(snapshot['nodes'], [before['nodes'][1]])
            self.assertEqual(snapshot['points'], [before['points'][-1]])
            self.assertFalse(snapshot['cache'][local['bssid']]['hasGraph'])
            self.assertTrue(snapshot['cache'][neighbor['bssid']]['data']['stale'])
        self.assertCountEqual(restored['points'], before['points'])
        self.assertCountEqual(restored['groups'], before['groups'])
        self.assertEqual(restored['mainOwners'], before['mainOwners'])

    def test_repeated_info_does_not_duplicate_local_graph_or_cache(self):
        local = dict(bssid='02:00:00:00:06:00', channel=37, frequency=6135,
                     center_chan1=31, htmode='EHT320', mode='Master')
        neighbor = dict(bssid='02:00:00:00:06:01', ssid='Neighbor', band=6,
                        channel=5, frequency=5975, signal=-67, mode='Master')
        result = self.replay(frames=[{'info': local, 'scan': [neighbor]},
                                   {'info': local, 'scan': [neighbor]}, {'info': local}])
        for index, snapshot in enumerate(result['snapshots']):
            self.assertEqual([row[1] for row in snapshot['rows']],
                             ['⬤ Local Interface', '⬤ Neighbor'])
            self.assertEqual(snapshot['groups'], ['Local Interface', 'Neighbor'])
            self.assertEqual(set(snapshot['cache']), {local['bssid'], neighbor['bssid']})
            self.assertEqual(snapshot['cache'][local['bssid']]['data']['signal'], -10)
            self.assertEqual(snapshot['cache'][neighbor['bssid']]['data']['signal'], -67)
            self.assertTrue(snapshot['cache'][neighbor['bssid']]['data']['stale'])
            if index == 2:
                self.assertEqual(snapshot['rows'][1][0], '-67\u00a0dBm')

    def test_valid_local_info_takes_precedence_over_same_bssid_scan(self):
        local = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                     center_chan1=1, htmode='HE20', mode='Master')
        scanned = dict(bssid=local['bssid'], ssid='Scanned same BSSID', band=6,
                       channel=1, frequency=5955, signal=-67, mode='Master')
        result = self.replay(frames=[{'info': local, 'scan': [scanned]},
                                   {'info': {}, 'scan': [scanned]}])
        before, after = result['snapshots']
        self.assertEqual([row[1] for row in before['rows']], ['⬤ Local Interface'])
        self.assertEqual(before['groups'], ['Local Interface'])
        self.assertEqual(before['cache'][local['bssid']]['data']['signal'], -10)
        self.assertFalse(before['cache'][local['bssid']]['data'].get('stale', False))
        self.assertEqual([row[1] for row in after['rows']], ['⬤ Scanned same BSSID'])
        self.assertEqual(after['groups'], ['Scanned same BSSID'])
        self.assertEqual(after['cache'][local['bssid']]['data']['signal'], -67)

    def test_rejected_info_does_not_overwrite_same_bssid_scan_cache(self):
        bssid = '02:00:00:00:06:01'
        neighbor = dict(bssid=bssid, ssid='Real neighbor', band=6, channel=1,
                        frequency=5955, signal=-67, mode='Master')
        unrelated = dict(bssid=bssid, channel=1, frequency=2412,
                         center_chan1=1, htmode='EHT20', mode='Master')
        result = self.replay(frames=[{'info': unrelated, 'scan': [neighbor]},
                                   {'info': unrelated}, {'info': {}}])
        for snapshot in result['snapshots']:
            self.assertEqual([row[1] for row in snapshot['rows']], ['⬤ Real neighbor'])
            self.assertEqual(snapshot['groups'], ['Real neighbor'])
            self.assertEqual(list(snapshot['cache']), [bssid])
            self.assertEqual(snapshot['cache'][bssid]['data']['frequency'], 5955)
            self.assertEqual(snapshot['cache'][bssid]['data']['signal'], -67)

    def test_missing_freqlist_mhz_cannot_validate_unknown_local_frequency(self):
        result = self.replay(freqs=[dict(band=6, channel=1)], frames=[{'info': dict(
            bssid='02:00:00:00:06:00', channel=1, center_chan1=1,
            htmode='HE20', mode='Master')}])
        snapshot = result['snapshots'][0]
        self.assertEqual(snapshot['rows'], [])
        self.assertEqual(snapshot['groups'], [])
        self.assertEqual(snapshot['cache'], {})

    def test_local_graph_is_removed_when_later_info_is_wrong_band_or_empty(self):
        local = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                     center_chan1=1, htmode='HE20', mode='Master')
        neighbor = dict(bssid='02:00:00:00:06:01', ssid='Neighbor', band=6,
                        channel=5, frequency=5975, signal=-67, mode='Master')
        wrong_band = dict(bssid='02:00:00:00:02:00', channel=1, frequency=2412,
                          center_chan1=1, htmode='HE20', mode='Master')
        for later in (wrong_band, {}):
            with self.subTest(later=later):
                result = self.replay(frames=[{'info': local, 'scan': [neighbor]},
                                            {'info': later}])
                self.assertEqual(result['snapshots'][0]['groups'], ['Local Interface', 'Neighbor'])
                snapshot = result['snapshots'][1]
                self.assertEqual([row[1] for row in snapshot['rows']], ['⬤ Neighbor'])
                self.assertEqual(snapshot['groups'], ['Neighbor'])
                self.assertEqual(list(snapshot['cache']), [neighbor['bssid']])

    def test_existing_narrow_local_graph_owns_wide_child_until_removed(self):
        local = dict(bssid='02:00:00:00:06:00', channel=37, frequency=6135,
                     center_chan1=37, htmode='EHT20', mode='Master')
        neighbor = dict(bssid='02:00:00:00:06:01', ssid='Neighbor', band=6,
                        channel=5, frequency=5975, signal=-67, mode='Master')
        result = self.replay(frames=[{'info': local, 'scan': [neighbor]},
                                     {'info': {**local, 'center_chan1': 31, 'htmode': 'EHT320'}},
                                     {'info': {}}])
        narrow, wide, removed = result['snapshots']
        self.assertEqual(narrow['groups'], ['Local Interface', 'Neighbor'])
        self.assertEqual(narrow['mainOwners'], [])
        self.assertEqual(wide['mainOwners'], ['Local Interface'])
        self.assertEqual(removed['groups'], ['Neighbor'])
        self.assertEqual(removed['mainOwners'], [])
        self.assertEqual(list(removed['cache']), [neighbor['bssid']])

    def test_wide_narrow_wide_refresh_replaces_highlight_at_new_channel(self):
        bssid = '02:00:00:00:06:00'
        wide = dict(bssid=bssid, channel=37, frequency=6135, center_chan1=31,
                    htmode='EHT320', mode='Master')
        narrow = {**wide, 'channel': 5, 'frequency': 5975, 'center_chan1': 5,
                  'htmode': 'EHT20'}
        wider_again = {**wide, 'channel': 69, 'frequency': 6295, 'center_chan1': 63}
        before, after, restored = self.replay(
            frames=[{'info': info} for info in (wide, narrow, wider_again)])['snapshots']
        narrow_control = self.replay(frames=[{'info': narrow}])['snapshots'][0]
        wide_control = self.replay(frames=[{'info': wider_again}])['snapshots'][0]

        self.assertEqual(before['mainOwners'], ['Local Interface'])
        self.assertTrue(before['cache'][bssid]['hasMain'])
        self.assertEqual(after['rows'][0][2:4], ['5', '20 MHz'])
        self.assertEqual(after['mainOwners'], [])
        self.assertFalse(after['cache'][bssid]['hasMain'])
        self.assertEqual(len(after['points']), 1)
        self.assertEqual(after, narrow_control)
        self.assertEqual(restored['rows'][0][2:4], ['69', '320 MHz'])
        self.assertEqual(restored['mainOwners'], ['Local Interface'])
        self.assertTrue(restored['cache'][bssid]['hasMain'])
        self.assertNotEqual(before['points'][-1], restored['points'][-1])
        self.assertEqual(restored, wide_control)

    def test_disjoint_vht_segments_draw_both_and_remove_only_surplus_on_refresh(self):
        first = dict(bssid='02:00:00:00:05:01', ssid='Wide neighbor', band=5,
                     channel=36, mhz=5180, signal=-67, mode='Master',
                     vht_operation=dict(channel_width=80, center_freq_1=42, center_freq_2=0))
        second = {**first, 'channel': 149, 'mhz': 5745, 'vht_operation': dict(
            channel_width=80, center_freq_1=155, center_freq_2=0)}
        wave2 = {**first, 'vht_operation': dict(channel_width=80, center_freq_1=42, center_freq_2=155)}
        legacy = {**first, 'vht_operation': dict(channel_width=8080, center_freq_1=42, center_freq_2=155)}

        def scan(*results, track=False):
            return self.replay(radio='radio1', band='5g', trackNodes=track,
                               frames=[{'scan': [res]} for res in results])['snapshots']

        left, right = scan(first, second)
        self.assertNotEqual(left['points'][0], right['points'][0])
        missing = {**wave2, 'vht_operation': dict(channel_width=80, center_freq_1=42, center_freq_2=171)}
        adjacent = {**wave2, 'vht_operation': dict(channel_width=80, center_freq_1=42, center_freq_2=58)}
        wide, repeated, narrow, restored, unavailable, touching = scan(
            wave2, wave2, first, legacy, missing, adjacent, track=True)
        for snapshot in (wide, repeated, restored):
            self.assertEqual(snapshot['rows'][0][3], '80+80 MHz')
            self.assertEqual(snapshot['groups'], [first['ssid']])
            self.assertEqual(snapshot['mainOwners'], [first['ssid']])
            self.assertEqual(snapshot['points'], [left['points'][0], right['points'][0], left['points'][1]])
        self.assertEqual(narrow['rows'][0][3], '80 MHz')
        self.assertEqual(narrow['points'], left['points'])
        self.assertEqual(wide['nodes'], repeated['nodes'])
        group, outline1, outline2, label, primary = wide['nodes'][0]
        self.assertEqual(narrow['nodes'], [[group, outline1, label, primary]])
        self.assertEqual(restored['nodes'][0][:2], [group, outline1])
        self.assertEqual(restored['nodes'][0][-2:], [label, primary])
        self.assertNotEqual(restored['nodes'][0][2], outline2)
        self.assertEqual(unavailable['points'], left['points'])
        self.assertEqual(touching['points'], left['points'])

    def test_he_and_local_two_segment_inputs_match_single_80mhz_controls(self):
        base = dict(bssid='02:00:00:00:06:01', channel=37, band=6, mhz=6135,
                    signal=-10, mode='Master')
        first = {**base, 'he_operation': dict(channel_width=80, center_freq_1=39, center_freq_2=0)}
        second = {**base, 'channel': 69, 'mhz': 6295,
                  'he_operation': dict(channel_width=80, center_freq_1=71, center_freq_2=0)}
        split = {**base, 'he_operation': dict(channel_width=160, center_freq_1=39, center_freq_2=71)}
        local = dict(bssid=base['bssid'], channel=37, frequency=6135, htmode='HE80+80',
                     center_chan1=39, center_chan2=71, mode='Master')
        left, right, he = self.replay(frames=[{'scan': [res]} for res in (first, second, split)])['snapshots']
        info = self.replay(frames=[{'info': local}])['snapshots'][0]
        for snapshot in (he, info):
            self.assertEqual(snapshot['rows'][0][3], '80+80 MHz')
            self.assertEqual(snapshot['points'], [left['points'][0], right['points'][0], left['points'][1]])

    def test_contiguous_scan_widths_use_only_the_full_width_center(self):
        first = dict(bssid='02:00:00:00:05:01', ssid='Neighbor', channel=36, mhz=5180,
                     band=5, signal=-67, mode='Master')
        legacy = {**first, 'vht_operation': dict(channel_width=160, center_freq_1=50, center_freq_2=0)}
        wave2 = {**first, 'vht_operation': dict(channel_width=80, center_freq_1=42, center_freq_2=50)}
        contiguous5 = self.replay(radio='radio1', band='5g',
            frames=[{'scan': [res]} for res in (legacy, wave2)])['snapshots']
        self.assertEqual(len(contiguous5[1]['points']), 2)
        self.assertEqual(contiguous5[1]['points'], contiguous5[0]['points'])

        six = {**first, 'band': 6, 'channel': 37, 'mhz': 6135, 'signal': -10}
        he = {**six, 'he_operation': dict(channel_width=160, center_freq_1=39, center_freq_2=47)}
        eht = {**he, 'eht_operation': dict(channel_width=320, center_freq_1=47, center_freq_2=31)}
        he_scan, eht_scan = self.replay(frames=[{'scan': [res]} for res in (he, eht)])['snapshots']
        he_info, eht_info = self.replay(frames=[
            {'info': dict(bssid='02:00:00:00:06:00', channel=37, frequency=6135,
                                 center_chan1=center, htmode=mode, mode='Master')}
            for center, mode in ((47, 'HE160'), (31, 'EHT320'))])['snapshots']
        for scan, info, width in ((he_scan, he_info, '160 MHz'), (eht_scan, eht_info, '320 MHz')):
            self.assertEqual(scan['rows'][0][3], width)
            self.assertEqual(len(scan['points']), 2)
            self.assertEqual(scan['points'], info['points'])

    def test_same_bssid_refresh_updates_label_and_hidden_fallback_in_place(self):
        bssid = '02:00:00:00:05:01'
        ap = dict(bssid=bssid, ssid='Before', channel=36, mhz=5180, band=5,
                  signal=-67, mode='Master')
        renamed = {**ap, 'ssid': 'Renamed <network>'}
        hidden = {key: value for key, value in ap.items() if key != 'ssid'}
        snapshots = self.replay(radio='radio1', band='5g', trackNodes=True,
            frames=[{'scan': [res]} for res in (ap, renamed, hidden)])['snapshots']
        for snapshot, label in zip(snapshots, (ap['ssid'], renamed['ssid'], bssid)):
            self.assertEqual(snapshot['groups'], [label])
            self.assertEqual(snapshot['nodes'], snapshots[0]['nodes'])
            self.assertEqual(snapshot['points'], snapshots[0]['points'])

    def test_local_bssid_change_replaces_graph_without_duplicating_neighbors(self):
        local = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                     center_chan1=1, htmode='HE20', mode='Master')
        replacement = {**local, 'bssid': '02:00:00:00:06:02', 'channel': 5,
                       'frequency': 5975, 'center_chan1': 5}
        neighbor = dict(bssid='02:00:00:00:06:01', ssid='Neighbor', band=6,
                        channel=9, frequency=5995, signal=-67, mode='Master')
        result = self.replay(frames=[{'info': local, 'scan': [neighbor]},
                                   {'info': replacement, 'scan': [neighbor]}])
        snapshot = result['snapshots'][1]
        self.assertEqual(snapshot['groups'].count('Local Interface'), 1)
        self.assertEqual(snapshot['groups'].count('Neighbor'), 1)
        self.assertEqual(set(snapshot['cache']), {replacement['bssid'], neighbor['bssid']})
        self.assertEqual([row[2] for row in snapshot['rows']], ['5', '9'])

    def test_scan_with_previous_local_bssid_is_preserved_after_info_rejection(self):
        local = dict(bssid='02:00:00:00:06:00', channel=1, frequency=5955,
                     center_chan1=1, htmode='HE20', mode='Master')
        scanned = dict(bssid=local['bssid'], ssid='Now scanned', band=6, channel=1,
                       frequency=5955, signal=-67, mode='Master')
        result = self.replay(frames=[{'info': local}, {'info': {}, 'scan': [scanned]}])
        snapshot = result['snapshots'][1]
        self.assertEqual(snapshot['groups'], ['Now scanned'])
        self.assertEqual([row[1] for row in snapshot['rows']], ['⬤ Now scanned'])
        self.assertEqual(snapshot['cache'][local['bssid']]['data']['signal'], -67)

    def test_normal_scan_neighbors_remain_band_filtered_with_local_info(self):
        cases = [('2g', 1, 2412), ('5g', 36, 5180), ('6g', 1, 5955)]
        for band, channel, frequency in cases:
            with self.subTest(band=band):
                local = dict(bssid='02:00:00:00:00:00', channel=channel,
                             frequency=frequency, center_chan1=channel,
                             htmode='HE20', mode='Master')
                scan = [dict(bssid=f'02:00:00:00:00:0{index + 1}', ssid=other,
                             band=int(other[0]), channel=chan, frequency=freq,
                             signal=-67, mode='Master')
                        for index, (other, chan, freq) in enumerate(cases)]
                result = self.replay(band=band, frames=[{'info': local, 'scan': scan}])
                snapshot = result['snapshots'][0]
                self.assertEqual([row[1] for row in snapshot['rows']],
                                 ['⬤ Local Interface', '⬤ ' + band])
                self.assertEqual(snapshot['groups'], ['Local Interface', band])


if __name__ == '__main__':
    unittest.main(verbosity=2)
