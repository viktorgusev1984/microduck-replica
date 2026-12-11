"""Interface to the optional controller selector installed on the board."""
import json
import subprocess
from pathlib import Path

SELECTOR = '/usr/local/bin/microduck-controller'
MODES = ('original', 'wii')
UNAVAILABLE = {'available': False, 'active': 'original', 'pending': None, 'apply_failed': False}


def request(mode=None):
    if mode is not None and mode not in MODES:
        raise ValueError('unknown controller mode')
    if not Path(SELECTOR).is_file():
        return UNAVAILABLE.copy()
    command = [SELECTOR, 'studio-status'] if mode is None else [
        '/usr/bin/sudo', '-n', SELECTOR, 'schedule', mode]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=5, text=True)
    if mode is None and result.returncode == 2:
        # Older optional modules support SSH selection only.
        original = subprocess.run([SELECTOR, 'status'], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=5, text=True, check=True).stdout.strip()
        if original not in MODES:
            raise ValueError('invalid controller mode')
        return {**UNAVAILABLE, 'active': original}
    result.check_returncode()
    state = json.loads(result.stdout)
    if (not isinstance(state, dict) or not UNAVAILABLE.keys() <= state.keys() or state['active'] not in MODES
            or state.get('pending') not in (None, *MODES)
            or type(state.get('available')) is not bool
            or type(state.get('apply_failed')) is not bool):
        raise ValueError('invalid controller mode status')
    return {key: state[key] for key in UNAVAILABLE}
