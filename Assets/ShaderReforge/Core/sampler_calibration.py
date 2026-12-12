"""Versioned Unity inline sampler calibration used by the desktop exporter."""
import json
from pathlib import Path

SOURCE_VERSION = '2019.4.31f1'
MODES = {f'{filter_name}_{wrap}' for filter_name in ('POINT', 'LINEAR', 'TRILINEAR')
         for wrap in ('CLAMP', 'REPEAT', 'MIRROR', 'MIRRORONCE')}
FIXTURE_SHA256 = '4ec489da893f086a21ad2a10d0e2796bb7c497a327246e1cf7218be92843e176'
CALIBRATION = Path(__file__).with_name('data') / 'unity-2019-inline-samplers.json'


def installed_calibration() -> dict:
    """Load only the verified mapping and its provenance, without a Unity bundle."""
    data = json.loads(CALIBRATION.read_text(encoding='utf-8'))
    expected = {
        str(i + 84*j): f'{filter_name}_{wrap}'
        for i, filter_name in enumerate(('point', 'linear', 'trilinear'))
        for j, wrap in enumerate(('repeat', 'clamp', 'mirror', 'mirroronce'))
    }
    if data != {'version': SOURCE_VERSION, 'inputSha256': FIXTURE_SHA256, 'mapping': expected}:
        raise ValueError('Packaged Unity 2019 inline sampler calibration differs from the verified mapping')
    return data
