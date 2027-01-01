"""Run with python3 -m unittest discover -s tests."""
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
proton = runpy.run_path(str(Path(sys.path[0]) / "proton"))
choose = proton["local_cpu_topology"]
Session = proton["Session"]
medium = (754, 4380000)
fast = (1024, 4608000)
efficient = (488, 2800000)


class LocalCPUs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.supplies = self.root / "class/power_supply"
        self.supplies.mkdir(parents=True)
        self.cpus = self.root / "devices/system/cpu"
        self.cpus.mkdir(parents=True)
        self.tree = self.root / "firmware/devicetree/base"

    def cluster(self, group, ids, tier):
        handle = (ids[0] + 1).to_bytes(4, "big")
        ctrl = self.tree / f"soc@{group}/performance-controller@{ids[0]}"
        ctrl.mkdir(parents=True)
        (ctrl / "phandle").write_bytes(handle)
        for cpu in ids:
            node = self.cpus / f"cpu{cpu}"
            (node / "of_node").mkdir(parents=True)
            (node / "of_node/performance-domains").write_bytes(handle)
            (node / "cpu_capacity").write_text(str(tier[0]))
            (node / "cpufreq").mkdir()
            (node / "cpufreq/cpuinfo_max_freq").write_text(str(tier[1]))
            (node / "cpufreq/affected_cpus").write_text(" ".join(map(str, ids)))

    def layout(self):
        for start, tier in [(0, medium), (6, medium), (12, fast)]:
            self.cluster(0, range(start, start + 6), tier)

    def select(self, count=18, allowed=None, present=None):
        (self.cpus / "online").write_text(f"0-{count - 1}")
        (self.cpus / "present").write_text(f"0-{(present or count) - 1}")
        with patch("os.cpu_count", return_value=count), patch(
                "os.sched_getaffinity", return_value=set(range(count)) if allowed is None else allowed):
            return choose(self.root)

    def test_laptop(self):
        self.layout()
        (self.supplies / "bat").mkdir()
        (self.supplies / "bat/type").write_text("Battery\n")
        self.assertEqual(self.select(), "10:0,1,2,3,4,5,6,7,8,9")
        (self.supplies / "bat/scope").write_text("Device\n")
        self.assertEqual(self.select(), "12:0,1,2,3,4,5,12,13,14,15,16,17")

    def test_desktop(self):
        self.layout()
        (self.tree / "soc@0").rename(self.tree / "soc")
        self.supplies.rmdir()
        self.assertEqual(self.select(), "12:0,1,2,3,4,5,12,13,14,15,16,17")

    def test_two_socs(self):
        self.layout()
        for start, tier in [(18, medium), (24, medium), (30, fast)]:
            self.cluster(1, range(start, start + 6), tier)
        self.assertEqual(self.select(36), "12:0,1,2,3,4,5,12,13,14,15,16,17")

    def test_cpufreq_controllers(self):
        self.layout()
        bus = self.tree / "soc@0"
        for ctrl in list(bus.glob("performance-controller@*")):
            ctrl.rename(bus / ctrl.name.replace("performance-controller@", "cpufreq@"))
        self.assertEqual(self.select(), "12:0,1,2,3,4,5,12,13,14,15,16,17")

        # A handle must identify a single controller across both naming schemes.
        other = bus / "performance-controller@42"
        other.mkdir()
        (other / "phandle").write_bytes((bus / "cpufreq@0/phandle").read_bytes())
        self.assertEqual(self.select(), "")

    def test_transient_supply(self):
        self.layout()
        (self.supplies / "usb/type").mkdir(parents=True)  # unreadable
        bat = self.supplies / "mouse"
        bat.mkdir()
        (bat / "type").write_text("Battery")
        read = Path.read_text

        def unplug(path):
            if path == bat / "scope":
                (bat / "type").unlink()
            return read(path)

        with patch.object(Path, "read_text", unplug):
            self.assertEqual(self.select(), "12:0,1,2,3,4,5,12,13,14,15,16,17")
        self.assertFalse((bat / "type").exists())

    def test_laptop_needs_two_similar_clusters(self):
        (self.supplies / "bat").mkdir()
        (self.supplies / "bat/type").write_text("Battery")
        self.cluster(0, range(6), medium)
        self.cluster(0, range(6, 12), fast)
        self.assertEqual(self.select(12), "")
        self.cluster(0, range(12, 14), medium)
        self.assertEqual(self.select(14), "")

    def test_small_laptop(self):
        (self.supplies / "bat").mkdir()
        (self.supplies / "bat/type").write_text("Battery")
        for start, tier in [(0, medium), (3, medium), (6, fast)]:
            self.cluster(0, range(start, start + 3), tier)
        self.assertEqual(self.select(9), "")

    def test_offline(self):
        self.layout()
        self.assertEqual(self.select(present=19), "")

    def test_interleaved_groups(self):
        for start, group, tier in [(0, 0, medium), (4, 1, fast), (8, 0, fast), (12, 1, medium)]:
            self.cluster(group, range(start, start + 4), tier)
        self.assertEqual(self.select(16), "8:0,1,2,3,8,9,10,11")

    def test_skip_efficiency_tier(self):
        self.cluster(0, range(6), efficient)
        self.cluster(0, range(6, 10), fast)
        self.assertEqual(self.select(10), "")

    def test_incomplete_or_restricted(self):
        self.layout()
        self.assertEqual(self.select(allowed=set(range(10))), "")
        self.assertEqual(self.select(allowed=set(range(1, 19))), "")
        for path, value in [("cpufreq/affected_cpus", b"0 1"), ("of_node/performance-domains", b"x"),
                            ("cpu_capacity", b"xyz"), ("cpufreq/cpuinfo_max_freq", b"0")]:
            target = self.cpus / "cpu1" / path
            data = target.read_bytes()
            target.write_bytes(value)
            self.assertEqual(self.select(), "")
            target.write_bytes(data)
        (self.cpus / "cpu1/cpu_capacity").unlink()
        self.assertEqual(self.select(), "")

    def launch(self, extra, expected, machine="aarch64", settings=None, verb="run", affinity=None):
        # Exercise settings precedence and inspect the actual child environment.
        runtime = Mock(wine_bin="wine", dist_dir="/runtime")
        config = Mock(user_settings=settings or {})
        env = dict(extra, FEX_APP_CONFIG="/config")
        selection = "8:0,1,2,3,4,5,6,7"
        with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules, user_settings=config), \
                patch.object(sys, "argv", ["proton", verb, "app.exe"]), \
                patch("platform.machine", return_value=machine), patch("shutil.which", return_value=None), \
                patch("os.sched_getaffinity", return_value=affinity or {0, 1}), patch("os.cpu_count", return_value=2), \
                patch.dict(Session.run.__globals__, g_proton=runtime, g_compatdata=Mock(prefix_dir="/prefix"),
                           file_exists=Mock(return_value=True), find_nvidia_wine_dll_dir=Mock(return_value=None),
                           local_cpu_topology=Mock(return_value=selection)) as namespace:
            session = Session()
            namespace["g_session"] = session
            session.init_session(verb != "runinprefix")
            with patch("subprocess.call") as call:
                if verb == "runinprefix":
                    session.run_proc([runtime.wine_bin, "app.exe"])
                elif verb == "run" or verb == "waitforexitandrun":
                    session.run()
                else:
                    self.assertNotIn("WINE_CPU_TOPOLOGY", session.env)
                    namespace["local_cpu_topology"].assert_not_called()
                    return
            self.assertEqual(call.call_args.kwargs["env"].get("WINE_CPU_TOPOLOGY"), expected)
            self.assertEqual(namespace["local_cpu_topology"].call_count, int(expected == selection))

    def test_default_launch(self):
        selection = "8:0,1,2,3,4,5,6,7"
        for verb in ("run", "runinprefix", "waitforexitandrun"):
            self.launch({}, selection, verb=verb)
        self.launch({"PROTON_LOCAL_CPUS": "1"}, selection)
        self.launch({}, None, verb="getcompatpath")
        self.launch({}, None, machine="x86_64")

    def test_opt_out(self):
        for value in ("0", "", "invalid"):
            self.launch({"PROTON_LOCAL_CPUS": value}, None)
        self.launch({}, None, settings={"PROTON_LOCAL_CPUS": "0"})
        self.launch({"PROTON_LOCAL_CPUS": "0"}, None, settings={"PROTON_LOCAL_CPUS": "1"})
        self.launch({"PROTON_LOCAL_CPUS": "1"}, "8:0,1,2,3,4,5,6,7", settings={"PROTON_LOCAL_CPUS": "0"})

    def test_existing_topology(self):
        for env in ({}, {"PROTON_LOCAL_CPUS": "0"}, {"PROTON_LOCAL_CPUS": "1"}):
            self.launch(env, "1:1", affinity={1})
            self.launch(dict(env, SteamGameId="15620"), "8")
            for key in ("PROTON_CPU_TOPOLOGY", "WINE_CPU_TOPOLOGY"):
                self.launch(dict(env, **{key: "4"}), "4")

    def test_settings(self):
        self.launch({}, "6", settings={"WINE_CPU_TOPOLOGY": "6"})
        # A late Proton override blocks automatic selection without changing
        # Proton's existing translation of launch-time overrides.
        self.launch({}, None, settings={"PROTON_CPU_TOPOLOGY": "4"})
