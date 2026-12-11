#!/usr/bin/env python3
"""Install the optional Wii adapter and explicitly select original or Wii input."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

CONFIG = Path('etc/microduck-controller')
FLAG = CONFIG / 'wii-enabled'
PENDING = CONFIG / 'next-mode'
FAILED = CONFIG / 'apply-failed'
UNIT = 'microduck-wiimote.service'
APPLY_UNIT = 'microduck-controller-apply.service'
APPLY_LINK = Path('etc/systemd/system/multi-user.target.wants') / APPLY_UNIT
MODES = ('original', 'wii')
FILES = {
    'wiimote_gamepad.py': 'usr/local/lib/microduck-wiimote/wiimote_gamepad.py',
    'controller.py': 'usr/local/lib/microduck-wiimote/controller.py',
    UNIT: 'etc/systemd/system/' + UNIT,
    APPLY_UNIT: 'etc/systemd/system/' + APPLY_UNIT,
    '99-microduck-wiimote.rules': 'etc/udev/rules.d/99-microduck-wiimote.rules',
    'sudoers-microduck-controller': 'etc/sudoers.d/microduck-controller',
}
LAUNCHER = '''#!/bin/sh
exec /usr/bin/python3 -I /usr/local/lib/microduck-wiimote/controller.py "$@"
'''


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_file(path, content, permissions):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        try:
            staged.write(content)
            staged.flush()
            os.fchmod(staged.fileno(), permissions)
            os.fsync(staged.fileno())
            os.replace(staged.name, path)
        finally:
            Path(staged.name).unlink(missing_ok=True)


class Controller:
    def __init__(self, root=Path('/'), run=subprocess.run):
        self.root = Path(root)
        self.flag = self.root / FLAG
        self.run = run

    def command(self, *args):
        return self.run(list(args), check=True)

    def mode(self):
        return 'wii' if self.flag.is_file() else 'original'

    def studio_status(self):
        try:
            pending = (self.root / PENDING).read_text().strip()
        except FileNotFoundError:
            pending = None
        return {'available': (self.root / APPLY_LINK).is_file(),
                'active': self.mode(), 'pending': pending if pending in MODES else None,
                'apply_failed': (self.root / FAILED).is_file()}

    def schedule(self, mode):
        if mode not in MODES:
            raise ValueError('unknown controller mode')
        if not (self.root / APPLY_LINK).is_file():
            raise RuntimeError('controller boot application is not installed')
        pending = self.root / PENDING
        pending.parent.mkdir(parents=True, exist_ok=True)
        if mode == self.mode():
            pending.unlink(missing_ok=True)
        else:
            write_file(pending, (mode + '\n').encode(), 0o644)
        (self.root / FAILED).unlink(missing_ok=True)
        # A user can power-cycle the board as soon as Studio confirms the save.
        # Sync the rename/unlink as well as a config directory created on first
        # selection, before returning success through the web API.
        sync_directory(pending.parent)
        sync_directory(pending.parent.parent)

    def apply_pending(self):
        pending = self.root / PENDING
        if not pending.is_file():
            return
        try:
            self.select(pending.read_text().strip())
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            (self.root / FAILED).touch()
            raise
        else:
            (self.root / FAILED).unlink(missing_ok=True)
        finally:
            pending.unlink(missing_ok=True)

    def require_stopped(self):
        # Never change input devices beneath a running control loop.
        for unit in ('robotd.service', 'padd.service'):
            state = self.run(['systemctl', 'is-active', unit], check=False,
                             capture_output=True, text=True).stdout.strip()
            if state not in ('inactive', 'failed', 'unknown'):
                raise RuntimeError(f'{unit} must be stopped before changing controller mode')

    def refresh_input(self):
        self.command('udevadm', 'control', '--reload-rules')
        # Target only the Wii source, never unrelated keyboards or gamepads.
        for entry in (self.root / 'sys/class/input').glob('event*'):
            try:
                if (entry / 'device/name').read_text().strip() == 'Nintendo Wii Remote':
                    self.command('udevadm', 'trigger', '--action=change', str(entry))
            except FileNotFoundError:
                pass  # The controller disconnected while we enumerated it.
        self.command('udevadm', 'settle')

    def require_single_controller(self):
        # padd selects a connected gamepad itself; do not promise to override it.
        remotes = 0
        for entry in (self.root / 'sys/class/input').glob('event*'):
            try:
                name = (entry / 'device/name').read_text().strip()
            except FileNotFoundError:
                continue
            if name == 'Nintendo Wii Remote':
                remotes += 1
                continue
            if name == 'Microduck Wii Remote':
                continue
            result = self.run(['udevadm', 'info', '--query=property', '--path=' + str(entry)],
                              check=True, capture_output=True, text=True)
            if 'ID_INPUT_JOYSTICK=1' in result.stdout.splitlines():
                raise RuntimeError(f'Disconnect other gamepads before selecting Wii: {name}')
        if remotes > 1:
            raise RuntimeError('Connect only one Wii Remote at a time')

    def original(self):
        # Stop first: release the grab, neutralize, and remove the virtual device.
        self.command('systemctl', 'disable', '--now', UNIT)
        self.flag.unlink(missing_ok=True)
        self.refresh_input()

    def select(self, mode):
        if mode not in MODES:
            raise ValueError('unknown controller mode')
        self.require_stopped()
        self.original()
        if mode == 'wii':
            try:
                self.require_single_controller()
                self.flag.parent.mkdir(parents=True, exist_ok=True)
                self.flag.touch(mode=0o644)
                self.refresh_input()
                self.command('systemctl', 'enable', '--now', UNIT)
                self.command('systemctl', 'is-active', '--quiet', UNIT)
            except BaseException:
                # Failed activation must not leave a persistent Wii opt-in behind.
                self.flag.unlink(missing_ok=True)
                self.original()
                raise

    def install(self, source, *, offline=False):
        for name in FILES:
            if not (source / name).is_file():
                raise RuntimeError('install must be run from the complete software/wii-remote directory')
        if not offline:
            self.require_stopped()
            # An earlier installation may still be running, including custom images.
            if (self.root / FILES[UNIT]).exists():
                self.command('systemctl', 'disable', '--now', UNIT)
        for name, destination in FILES.items():
            write_file(self.root / destination, (source / name).read_bytes(),
                       0o440 if name == 'sudoers-microduck-controller' else 0o644)
        write_file(self.root / 'usr/local/bin/microduck-controller', LAUNCHER.encode(), 0o755)
        self.flag.unlink(missing_ok=True)
        (self.root / PENDING).unlink(missing_ok=True)
        (self.root / FAILED).unlink(missing_ok=True)
        apply_link = self.root / APPLY_LINK
        apply_link.parent.mkdir(parents=True, exist_ok=True)
        apply_link.unlink(missing_ok=True)
        apply_link.symlink_to('../' + APPLY_UNIT)
        # Remove the old custom-image autostart and module-load configuration too.
        (self.root / ('etc/systemd/system/multi-user.target.wants/' + UNIT)).unlink(missing_ok=True)
        (self.root / 'etc/modules-load.d/microduck-wiimote.conf').unlink(missing_ok=True)
        if not offline:
            self.command('systemctl', 'daemon-reload')
            self.original()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', *MODES, 'install', 'studio-status', 'schedule', 'apply-pending'))
    parser.add_argument('mode', nargs='?', choices=MODES, help='controller mode for schedule')
    parser.add_argument('--root', type=Path, help='install into an offline image root; install only')
    args = parser.parse_args()
    if (args.action == 'schedule') != (args.mode is not None):
        parser.error('specify a controller mode only with schedule')
    if args.root is not None and (args.action != 'install' or args.root.resolve() == Path('/')):
        parser.error('--root is only for installation into an offline image directory')
    control = Controller(args.root.resolve() if args.root is not None else Path('/'))
    if args.action == 'status':
        print(control.mode())
        return
    if args.action == 'studio-status':
        print(json.dumps(control.studio_status()))
        return
    if args.root is None and os.geteuid() != 0:
        parser.error('run with sudo')
    # Serialise live changes. Offline installation does not touch the host system.
    # /run/lock can be world-writable. The sudo entry point must not open a
    # caller-created lock file or follow a symlink.
    lockpath = control.root / 'run/microduck-controller/lock'
    try:
        lockpath.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        lock = os.open(lockpath, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.action == 'install':
                control.install(Path(__file__).resolve().parent, offline=args.root is not None)
            elif args.action == 'schedule':
                control.schedule(args.mode)
                print(json.dumps(control.studio_status()))
                return
            elif args.action == 'apply-pending':
                control.apply_pending()
            else:
                control.select(args.action)
                (control.root / PENDING).unlink(missing_ok=True)
                (control.root / FAILED).unlink(missing_ok=True)
        finally:
            os.close(lock)
        print(f'Selected controller: {control.mode()}')
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
