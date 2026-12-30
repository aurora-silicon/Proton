#!/usr/bin/env python3
"""Offline tests for Proton's 32-bit-only DOTNET_EnableWriteXorExecute default."""
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

PROTON_PATH = pathlib.Path(__file__).resolve().parents[1] / "proton"


def load_proton_module():
    loader = importlib.machinery.SourceFileLoader("aurora_proton_script", str(PROTON_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def make_pe(path, machine):
    pe_off = 0x80
    buf = bytearray(pe_off + 8)
    buf[0:2] = b"MZ"
    buf[60:64] = pe_off.to_bytes(4, "little")
    buf[pe_off:pe_off + 4] = b"PE\0\0"
    buf[pe_off + 4:pe_off + 6] = machine.to_bytes(2, "little")
    path.write_bytes(buf)


class DotnetWxDefaultTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_proton_module()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.pe_x86 = self.root / "wpfprobe-x86.exe"
        self.pe_x64 = self.root / "wpfprobe-x64.exe"
        self.pe_arm64 = self.root / "wpfprobe-arm64.exe"
        self.not_pe = self.root / "not-a-pe.bin"
        make_pe(self.pe_x86, 0x014c)
        make_pe(self.pe_x64, 0x8664)
        make_pe(self.pe_arm64, 0xaa64)
        self.not_pe.write_bytes(b"\x7fELFnotape")
        self.prefix = self.root / "pfx"
        (self.prefix / "dosdevices").mkdir(parents=True)
        os.symlink(str(self.root), self.prefix / "dosdevices" / "c:")
        os.symlink("/", self.prefix / "dosdevices" / "z:")

    def tearDown(self):
        self.tmp.cleanup()

    def _run_init_session(self, argv, initial_env, machine="aarch64"):
        dist = self.root / "files"
        (dist / "lib" / "wine").mkdir(parents=True, exist_ok=True)
        (dist / "lib64" / "wine").mkdir(parents=True, exist_ok=True)
        (dist / "share" / "fex-emu").mkdir(parents=True, exist_ok=True)
        (dist / "share" / "media").mkdir(parents=True, exist_ok=True)
        (self.root / "version").write_text("1700000000 Aurora-Proton11-9\n")
        compat = types.SimpleNamespace(
            base_dir=str(self.root) + "/",
            prefix_dir=str(self.prefix) + "/",
            fex_config_file=str(self.root / "fex.json"),
            version_file=str(self.root / "version"),
            path=lambda p: os.path.join(str(self.root), p),
            setup_prefix=lambda: None,
            sync_appcache=lambda: None,
            migrate_files=lambda: None,
            update_prefix_files=lambda: None,
            prefix_lock=mock.MagicMock(),
        )
        proton_obj = types.SimpleNamespace(
            base_dir=str(self.root) + "/",
            dist_dir=str(dist) + "/",
            bin_dir=str(dist / "bin") + "/",
            lib_dir=str(dist / "lib") + "/",
            lib64_dir=str(dist / "lib64") + "/",
            fonts_dir=str(dist / "share" / "fonts") + "/",
            media_dir=str(dist / "share" / "media") + "/",
            wine_bin=str(dist / "bin" / "wine"),
            wineserver_bin=str(dist / "bin" / "wineserver"),
            user_settings_file=str(self.root / "user_settings.py"),
            version_file=str(self.root / "version"),
            host_pe_arch="aarch64-windows" if machine == "aarch64" else "x86_64-windows",
            path=lambda p: os.path.join(str(self.root), p),
        )
        env = dict(initial_env)
        env.setdefault("STEAM_COMPAT_DATA_PATH", str(self.root))
        env.setdefault("STEAM_COMPAT_CLIENT_INSTALL_PATH", str(self.root))
        env.setdefault("STEAM_COMPAT_INSTALL_PATH", str(self.root))
        env.setdefault("SteamAppId", "0")
        env.setdefault("SteamGameId", "0")
        env.setdefault("HOME", str(self.root))

        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(self.mod.platform, "machine", return_value=machine), \
             mock.patch.object(self.mod.sys, "argv", argv), \
             mock.patch.object(self.mod, "g_proton", proton_obj, create=True), \
             mock.patch.object(self.mod, "g_compatdata", compat, create=True):
            sess = self.mod.Session()
            with mock.patch.object(self.mod, "g_session", sess, create=True):
                sess.init_wine()
                sess.init_session(update_prefix_files=False)
            return dict(sess.env)

    def test_pe_machine_detection(self):
        self.assertEqual(self.mod.pe_machine(str(self.pe_x86)), 0x014c)
        self.assertEqual(self.mod.pe_machine(str(self.pe_x64)), 0x8664)
        self.assertEqual(self.mod.pe_machine(str(self.pe_arm64)), 0xaa64)
        self.assertIsNone(self.mod.pe_machine(str(self.not_pe)))
        self.assertIsNone(self.mod.pe_machine(str(self.root / "missing.exe")))

    def test_target_is_i386_pe_unix_and_windows_paths(self):
        pfx = str(self.prefix) + "/"
        self.assertTrue(self.mod.target_is_i386_pe([str(self.pe_x86)], pfx))
        self.assertFalse(self.mod.target_is_i386_pe([str(self.pe_x64)], pfx))
        self.assertFalse(self.mod.target_is_i386_pe([str(self.pe_arm64)], pfx))
        self.assertFalse(self.mod.target_is_i386_pe([str(self.not_pe)], pfx))
        win_c = r"C:\wpfprobe-x86.exe"
        win_z = "Z:" + str(self.pe_x86).replace("/", "\\")
        win_z64 = "Z:" + str(self.pe_x64).replace("/", "\\")
        self.assertTrue(self.mod.target_is_i386_pe([win_c], pfx))
        self.assertTrue(self.mod.target_is_i386_pe([win_z], pfx))
        self.assertFalse(self.mod.target_is_i386_pe([win_z64], pfx))

    def test_init_session_32bit_only_and_overrides(self):
        # 32-bit x86 PE gets default 0 on aarch64 for run/waitforexitandrun/runinprefix
        for verb in ("run", "waitforexitandrun", "runinprefix"):
            env = self._run_init_session(["proton", verb, str(self.pe_x86)], {})
            self.assertEqual(env.get("DOTNET_EnableWriteXorExecute"), "0")
        # 64-bit x64 & ARM64 PEs keep DOTNET_EnableWriteXorExecute unset (W^X enabled)
        for exe in (self.pe_x64, self.pe_arm64, self.not_pe):
            env = self._run_init_session(["proton", "run", str(exe)], {})
            self.assertNotIn("DOTNET_EnableWriteXorExecute", env)
        # Caller overrides (1, 0, empty) are preserved verbatim
        for val in ("1", "0", ""):
            env = self._run_init_session(["proton", "run", str(self.pe_x86)], {"DOTNET_EnableWriteXorExecute": val})
            self.assertEqual(env.get("DOTNET_EnableWriteXorExecute"), val)
        # Non-aarch64 hosts are untouched
        env = self._run_init_session(["proton", "run", str(self.pe_x86)], {}, machine="x86_64")
        self.assertNotIn("DOTNET_EnableWriteXorExecute", env)

    def test_optional_real_wpfprobe_binaries(self):
        x86 = os.environ.get("AURORA_TEST_WPFPROBE_X86")
        x64 = os.environ.get("AURORA_TEST_WPFPROBE_X64")
        if x86 and os.path.isfile(x86):
            self.assertEqual(self.mod.pe_machine(x86), 0x014c)
            env = self._run_init_session(["proton", "run", x86], {})
            self.assertEqual(env.get("DOTNET_EnableWriteXorExecute"), "0")
            env_ov = self._run_init_session(["proton", "run", x86], {"DOTNET_EnableWriteXorExecute": "1"})
            self.assertEqual(env_ov.get("DOTNET_EnableWriteXorExecute"), "1")
        if x64 and os.path.isfile(x64):
            self.assertEqual(self.mod.pe_machine(x64), 0x8664)
            env = self._run_init_session(["proton", "run", x64], {})
            self.assertNotIn("DOTNET_EnableWriteXorExecute", env)


if __name__ == "__main__":
    unittest.main()
