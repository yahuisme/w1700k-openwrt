"""Read the native ImmortalWrt production workflow."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ENTRY = WORKFLOW = ROOT / '.github/workflows/W1700K.yaml'
INPUT_ENV = {'system': 'SYSTEM', 'title': 'DISTRO_TITLE', 'tc': 'TC_PREFIX',
             'cc': 'CC_PREFIX', 'dl': 'DL_PREFIX', 'tb': 'TB_PREFIX'}


def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def build_job(document=None):
    return (workflow() if document is None else document)['jobs']['immortalwrt']


def selected_inputs():
    env = build_job()['env']
    return {key: env[name] for key, name in INPUT_ENV.items()}
