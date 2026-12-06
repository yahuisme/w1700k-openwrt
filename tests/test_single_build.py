"""The checked-in ImmortalWrt profile feeds the sole native build job."""
import json
import unittest

import yaml

from scripts import cache_helper
from workflow_fixture import ROOT, WORKFLOW, build_job, selected_inputs, workflow


class SingleBuildTests(unittest.TestCase):
    def test_one_native_job_without_selection_or_indirection(self):
        document = workflow()
        self.assertEqual(document['name'], 'W1700K Firmware')
        self.assertEqual(list(document['jobs']), ['immortalwrt'])
        self.assertFalse((ROOT / '.github/workflows/build-firmware.yaml').exists())
        job = build_job(document)
        for field in ('needs', 'if', 'uses', 'strategy'):
            self.assertNotIn(field, job)
        self.assertEqual(job['env']['SYSTEM'], 'immortalwrt')
        self.assertEqual(job['env']['DISTRO_TITLE'], 'ImmortalWrt')
        self.assertEqual(job['name'], 'ImmortalWrt build firmware')
        self.assertEqual(job['runs-on'], 'ubuntu-24.04-arm')
        self.assertEqual(job['steps'][0]['uses'], 'actions/checkout@v7')
        self.assertNotIn('ref', job['steps'][0].get('with', {}))
        text = WORKFLOW.read_text()
        self.assertFalse(any(event.anchor is not None for event in yaml.parse(text)
                             if hasattr(event, 'anchor')))
        self.assertNotIn('select_distribution', text)
        self.assertNotIn('Select distribution', [step['name'] for step in job['steps']])
        self.assertFalse((ROOT / 'scripts/select_distribution.py').exists())
        self.assertFalse((ROOT / 'user/immortalwrt').exists())

    def test_default_profile_and_installer_payload_names_agree(self):
        profile = ROOT / 'user/default'
        metadata = json.loads((profile / 'build.json').read_text())
        self.assertEqual(metadata['system'], 'immortalwrt')
        installer = (ROOT / 'installer/files/installer/install.sh').read_text()
        for suffix in ('squashfs-sysupgrade', 'initramfs-recovery'):
            self.assertIn(f'/immortalwrt-airoha-an7581-gemtek_w1700k-ubi-{suffix}.itb', installer)
        self.assertNotIn('/openwrt-airoha-an7581-', installer)
        self.assertTrue((profile / 'files/etc/uci-defaults/99-w1700k-defaults').is_file())

    def test_cache_namespaces_and_record_outputs_match_the_single_job(self):
        document = workflow()
        inputs = selected_inputs()
        self.assertEqual({tier: inputs[tier] for tier in ('tc', 'cc', 'dl', 'tb')}, {
            'tc': 'tc-v3-immortalwrt-', 'cc': 'cc-v3-immortalwrt.',
            'dl': 'dl-v3-immortalwrt.', 'tb': 'tb-v1-immortalwrt-',
        })
        self.assertEqual(set(cache_helper.SLOTS), {inputs[tier] for tier in ('tc', 'cc', 'dl', 'tb')})
        self.assertEqual(document['env']['DK_PROFILE'], '/bld/user/default')
        steps = {step.get('id'): step for step in build_job(document)['steps']}
        upload = steps['record_upload']
        self.assertIn('env.SYSTEM', upload['with']['name'])
        self.assertEqual(upload['with']['retention-days'], 30)
        for step_id in ('formal', 'stage'):
            self.assertIn('openwrt_bin/targets "$SYSTEM"', steps[step_id]['run'])


if __name__ == '__main__':
    unittest.main()