"""Sparse media and fake devices only. Run without sudo."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import tempfile
import unittest
from unittest.mock import patch
import uuid

import device
import firstboot
import install
import layout
import receiver


def seed(file, sectors):
    length = 4200 * layout.MIB
    parts = layout.seed_parts(length)
    count = layout.FIRST + sum(n for _, n in parts.values()) + layout.ALIGN
    prefix = bytearray(layout.FIRST * 512)
    prefix[450] = 0xee
    prefix[510:512] = b"\x55\xaa"
    prefix[32768:32772] = b"BOOT"
    ident = uuid.uuid4()
    front, backup = layout.gpt(prefix, count, parts, ident)
    prefix[:len(front)] = front
    file.truncate(sectors * 512)
    file.write(prefix)
    file.seek(count * 512 - len(backup))
    file.write(backup)
    file.flush()
    return dict(id=str(ident), length=length, seed_sectors=count, seed_hash=hashlib.sha256(prefix).hexdigest(),
                loader=hashlib.sha256(prefix[32768:]).hexdigest())


class MediaTests(unittest.TestCase):
    def test_real_sizes_and_idempotent_expansion(self):
        for sectors in (30_535_680, 61_194_240, 62_521_344, 124_735_488):
            with self.subTest(sectors=sectors), tempfile.TemporaryFile() as disk:
                media = seed(disk, sectors)
                self.assertTrue(firstboot.expand(disk, sectors, media))
                self.assertFalse(firstboot.expand(disk, sectors, media))
                device.verify_disk(disk, sectors, media)
                parts = layout.parts(sectors)
                self.assertEqual(parts["A"][0], layout.seed_parts(media["length"])["A"][0])
                self.assertEqual(parts["A"][1], parts["B"][1])
                self.assertGreaterEqual(parts["data"][1], layout.MIN_DATA)
                disk.seek(32768)
                self.assertEqual(disk.read(4), b"BOOT")
                disk.seek(-512, 2)
                disk.write(bytes(512))
                with self.assertRaisesRegex(ValueError, "secondary"):
                    firstboot.expand(disk, sectors, media)

    def test_reject_modified_seed_before_writing(self):
        for offset in (1024, 32768, -1):
            with tempfile.TemporaryFile() as disk:
                size = 30_535_680
                media = seed(disk, size)
                disk.seek(offset if offset >= 0 else media["seed_sectors"] * 512 + offset - 512)
                disk.write(b"BAD!")
                with self.assertRaises(ValueError):
                    firstboot.expand(disk, size, media)
                disk.seek(-512, 2)
                self.assertEqual(disk.read(512), bytes(512))

    def test_reject_short_media_and_oversized_seed(self):
        with self.assertRaises(ValueError):
            layout.parts(15_000_000)
        with tempfile.TemporaryFile() as disk:
            media = seed(disk, 30_535_680)
            media["length"] = 9 * 1024 * layout.MIB
            with self.assertRaisesRegex(ValueError, "small"):
                firstboot.expand(disk, 30_535_680, media)

    def test_boot_device(self):
        board = b"radxa,zero-3w\0rockchip,rk3566\0"
        for kind in ("MMC", "SD"):
            for name, slot in (("mmcblk1p2", "A"), ("mmcblk0p3", "B")):
                self.assertEqual(device.identity(board, kind, 512, name, "duck.slot=" + slot), slot)
        for args in [(b"other", "MMC", 512, "mmcblk0p2", "duck.slot=A"),
                     (board, "USB", 512, "mmcblk0p2", "duck.slot=A"),
                     (board, "SD", 4096, "mmcblk0p2", "duck.slot=A"),
                     (board, "SD", 512, "mmcblk0p4", "duck.slot=B"),
                     (board, "SD", 512, "mmcblk0p3", "duck.slot=A")]:
            with self.assertRaises(ValueError):
                device.identity(*args)

    def test_shared_directories_initialized_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data = root / "data"
            firstboot.prepare_data(root / "A", data, True)
            for name in firstboot.SHARED:
                (data / name / "example").write_bytes(b"persist")
            firstboot.prepare_data(root / "B", data, False)
            for name in firstboot.SHARED:
                self.assertEqual((data / name / "example").read_bytes(), b"persist")
            with self.assertRaisesRegex(ValueError, "missing"):
                firstboot.prepare_data(root / "B", root / "missing", False)

    def test_calibration_defaults_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "etc/robot/feetech-ft5"
            base.mkdir(parents=True)
            (root / "etc/passwd").write_text("radxa:x:1000:1000:::")
            for name in ("robotd.toml", "robotd.saved.toml", "hd1910-calibration.toml", "pad-settings.json"):
                (base / name).write_bytes(b"defaults")
            previous = install.compatibility(root)
            (base / "hd1910-calibration.toml").write_bytes(b"different schema")
            self.assertNotEqual(install.compatibility(root), previous)

    def test_studio_restart_guard(self):
        path = Path(__file__).resolve().parents[1] / "studio/deploy/microduck-maintenance"
        loader = SourceFileLoader("maintenance", str(path))
        helper = module_from_spec(spec_from_loader(loader.name, loader))
        loader.exec_module(helper)
        with patch.dict(sys.modules, maintenance=helper), patch.object(helper, "rpc") as rpc:
            rpc.return_value = {"mode": "commissioning", "phase": "ready", "torque_state": "off"}
            self.assertTrue(receiver.idle())
            rpc.return_value["phase"] = "read_error"
            self.assertFalse(receiver.idle())
            rpc.return_value = {"mode": "motion", "phase": "control", "policy_enabled": False,
                                "native": {"torque_state_confirmed": False}}
            self.assertTrue(receiver.idle())
            rpc.return_value["policy_enabled"] = True
            self.assertFalse(receiver.idle())
            rpc.return_value = {"policy_enabled": False, "native": {"torque_enabled": False}}
            self.assertFalse(receiver.idle())
            rpc.side_effect = TimeoutError()
            self.assertFalse(receiver.idle())

    def test_restart_requires_pending_activation_and_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot = Path(tmp)
            entry = "label B\n  append root=UUID=new\n"
            (boot / "entry-B").write_text(entry)
            (boot / "pending.json").write_text(json.dumps(dict(slot="B", digest="a"*64, uuid="new")))
            menu = boot / "boot/extlinux/extlinux.conf"
            menu.parent.mkdir(parents=True)
            menu.write_text("default A\n")
            request = dict(op="restart", digest="a"*64)
            with patch.object(receiver, "devices", return_value=("A", "B", {"boot": boot})), \
                 patch.object(receiver, "mounted", return_value=nullcontext(boot)), \
                 patch.object(receiver, "idle", return_value=False) as idle, \
                 patch.object(receiver.subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    receiver.command(request, None)
                menu.write_text("default B\n" + entry)
                with self.assertRaisesRegex(ValueError, "Not idle"):
                    receiver.command(request, None)
                run.assert_not_called()
                idle.return_value = True
                self.assertEqual(receiver.command(request, None), {"rebooting": True})
                run.assert_called_once()
