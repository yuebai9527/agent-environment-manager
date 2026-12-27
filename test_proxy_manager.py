"""Run with: python -m unittest -v test_proxy_manager.py.

All edits use temporary copies. Live config and live Xray are never restarted.
"""
import copy
import base64
import ctypes
import importlib.util
import json
import sqlite3
import re
from pathlib import Path
import shutil
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import uuid
from unittest.mock import patch
import urllib.error
import urllib.request

import antigravity_acp
import null_browser

SPEC = importlib.util.spec_from_file_location("proxy_manager", Path(__file__).with_name("proxy-manager.py"))
pm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pm)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="proxy-manager-test-")
        self.root = Path(self.temp.name).resolve()
        (self.root / "xray.exe").touch()
        run_process = pm.run_process

        def run_fixture_process(command, *args, **kwargs):
            if Path(command[0]).name.casefold() == "xray.exe" and list(command[1:3]) == ["run", "-test"]:
                return ""
            return run_process(command, *args, **kwargs)

        process_patch = patch.object(pm, "run_process", side_effect=run_fixture_process)
        process_patch.start()
        self.addCleanup(process_patch.stop)
        for name in ["start-chain-new.bat", "stop-chain-new.bat", "use-proxy-new.ps1", "agent-login-isolation.ps1"]:
            shutil.copyfile(pm.ROOT / name, self.root / name)
        # Fixed synthetic fixture: tests must not depend on the user's current nodes/credentials.
        config = {"log": {"loglevel": "warning"}, "inbounds": [], "outbounds": [], "routing": {"rules": []}}
        for index, host in enumerate(("192.0.2.31", "198.51.100.32", "203.0.113.33"), 1):
            config["outbounds"].append({"tag": f"out-{index}", "protocol": "socks",
                "settings": {"servers": [{"address": host, "port": 1080, "users": [{"user": "fixture-user", "pass": "fixture-password"}]}]},
                "streamSettings": {"sockopt": {"dialerProxy": "v2rayn"}}})
            config["inbounds"].append({"tag": f"in-{index}", "listen": "127.0.0.1", "port": 20000 + index, "protocol": "socks", "settings": {"udp": True}})
            config["routing"]["rules"].append({"type": "field", "inboundTag": [f"in-{index}"], "outboundTag": f"out-{index}"})
        config["outbounds"].append({"tag": "v2rayn", "protocol": "socks", "settings": {"servers": [{"address": "127.0.0.1", "port": 10808}]}})
        for index, base in ((2, 20010), (3, 20012)):
            socks_tag, http_tag = f"in-term-{index}-socks", f"in-term-{index}-http"
            config["inbounds"].extend([
                {"tag": socks_tag, "listen": "127.0.0.1", "port": base, "protocol": "socks", "settings": {"udp": True}},
                {"tag": http_tag, "listen": "127.0.0.1", "port": base + 1, "protocol": "http", "settings": {}}])
            config["routing"]["rules"].append({"type": "field", "inboundTag": [socks_tag, http_tag], "outboundTag": f"out-{index}"})
        (self.root / pm.CONFIG).write_bytes(pm.encode_json(config))
        self.manager = pm.Manager(self.root, profile_base=self.root / pm.PROFILE_DIRECTORY)
        self.initial = (self.root / pm.CONFIG).read_bytes()

    def tearDown(self):
        self.manager.agent_windows.close()
        self.temp.cleanup()

    def mutate(self, action, **payload):
        return self.manager.mutate(action, {"revision": self.manager.revision(), **payload})

    def new_node(self, **extra):
        payload = {"host": "192.0.2.77", "port": 1080, "username": "test-user", "password": "test:password"}
        payload.update(extra)
        return self.mutate("save-node", **payload)

    def test_node_display_migration_merges_results_and_preserves_shared_order(self):
        entry = self.manager.model()["entries"][0]["id"]
        now = time.time_ns() // 1_000_000

        def record(at, location):
            return {"at": at, "configRevision": self.manager.config_fingerprint(),
                    "result": {"SOCKS": {"ok": True, "ip": "192.0.2.1", "latencyMs": 12},
                               "locations": {"192.0.2.1": {"location": location}}}}

        revision = self.manager.revision()
        chrome = self.manager.update_node_display({
            "operation": "import", "order": ["out-2", "out-1", "unknown"],
            "tests": {entry: record(now - 2000, "日本 东京"), "unknown": record(now, "未知")},
        })["display"]
        edge = self.manager.update_node_display({
            "operation": "import", "order": ["out-1", "out-2"],
            "tests": {entry: record(now, "韩国 首尔")},
        })["display"]
        self.assertEqual(edge["order"], ["out-2", "out-1"])
        self.assertEqual(edge["orderVersion"], chrome["orderVersion"])
        self.assertEqual(list(edge["tests"]), [entry])
        self.assertEqual(edge["tests"][entry]["result"]["locations"]["192.0.2.1"]["location"], "韩国 首尔")
        replay = self.manager.update_node_display({
            "operation": "import", "tests": {entry: record(now - 2000, "日本 东京")},
        })["display"]
        self.assertEqual(replay, edge)
        self.assertEqual(self.manager.revision(), revision)
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)

    def test_node_display_rejects_concurrent_sort_and_persists_server_test(self):
        first = self.manager.update_node_display({
            "operation": "order", "orderVersion": 0, "order": ["out-1", "out-3", "out-2"],
        })["display"]
        conflict = self.manager.update_node_display({
            "operation": "order", "orderVersion": 0, "order": ["out-2", "out-3", "out-1"],
        })
        self.assertEqual(conflict, {"conflict": True, "display": first})
        entry = self.manager.model()["entries"][0]["id"]
        test = {"HTTP": {"ok": True, "ip": "198.51.100.2", "latencyMs": 54}}
        with patch.object(self.manager, "test_entry", return_value=test):
            result = self.manager.record_node_test({"id": entry, "revision": self.manager.revision()})
        self.assertEqual(result["display"]["order"], first["order"])
        self.assertEqual(result["display"]["tests"][entry]["result"], test)
        reopened = pm.Manager(self.root, profile_base=self.root / pm.PROFILE_DIRECTORY)
        try:
            self.assertEqual(reopened.node_display(), result["display"])
        finally:
            reopened.agent_windows.close()

    def test_import_ipv4_ipv6_and_colon_password(self):
        self.assertEqual(pm.parse_node_line("192.0.2.1:1080:u:p:more")["password"], "p:more")
        self.assertEqual(pm.parse_node_line("[2001:db8::1]:1080:u:p")["host"], "2001:db8::1")
        for line in ("hello", "192.0.2.1:0:u:p", "bad host:1080:u:p"):
            with self.assertRaises(pm.ManagerError):
                pm.parse_node_line(line)

    def test_first_run_creates_only_an_empty_direct_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manager = pm.Manager(root, profile_base=root / "profiles")
            manager.initialize_config()
            starter = manager.load()
            self.assertEqual(starter["inbounds"], [])
            self.assertEqual(starter["outbounds"], [{"tag": pm.UPSTREAM_TAG, "protocol": "freedom"}])
            self.assertTrue(manager.fresh_config)
            manager.profile_base = root / "new" / "profiles"
            preview = manager.manage_agent_environment({"operation": "preview-create", "agent": "codex",
                                                        "parent": str(manager.profile_base),
                                                        "revision": manager.revision()})
            manager.manage_agent_environment({"operation": "create", "agent": "codex",
                                              "parent": str(manager.profile_base),
                                              "expectedHome": preview["home"], "revision": manager.revision()})
            self.assertTrue((manager.profile_base / ".codex-1" / "config.toml").is_file())
            (root / pm.CONFIG).write_bytes(self.initial)
            manager.initialize_config()
            self.assertEqual((root / pm.CONFIG).read_bytes(), self.initial)

    def test_credentials_are_only_returned_by_explicit_operations(self):
        with patch.object(self.manager, "runtime", return_value={}):
            state = self.manager.state()
        self.assertTrue(all("password" not in node and "username" not in node for node in state["nodes"]))
        self.assertEqual(self.manager.node_credentials({"id": "out-1"}),
                         {"username": "fixture-user", "password": "fixture-password"})
        entry = next(item for item in state["entries"] if item["id"] == "in-term-2-socks")
        self.assertEqual(entry["localEndpoints"], {"socks": True, "http": True})
        self.assertEqual(self.manager.local_endpoint({"id": entry["id"], "protocol": "http"}),
                         {"text": "127.0.0.1:20011::"})

    def test_domain_can_be_imported_saved_and_tested_with_different_exits(self):
        parsed = pm.parse_node_line("Proxy-Codex-Edge.Example.test:1080:demo:pass:part")
        self.assertEqual(parsed, {"host": "proxy-codex-edge.example.test", "port": 1080,
                                  "username": "demo", "password": "pass:part"})
        self.assertEqual(pm.upstream_address("例子.example"), "xn--fsqu00a.example")
        for host in ("https://proxy.example.test", "proxy.example.test:1080", "10.999.1.2",
                     "proxy.example.test&echo", "fe80::1%fake&echo", "-proxy.example.test"):
            with self.assertRaisesRegex(pm.ManagerError, "invalid_host"):
                pm.upstream_address(host)

        self.mutate("save-node", **parsed)
        model = self.manager.model()
        node = next(n for n in model["nodes"] if n["host"] == parsed["host"])
        entry = next(e for e in model["entries"] if e["nodeId"] == node["id"] and e["kind"] == "terminal")
        self.assertEqual(entry["launcherStem"], "startWtByProxy-proxy-codex-edge.example.test")
        self.assertFalse((self.root / f'{entry["launcherStem"]}.bat').exists())
        script = Path(self.generate(entry)["path"])
        self.assertIn(b"-DynamicExit -VerifySocks", script.read_bytes())
        self.assertNotIn(b"-ExpectedExitIp", script.read_bytes())
        with (patch.object(self.manager, "runtime", return_value={"pending": False, "running": True}),
              patch.object(pm, "run_process", side_effect=[
                  "203.0.113.20", "203.0.113.21", "当前 IP：203.0.113.21 来自于：HTTP ISP",
                  "当前 IP：203.0.113.20 来自于：SOCKS ISP"])):
            result = self.manager.test_entry({"id": entry["id"], "revision": self.manager.revision()})
        self.assertEqual(result["SOCKS"], {"ip": "203.0.113.20", "expected": None, "ok": True})
        self.assertEqual(result["HTTP"], {"ip": "203.0.113.21", "expected": None, "ok": True})
        self.assertEqual(result["locations"], {
            "203.0.113.20": {"location": "SOCKS ISP"}, "203.0.113.21": {"location": "HTTP ISP"}})

    def test_lan_address_used_in_copy_and_test_with_shared_exit(self):
        config = self.manager.load()
        for inbound in config["inbounds"]:
            if inbound["tag"].startswith("in-term-2-"):
                inbound["listen"] = "192.168.1.20"
        (self.root / pm.CONFIG).write_bytes(pm.encode_json(config))
        model = self.manager.model()
        entry = next(e for e in model["entries"] if e["id"] == "in-term-2-socks")
        self.assertEqual(entry["localHost"], "192.168.1.20")
        self.assertEqual(entry["localEndpoints"]["socks"], "192.168.1.20:20010::")
        node = self.manager.choose(model["nodes"], entry["nodeId"])
        content, _ = self.manager.agent_launcher(entry, node, "antigravity", "")
        self.assertIn(b'-ProxyHost "192.168.1.20"', content)
        with (patch.object(self.manager, "runtime", return_value={"pending": False, "running": True}),
              patch.object(pm, "run_process", side_effect=[
                  "198.51.100.32\n\n0.123456", "198.51.100.32\n0.258900", "当前 IP：198.51.100.32 来自于：Demo ISP"]) as run):
            result = self.manager.test_entry({"id": entry["id"], "revision": self.manager.revision()})
        self.assertEqual(result["locations"], {"198.51.100.32": {"location": "Demo ISP"}})
        self.assertEqual((result["SOCKS"]["latencyMs"], result["HTTP"]["latencyMs"]), (123, 259))
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(all(r"\n%{time_starttransfer}" in cmd for cmd in commands[:2]))
        self.assertEqual([cmd[3] for cmd in commands], [
            "socks5://192.168.1.20:20010", "http://192.168.1.20:20011", "http://192.168.1.20:20011"])

    def test_local_endpoint_copy_uses_inbound_credentials_and_ports(self):
        config = self.manager.load()
        by_tag = {item["tag"]: item for item in config["inbounds"]}
        by_tag["in-term-2-socks"]["settings"] = {
            "auth": "password", "accounts": [{"user": "local-socks", "pass": "socks:secret"}]}
        by_tag["in-term-2-http"]["settings"] = {
            "users": [{"user": "local-http", "pass": "http-secret"}]}
        by_tag["in-2"]["settings"]["accounts"] = [{"user": "ignored", "pass": "no-auth"}]
        entries = {entry["id"]: entry for entry in self.manager.model(config)["entries"]}
        self.assertEqual(entries["in-term-2-socks"]["localEndpoints"], {
            "socks": "127.0.0.1:20010:local-socks:socks:secret",
            "http": "127.0.0.1:20011:local-http:http-secret"})
        self.assertEqual(entries["in-2"]["localEndpoints"], {"socks": "127.0.0.1:20002::"})
        self.assertEqual(entries["in-term-3-socks"]["localEndpoints"], {
            "socks": "127.0.0.1:20012::", "http": "127.0.0.1:20013::"})

    def test_state_orders_new_nodes_and_entries_first_even_after_edit(self):
        self.new_node()
        self.new_node(host="192.0.2.88")
        self.mutate("save-node", id="out-1", host="192.0.2.99", port=1080)
        with patch.object(self.manager, "runtime", return_value={}):
            state = self.manager.state()
        self.assertEqual([node["host"] for node in state["nodes"][:2]],
                         ["192.0.2.88", "192.0.2.77"])
        self.assertEqual(state["nodes"][-1]["host"], "192.0.2.99")
        newest_id = state["nodes"][0]["id"]
        self.assertEqual([entry["nodeId"] for entry in state["entries"][:2]],
                         [newest_id, newest_id])
        self.assertEqual(state["entries"][-1]["id"], "in-1")

    def test_backups_sort_by_creation_time_and_break_legacy_second_ties(self):
        self.manager.backups.mkdir()
        cases = [
            ("20261129-120000-ffffffff", "2026-11-29T12:00:00", 1),
            ("20261129-120000-00000000", "2026-11-29T12:00:00", 2),
            ("20261129-120000-11111111", "2026-11-29T12:00:00.500000", 3),
        ]
        for backup_id, created, order in cases:
            folder = self.manager.backups / backup_id
            folder.mkdir()
            manifest = folder / "manifest.json"
            manifest.write_bytes(pm.encode_json({"created": created, "label": "save-node", "files": {}}))
            tick = 1_700_000_000_000_000_000 + order * 1_000_000
            os.utime(manifest, ns=(tick, tick))
        self.assertEqual([record["id"] for record in self.manager.backup_list()],
                         [case[0] for case in reversed(cases)])

    def test_terminal_working_directory_preserves_following_arguments(self):
        parse = ctypes.windll.shell32.CommandLineToArgvW
        parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
        parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        directory = "C:\\proxy configs\\chain\\"
        model = self.manager.model()
        for entry in (item for item in model["entries"] if item["kind"] == "terminal"):
            node = self.manager.choose(model["nodes"], entry["nodeId"])
            content, _ = self.manager.agent_launcher(entry, node, "antigravity", "")
            command = next(line for line in content.decode("ascii").splitlines() if line.startswith("wt.exe "))
            count = ctypes.c_int()
            argv = parse(command.replace("%~dp0", directory), ctypes.byref(count))
            self.assertTrue(argv)
            try:
                arguments = [argv[i] for i in range(count.value)]
            finally:
                free(argv)
            self.assertEqual(arguments[2], directory + "..")
            self.assertEqual(arguments[3], "powershell")
            self.assertEqual(arguments[arguments.index("-File") + 1], directory + "..\\use-proxy-new.ps1")

    def test_terminal_script_repair_requires_current_confirmation_and_respects_group_policy(self):
        observed = {
            "account": "TEST\\User",
            "effective": "Restricted",
            "scopes": {"MachinePolicy": "Undefined", "UserPolicy": "Undefined"},
            "marked": ["use-proxy-new.ps1", "other.ps1"],
        }
        with patch.object(pm, "powershell", side_effect=lambda source: json.dumps(observed)) as run:
            preview = self.manager.terminal_script_policy({})
            self.assertTrue(preview["changePolicy"])
            self.assertEqual(preview["unblock"], ["use-proxy-new.ps1"])
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("Set-ExecutionPolicy", run.call_args.args[0])
            self.assertNotIn("Unblock-File", run.call_args.args[0])
            observed["scopes"]["MachinePolicy"] = "Restricted"
            with self.assertRaisesRegex(pm.ManagerError, "terminal_policy_changed"):
                self.manager.terminal_script_policy({"confirm": preview["confirmation"]})
            self.assertEqual(run.call_count, 2)
            self.assertIsNone(self.manager.terminal_script_policy({})["confirmation"])
            observed["scopes"]["MachinePolicy"] = "Undefined"
            self.assertTrue(self.manager.terminal_script_policy({"confirm": preview["confirmation"]})["repaired"])
            self.assertIn("Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned", run.call_args.args[0])
            self.assertIn("Unblock-File -LiteralPath", run.call_args.args[0])
            self.assertNotIn("other.ps1", run.call_args.args[0])

    def test_null_browser_keeps_original_associations_and_checks_both_when_restoring(self):
        browser = null_browser.NullBrowser(self.root / "null browser")
        original = {
            "http": {"id": "BrowserOne.URL", "name": "Browser One"},
            "https": {"id": "BrowserTwo.URL", "name": "Browser Two"},
        }
        selected = {"id": null_browser.PROG_ID, "name": null_browser.APP_NAME}
        associations = copy.deepcopy(original)
        with (patch.object(null_browser, "current_associations", side_effect=lambda: copy.deepcopy(associations)),
              patch.object(null_browser, "write_registration") as register,
              patch.object(null_browser, "open_default_settings") as settings,
              patch.object(null_browser, "registered_app", side_effect=lambda key, _: ("registeredAppMachine", key))):
            prepared = browser.prepare_enable()
            self.assertEqual(prepared["saved"], original)
            self.assertEqual(prepared["active"], [])
            self.assertTrue(prepared["logging"])
            register.assert_called_once()
            settings.assert_called_with(("registeredAppUser", null_browser.APP_NAME))
            self.assertTrue((browser.directory / "handler.pyw").is_file())
            associations["http"] = selected
            handler = browser.directory / "handler.pyw"
            handler.write_text("# Prior installed handler", "utf-8")
            self.assertTrue(browser.status()["logging"])
            self.assertEqual(handler.read_bytes(), (pm.ROOT / "null-browser-handler.pyw").read_bytes())
            self.assertEqual(browser.prepare_enable()["saved"], original)
            associations["https"] = selected
            self.assertEqual(browser.status()["active"], ["http", "https"])
            self.assertFalse(browser.guide_restore()["restored"])
            settings.assert_called_with(("registeredAppMachine", "BrowserOne.URL"))
            associations["http"] = original["http"]
            self.assertFalse(browser.guide_restore()["restored"])
            settings.assert_called_with(("registeredAppMachine", "BrowserTwo.URL"))
            associations["https"] = original["https"]
            count = settings.call_count
            self.assertTrue(browser.guide_restore()["restored"])
            self.assertEqual(settings.call_count, count)

    def test_null_browser_handler_logs_complete_urls_with_an_old_disable_marker(self):
        browser = null_browser.NullBrowser(self.root / "null browser")
        browser.directory.mkdir()
        handler = browser.directory / "handler.pyw"
        shutil.copyfile(pm.ROOT / "null-browser-handler.pyw", handler)
        url = "https://example.test/path?one=a%20b&two=2#end"
        for target in (url, "file:///C:/example", "https://example.test/\ninvalid"):
            subprocess.run([sys.executable, "-I", str(handler), target], check=True, timeout=10)
        before = browser.log.read_text("utf-8").splitlines()
        self.assertEqual(len(before), 1)
        self.assertEqual(before[0].split("\t", 1)[1], url)
        (browser.directory / "logging.disabled").touch()
        second = "https://example.test/second?one=2#end"
        subprocess.run([sys.executable, "-I", str(handler), second], check=True, timeout=10)
        after = browser.log.read_text("utf-8").splitlines()
        self.assertEqual(after[:-1], before)
        self.assertEqual(after[-1].split("\t", 1)[1], second)
        with patch.object(null_browser.os, "startfile") as open_file:
            browser.open_log()
            open_file.assert_called_once_with(str(browser.log))

    def generate(self, entry, agent='codex', base_dir=''):
        parent = Path(base_dir) if base_dir else self.manager.profile_base
        home = str(parent / (agent if isinstance(agent, str) else 'unknown') / uuid.uuid4().hex)
        return self.manager.generate_agent_script({'id': entry['id'], 'agent': agent, 'home': home, 'revision': self.manager.revision()})

    def test_embedded_script_keeps_agent_setup_and_network_checks(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        for agent in ("claude", "codex", "antigravity"):
            with self.subTest(agent=agent):
                args = {"id": entry["id"], "agent": agent, "revision": self.manager.revision()}
                if agent != "antigravity":
                    args["home"] = str(self.manager.profile_base / ("." + agent + "-dev"))
                path = Path(self.manager.generate_agent_script(args)["path"])
                source = path.read_bytes()
                script = pm.embedded_script(source.decode("ascii"))
                self.assertNotIn("wt.exe", script)
                self.assertIn('cd /d "%~dp0.." || exit /b 1', script)
                self.assertIn(source.decode("ascii").split(" powershell ", 1)[1], script)
                self.assertIn("-VerifySocks", script)
                if agent == "claude":
                    self.assertIn('set "BROWSER=', script)
                self.assertEqual(path.read_bytes(), source)
                with self.assertRaises(ValueError):
                    pm.embedded_script(source.decode("ascii") * 2)
        with self.assertRaises(ValueError):
            pm.embedded_script("powershell -File use-proxy-new.ps1")

    def test_terminal_output_split_titles_and_bounded_replay(self):
        from terminal_host import Session, TerminalHost
        host = TerminalHost(self.root)
        session = Session(host, {"alias":"", "file":"test.bat", "agent":"codex"})
        for fragment in ["\x1b", "]2;中文", "项目\x1b", "\\"]:
            session.output(fragment)
        self.assertEqual(session.title, "中文项目")
        with patch("terminal_host.MAX_BUFFER", 56), patch("terminal_host.MAX_CHUNK", 6):
            for i in range(50):
                session.output(str(i % 10))
            first = session.read(0)
            self.assertTrue(first["reset"])
            self.assertTrue(first["more"])
            text = first["text"]
            while first["more"]:
                first = session.read(first["cursor"])
                self.assertFalse(first["reset"])
                text += first["text"]
            self.assertTrue(text.endswith("0123456789" * 5))
            self.assertIsNone(session.read(first["cursor"]))
            self.assertLessEqual(session.length, 56)
        session.output("after")
        self.assertEqual(session.read(first["cursor"])["text"], "after")

    def test_pty_replay_after_eviction_restores_input_modes_at_boundary(self):
        from terminal_host import TerminalHost, Session
        session = Session(TerminalHost(self.root), {"alias":"", "file":"test.bat", "agent":"codex"})
        with patch("terminal_host.MAX_BUFFER", 40), patch("terminal_host.MAX_CHUNK", 16):
            session.output("\x1b[?1049h\x1b[?1003;")
            session.output("1006h\x1b[?2004h")
            session.output("A" * 34)
            block = session.read(0)
            self.assertTrue(block["reset"])
            self.assertEqual(block["modePrefix"], "\x1b[?1049h\x1b[?2004h\x1b[?1006h\x1b[?1003h")
            self.assertEqual(block["text"], "A"*34)
            session.output("\x1b[?1003;1006;2004;1049l")
            self.assertNotIn("modePrefix", session.read(block["cursor"]))
            self.assertIn("\x1b[?1049h", session.read(0)["modePrefix"])
            session.output("B"*30)
            self.assertEqual(session.read(0)["modePrefix"], "")

    def test_terminal_upgrade_keeps_old_sessions_and_isolates_writes(self):
        client = self.manager.terminals
        client.legacy.touch()
        client.endpoint.touch()
        legacy = {"version": 7, "sessions": [{"id":"old"}], "blocks":[{"id":"old","text":"one"}]}
        current = {"version": 8, "sessions": [{"id":"new"}], "blocks":[{"id":"new","text":"two"}]}
        with patch.object(client, "connect", return_value=object()), \
                patch.object(client, "exchange", return_value=legacy) as old, \
                patch.object(client, "current", return_value=current) as new:
            result = client.call({"operation":"poll", "wait":True})
            self.assertEqual(result["version"], "7/8")
            self.assertEqual([item["id"] for item in result["sessions"]], ["old", "new"])
            self.assertEqual({item["text"] for item in result["blocks"]}, {"one","two"})
            self.assertFalse(new.call_args.args[0]["wait"])
            self.assertFalse(old.call_args.args[1]["wait"])
            old.reset_mock()
            new.return_value = {"ok":True}
            client.call({"operation":"input", "id":"new", "data":"abc"})
            old.assert_not_called()
            new.return_value = {"error":"terminal_missing"}
            old.return_value = {"ok":True}
            payload = {"operation":"input", "id":"old", "data":"xyz"}
            self.assertTrue(client.call(payload)["ok"])
            self.assertEqual(old.call_args.args[1], payload)

    def test_windows_runtime_matches_packaged_console(self):
        import sysconfig
        import win_conpty
        if sysconfig.get_platform() == "win-amd64" and win_conpty.AVAILABLE:
            self.assertTrue(win_conpty.PACKAGED, "Missing or mismatched x64 ConPTY runtime")
        with patch.object(Path, "read_bytes", return_value=b"wrong runtime"):
            self.assertIs(win_conpty.console_library(), win_conpty.kernel)

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_restart_guard_does_not_rely_on_tab_title_alone(self):
        from workbench_safety import blockers
        from unittest.mock import Mock
        t = self.manager.agent_windows
        client = Mock()
        client.active.return_value = True
        rid = uuid.uuid4().hex
        item = dict(recordId=rid, id="runtime", title="Agent", agent="codex", closed=False, started=1)
        t.managed[rid] = dict(id=rid,closed=True,hwnd=0,embeddedId="runtime",profile=["codex","test"],
                              embeddedSession=str(uuid.uuid4()))
        client.call.return_value = {"sessions":[item]}
        for phase in ("working","attention","unknown"):
            item["workState"] = phase
            self.assertEqual(blockers(t,client)[0]["phase"],phase)
        item["workState"] = ""
        self.assertTrue(blockers(t,client,{rid}))
        with patch("workbench_safety.terminal_outcome",return_value=None):
            self.assertTrue(blockers(t,client))
        with patch("workbench_safety.terminal_outcome",return_value="done"):
            self.assertEqual(blockers(t,client),[])
            item["recordId"] = "different"
            self.assertTrue(blockers(t,client))
        client.call.side_effect = OSError()
        self.assertTrue(blockers(t,client))
        with patch.object(self.manager,"active_tasks",return_value=[{"label":"test"}]), patch.object(pm,"run_batch") as run:
            with self.assertRaisesRegex(pm.ManagerError,"tasks_running"):
                self.manager.apply({"revision":self.manager.revision()})
            run.assert_not_called()

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_terminal_links_open_local_previews_and_never_run_scripts(self):
        sid = uuid.uuid4().hex
        rows = [{"id": sid, "closed": False}]
        def open_link(path):
            return self.manager.terminal_action({"operation": "open-link", "id": sid, "path": str(path)})
        preview = self.root / "中文 name #1.html"
        preview.touch()
        browser = self.root / "Google/Chrome/Application/chrome.exe"
        browser.parent.mkdir(parents=True)
        browser.touch()
        with patch.object(self.manager.terminals, "call", return_value={"sessions": rows}), \
                patch.dict(os.environ, {"ProgramFiles": str(self.root)}), patch.object(pm.subprocess, "Popen") as launch:
            for path in ["relative.txt", "https://example.org", r"\\server\files\test.jpg",
                         r"C:\Temp\..\file", r"C:\file.txt:stream", r"C:\CON", r"C:\*.bat"]:
                with self.assertRaisesRegex(pm.ManagerError, "terminal_link_invalid"):
                    open_link(path)
            with self.assertRaisesRegex(pm.ManagerError, "terminal_link_missing"):
                open_link(self.root / "missing.png")
            launch.assert_not_called()
            self.assertEqual(open_link(preview.as_posix())["opened"], "preview")
            self.assertEqual(launch.call_args.args[0], [browser, preview.as_uri()])
            self.assertEqual(open_link(self.root)["opened"], "folder")
            self.assertEqual(open_link(self.root / pm.CONFIG)["opened"], "text")
            self.assertEqual(launch.call_args.args[0][0].name, "notepad.exe")
            self.assertEqual(open_link(self.root / "start-chain-new.bat")["opened"], "reveal")
            self.assertEqual(launch.call_args.args[0][0].name, "explorer.exe")
            self.assertEqual(launch.call_args.args[0][1], "/select,")
            rows.clear()
            launch.reset_mock()
            with self.assertRaisesRegex(pm.ManagerError, "terminal_missing"):
                open_link(preview)
            launch.assert_not_called()

    def test_snapshot_and_restore_preserves_profiles_and_excludes_chain(self):
        m = self.manager
        data = m.data_action
        entry = next(e for e in m.model()["entries"] if e["kind"]=="terminal")
        generated = self.generate(entry)
        row = dict(id=uuid.uuid4().hex,profile=["codex",generated["home"]],alias="QA",hwnd=0,
                   file="old",started=1,closed=True)
        m.agent_windows.managed[row["id"]] = row
        m.history.record(row,"sample","sent")
        key = data(dict(operation="snapshot"))["backup"]
        preview = data(dict(operation="preview",backup=key))
        self.assertEqual(preview["messages"],1)
        self.assertEqual(preview["records"],1)
        self.assertEqual(m.backup_list()[0]["id"],key)
        self.assertEqual(preview["profiles"],len(m.read_agent_catalog()["environments"]))
        m.history.record(row,"another","sent")
        before = (m.root / pm.CONFIG).read_bytes()
        with self.assertRaises(pm.ManagerError):
            data(dict(operation="restore",backup=key,revision=m.revision(),hashes={}))
        data(dict(operation="restore",backup=key,revision=m.revision(),hashes=preview["hashes"]))
        with m.history.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],1)
        self.assertTrue(m.agent_windows.managed[row["id"]]["closed"])
        self.assertEqual(before,(m.root / pm.CONFIG).read_bytes())
        self.assertEqual(len(m.backup_list()),2)
        for _ in range(32):
            m.commit({},"save-node")
        self.assertEqual(len(m.backup_list()),34)
        key = m.backup_list()[0]["id"]
        info = data(dict(operation="preview",backup=key))
        self.assertFalse(info["added"] or info["changed"] or info["removed"])

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_embedded_chat_revalidates_agent_before_enter(self):
        from terminal_host import TerminalHost, TerminalClient
        from unittest.mock import Mock
        host = TerminalHost(self.root)
        row = Mock(id="live", record_id="desk", title="Codex", exit=None, bracketed=True,
                   agent="codex", command_pid=10, submitting=False)
        host.sessions[row.id] = row
        spec = {"operation":"chat","recordId":"desk","id":"live","text":"hello"}
        programs = {11:{"Name":"powershell.exe", "ParentProcessId":10},
                    12:{"Name":"codex.exe", "ParentProcessId":11}}
        with patch("wt_delivery.process_index",return_value=programs), \
             patch("wt_delivery.process_stamp",return_value=1), patch("terminal_host.time.sleep") as pause:
            row.bracketed = False
            self.assertEqual(host.submit_chat(spec)["error"],"chat_not_ready")
            row.bracketed = True
            self.assertEqual(host.submit_chat(dict(spec,recordId="other"))["error"],"chat_not_ready")
            row.console.send.assert_not_called()
            self.assertEqual(host.submit_chat(spec)["status"],"sent")
            self.assertEqual(row.console.send.call_count,2)
            self.assertIn(b"[200~hello",row.console.send.call_args_list[0].args[0])
            self.assertIn(b"[13;",row.console.send.call_args.args[0])
            pause.side_effect = lambda _: programs.pop(12)
            self.assertEqual(host.submit_chat(spec)["status"],"uncertain")
            self.assertEqual(row.console.send.call_count,3)
            self.assertFalse(row.submitting)
            self.assertEqual(host.submit_chat(spec)["error"],"chat_not_ready")
        client = TerminalClient(self.root)
        client.older[-1].touch()
        with patch.object(client, "connect", return_value=None) as connect:
            self.assertEqual(client.call(spec)["error"], "chat_legacy_host")
            connect.assert_called_once_with()

    def test_backup_index_skips_credentials(self):
        m = self.manager
        node = m.model()["nodes"][0]
        (self.root / pm.NODE_NOTES).write_text(json.dumps({node["id"]:"searchable remark"}),"utf8")
        key = m.commit({}, "save-node")
        value = m.data_action({"operation":"index","ids":[key]})["index"][key]
        self.assertIn(node["host"], value)
        self.assertIn("searchable remark", value)
        for field in ("username","password"):
            if node[field]:
                self.assertNotIn(node[field], value.split())
        with self.assertRaises(pm.ManagerError):
            m.data_action({"operation":"index","ids":[key]*31})

    def test_chat_embedded_submission_matches_one_agent_event(self):
        m=self.manager
        tracker=m.agent_windows
        key=uuid.uuid4().hex
        row=dict(id=key, file="test", agent="codex", embeddedId="a", closed=True,
                 started=1, hwnd=0, profile=["codex","sample"])
        tracker.managed[key]=row
        token=m.chat_operation("draft",{"window":key})["token"]
        self.assertTrue(token)
        m.history.save_draft(key,"hello")
        payload=dict(window=key,token=token,text="hello")
        with patch.object(m.terminals,"call",return_value={"status":"sent"}) as call:
            row["embeddedId"]="b"
            with self.assertRaisesRegex(pm.ManagerError,"chat_changed"):
                m.chat_operation("send",payload)
            call.assert_not_called()
            row["embeddedId"]="a"
            res=m.chat_operation("send",payload)
            self.assertEqual(call.call_args.args[0]["recordId"],key)
            self.assertEqual(res["status"],"sent")
        m.history.import_terminal(row,"codex",[("event","turn","hello",pm.time.time_ns()//1000000)],{})
        with m.history.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT message FROM terminal_inputs").fetchone()[0],res["id"])
        self.assertFalse(m.history.draft(key)[0])

    def test_migrate_terminal_records_without_bat(self):
        m = self.manager
        entry = next(e for e in m.model()["entries"] if e["kind"] == "terminal")
        tracker = m.agent_windows
        def prepare(agent, mode):
            item = self.generate(entry, agent)
            path = Path(item["path"])
            source = path.read_text("utf8")
            if mode == "custom":
                path.write_text(source + "\necho custom\n", "utf8")
            if mode == "legacy":
                old = source.replace(' -d "%~dp0.." ', f' -d {m.root.parent} ').replace(
                    r"%~dp0..\start-chain-new.bat", str(m.root / "start-chain-new.bat"))
                path.write_text(m.legacy_browser(old), "utf8")
            rid = uuid.uuid4().hex
            row = dict(id=rid, file=path.relative_to(m.root).as_posix(), closed=True, hwnd=0,
                       started=1, profile=[agent,item["home"]], arguments="resume test",
                       alias="测试", emoji="🚀", cwd=str(m.root) if mode != "legacy" else "")
            tracker.managed[rid] = row
            return rid, path, path.read_bytes()
        rid, path, original = prepare("codex", "current")
        old, legacy_path, legacy = prepare("claude", "legacy")
        skip, custom_path, custom = prepare("codex", "custom")
        tracker.save_registry(tracker.managed.values())
        before = tracker.registry.read_bytes()
        self.assertEqual(m.migrate_terminal_records(), 2)
        self.assertEqual(m.migrate_terminal_records(), 0)
        backup, = (m.root / "data").glob("terminal-records-before-direct-*.json")
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual((original,legacy,custom),tuple(p.read_bytes() for p in (path,legacy_path,custom_path)))
        self.assertTrue(tracker.managed[skip]["file"].endswith(".bat"))
        path.unlink()
        legacy_path.unlink()
        row = tracker.managed[rid]
        self.assertEqual((row["alias"],row["emoji"]), ("测试","🚀"))
        session = {"file":path.name}
        tracker.terminal_fields(session,row)
        self.assertEqual(session["file"],row["file"])
        with patch.object(m.terminals,"call",return_value={"id":"demo"}) as dispatch:
            m.terminal_action(dict(operation="start",cols=80,rows=25,id=rid,preview=m.terminal_preview(row)))
            args = dispatch.call_args.args[0]
            self.assertIn("-AgentName codex",args["script"])
            self.assertEqual(args["restore"]["launchArgs"],["resume","test"])
            self.assertEqual(args["restore"]["cwd"],str(m.root))
        saved = tracker.managed[old]
        self.assertEqual(saved["cwd"],str(m.root.parent))
        self.assertIn(r"BROWSER=Z:\Program Files",m.terminal_launcher(saved["file"],saved)[1][2])

    def test_direct_terminal_without_export_and_restore(self):
        m = self.manager
        def env(action, **values):
            return m.manage_agent_environment(dict(operation=action,agent="codex",parent=str(self.root),
                                                   revision=m.revision(),**values))
        home = env("preview-create")["home"]
        environment = env("create",expectedHome=home)["id"]
        entry = next(e for e in m.model()["entries"] if e["kind"] == "terminal")
        target = self.root / "工作 目录" / "子项目"
        spec = dict(operation="start", cols=90, rows=24, entryKey=entry["launchKey"],
                    environmentId=environment, revision=m.revision(), cwd=str(target))
        call = m.terminal_action
        self.assertFalse(call(dict(operation="check-cwd",cwd=str(target)))["exists"])
        self.assertFalse(target.exists())
        for override in [dict(cwd="..\\bad"),dict(cwd="Z:relative"),dict(cwd=str(self.root / "a" / ".." / "bad")),
                         dict(cwd=str(self.root / "xray.exe")), dict(cwd=str(self.root / "NUL")),
                         dict(environmentId="invalid"),dict(entryKey="0"*24),dict(revision="changed"),
                         dict(alias="a"*81),dict(alias="a\nb"),dict(emoji="bad"),dict(iconImage="bad"),
                         dict(emoji="🚀",iconImage=base64.b64encode(bytes(6400)).decode())]:
            with self.assertRaises(pm.ManagerError):
                call(dict(spec, createDirectory=True, **override))
        with self.assertRaises(pm.ManagerError):
            call(spec)
        self.assertFalse(target.exists())
        with patch.object(m.terminals,"call",return_value={"id":"demo"}) as dispatch:
            call(dict(spec,createDirectory=True,alias=" 开发 ",emoji="🚀"))
            args = dispatch.call_args.args[0]
            self.assertEqual((args["alias"],args["emoji"]),("开发","🚀"))
            self.assertTrue(target.is_dir())
            self.assertEqual(args["restore"],{"cwd":str(target)})
            self.assertIn("-AgentName codex", args["script"])
            self.assertIn("-SocksPort "+str(entry["socksPort"]),args["script"])
            self.assertIn("-VerifySocks",args["script"])
            self.assertNotIn(str(target),args["script"])
            with self.assertRaises(pm.ManagerError):
                call(dict(spec,createDirectory=True))
            rid = args["recordId"]
            original = dict(id=rid,file=args["file"],closed=True,hwnd=0,started=1,profile=["codex",home],
                            cwd=str(target),arguments="resume test")
            m.agent_windows.managed[rid] = original
            call(dict(operation="start",cols=80,rows=25,id=rid,preview=m.terminal_preview(original)))
            self.assertEqual(dispatch.call_args.args[0]["restore"]["launchArgs"],["resume","test"])
            self.assertEqual(dispatch.call_args.args[0]["script"],args["script"])
            with patch.object(m,"run_agent_launcher",return_value=True) as native:
                image = base64.b64encode(bytes(6400)).decode()
                self.assertTrue(call(dict(spec,operation="start-wt",alias="QA",iconImage=image))["managed"])
                self.assertEqual(native.call_args.kwargs["cwd"],str(target))
                identity = native.call_args.kwargs["identity"]
                tracker = m.agent_windows
                with patch.object(tracker,"desktop"), patch.object(tracker,"start"):
                    new_id = uuid.uuid4().hex
                    self.assertTrue(tracker.launch(args["file"],new_id,identity=identity))
                    pending = tracker.pending[new_id][0]
                    self.assertEqual((pending["alias"],pending["iconImage"]),("QA",image))
                    tracker.cancel(new_id)
        self.assertFalse(list(m.agent_script_dir.glob("*.bat")))

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_embedded_terminal_validates_requests_and_archived_profile(self):
        call = self.manager.terminal_action
        start = dict(operation="start", cols=80, rows=25)
        with patch.object(self.manager.terminals, "call", return_value={"id": "test"}) as dispatch:
            for bad in [dict(start, file="../startWtByProxy-192.0.2.5-Codex.bat"),
                        dict(start, id="0"*32), dict(start, rows=0), dict(start, cols=True),
                        dict(operation="input", id="0"*32, data=""), dict(operation="close", id="untrusted"),
                        dict(operation="rename", id="0"*32, alias="", emoji="invalid text"),
                        dict(operation="rename", id="0"*32, alias="", iconImage="bad"),
                        dict(operation="rename", id="0"*32, alias="", emoji="🚀",
                             iconImage=base64.b64encode(bytes(6400)).decode()),
                        dict(operation="poll", cursors={str(i):0 for i in range(5)}),
                        dict(operation="run", id="f"*32, data="arbitrary")]:
                with self.assertRaises(pm.ManagerError):
                    call(bad)
            dispatch.assert_not_called()
            entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
            generated = self.generate(entry)
            original = dict(file=Path(generated["path"]).relative_to(self.root).as_posix(),
                            cwd=str(self.root), argumentCwd=str(self.root), alias="项目", emoji="🚀",
                            arguments='resume "example session"', profile=["codex", generated["home"]])
            with patch.object(self.manager.agent_windows, "archived", return_value=original):
                preview = {key: original[key] for key in ("file", "cwd", "arguments")}
                with self.assertRaises(pm.ManagerError):
                    call(dict(start, id="a"*32, preview=dict(preview, arguments="changed")))
                call(dict(start, id="a"*32, preview=preview, file="ignored.bat", script="ignored", alias="ignored"))
                args = dispatch.call_args.args[0]
                self.assertEqual(args["file"], original["file"])
                self.assertEqual(args["alias"], original["alias"])
                self.assertEqual(args["emoji"], "🚀")
                self.assertEqual(args["iconImage"], "")
                self.assertIn("-AgentName codex", args["script"])
                self.assertEqual(args["restore"], {"cwd":str(self.root), "argumentCwd":str(self.root),
                                                   "launchArgs":["resume", "example session"]})
                original.update(emoji="", iconImage=base64.b64encode(bytes(6400)).decode())
                call(dict(start, id="a"*32, preview=preview))
                self.assertEqual(dispatch.call_args.args[0]["iconImage"], original["iconImage"])
                self.assertEqual(dispatch.call_args.args[0]["emoji"], "")
                original["profile"] = ["codex", "C:\\old"]
                with self.assertRaises(pm.ManagerError):
                    call(dict(start, id="a"*32, preview=preview))
                self.assertEqual(dispatch.call_count, 2)

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_terminal_record_follows_runtime_and_keeps_same_script_independent(self):
        windows = self.manager.agent_windows
        profile = ["claude", str(self.root)]
        original = dict(id="1"*32, file="same.bat", started=1, hwnd=0, closed=True, profile=profile,
                        arguments="--resume example", alias="saved", emoji="🚀", cwd=str(self.root))
        windows.managed[original["id"]] = original.copy()
        runtime = dict(id="a"*32, file=original["file"], started=3, title="live", exit=None)
        windows.attach_terminal(runtime, original["id"], profile)
        self.assertEqual(runtime["recordId"], original["id"])
        self.assertIsNone(windows.archived(original["id"]))
        self.assertFalse(windows.forget(original["id"]))
        self.assertFalse(windows.launch(original["file"], original["id"], profile, restoring=True))
        second = dict(runtime, id="b"*32, alias="第二个窗口", emoji="🐛")
        windows.attach_terminal(second, "2"*32, profile)
        self.assertEqual(windows.record("2"*32)["alias"],"第二个窗口")
        self.assertEqual(windows.record("2"*32)["emoji"],"🐛")
        self.assertNotEqual(runtime["recordId"], second["recordId"])
        windows.sync_terminals([])  # late poll from before the launch
        self.assertIsNone(windows.archived(original["id"]))
        windows.sync_terminals([dict(runtime, exit=9, cwd=str(self.root.parent))])
        self.assertIsNone(windows.archived(original["id"]))
        windows.sync_terminals([dict(runtime,exit=9,cwd=str(self.root.parent))], closing=runtime["id"])
        saved = windows.archived(original["id"])
        self.assertEqual(saved["cwd"], str(self.root.parent))
        for key in ("profile","alias","arguments","emoji","started"):
            self.assertEqual(saved[key], original[key])
        self.assertIsNone(windows.archived(second["recordId"]))
        windows.sync_terminals([dict(second,exit=0)])
        self.assertTrue(windows.archived(second["recordId"]))

    def test_failed_terminal_keeps_output_until_dismissed(self):
        from terminal_host import TerminalHost, Session
        host = TerminalHost(self.root)
        session = Session(host, {"alias":"", "file":"test.bat", "agent":"codex"})
        session.output("last screen")
        session.exit, session.exited = 2, time.monotonic() - 86400
        host.sessions[session.id] = session
        host.maintain()
        self.assertEqual(host.sessions[session.id].read(0)["text"], "last screen")

    def test_terminal_history_only_loads_older_pages_on_demand(self):
        from terminal_history import TerminalHistory
        history = TerminalHistory()
        size = (100, 35)
        observed = {"sessions":[{"id":"a"}], "blocks":[{"id":"a", "cursor":11}]}
        history.observe(observed, set())
        page = dict(cursor=10, screen="最新画面", pages=["oldest", "middle"])
        self.assertFalse(history.save("b",page,size)["saved"])
        head = history.save("a",page,size)["before"]
        self.assertFalse(history.recent("a",(80,35)))
        self.assertEqual(history.recent("a",size),
                         dict(screen="最新画面",cursor=10,before=head,clipped=False))
        latest = history.save("a",dict(cursor=11,screen="changed",before=head,pages=["third"]),size)
        self.assertFalse(history.save("a",page,size)["saved"])
        self.assertTrue(history.save("a",dict(page,cursor=11,before=head),size)["resync"])
        pointer = latest["before"]
        for label in ("third", "middle", "oldest"):
            chunk = history.older("a",pointer)
            self.assertEqual(chunk["text"],label)
            pointer = chunk["before"]
        self.assertEqual(pointer,0)
        with patch("terminal_history.MAX_LINES",120):
            self.assertTrue(history.save("a",dict(page,cursor=11,before=latest["before"],pages=["fourth"]),size)["clipped"])
            self.assertTrue(history.older("a",head)["clipped"])
        history.observe({"sessions":[], "blocks":[]}, {"a"})
        self.assertFalse(history.recent("a",size))
        self.assertFalse(history.save("a",page,size)["saved"])

    def test_codex_sticky_fallback_only_uses_matching_thread_and_visible_messages(self):
        sid, runtime = str(uuid.uuid4()), uuid.uuid4().hex
        directory = self.root / "sessions" / "2026" / "12" / "26"
        directory.mkdir(parents=True)
        path = directory / f"rollout-{sid}.jsonl"
        rows = [{"type":"session_meta", "payload":{"id":sid}}]
        def event(turn, kind, text, phase=None):
            item = dict(type=kind, phase=phase, content=[dict(type="text" if kind=="UserMessage" else "Text", text=text)])
            rows.append(dict(type="event_msg",payload=dict(type="item_completed",thread_id=sid,turn_id=turn,item=item)))
        event("a", "UserMessage", "A")
        event("b", "UserMessage", "B")
        rows.append(dict(type="compacted",payload=dict(message="hidden")))
        event("b", "AgentMessage", "commentary", "commentary")
        event("b", "CommandExecution", "private")
        event("b", "AgentMessage", "visible", "final_answer")
        event("c", "UserMessage", "C long question")
        event("d", "UserMessage", "D")
        rows.append(dict(type="event_msg",payload=dict(type="thread_rolled_back",num_turns=1)))
        path.write_text("".join(json.dumps(e)+"\n" for e in rows),encoding="utf8")
        windows = self.manager.agent_windows
        windows.managed["test"] = dict(embeddedId=runtime,profile=["codex",str(self.root)],arguments=f"resume {sid}")
        def lookup(**payload):
            return self.manager.terminal_action(dict(operation="previous-prompt",id=runtime,**payload))
        self.assertEqual(lookup(anchor="C long…"), {"previous":{"key":"b","prompt":"B"}})
        self.assertEqual(lookup(latest=True)["prompt"], "C long question")
        self.assertEqual(lookup(key="b"),dict(key="b",prompt="B",answer="visible",previous=dict(key="a",prompt="A")))
        self.assertFalse(lookup(key="d"))
        def outcome(kind, **fields):
            record = dict(timestamp="2026-12-26T09:00:00Z", type="event_msg",
                          payload=dict(type=kind, turn_id="c", **fields))
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(record)+"\n")
            return lookup(latest=True, statusOnly=True, since=1)
        self.assertEqual(outcome("task_started"), {"outcome":None})
        self.assertEqual(outcome("agent_message", phase="final_answer", message="waiting"), {"outcome":None})
        self.assertEqual(outcome("turn_aborted", reason="interrupted"), {"outcome":"idle"})
        self.assertEqual(outcome("task_complete", last_agent_message="response"), {"outcome":"done"})
        self.assertEqual(outcome("thread_rolled_back", num_turns=1), {"outcome":"idle"})
        windows.state_path(runtime).with_suffix(".reply.json").write_text(
            json.dumps(dict(agent="codex",session=str(uuid.uuid4()))),encoding="utf8")
        self.assertFalse(lookup(anchor="C long…"))
        self.assertFalse(lookup(key="a"))
        self.assertFalse(lookup(latest=True, statusOnly=True, since=1))

    def test_pty_history_only_imports_bound_public_turns_and_respects_deletion(self):
        from wt_sessions import millis, ReplySync
        sid, identifier, runtime = str(uuid.uuid4()), uuid.uuid4().hex, uuid.uuid4().hex
        start = "2026-12-26T01:00:00Z"
        path = self.root / "sessions" / "2026" / "12" / "26" / f"rollout-{sid}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(type="session_meta",payload=dict(id=sid)))+"\n", encoding="utf8")
        def emit(event, turn="a", timestamp=start, **kwargs):
            data = dict(type=event,turn_id=turn,**kwargs)
            with path.open("a",encoding="utf8") as fp:
                fp.write(json.dumps(dict(timestamp=timestamp,type="event_msg",payload=data))+"\n")
        tracker = self.manager.agent_windows
        tracker.managed[identifier] = dict(id=identifier, closed=True, file="demo.bat", alias="PTY", started=1,
                                          arguments="resume "+sid, title="Codex")
        session = dict(id=runtime, file="demo.bat", started=millis(start), title="Codex")
        tracker.attach_terminal(session,identifier,["codex",str(self.root)])
        emit("user_message", "prior", "2026-12-25T01:00:00Z", message="outside PTY")
        emit("task_started")
        emit("item_completed",item=dict(type="UserMessage",content=[dict(type="text",text="Q")]))
        emit("user_message",message="Q")
        emit("item_completed",item=dict(type="AgentMessage",phase="commentary",content="hidden"))
        emit("user_message",message="corrected")
        sync, store = self.manager.reply_sync, self.manager.history
        store.save_draft(identifier, "Q")
        def check():
            sync.sync_once()
            return self.manager.window_messages(dict(operation="search",window=identifier))["items"]
        items = check()
        self.assertEqual([i["body"] for i in items], ["corrected", "Q"])
        self.assertEqual(items[0]["matchState"],"waiting")
        self.assertEqual(store.draft(identifier)[0],"Q")
        self.assertFalse(store.pending())
        emit("task_complete",last_agent_message="Final")
        items = check()
        self.assertEqual([i["reply"]["body"] for i in items],["Final","Final"])
        self.assertEqual(store.search(summary=True)["counts"]["replies"],1)
        self.assertEqual(tracker.message_counts[identifier],2)
        store.change(items[0]["id"])
        store.change(items[1]["id"],True)
        ReplySync(tracker,store).sync_once()
        self.assertEqual(len(check()),1)
        self.assertTrue(check()[0]["favorite"])
        emit("task_started","b")
        emit("user_message","b",message="cancel")
        emit("turn_aborted","b",reason="interrupted")
        self.assertNotIn("reply",check()[0])
        self.assertEqual(len(store.search(agent="codex")["items"]),2)
        tracker.state_path(runtime).with_suffix(".reply.json").write_text(
            json.dumps(dict(agent="codex",session=str(uuid.uuid4()),at=millis(start))),encoding="utf8")
        emit("user_message","c",message="wrong")
        self.assertEqual(len(check()),2)

    def test_codex_blinking_approval_title(self):
        from agent_windows import APPROVAL_TITLE, stable_window_title, window_work
        for title in ("[ ! ] Action Required | codex | demo", "[ . ] Action Required | codex | demo",
                      "Action Required", "[!] Action required: Codex"):
            self.assertEqual(window_work({}, title, 0, 1000)["state"], "attention")
        self.assertEqual(stable_window_title("[ . ] Action Required"), "[ ! ] Action Required")
        self.assertFalse(APPROVAL_TITLE.search("codex | Action Required"))
        self.assertFalse(APPROVAL_TITLE.search("Action Required guide"))

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_failed_resize_keeps_input_pipe_and_previous_grid(self):
        import queue
        import threading
        from win_conpty import PseudoConsole
        console = PseudoConsole.__new__(PseudoConsole)
        console.size = (151, 43)
        console.console = None
        console.console_lock = threading.Lock()
        console.closing = threading.Event()
        console.commands = queue.Queue()
        results = []
        console.resized = lambda old, new, code: results.append((console.size, code))
        console.stop = lambda reason: console.closing.set()
        reader, console.writer = os.pipe()
        try:
            for command in [(74, 43), b"first", (75, 43), b"second", (76, 43), b"third", None]:
                console.send(command)
            with patch("win_conpty.resize_console", side_effect=[OSError(6, "test"), -2147024890, 0]):
                console.write()
            self.assertEqual(os.read(reader, 64), b"firstsecondthird")
            self.assertEqual([size for size, code in results], [(151, 43), (151, 43), (76, 43)])
            self.assertEqual([bool(code) for size, code in results], [True, True, False])
        finally:
            os.close(reader)

    @unittest.skipUnless(pm.CONPTY_AVAILABLE, "ConPTY requires Windows 10 1809 or newer")
    def test_conpty_round_trip_with_new_client_resize_and_exit(self):
        from agent_reply_signal import record_reply
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        path = Path(self.generate(entry)["path"])
        # Never run the production proxy script or load a real user profile.
        (self.root / "use-proxy-new.ps1").write_text("""
$Host.UI.RawUI.WindowTitle = '测试控制台'
if (-not $env:NO_COLOR -and $env:TERM -eq 'xterm-256color' -and $env:WT_SESSION) {
    Write-Host '中文-READY' -ForegroundColor Cyan
}
""", encoding="utf-8-sig")
        path.write_bytes(path.read_bytes().replace(b"-NoProfile ", b"-NoProfile -ExecutionPolicy Bypass "))
        original = path.read_bytes()
        call = self.manager.terminal_action
        with patch.dict(os.environ, {"TERM":"dumb", "NO_COLOR":"1"}):
            row = call(dict(operation="start", file=path.relative_to(self.root).as_posix(), cols=100, rows=24))
        identifier = row["id"]
        record_id = row["recordId"]
        self.assertIsNone(self.manager.agent_windows.archived(record_id))
        reconnect = pm.TerminalClient(self.root)

        def wait_for(condition):
            end = time.monotonic() + 12
            while time.monotonic() < end:
                response = reconnect.call(dict(operation="poll", cursors={identifier:0}))
                text = "".join(block["text"] for block in response["blocks"])
                if condition(response["sessions"][0], text):
                    return response["sessions"][0], text
                time.sleep(.06)
            self.fail("Timed out waiting for the isolated pseudoconsole")

        try:
            _, output = wait_for(lambda r, t: "测试控制台" in r["title"] and "中文-READY" in t)
            self.assertIn("\x1b[", output)
            call(dict(operation="rename", id=identifier, alias="测试一", emoji="🚀"))
            self.assertEqual(self.manager.agent_windows.record(record_id)["emoji"], "🚀")
            wait_for(lambda r, t: r["emoji"] == "🚀" and not r["iconKey"])
            image = base64.b64encode(bytes(6400)).decode()
            result = call(dict(operation="rename", id=identifier, alias="测试一", iconImage=image))
            self.assertEqual(result["iconImage"], image)
            self.assertEqual(result["emoji"], "")
            frame = call(dict(operation="poll", knownIcons=[result["iconKey"]]))["sessions"][0]
            self.assertNotIn("iconImage", frame)
            self.assertEqual(frame["iconKey"], result["iconKey"])
            call(dict(operation="rename", id=identifier, alias="测试一"))
            wait_for(lambda r, t: r.get("iconImage") == image)
            cleared = call(dict(operation="rename", id=identifier, alias="测试一", emoji="", iconImage=""))
            self.assertFalse(cleared["iconKey"] or cleared["emoji"])
            call(dict(operation="input", id=identifier,
                      data="1..30 | ForEach-Object { Write-Host ('输出'+$_); Start-Sleep -Milliseconds 20 }\r"))
            wait_for(lambda r, t: "输出1" in t)
            for cols, rows in [(151, 43), (74, 43), (151, 43), (74, 20), (94, 26)]:
                call(dict(operation="resize", id=identifier, cols=cols, rows=rows))
                time.sleep(.035)
            wait_for(lambda r, t: "输出30" in t and not r["closed"] and not r["resizeError"])
            wait_for(lambda r, t: (r["cols"], r["rows"], r["alias"]) == (94, 26, "测试一"))
            call(dict(operation="input", id=identifier, data="Write-Host ('测试'+'成功')\r"))
            wait_for(lambda r, t: "测试成功" in t)
            record_reply("codex", self.root / f".proxy-manager-window-{identifier}.json", {})
            reply, _ = wait_for(lambda r, t: r["unreadReply"] and r["workState"] == "done")
            call(dict(operation="seen", id=identifier, at=reply["workAt"]))
            wait_for(lambda r, t: not r["unreadReply"])
            call(dict(operation="input", id=identifier, data="exit\r"))
            wait_for(lambda r, t: r["closed"])
            call(dict(operation="poll"))
            archived = self.manager.agent_windows.archived(record_id)
            self.assertEqual(archived["alias"], "测试一")
            log = (self.root / ".proxy-manager-terminal-diagnostics.log").read_text(encoding="utf8")
            self.assertIn("resize id=", log)
            self.assertNotIn("Write-Host", log)
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(list(path.parent.glob(".proxy-manager-embedded-*.bat")))
        finally:
            call(dict(operation="close", id=identifier))
        self.assertEqual(reconnect.call({"operation":"poll"})["sessions"], [])

    def test_each_generation_creates_one_independent_new_script(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        before = (self.root / pm.CONFIG).read_bytes()
        mtime = (self.root / pm.CONFIG).stat().st_mtime_ns
        base_dir = str(self.root / "profiles &!%literal%$`'\u914d\u7f6e")
        first = self.generate(entry, base_dir=base_dir)
        first_bytes = Path(first['path']).read_bytes()
        second = self.generate(entry)
        third = self.generate(entry, 'claude')
        self.assertEqual(first['filename'], 'startWtByProxy-198.51.100.32-Codex-' + Path(first['home']).name + '.bat')
        self.assertNotEqual(first['filename'], second['filename'])
        self.assertEqual(Path(first['path']).read_bytes(), first_bytes)
        for result, agent in ((first, 'codex'), (second, 'codex'), (third, 'claude')):
            content = Path(result['path']).read_text('ascii')
            self.assertEqual(content.count('-AgentName'), 1)
            self.assertIn('-AgentName ' + agent, content)
        encoded = re.search(r'-AgentHomeBase64 (\S+)', first_bytes.decode('ascii'))[1]
        self.assertEqual(base64.b64decode(encoded).decode('utf-8'), first['home'])
        self.assertTrue(Path(first['home']).is_dir())
        self.assertTrue(Path(first['home']).is_relative_to(Path(base_dir)))
        self.assertNotEqual(first['home'], second['home'])
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), before)
        self.assertEqual((self.root / pm.CONFIG).stat().st_mtime_ns, mtime)
        self.assertFalse((self.root / pm.AGENT_CONFIG).exists())

    def test_generation_prepares_fresh_login_configs_before_running_bat(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        for agent in ("claude", "codex", "gemini"):
            generated = self.generate(entry, agent)
            profile = Path(generated['home'])
            self.assertFalse((profile / 'workspace').exists())
            self.assertFalse((profile / 'agent-profile.json').exists())
            content = Path(generated['path']).read_text('ascii')
            self.assertIn('powershell -NoProfile -NoExit', content)
            self.assertIn('-IsolateAgentLogin', content)
            self.assertEqual(Path(generated['path']).parent, self.root / 'startWtByProxyBat')
            self.assertIn('%~dp0..\\use-proxy-new.ps1', content)
            model_entry = next(e for e in self.manager.model()['entries'] if e['id'] == entry['id'])
            self.assertIn(str(Path('startWtByProxyBat') / generated['filename']), model_entry['agentScripts'])
            if agent == 'claude':
                self.assertIn('set "BROWSER=%~dp0..\\no-browser.exe"', content)
                self.assertNotIn('set "NO_BROWSER=', content)
            elif agent == 'gemini':
                self.assertIn('set "BROWSER=www-browser"', content)
                self.assertIn('set "NO_BROWSER=true"', content)
            else:
                self.assertNotIn('set "BROWSER=', content)
            if agent in ('claude', 'gemini'):
                self.assertIn('setlocal', content)
                self.assertIn('wt.exe new-tab --inheritEnvironment -d ', content)
                self.assertLess(content.index('set "BROWSER='), content.index('wt.exe'))
            if agent == 'codex':
                config = tomllib.loads((profile / 'config.toml').read_text('utf-8'))
                self.assertEqual(config['cli_auth_credentials_store'], 'file')
                self.assertEqual(config['forced_login_method'], 'chatgpt')
                self.assertFalse((profile / 'auth.json').exists())
            elif agent == 'claude':
                self.assertEqual(json.loads((profile / 'settings.json').read_text('utf-8'))['forceLoginMethod'], 'claudeai')
                self.assertFalse((profile / '.credentials.json').exists())
            else:
                settings = json.loads((profile / '.gemini' / 'settings.json').read_text('utf-8'))
                self.assertEqual(settings['security']['auth']['enforcedType'], 'oauth-personal')
                self.assertIn('GEMINI_API_KEY', settings['advanced']['excludedEnvVars'])
                self.assertTrue((profile / '.env').exists())

    def test_antigravity_launcher_uses_selected_ports_without_creating_a_profile(self):
        entry = next(item for item in self.manager.model()["entries"] if item["kind"] == "terminal")
        payload = {"id": entry["id"], "agent": "antigravity", "revision": self.manager.revision()}
        result = self.manager.generate_agent_script(payload)
        path = Path(result["path"])
        content = path.read_bytes()
        self.assertEqual(path.name, entry["launcherStem"] + "-Antigravity.bat")
        self.assertIn(f'-SocksPort {entry["socksPort"]} -HttpPort {entry["httpPort"]}'.encode(), content)
        self.assertIn(b'-AgentName antigravity', content)
        self.assertNotIn(b'-AgentHomeBase64', content)
        self.assertNotIn(b'-IsolateAgentLogin', content)
        self.assertIsNone(result["variable"])
        self.assertFalse(self.manager.profile_base.exists())
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        model = next(item for item in self.manager.model()["entries"] if item["id"] == entry["id"])
        self.assertIn(str(path.relative_to(self.root)), model["agentScripts"])
        with self.assertRaisesRegex(pm.ManagerError, "antigravity_script_exists"):
            self.manager.generate_agent_script({**payload, "revision": result["revision"]})
        self.assertEqual(path.read_bytes(), content)

    def test_acp_launchers_bind_distinct_profiles_for_login_and_stdio(self):
        entry = next(item for item in self.manager.model()["entries"] if item["kind"] == "terminal")
        outputs = []
        for suffix in ("A", "B"):
            profile = self.manager.profile_base / ("agy-" + suffix)
            output = self.manager.generate_agent_script({
                "id": entry["id"], "agent": "antigravity-acp", "home": str(profile),
                "revision": self.manager.revision(),
            })
            outputs.append(output)
            data = profile / antigravity_acp.APP_DATA_DIR
            self.assertEqual(Path(output["configDir"]), data)
            self.assertEqual(json.loads((data / "settings.json").read_text("utf-8"))["auth"]["type"],
                             "oauth-personal")
            self.assertFalse((data / antigravity_acp.TOKEN_FILE).exists())
            self.assertTrue(output["filename"].endswith("-Antigravity-ACP-" + suffix + ".bat"))
            content = Path(output["path"]).read_text("ascii")
            self.assertIn('-AgentName antigravity-acp', content)
            self.assertIn('goto acp_stdio', content)
            self.assertNotIn("-IsolateAgentLogin", content)
            self.assertEqual(base64.b64decode(output["client"]["args"][-3]).decode(), str(profile))
            self.assertEqual(output["client"]["args"][-2:], [str(entry["socksPort"]), str(entry["httpPort"])])

        profile = Path(outputs[0]["home"])
        token = Path(outputs[0]["configDir"]) / antigravity_acp.TOKEN_FILE
        def run(command, **kwargs):
            if command[-1] == "--version":
                return subprocess.CompletedProcess(command, 0, stdout=b"1.5.25")
            if command[-1] == "--login":
                token.touch()
            return subprocess.CompletedProcess(command, 0)
        with (patch.object(antigravity_acp, "find_agy", return_value=self.root / "agy.exe"),
              patch.object(antigravity_acp.socket, "create_connection"),
              patch.object(antigravity_acp.subprocess, "run", side_effect=run) as child,
              patch.dict(os.environ, {"AGY_ADC_AUTH": "true", "GOOGLE_API_KEY": "fixture"})):
            ports = (entry["socksPort"], entry["httpPort"])
            antigravity_acp.launch(profile, *ports, login=True)
            antigravity_acp.launch(profile, *ports)
            with self.assertRaisesRegex(RuntimeError, "agy-acp-login"):
                antigravity_acp.launch(Path(outputs[1]["home"]), *ports)
            calls = [call for call in child.call_args_list if call.args[0][1] == "acp"]
            self.assertEqual([call.args[0][-1] for call in calls], ["--login", "--stdio"])
            for call in calls:
                self.assertEqual(call.args[0][2:6], ["--gemini-dir", str(profile), "--app-data-dir", antigravity_acp.APP_DATA_DIR])
                self.assertEqual(call.kwargs["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
                self.assertNotIn("AGY_ADC_AUTH", call.kwargs["env"])
                self.assertNotIn("GOOGLE_API_KEY", call.kwargs["env"])
                self.assertNotIn("stdout", call.kwargs)

    def test_default_suggestions_use_the_portable_profile_base(self):
        manager = pm.Manager(self.root)
        with patch.object(manager, 'runtime', return_value={}):
            state = manager.state()
        self.assertEqual(state['profileBase'], str(pm.DEFAULT_PROFILE_BASE))
        entry = next(e for e in state['entries'] if e['kind'] == 'terminal')
        for agent in pm.PROFILE_PREFIXES:
            suggested = entry['suggestedHomes'][agent]
            self.assertEqual(Path(suggested).parent, pm.DEFAULT_PROFILE_BASE)
            self.assertTrue(Path(suggested).name.startswith(pm.PROFILE_PREFIXES[agent] + '-'))

    def test_numbered_suggestions_skip_existing_directories(self):
        with patch.object(self.manager, 'runtime', return_value={}):
            state = self.manager.state()
            entry = next(e for e in state['entries'] if e['kind'] == 'terminal')
            for agent, prefix in pm.PROFILE_PREFIXES.items():
                first = Path(entry['suggestedHomes'][agent])
                self.assertEqual(first, self.manager.profile_base / (prefix + '-1'))
                first.mkdir(parents=True)
            next_state = self.manager.state()
        entry = next(e for e in next_state['entries'] if e['kind'] == 'terminal')
        for agent, prefix in pm.PROFILE_PREFIXES.items():
            self.assertEqual(Path(entry['suggestedHomes'][agent]), self.manager.profile_base / (prefix + '-2'))

    def test_directory_is_required_used_exactly_and_existing_login_is_preserved(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        for value in ('', None):
            with self.assertRaisesRegex(pm.ManagerError, 'invalid_agent_home'):
                self.manager.generate_agent_script({'id': entry['id'], 'agent': 'codex', 'home': value, 'revision': self.manager.revision()})
        home = self.root / 'chosen-exactly'
        payload = {'id': entry['id'], 'agent': 'codex', 'home': str(home), 'revision': self.manager.revision()}
        result = self.manager.generate_agent_script(payload)
        self.assertEqual(result['home'], str(home))
        self.assertTrue((home / 'config.toml').is_file())
        auth = home / 'auth.json'
        auth.write_bytes(b'{"fixture":"existing-login"}')
        payload['revision'] = self.manager.revision()
        with self.assertRaisesRegex(pm.ManagerError, 'profile_exists'):
            self.manager.generate_agent_script(payload)
        self.assertEqual(auth.read_bytes(), b'{"fixture":"existing-login"}')

    def test_isolated_agent_commands_clear_inherited_auth_and_keep_system_home(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        fake_bin = self.root / 'fake-bin'
        fake_bin.mkdir()
        for agent, variable in [('claude', 'CLAUDE_CONFIG_DIR'), ('codex', 'CODEX_HOME'), ('gemini', 'GEMINI_CLI_HOME')]:
            generated = self.generate(entry, agent)
            profile = generated['home']
            fake = fake_bin / (agent + '.ps1')
            foreign_name = {'claude': 'ANTHROPIC_API_KEY', 'codex': 'CODEX_ACCESS_TOKEN', 'gemini': 'GEMINI_API_KEY'}[agent]
            fake.write_text("[pscustomobject]@{arguments=@($args);profile=$env:" + variable + ";cwd=(Get-Location).Path;" +
                "foreign=@($env:" + foreign_name + ");" +
                "encrypted=$env:GEMINI_FORCE_ENCRYPTED_FILE_STORAGE} | ConvertTo-Json -Depth 4 -Compress", encoding='utf-8-sig')
            encoded = base64.b64encode(profile.encode('utf-8')).decode('ascii')
            helper = str(self.root / 'agent-login-isolation.ps1').replace("'", "''")
            source = (f". '{helper}';"
                f"$profilePath=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'));"
                f"$env:PATH='{fake_bin};'+$env:PATH;"
                + f"Set-Location -LiteralPath '{profile if agent == 'gemini' else self.root}';"
                "$originalHome=$env:HOME;$originalProfile=$env:USERPROFILE;"
                f"Initialize-AgentLoginIsolation -Name {agent} -ProfilePath $profilePath;"
                "$foreignVar=switch('" + agent + "'){'claude'{'ANTHROPIC_API_KEY'}'codex'{'CODEX_ACCESS_TOKEN'}'gemini'{'GEMINI_API_KEY'}};"
                "[Environment]::SetEnvironmentVariable($foreignVar,'foreign-account-token','Process');"
                f"{agent} --version;"
                "if($env:HOME -ne $originalHome -or $env:USERPROFILE -ne $originalProfile){throw 'System HOME changed'}")
            output = pm.powershell(source)
            self.assertEqual(len(output.splitlines()), 1, 'Isolation setup should not print extra status lines')
            result = json.loads(output.splitlines()[-1])
            self.assertEqual(result['profile'], profile)
            self.assertEqual(result['cwd'], str(Path(profile) if agent == 'gemini' else self.root))
            self.assertNotIn('foreign-account-token', result['foreign'])
            if agent == 'codex':
                self.assertIn('cli_auth_credentials_store="file"', result['arguments'])
                self.assertIn('forced_login_method="chatgpt"', result['arguments'])
            elif agent == 'claude':
                self.assertIn('--setting-sources', result['arguments'])
                self.assertIn('user', result['arguments'])
            else:
                self.assertEqual(result['encrypted'], 'false')

    def test_gemini_project_auth_override_is_refused_without_editing_project(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        generated = self.generate(entry, 'gemini')
        project = self.root / 'foreign-project'
        project.mkdir()
        env_file = project / '.env'
        env_file.write_text('GEMINI_API_KEY=foreign-project-token\n', encoding='utf-8')
        encoded = base64.b64encode(generated['home'].encode('utf-8')).decode('ascii')
        helper = str(self.root / 'agent-login-isolation.ps1').replace("'", "''")
        source = (f". '{helper}';"
            f"$p=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'));"
            "Initialize-AgentLoginIsolation -Name gemini -ProfilePath $p;"
            f"Set-Location -LiteralPath '{project}';gemini;"
            "if($global:LASTEXITCODE -ne 1){throw 'Project credential override not blocked'}")
        output = pm.powershell(source)
        self.assertIn('Project environment can override isolated login', output)
        self.assertEqual(env_file.read_text('utf-8'), 'GEMINI_API_KEY=foreign-project-token\n')

    def test_windows_antigravity_environment_displays_and_opens_the_cli_directory(self):
        windows_home = self.root / "sample-windows-user"
        directory = windows_home / ".gemini" / "antigravity-cli"
        directory.mkdir(parents=True)
        with (patch.object(Path, "home", return_value=windows_home),
              patch.object(pm.os, "startfile") as open_folder):
            environment = next(row for row in self.manager.agent_environments_view(self.manager.model())
                               if row["agent"] == "antigravity")
            self.assertEqual(Path(environment["directory"]), directory)
            self.assertTrue(environment["directoryExists"])
            self.assertEqual(environment["home"], "")
            self.manager.manage_agent_environment({"operation": "open", "id": environment["id"],
                                                   "revision": self.manager.revision()})
            open_folder.assert_called_once_with(str(directory))
            self.manager.manage_agent_environment({"operation": "rename", "id": environment["id"], "name": "Team agy",
                                                   "revision": self.manager.revision()})
            renamed = next(row for row in self.manager.agent_environments_view(self.manager.model())
                           if row["id"] == environment["id"])
            self.assertEqual(renamed["name"], "Team agy")
            self.assertEqual(Path(renamed["directory"]), directory)

    def test_agent_environment_generates_for_multiple_entries_with_one_home(self):
        def operation(action, **payload):
            return self.manager.manage_agent_environment({"revision": self.manager.revision(),
                                                          "operation": action, **payload})

        parent = self.root / "chosen-parent"
        parent.mkdir()
        choice = operation("preview-create", agent="codex", parent=str(parent))
        profile = parent / ".codex-1"
        self.assertEqual(Path(choice["home"]), profile)
        environment = operation("create", agent="codex", parent=str(parent), expectedHome=choice["home"])["id"]
        operation("rename", id=environment, name="Team")
        credentials = profile / "auth.json"
        credentials.write_text('{"fixture": true}', encoding="utf-8")
        ids = ["in-term-2-socks", "in-term-3-socks"]
        preview = operation("preview", id=environment, entryIds=ids)["files"]
        self.assertEqual(len(preview), 2)
        self.assertFalse(self.manager.agent_script_dir.exists())
        generated = operation("generate", id=environment, entryIds=ids)["files"]
        self.assertEqual([file["filename"] for file in generated], [file["filename"] for file in preview])
        for item in generated:
            script = (self.root / item["file"]).read_text("ascii")
            encoded = re.search(r"-AgentHomeBase64 (\S+)", script)[1]
            self.assertEqual(base64.b64decode(encoded).decode("utf-8"), str(profile))
        second = operation("generate", id=environment, entryIds=ids[:1])["files"][0]
        self.assertTrue(second["filename"].endswith("-Codex-1-2.bat"))
        self.assertEqual(credentials.read_text("utf-8"), '{"fixture": true}')
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        with patch.object(pm, "atomic_write", side_effect=OSError("fixture write error")):
            with self.assertRaises(OSError):
                operation("generate", id=environment, entryIds=ids)
        self.assertEqual(len(list(self.manager.agent_script_dir.glob("*.bat"))), 3)

        self.mutate("save-entry", id=ids[0], nodeId="out-2", socksPort=20011, httpPort=20010)
        catalog = self.manager.agent_environments_view(self.manager.model())
        item = next(row for row in catalog if row["id"] == environment)
        self.assertEqual(sorted(script["status"] for script in item["scripts"]), ["changed", "changed", "ready"])
        operation("remove", id=environment)
        catalog = self.manager.agent_environments_view(self.manager.model())
        self.assertFalse(any(row["id"] == environment for row in catalog))
        self.assertTrue(credentials.is_file())
        self.assertTrue(all((self.root / item["file"]).is_file() for item in generated))
        found = operation("inspect", source="directory", path=str(profile))
        operation("register", source="directory", path=str(profile),
                  expectedAgent=found["agent"], expectedHome=found["home"])
        catalog = self.manager.agent_environments_view(self.manager.model())
        item = next(row for row in catalog if row["id"] == environment)
        self.assertEqual(item["name"], profile.name)
        self.assertEqual(len(item["scripts"]), 3)

    def test_environment_notes_persist_for_discovered_and_registered_environments(self):
        def operation(action, **payload):
            return self.manager.manage_agent_environment({"revision": self.manager.revision(),
                                                          "operation": action, **payload})

        system = self.manager.agent_environment("antigravity", "", "")
        result = operation("save-note", id=system["id"], note="  Shared Windows account  ")
        self.assertEqual(result["note"], "Shared Windows account")
        self.assertTrue(result["changed"])
        catalog = self.root / pm.AGENT_ENVIRONMENTS
        mtime = catalog.stat().st_mtime_ns
        self.assertFalse(operation("save-note", id=system["id"], note=result["note"])["changed"])
        self.assertEqual(catalog.stat().st_mtime_ns, mtime)
        with self.assertRaisesRegex(pm.ManagerError, "invalid_note"):
            operation("save-note", id=system["id"], note="x" * 501)
        with self.assertRaisesRegex(pm.ManagerError, "not_found"):
            operation("save-note", id="missing", note="Fixture note")
        home = operation("preview-create", agent="codex", parent=str(self.manager.profile_base))["home"]
        identifier = operation("create", agent="codex", parent=str(self.manager.profile_base), expectedHome=home)["id"]
        config = Path(home) / "config.toml"
        original = config.read_bytes()
        operation("save-note", id=identifier, note="QA\nTeam")
        operation("rename", id=identifier, name="Codex Team")
        expected = {system["id"]: "Shared Windows account", identifier: "QA\nTeam"}
        rows = self.manager.agent_environments_view(self.manager.model())
        self.assertEqual({row["id"]: row["note"] for row in rows}, expected)
        self.assertTrue(operation("save-note", id=identifier, note="   ")["changed"])
        self.assertNotIn("note", self.manager.read_agent_catalog()["environments"][identifier])
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)

    def test_environment_registration_validates_vendor_and_imports_only_home_from_bat(self):
        def operation(action, **payload):
            return self.manager.manage_agent_environment({"revision": self.manager.revision(),
                                                          "operation": action, **payload})

        arbitrary = self.root / "unrelated"
        arbitrary.mkdir()
        (arbitrary / "settings.json").write_text('{"color": "blue"}', encoding="utf-8")
        with self.assertRaisesRegex(pm.ManagerError, "unknown_environment_directory"):
            operation("inspect", source="directory", path=str(arbitrary), agent="claude")
        with self.assertRaisesRegex(pm.ManagerError, "unknown_environment_directory"):
            operation("register", source="directory", path=str(arbitrary),
                      expectedAgent="claude", expectedHome=str(arbitrary))

        fixtures = self.root / "registration-fixtures"
        for agent, child in [("claude", ""), ("gemini", ".gemini"), ("antigravity-acp", pm.ACP_DATA_DIR)]:
            profile = fixtures / agent
            self.manager.prepare_agent_profile(agent, profile)
            found = operation("inspect", source="directory", path=str(profile / child))
            self.assertEqual((found["agent"], Path(found["home"])), (agent, profile))
        with self.assertRaisesRegex(pm.ManagerError, "environment_directory_changed"):
            operation("register", source="directory", path=str(fixtures / "gemini"),
                      expectedAgent="codex", expectedHome=str(fixtures / "gemini"))

        profile = fixtures / "custom-codex"
        self.manager.prepare_agent_profile("codex", profile)
        encoded = base64.b64encode(str(profile).encode("utf-8")).decode("ascii")
        bat = fixtures / "import-example.bat"
        bat.write_text(f'powershell -File "use-proxy-new.ps1" -AgentName codex -AgentHomeBase64 {encoded} -ExpectedExitIp invalid -SocksPort invalid',
                       encoding="ascii")
        found = operation("inspect", source="bat", path=str(bat))
        self.assertEqual(found["agent"], "codex")
        result = operation("register", source="bat", path=str(bat),
                           expectedAgent=found["agent"], expectedHome=found["home"])
        stored = self.manager.read_agent_catalog()
        self.assertEqual(stored["environments"][result["id"]]["home"], str(profile))
        self.assertEqual(stored["scripts"], {})
        self.assertTrue(bat.exists())
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)

    def test_detects_legacy_agent_launchers_without_reading_credentials(self):
        profile = self.root / pm.PROFILE_DIRECTORY / "gemini-before"
        result = self.manager.generate_agent_script({"revision": self.manager.revision(),
            "id": "in-term-2-socks", "agent": "gemini", "home": str(profile)})
        (self.root / pm.AGENT_ENVIRONMENTS).unlink()
        catalog = self.manager.agent_environments_view(self.manager.model())
        legacy = next(row for row in catalog if row["agent"] == "gemini")
        self.assertEqual(legacy["home"], str(profile))
        self.assertEqual(legacy["scripts"][0]["entryId"], "in-term-2-socks")
        self.assertEqual(legacy["scripts"][0]["status"], "ready")
        self.manager.manage_agent_environment({"revision": self.manager.revision(), "operation": "scan"})
        self.assertIn(result["filename"], (self.root / pm.AGENT_ENVIRONMENTS).read_text("utf-8"))

    def test_generated_scripts_survive_node_changes_deletion_and_restore(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        first = self.generate(entry)
        original = Path(first['path']).read_bytes()
        node = self.manager.choose(self.manager.model()['nodes'], entry['nodeId'])
        saved = self.mutate('save-node', **{**node, 'host': '192.0.2.88'})
        self.assertEqual(Path(first['path']).read_bytes(), original)
        newer = self.generate(entry)
        newer_bytes = Path(newer['path']).read_bytes()
        self.manager.restore({'revision': self.manager.revision(), 'backup': saved['backup']})
        self.assertEqual(Path(newer['path']).read_bytes(), newer_bytes)
        self.mutate('delete-entry', id=entry['id'])
        self.assertEqual(Path(first['path']).read_bytes(), original)
        self.assertEqual(Path(newer['path']).read_bytes(), newer_bytes)

    def test_agent_names_match_directories_and_collision_creates_nothing(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        for agent, directory, label in (
                ('claude', '.claude-work', 'Claude-work'),
                ('codex', '.codex-1', 'Codex-1'),
                ('gemini', 'gemini-personal', 'Gemini-personal'),
                ('claude', 'custom name.v2', 'Claude-custom name.v2')):
            home = self.manager.profile_base / directory
            expected = entry['launcherStem'] + '-' + label + '.bat'
            self.assertEqual(pm.agent_script_name(entry['launcherStem'], agent, str(home)), expected)
            self.manager.agent_script_dir.mkdir(exist_ok=True)
            collision = self.manager.agent_script_dir / expected
            collision.write_bytes(b'original')
            with self.assertRaisesRegex(pm.ManagerError, 'agent_script_exists'):
                self.manager.generate_agent_script({'id': entry['id'], 'agent': agent,
                    'home': str(home), 'revision': self.manager.revision()})
            self.assertFalse(home.exists())
            self.assertEqual(collision.read_bytes(), b'original')
            self.assertTrue(pm.is_agent_export(expected))
            collision.unlink()
            generated = self.manager.generate_agent_script({'id': entry['id'], 'agent': agent,
                'home': str(home), 'revision': self.manager.revision()})
            self.assertEqual(generated['filename'], expected)

    def test_generation_never_overwrites_existing_or_legacy_scripts(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        collision = self.root / (entry['launcherStem'] + '-Codex.bat')
        collision.write_bytes(b'@echo off\r\necho custom\r\n')
        legacy = {entry['id']: {'codex': r'D:\old-profile'}}
        (self.root / pm.AGENT_CONFIG).write_bytes(pm.encode_json(legacy))
        result = self.generate(entry)
        self.assertNotEqual(result['filename'], collision.name)
        self.assertEqual(collision.read_bytes(), b'@echo off\r\necho custom\r\n')
        self.assertEqual(json.loads((self.root / pm.AGENT_CONFIG).read_text('utf-8')), legacy)
        self.assertNotIn(collision.name, next(e["agentScripts"] for e in self.manager.model()["entries"]
                                             if e["id"] == entry["id"]))

    def test_generation_rejects_invalid_paths_agents_and_nonterminal_entries(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        for value in ('relative', r'C:relative', r'%USERPROFILE%\profile', 'D:\\bad"path', 'D:\\bad\npath', r'D:\bad*path'):
            with self.assertRaisesRegex(pm.ManagerError, 'invalid_agent_home'):
                self.manager.generate_agent_script({'id': entry['id'], 'agent': 'codex', 'home': value, 'revision': self.manager.revision()})
        for agent in ('unknown', None, []):
            with self.assertRaisesRegex(pm.ManagerError, 'invalid_agent_home'):
                self.generate(entry, agent=agent)
        ordinary = next(e for e in self.manager.model()['entries'] if e['kind'] == 'socks')
        with self.assertRaisesRegex(pm.ManagerError, 'invalid_agent_home'):
            self.generate(ordinary)
        with self.assertRaisesRegex(pm.ManagerError, 'invalid_request'):
            self.mutate('save-entry', **{**entry, 'agentHomes': {'codex': r'D:\profile'}})
        self.assertFalse(any(self.manager.agent_script_dir.glob('*-Codex*.bat')))

    def test_new_terminal_can_generate_one_agent_script(self):
        node = self.manager.model()['nodes'][0]
        self.mutate('save-entry', nodeId=node['id'], kind='terminal')
        entry = next(e for e in self.manager.model()['entries'] if e['nodeId'] == node['id'] and e['kind'] == 'terminal')
        result = self.generate(entry, 'gemini')
        self.assertEqual(result['filename'], 'startWtByProxy-192.0.2.31-Gemini-' + Path(result['home']).name + '.bat')
        self.assertFalse(any(self.manager.agent_script_dir.glob('*-Claude*.bat')))
        self.assertFalse(any(self.manager.agent_script_dir.glob('*-Codex*.bat')))

    def test_failed_generation_removes_only_its_incomplete_file(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        original = self.generate(entry)
        old_bytes = Path(original['path']).read_bytes()
        with patch.object(pm.os, 'fsync', side_effect=OSError('simulated disk error')):
            with self.assertRaises(OSError):
                self.generate(entry)
        self.assertEqual([p.name for p in self.manager.agent_script_dir.glob('*-Codex*.bat')], [original['filename']])
        self.assertEqual(Path(original['path']).read_bytes(), old_bytes)

    def test_failed_bat_write_removes_its_new_profile_without_touching_previous_login(self):
        entry = next(e for e in self.manager.model()['entries'] if e['kind'] == 'terminal')
        original = self.generate(entry)
        profiles_before = set((self.root / pm.PROFILE_DIRECTORY).rglob('config.toml'))
        original_prepare = self.manager.prepare_agent_profile
        original_fsync = pm.os.fsync
        prepared = False

        def prepare(*args):
            nonlocal prepared
            files = original_prepare(*args)
            prepared = True
            return files

        def fail_bat_sync(descriptor):
            if prepared:
                raise OSError('simulated BAT write error')
            return original_fsync(descriptor)

        with patch.object(self.manager, 'prepare_agent_profile', side_effect=prepare), patch.object(pm.os, 'fsync', side_effect=fail_bat_sync):
            with self.assertRaises(OSError):
                self.generate(entry)
        self.assertEqual(set((self.root / pm.PROFILE_DIRECTORY).rglob('config.toml')), profiles_before)
        self.assertEqual([p.name for p in self.manager.agent_script_dir.glob('*-Codex*.bat')], [original['filename']])

    def test_powershell_agent_environment_uses_official_variables(self):
        helper = str(self.root / "use-proxy-new.ps1").replace("'", "''")
        for agent in ("claude", "codex", "gemini"):
            variable = pm.AGENTS[agent][1]
            profile = str(self.root / (agent + " 配置 空格 &!%literal%$`'"))
            encoded = base64.b64encode(profile.encode("utf-8")).decode("ascii")
            source = ("$tokens=$null;$errors=$null;"
                f"$ast=[System.Management.Automation.Language.Parser]::ParseFile('{helper}',[ref]$tokens,[ref]$errors);"
                "if($errors.Count){throw 'PowerShell syntax error'};"
                "$f=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Set-AgentHomeEnvironment'},$true);"
                ". ([scriptblock]::Create($f.Extent.Text));"
                "function Write-Host {param($Object,$ForegroundColor) if($ForegroundColor -ne 'Cyan'){throw 'Agent message is not cyan'}; [Console]::WriteLine($Object)};"
                "$originalHome=$env:HOME;$originalProfile=$env:USERPROFILE;"
                f"Set-AgentHomeEnvironment -Name {agent} -EncodedPath {encoded};"
                "if($env:HOME -ne $originalHome -or $env:USERPROFILE -ne $originalProfile){throw 'System HOME changed'};"
                f"[Environment]::GetEnvironmentVariable('{variable}','Process')")
            output = pm.powershell(source)
            self.assertEqual(output.splitlines()[-1], profile)
            self.assertIn(variable + "=" + profile, output)
            self.assertNotIn('Login isolation:', output)
            self.assertNotIn('Workspace:', output)
            self.assertIn({"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}[agent], output)
            self.assertTrue(Path(profile).is_dir())

    def test_proxy_launcher_restores_color_only_in_interactive_windows_terminal(self):
        probe = self.root / "terminal-color-probe.ps1"
        probe.write_text(
            "& (Join-Path $PSScriptRoot 'use-proxy-new.ps1') -ProxyHost 127.0.0.1 -SocksPort 1 -HttpPort 1 "
            "-ExpectedExitIp 'invalid-test-ip' -StartScript ''\n"
            "@{noColor=$env:NO_COLOR; term=$env:TERM; colorTerm=$env:COLORTERM; "
            "redirected=[Console]::IsOutputRedirected} | ConvertTo-Json -Compress | "
            "Set-Content -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'terminal-color.json')\n",
            encoding="utf-8-sig",
        )
        env = dict(os.environ, WT_SESSION=str(uuid.uuid4()), NO_COLOR="1", TERM="dumb")
        env.pop("COLORTERM", None)
        env.pop("PROXY_DESK_AGENT_WINDOW", None)
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(probe)]
        result = self.root / "terminal-color.json"
        startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
        subprocess.run(command, env=env, timeout=10, check=True, startupinfo=startup,
                       creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.assertEqual(json.loads(result.read_text("utf-8-sig")),
                         {"noColor": None, "term": "xterm-256color", "colorTerm": "truecolor", "redirected": False})
        result.unlink()
        subprocess.run(command, env=env, timeout=10, check=True, capture_output=True, creationflags=pm.NO_WINDOW)
        self.assertEqual(json.loads(result.read_text("utf-8-sig")),
                         {"noColor": "1", "term": "dumb", "colorTerm": None, "redirected": True})

    def test_existing_import_and_preserve_extra_fields(self):
        model = self.manager.model()
        self.assertEqual(len(model["nodes"]), 3)
        self.assertEqual(len(model["entries"]), 5)
        config = self.manager.load()
        config["custom-key"] = {"preserved": True}
        config["outbounds"][0]["settings"]["servers"][0]["custom"] = "kept"
        (self.root / pm.CONFIG).write_bytes(pm.encode_json(config))
        node = self.manager.model()["nodes"][0]
        self.mutate("save-node", **{**node, "port": 1082})
        result = self.manager.load()
        self.assertTrue(result["custom-key"]["preserved"])
        self.assertEqual(result["outbounds"][0]["settings"]["servers"][0]["custom"], "kept")

    def test_only_explicit_agent_generation_writes_a_launcher(self):
        before = self.manager.revision()
        created = self.new_node()
        self.assertNotEqual(before, self.manager.revision())
        model = self.manager.model()
        node = next(n for n in model["nodes"] if n["host"] == "192.0.2.77")
        entries = [e for e in model["entries"] if e["nodeId"] == node["id"]]
        self.assertEqual(len(entries), 2)
        terminal = next(e for e in entries if e["kind"] == "terminal")
        self.assertEqual(list(self.root.glob("startWtByProxy-*.bat")), [])
        self.mutate("save-node", **{**node, "host": "192.0.2.88"})
        config = self.manager.load()
        first_port = self.manager.allocate_port(config, 24000)
        # Reserve first port in our model to allocate a distinct second port.
        config["inbounds"].append({"port": first_port})
        second_port = self.manager.allocate_port(config, 24000)
        self.mutate("save-entry", id=terminal["id"], nodeId=node["id"], socksPort=first_port, httpPort=second_port)
        self.assertEqual(list(self.root.glob("startWtByProxy-*.bat")), [])
        script = Path(self.generate(terminal)["path"])
        self.assertIn(b'-ExpectedExitIp 192.0.2.88', script.read_bytes())
        self.assertNotIn(b"test:password", script.read_bytes())
        self.assertIn(f"-SocksPort {first_port}".encode(), script.read_bytes())
        self.assertIn(f"-HttpPort {second_port}".encode(), script.read_bytes())
        self.mutate("delete-entry", id=terminal["id"])
        self.assertTrue(script.is_file())
        self.assertTrue(any(n["id"] == node["id"] for n in self.manager.model()["nodes"]))
        self.mutate("delete-node", id=node["id"])
        self.assertFalse(any(n["id"] == node["id"] for n in self.manager.model()["nodes"]))
        self.manager.restore({"revision": self.manager.revision(), "backup": created["backup"]})
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        self.assertTrue(script.is_file())
        self.assertEqual(list(self.root.glob("startWtByProxy-*.bat")), [])

    def test_shared_socks_node_and_note_only_update(self):
        created = self.new_node(shareSocks=True, note="Profile A\nUsed for testing")
        model = self.manager.model()
        node = next(n for n in model["nodes"] if n["host"] == "192.0.2.77")
        entries = [e for e in model["entries"] if e["nodeId"] == node["id"]]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["kind"], "terminal")
        self.assertEqual(entry["localEndpoints"]["socks"], f'127.0.0.1:{entry["socksPort"]}::')
        self.assertEqual(list(self.root.glob("startWtByProxy-*.bat")), [])
        self.assertEqual(node["note"], "Profile A\nUsed for testing")
        with self.assertRaisesRegex(pm.ManagerError, "duplicate_node"):
            self.new_node(port=9080)

        config_bytes = (self.root / pm.CONFIG).read_bytes()
        with patch.object(self.manager, "validate") as validate:
            changed = self.mutate("save-note", id=node["id"], note="Renamed profile")
            unchanged = self.mutate("save-note", id=node["id"], note="Renamed profile")
            validate.assert_not_called()
        self.assertEqual(unchanged, {"backup": None, "revision": changed["revision"], "noteOnly": True,
                                     "note": {"id": node["id"], "text": "Renamed profile"}, "backupRecord": None})
        self.assertTrue(changed["noteOnly"])
        self.assertEqual(changed["backupRecord"], self.manager.backup_list()[0])
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), config_bytes)
        self.manager.restore({"revision": self.manager.revision(), "backup": changed["backup"]})
        self.assertEqual(self.manager.node_notes()[node["id"]], node["note"])
        self.manager.restore({"revision": self.manager.revision(), "backup": created["backup"]})
        self.assertFalse((self.root / pm.NODE_NOTES).exists())

    def test_terminal_reuses_existing_socks_without_reassigning_old_port(self):
        with self.assertRaisesRegex(pm.ManagerError, "invalid_socks_reuse"):
            self.mutate("save-entry", nodeId="out-2", kind="terminal", reuseSocksId="in-1")
        self.mutate("save-entry", id="in-term-2-socks", nodeId="out-2",
                    httpPort=20011, reuseSocksId="in-2")
        entries = {entry["id"]: entry for entry in self.manager.model()["entries"]}
        self.assertEqual((entries["in-2"]["kind"], entries["in-2"]["socksPort"], entries["in-2"]["httpPort"]),
                         ("terminal", 20002, 20011))
        self.assertEqual((entries["in-term-2-socks"]["kind"], entries["in-term-2-socks"]["socksPort"]),
                         ("socks", 20010))
        script = Path(self.generate(entries["in-2"])["path"])
        self.assertIn(b"-SocksPort 20002 -HttpPort 20011", script.read_bytes())

        self.mutate("save-entry", nodeId="out-1", kind="terminal", reuseSocksId="in-1")
        promoted = next(entry for entry in self.manager.model()["entries"] if entry["id"] == "in-1")
        self.assertEqual((promoted["kind"], promoted["socksPort"]), ("terminal", 20001))
        self.assertIn("-SocksPort 20001", Path(self.generate(promoted)["path"]).read_text("ascii"))
        self.assertEqual(list(self.root.glob("startWtByProxy-*.bat")), [])

    def test_two_terminal_entries_on_same_ip_have_unique_scripts(self):
        node = self.manager.model()["nodes"][1]
        self.mutate("save-entry", nodeId=node["id"], kind="terminal")
        entries = [e for e in self.manager.model()["entries"] if e["nodeId"] == node["id"] and e["kind"] == "terminal"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(len({e["launcherStem"] for e in entries}), 2)
        self.assertEqual(list(self.root.glob("startWtByProxy-*.bat")), [])

    def test_stale_revision_duplicate_busy_port_and_existing_legacy_bat(self):
        original = self.manager.revision()
        with self.assertRaisesRegex(pm.ManagerError, "stale_config"):
            self.manager.mutate("save-node", {"revision": "stale"})
        with self.assertRaisesRegex(pm.ManagerError, "duplicate_port"):
            self.new_node(socksPort=20001)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaisesRegex(pm.ManagerError, "port_busy"):
                self.new_node(socksPort=listener.getsockname()[1])
        self.assertEqual(original, self.manager.revision())
        conflict = self.root / "startWtByProxy-192.0.2.77.bat"
        conflict.write_bytes(b"@echo off\r\necho custom\r\n")
        saved = self.new_node()
        self.assertEqual(conflict.read_bytes(), b"@echo off\r\necho custom\r\n")
        self.manager.restore({"revision": self.manager.revision(), "backup": saved["backup"]})
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        self.assertEqual(conflict.read_bytes(), b"@echo off\r\necho custom\r\n")

    def test_configuration_restore_ignores_legacy_launchers_in_old_snapshots(self):
        name = "startWtByProxy-192.0.2.77.bat"
        backup = self.manager.commit({name: b"@echo off\r\n"}, "save-node")
        directory, manifest = self.manager.backup_manifest(backup)
        (directory / name).write_bytes((self.root / name).read_bytes())
        manifest["files"][name] = True
        (directory / "manifest.json").write_bytes(pm.encode_json(manifest))
        (self.root / name).unlink()
        self.manager.restore({"revision": self.manager.revision(), "backup": backup})
        self.assertFalse((self.root / name).exists())

    def test_validation_failure_does_not_write(self):
        with patch.object(self.manager, "validate", side_effect=pm.ManagerError("validation_failed")):
            with self.assertRaises(pm.ManagerError):
                self.new_node()
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        self.assertFalse(self.manager.backup_list())

    def test_transaction_write_failure_rolls_back_every_file(self):
        original_write = pm.atomic_write
        failed = False

        def fail_once(path, data):
            nonlocal failed
            if Path(path) == self.root / pm.CONFIG and not failed:
                failed = True
                raise OSError("simulated disk error")
            return original_write(path, data)

        with patch.object(pm, "atomic_write", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.new_node()
        self.assertTrue(failed)
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        self.assertFalse((self.root / "startWtByProxy-192.0.2.77.bat").exists())
        self.assertFalse((self.root / pm.JOURNAL).exists())

    def test_crash_journal_is_recovered_on_startup(self):
        backup = self.manager.commit({pm.CONFIG: self.initial}, "save-node")
        (self.root / pm.CONFIG).write_bytes(b"invalid")
        (self.root / pm.JOURNAL).write_bytes(pm.encode_json({"backup": backup}))
        recovered = pm.Manager(self.root)
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)
        self.assertEqual(len(recovered.model()["nodes"]), 3)
        self.assertFalse((self.root / pm.JOURNAL).exists())

    def test_upstream_detects_local_socks_listeners_and_uses_the_parent_client(self):
        snapshot = {
            "processes": [{"pid": 10}],
            "programs": [
                {"ProcessId": pid, "ParentProcessId": parent, "Name": name, "ExecutablePath": name}
                for pid, parent, name in ((10, 0, "xray.exe"), (11, 12, "xray.exe"), (12, 0, "v2rayN.exe"),
                                          (13, 14, "verge-mihomo.exe"), (14, 0, "clash-verge.exe"),
                                          (15, 0, "sing-box.exe"), (16, 0, "unrelated.exe"))
            ],
            "listeners": [
                {"OwningProcess": pid, "LocalAddress": address, "LocalPort": port}
                for pid, address, port in ((10, "127.0.0.1", 20001), (11, "127.0.0.1", 10808),
                                            (13, "0.0.0.0", 7897), (15, "::", 9090),
                                            (15, "::1", 1080), (16, "127.0.0.1", 1070))
            ],
        }
        with (patch.object(self.manager, "network_snapshot", return_value=snapshot),
              patch.object(self.manager, "accepts_socks5", side_effect=lambda endpoint: endpoint[1] != 9090) as probe,
              patch.object(pm, "executable_icon", side_effect=lambda path: path)):
            detected = self.manager.manage_upstream({"operation": "detect"})["candidates"]
        self.assertEqual(detected, [
            {"name": "Clash Verge Rev", "host": "127.0.0.1", "port": 7897, "icon": "clash-verge.exe"},
            {"name": "sing-box", "host": "::1", "port": 1080, "icon": "sing-box.exe"},
            {"name": "v2rayN", "host": "127.0.0.1", "port": 10808, "icon": "v2rayN.exe"},
        ])
        self.assertEqual({call.args[0][1] for call in probe.call_args_list}, {10808, 7897, 9090, 1080})

    def test_upstream_location_ip_and_latency_come_from_the_same_response(self):
        listener = {"OwningProcess": 1, "LocalAddress": "127.0.0.1", "LocalPort": 10808}
        with (patch.object(self.manager, "network_snapshot", return_value={"listeners": [listener]}),
              patch.object(pm, "run_process", return_value="当前 IP：192.0.2.13 来自于：韩国 首尔  kt.com\r\n\n0.123") as curl):
            result = self.manager.test_upstream("127.0.0.1", 10808)
        self.assertEqual(result, {"ip": "192.0.2.13", "location": "韩国 首尔  kt.com", "latencyMs": 123})
        curl.assert_called_once()
        self.assertEqual(curl.call_args.args[0][-1], "https://myip.ipip.net")

    def test_upstream_opens_the_detected_gui_and_its_folder(self):
        app = self.root / "v2rayN.exe"
        core = self.root / "xray.exe"
        app.touch()
        core.touch()
        snapshot = {
            "listeners": [{"OwningProcess": 12, "LocalAddress": "127.0.0.1", "LocalPort": 10808}],
            "programs": [
                {"ProcessId": 12, "ParentProcessId": 13, "Name": core.name, "ExecutablePath": str(core)},
                {"ProcessId": 13, "ParentProcessId": 0, "Name": app.name, "ExecutablePath": str(app)},
            ],
        }
        with (patch.object(self.manager, "network_snapshot", return_value=snapshot),
              patch.object(pm.os, "startfile") as open_path):
            selected = self.manager.runtime()["upstream"]
            self.assertEqual(selected["applicationPath"], str(app))
            self.assertTrue(selected["canOpenApp"])
            for operation in ("open-app", "open-app-folder"):
                self.manager.manage_upstream({"operation": operation, "applicationPath": str(app)})
            with self.assertRaisesRegex(pm.ManagerError, "upstream_app_unavailable"):
                self.manager.manage_upstream({"operation": "open-app", "applicationPath": str(core)})
            self.assertEqual(open_path.call_count, 2)
            self.assertEqual(open_path.call_args_list[0].args, (str(app),))
            self.assertEqual(open_path.call_args_list[0].kwargs, {"cwd": str(app.parent)})
            open_path.assert_called_with(str(app.parent))

    def test_v2ray_node_probe_keeps_the_normal_routing_result_and_has_its_own_status(self):
        snapshot = {
            "listeners": [{"OwningProcess": 12, "LocalAddress": "127.0.0.1", "LocalPort": 10808}],
            "programs": [{"ProcessId": 12, "ParentProcessId": 13, "Name": "xray.exe"},
                         {"ProcessId": 13, "ParentProcessId": 0, "Name": "v2rayN.exe"}],
        }
        normal = {"ip": "192.0.2.1", "latencyMs": 100}
        tunneled = {"ip": "192.0.2.2", "latencyMs": 200}
        revision = self.manager.revision()
        with (patch.object(self.manager, "network_snapshot", return_value=snapshot),
              patch.object(self.manager, "probe_socks_exit", side_effect=lambda _: dict(normal)),
              patch.object(self.manager, "probe_v2ray_node", return_value=tunneled) as node_probe):
            payload = {"operation": "test", "host": "127.0.0.1", "port": 10808}
            result = self.manager.manage_upstream(payload)
            self.assertEqual(result, {**normal, "v2rayNode": tunneled, "app": "v2rayN",
                                      "host": payload["host"], "port": payload["port"], "at": result["at"]})
            self.assertGreater(result["at"], 0)
            node_probe.assert_called_once_with(snapshot, 12, 10808)
            self.assertEqual(self.manager.test_upstream("127.0.0.1", 10808)["v2rayNode"], tunneled)
            node_probe.side_effect = pm.ManagerError("v2ray_node_start_failed")
            failed = self.manager.manage_upstream(payload)
            self.assertEqual(failed["ip"], normal["ip"])
            self.assertEqual(failed["v2rayNode"], {"error": {"code": "v2ray_node_start_failed"}})
        restarted = pm.Manager(self.root, profile_base=self.root / pm.PROFILE_DIRECTORY)
        with patch.object(restarted, "runtime", return_value={}):
            self.assertEqual(restarted.state()["upstreamLastTest"], failed)
        self.assertEqual(restarted.revision(), revision)

    def test_upstream_history_keeps_each_address_and_records_connection_errors(self):
        with patch.object(self.manager, "test_upstream", return_value={"ip": "192.0.2.20"}):
            good = self.manager.record_upstream_test("127.0.0.1", 10808)
        with patch.object(self.manager, "test_upstream", side_effect=pm.ManagerError("upstream_probe_failed")):
            failed = self.manager.record_upstream_test("::1", 7897)
        history = self.manager.upstream_test_records()
        self.assertEqual(history["127.0.0.1:10808"]["record"], good)
        self.assertEqual(history["[::1]:7897"]["record"], failed)
        self.assertEqual(failed["error"]["code"], "upstream_probe_failed")

    def test_upstream_and_core_save_is_verified_and_restorable(self):
        initial = self.manager.load()
        original_core = self.manager.core
        alternative = self.root / "independent core" / "xray.exe"
        alternative.parent.mkdir()
        alternative.touch()
        payload = {"operation": "save", "revision": self.manager.revision(), "host": "::1",
                   "port": 7897, "core": str(alternative)}
        with patch.object(self.manager, "test_upstream", side_effect=pm.ManagerError("upstream_probe_failed")):
            with self.assertRaisesRegex(pm.ManagerError, "upstream_probe_failed"):
                self.manager.manage_upstream(payload)
        self.assertEqual(self.manager.load(), initial)
        self.assertFalse((self.root / pm.CORE_PATH_FILE).exists())
        with (patch.object(self.manager, "test_upstream", return_value={"ip": "192.0.2.20"}) as probe,
              patch.object(self.manager, "validate") as validate):
            result = self.manager.manage_upstream(payload)
            probe.assert_called_once_with("::1", 7897)
            self.assertEqual(validate.call_args.args[1], alternative)
        after = self.manager.load()
        self.assertEqual(self.manager.core, alternative)
        self.assertEqual(self.manager.upstream_server(after), {"address": "::1", "port": 7897})
        self.assertEqual(initial["inbounds"], after["inbounds"])
        self.assertEqual(initial["routing"], after["routing"])
        self.assertEqual([item for item in initial["outbounds"] if item["tag"] != pm.UPSTREAM_TAG],
                         [item for item in after["outbounds"] if item["tag"] != pm.UPSTREAM_TAG])
        self.manager.restore({"revision": result["revision"], "backup": result["backup"]})
        self.assertEqual(self.manager.load(), initial)
        self.assertEqual(self.manager.core, original_core)

    def test_apply_uses_only_local_start_stop_and_reports_failure(self):
        ready = {"running": True, "error": None, "ready": True, "ports": [20001]}
        with patch.object(self.manager, "runtime", return_value=ready), patch.object(pm, "run_batch", return_value="ready") as run:
            result = self.manager.apply({"revision": self.manager.revision()})
            self.assertTrue(result["status"]["ready"])
            self.assertEqual([call.args[0].name for call in run.call_args_list], ["stop-chain-new.bat", "start-chain-new.bat"])
            self.assertEqual(run.call_args_list[-1].kwargs["core"], self.manager.core)
        with patch.object(self.manager, "runtime", return_value=ready), patch.object(pm, "run_batch", side_effect=pm.ManagerError("process_failed", "failed to start")):
            with self.assertRaisesRegex(pm.ManagerError, "apply_failed"):
                self.manager.apply({"revision": self.manager.revision()})

    def test_batch_returns_while_background_process_inherits_output(self):
        helper = self.root / "spawn_background.py"
        helper.write_text(
            "import subprocess,sys\n"
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(3)'],close_fds=False)\n"
            "print(p.pid,flush=True)\n", encoding="utf-8")
        batch = self.root / "background-test.bat"
        batch.write_bytes(f'@echo off\r\n"{sys.executable}" "{helper}"\r\n'.encode("utf-8"))
        child_pid = None
        try:
            # A PIPE implementation blocks on the inherited handle and fails this timeout.
            child_pid = int(pm.run_batch(batch, timeout=2))
        finally:
            if child_pid:
                os.kill(child_pid, signal.SIGTERM)

    def test_open_folder_only_opens_known_existing_directories(self):
        self.manager.profile_base.mkdir(parents=True, exist_ok=True)
        with patch.object(pm.os, 'startfile') as launch:
            for key, path in (('profiles', self.manager.profile_base), ('workbench', self.root)):
                self.manager.open_folder({'folder': key})
                launch.assert_called_with(str(path.resolve()))
            for value in ('..', 'C:\\Windows', None, []):
                with self.assertRaises(pm.ManagerError):
                    self.manager.open_folder({'folder': value})
            self.assertEqual(launch.call_count, 2)
            self.manager.profile_base.rmdir()
            with self.assertRaises(pm.ManagerError) as error:
                self.manager.open_folder({'folder': 'profiles'})
            self.assertEqual(error.exception.code, 'folder_missing')
            self.assertEqual(launch.call_count, 2)

    def test_script_actions_use_selected_apps_and_only_open_managed_bats(self):
        entry = self.manager.choose(self.manager.model()["entries"], "in-term-2-socks")
        generated = self.generate(entry)
        script = Path(generated["path"])
        reference = script.relative_to(self.root).as_posix()
        initial = script.read_bytes()
        default = self.manager.manage_agent_script({"operation": "apps"})["defaults"]["editor"]
        self.assertEqual(Path(default).name.lower(), "notepad.exe")
        with patch.object(pm.subprocess, "Popen") as launch:
            self.manager.manage_agent_script({"operation": "edit", "file": reference})
            launch.assert_called_once_with([default, str(script)], cwd=script.parent)
        tools = self.root / "Custom Apps"
        tools.mkdir()
        terminal, editor = (tools / filename for filename in ("wt.exe", "text editor.exe"))
        terminal.touch()
        editor.touch()
        revision = self.manager.revision()
        saved = self.manager.manage_agent_script({"operation": "save-apps", "terminal": str(terminal), "editor": str(editor)})
        self.assertEqual(saved["values"], {"terminal": str(terminal), "editor": str(editor)})
        self.assertEqual(self.manager.revision(), revision)
        unmanaged = script.with_name("startWtByProxy-unmanaged-Codex.bat")
        unmanaged.write_text("@echo off", "ascii")
        with (patch.object(pm.subprocess, "Popen") as launch,
              patch.object(pm.os, "startfile") as folder,
              patch.object(self.manager.agent_windows, "launch") as register):
            self.manager.manage_agent_script({"operation": "run", "file": reference})
            command = launch.call_args
            self.assertIn('"%PROXY_DESK_AGENT_SCRIPT%"', command.args[0])
            environment = command.kwargs["env"]
            identifier = environment["PROXY_DESK_AGENT_WINDOW"]
            self.assertEqual(Path(environment["PROXY_DESK_AGENT_SCRIPT"]),
                             script.with_name(f".proxy-manager-launch-{identifier}.bat"))
            register.assert_called_once_with(reference, identifier, ["codex", generated["home"]],
                                             restoring=False, state_token=identifier)
            self.assertEqual(command.kwargs["env"]["PATH"].split(os.pathsep)[0], str(tools))
            self.manager.manage_agent_script({"operation": "edit", "file": str(script.relative_to(self.root))})
            launch.assert_called_with([str(editor), str(script)], cwd=script.parent)
            self.manager.manage_agent_script({"operation": "folder", "file": reference})
            folder.assert_called_once_with(str(script.parent))
            for file in (str(script), f"../{reference}", f"startWtByProxyBat/../{script.name}", unmanaged.name,
                         unmanaged.relative_to(self.root).as_posix(), "start-chain-new.bat", reference + ":hidden"):
                with self.assertRaises(pm.ManagerError):
                    self.manager.manage_agent_script({"operation": "run", "file": file})
            self.assertEqual(launch.call_count, 2)
        self.assertEqual(script.read_bytes(), initial)
        with self.assertRaisesRegex(pm.ManagerError, "script_terminal_invalid"):
            self.manager.manage_agent_script({"operation": "save-apps", "terminal": str(editor), "editor": ""})
        self.assertEqual(self.manager.agent_script_apps(), saved["values"])
        with patch.object(pm, "executable_icon", side_effect=lambda path: f"icon:{path}"):
            restored = self.manager.manage_agent_script({"operation": "save-apps", "field": "editor", "path": default})
        self.assertEqual(restored["values"], {"terminal": str(terminal), "editor": ""})
        self.assertEqual(restored["icons"], {"terminal": f"icon:{terminal}", "editor": f"icon:{default}"})

    def test_deleting_launcher_removes_file_and_record_but_preserves_environment(self):
        entry = self.manager.choose(self.manager.model()["entries"], "in-term-2-socks")
        first = self.generate(entry)
        second = self.generate(entry, "claude")
        script, other = (Path(item["path"]) for item in (first, second))
        original = script.read_bytes()
        reference = script.relative_to(self.root).as_posix()
        catalog = self.manager.read_agent_catalog()
        identifier = catalog["scripts"][reference]["environmentId"]
        revision = self.manager.revision()
        script.write_bytes(original + b"\r\nrem external edit\r\n")
        with self.assertRaisesRegex(pm.ManagerError, "stale_config"):
            self.manager.manage_agent_script({"operation": "delete", "file": reference, "revision": revision})
        self.assertTrue(script.is_file())
        before = (self.root / pm.CONFIG).read_bytes()
        result = self.manager.manage_agent_script({"operation": "delete", "file": reference,
                                                   "revision": self.manager.revision()})
        self.assertFalse(script.exists())
        self.assertTrue(other.is_file())
        self.assertTrue((Path(first["home"]) / "config.toml").is_file())
        remaining = self.manager.read_agent_catalog()
        self.assertNotIn(reference, remaining["scripts"])
        self.assertEqual(remaining["environments"][identifier], catalog["environments"][identifier])
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), before)
        self.assertEqual((self.manager.backups / result["backup"] / reference).read_bytes(),
                         original + b"\r\nrem external edit\r\n")

    def test_last_active_terminal_follows_foreground_across_scripts(self):
        tracker = self.manager.agent_windows
        with patch.object(tracker, "desktop") as desktop:
            desktop.owns.return_value = True
            desktop.title.return_value = "Same title"
            for hwnd in (1, 2):
                key = uuid.uuid4().hex
                tracker.managed[key] = dict(id=key, file=f"{hwnd}.bat", hwnd=hwnd, started=hwnd)
            def active(hwnd):
                desktop.active_window.return_value = hwnd
                tracker.scan()
                return [(r["file"], r["foreground"]) for r in tracker.snapshot if r["lastActive"]]
            self.assertEqual(active(1), [("1.bat", True)])
            self.assertEqual(active(99), [("1.bat", False)])
            tracker.remember_foreground(2)
            tracker.remember_foreground(99)
            self.assertEqual(active(99), [("2.bat", False)])
            desktop.owns.side_effect = lambda hwnd, key: hwnd != 2
            self.assertEqual(active(99), [])

    def test_window_alias_survives_tracker_restart_and_keeps_live_title(self):
        identifier = uuid.uuid4().hex
        tracker = self.manager.agent_windows
        registry = tracker.registry
        with patch.object(tracker, "desktop") as desktop:
            desktop.owns.return_value = True
            desktop.title.return_value = "Original title"
            tracker.managed[identifier] = {"id": identifier, "file": "fixture.bat", "started": 1, "hwnd": 123}
            tracker.scan()
            result = self.manager.manage_agent_script({"operation": "rename-window", "id": identifier,
                                                       "alias": " Work ", "emoji": "\U0001f469\U0001f3fd\u200d\U0001f4bb"})
            self.assertEqual(result, {"alias": "Work"})
            reopened = pm.AgentWindows(registry, tracker.write, tracker.tab_titles, desktop=desktop)
            desktop.title.return_value = "Updated title"
            reopened.scan()
            self.assertEqual(reopened.snapshot[0]["alias"], "Work")
            self.assertEqual(reopened.snapshot[0]["title"], "Updated title")
            self.assertEqual(reopened.snapshot[0]["emoji"], "\U0001f469\U0001f3fd\u200d\U0001f4bb")
            self.assertEqual(self.manager.manage_agent_script({
                "operation": "rename-window", "id": identifier, "alias": "Work", "emoji": "\U0001f1f0\U0001f1f7",
            }), {"alias": "Work"})
            self.assertEqual(tracker.snapshot[0]["alias"], "Work")
            self.manager.manage_agent_script({"operation": "rename-window", "id": identifier, "alias": ""})
            self.assertEqual(tracker.snapshot[0]["alias"], "")
            self.assertEqual(tracker.snapshot[0]["emoji"], "\U0001f1f0\U0001f1f7")
            with self.assertRaisesRegex(pm.ManagerError, "invalid_agent_window_emoji"):
                self.manager.manage_agent_script({"operation": "rename-window", "id": identifier,
                                                  "alias": "", "emoji": "\U0001f41b\U0001f41b"})
            self.manager.manage_agent_script({"operation": "rename-window", "id": identifier, "alias": "", "emoji": ""})
            self.assertEqual(tracker.snapshot[0]["emoji"], "")
            desktop.owns.return_value = False
            with self.assertRaisesRegex(pm.ManagerError, "agent_window_closed"):
                self.manager.manage_agent_script({"operation": "rename-window", "id": identifier, "alias": "Closed"})

    def test_window_composer_marks_only_its_target_until_dismissed(self):
        from agent_windows import COMPOSER_SELECTED_PROPERTY, COMPOSER_TARGET_PROPERTY

        tracker = self.manager.agent_windows
        first, second = uuid.uuid4().hex, uuid.uuid4().hex
        with patch.object(tracker, "desktop") as desktop:
            desktop.owns.return_value = True
            desktop.title.return_value = "Terminal"
            tracker.managed[first] = {"id": first, "file": "one.bat", "hwnd": 100, "started": 1}
            tracker.managed[second] = {"id": second, "file": "two.bat", "hwnd": 200, "started": 2}
            properties = {(200, COMPOSER_SELECTED_PROPERTY): 300, (300, COMPOSER_TARGET_PROPERTY): 200}
            desktop.get_property.side_effect = lambda hwnd, name: properties.get((hwnd, name))
            desktop.active_window.return_value = 300
            tracker.scan()
            self.assertEqual([row["id"] for row in tracker.snapshot if row["composing"]], [second])
            desktop.active_window.return_value = 200
            tracker.scan()
            self.assertTrue(tracker.snapshot[0]["composing"])
            del properties[300, COMPOSER_TARGET_PROPERTY]
            tracker.scan()
            self.assertFalse(any(row["composing"] for row in tracker.snapshot))
            self.assertTrue(tracker.snapshot[0]["foreground"])

    def test_title_animation_does_not_change_version_or_write_registry(self):
        tracker = self.manager.agent_windows
        identifier = uuid.uuid4().hex
        tracker.managed[identifier] = dict(id=identifier, file="demo.bat", started=1, hwnd=7, arguments="")
        with patch.object(tracker, "desktop") as desktop, patch.object(tracker, "write", wraps=tracker.write) as write:
            desktop.owns.return_value = True
            desktop.active_window.return_value = 0
            desktop.title.return_value = "codex ⠋ One"
            tracker.scan()
            version = tracker.version
            for glyph in "⠙⠹⠸⠼⠴⠦⠧⠇⠏":
                desktop.title.return_value = f"codex {glyph} One"
                tracker.scan()
            self.assertEqual(tracker.version, version)
            write.assert_not_called()
            desktop.title.return_value = "codex Two"
            tracker.scan()
            self.assertEqual(tracker.snapshot[0]["title"], "codex Two")
            write.assert_not_called()
            tracker.title_deadline = time.monotonic() - 1
            tracker.scan()
            write.assert_called_once()
            self.assertEqual(json.loads(tracker.registry.read_text("utf8"))[0]["title"], "codex Two")
            desktop.owns.return_value = False
            tracker.scan()
            self.assertTrue(json.loads(tracker.registry.read_text("utf8"))[0]["closed"])

    def test_old_window_icons_migrate_once_and_delta_reconnect_restores_image(self):
        tracker = self.manager.agent_windows
        image = base64.b64encode(bytes((30, 56, 215, 255)) * 1600).decode("ascii")
        records = [dict(id=uuid.uuid4().hex, hwnd=0, file="demo.bat", started=n, closed=True,
                        arguments="", iconImage=image) for n in range(2)]
        tracker.write(tracker.registry, records)
        with patch.object(tracker, "desktop") as desktop:
            migrated = pm.AgentWindows(tracker.registry, tracker.write, tracker.tab_titles, desktop=desktop)
            migrated.scan()
            saved = json.loads(tracker.registry.read_text("utf8"))
            self.assertNotIn("iconImage", saved[0])
            self.assertEqual(saved[0]["iconKey"], saved[1]["iconKey"])
            self.assertEqual(len(list(migrated.icon_folder.glob("*.json"))), 1)
            restored = pm.AgentWindows(tracker.registry, tracker.write, tracker.tab_titles, desktop=desktop)
            restored.scan()
            rows = restored.snapshot
            self.assertEqual([row["iconImage"] for row in rows], [image, image])
            stream = pm.WindowStream()
            first = stream.update(rows)
            self.assertTrue(first["reset"])
            self.assertEqual(first["icons"], {saved[0]["iconKey"]: image})
            self.assertNotIn("iconImage", first["updates"][0])
            changed = [dict(rows[0], title="new")]
            self.assertEqual(stream.update(changed), {
                "reset": False, "removed": [rows[1]["id"]], "icons": {},
                "updates": [{"id": rows[0]["id"], "title": "new"}]})
            self.assertEqual(pm.WindowStream().update(changed)["icons"], first["icons"])
            self.assertEqual(stream.update([dict(changed[0], iconImage="")])["updates"][0]["iconKey"], "")

    def test_draft_recovery_is_private_per_window_and_only_sent_or_forgotten_clears_it(self):
        tracker = self.manager.agent_windows
        first, second = uuid.uuid4().hex, uuid.uuid4().hex
        for identifier in (first, second):
            tracker.managed[identifier] = dict(id=identifier, file="demo.bat", started=1, hwnd=0, closed=True)
        tracker.scan()
        self.manager.history.save_draft(first, "Draft\n内容", "2.1")
        self.manager.history.save_draft(second, "Second draft")
        history = pm.MessageHistory(self.root)
        self.assertEqual(history.draft(first), ("Draft\n内容", "2.1"))
        self.assertEqual(history.counts(), {})
        self.manager.refresh_draft_flags()
        self.assertTrue(all(row["draft"] for row in tracker.snapshot))
        self.assertNotIn("Draft", json.dumps(tracker.snapshot))
        for status in ("failed", "uncertain"):
            history.record(tracker.managed[first], "Draft\n内容", status)
            self.assertIn(first, history.draft_ids())
        history.record(tracker.managed[first], "Draft\n内容", "sent")
        self.assertEqual(history.draft_ids(), {second})
        self.manager.manage_agent_script({"operation": "forget-window", "id": second})
        self.assertFalse(history.draft_ids())
        self.assertEqual(history.counts()[first], 3)

    @unittest.skipUnless(os.name == "nt", "Windows app launcher")
    def test_app_window_recognition_with_localized_activity(self):
        from workbench_launcher import DEFAULT_PORT, workbench_title
        for title in ("Agent环境管理器", "Agent环境管理器 · 已断开",
                      "Agent环境管理器 · 待确认 1 · 未读 15 · 工作中 2 · 待核实 1",
                      "Agent Environment Manager · Unread 1 · Working 3",
                      "Agent Environment Manager · Disconnected"):
            self.assertTrue(workbench_title(title, DEFAULT_PORT))
            self.assertFalse(workbench_title(title, DEFAULT_PORT + 1))
            self.assertFalse(workbench_title(title + " - Google Chrome", DEFAULT_PORT))
        self.assertTrue(workbench_title("Agent环境管理器 [19876] · 未读 1", 19876))
        for title in ("Agent环境管理器 [19876]", "Agent环境管理器 · 其他",
                      "Agent环境管理器 · 未读 0", "Agent环境管理器 · 工作中 2 - 编辑器"):
            self.assertFalse(workbench_title(title, DEFAULT_PORT))

    @unittest.skipUnless(os.name == "nt", "Windows service launcher")
    def test_watchdog_confirms_hang_and_retries_until_intentional_stop(self):
        import workbench_launcher as launcher
        from types import SimpleNamespace
        from unittest.mock import Mock
        app = launcher.Launcher(SimpleNamespace(root=self.root, port=18766, no_browser=True), None, None)
        for recovered in (True, False):
            child = Mock(pid=456)
            child.poll.return_value = None
            child.wait.return_value = 1
            def advance(healthy, delay, process):
                if ready.call_count == 8:
                    process.poll.return_value = 0
            with patch.object(app, "ready", side_effect=[True] + [False] * 6 + [recovered]) as ready, \
                    patch.object(app, "update", side_effect=advance):
                app.supervise(child)
                ready.assert_called_with(child, confirm=True)
                self.assertEqual(child.terminate.call_count, int(not recovered))
        child.poll.return_value = 1
        with patch.object(app, "ready", return_value=False), patch.object(app, "spawn", return_value=child), \
                patch.object(app, "supervise", side_effect=[1] * 8 + [launcher.STOP_EXIT]), \
                patch.object(app, "update") as delay:
            app.run()
        self.assertEqual([call.args[1] for call in delay.call_args_list],
                         [1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000])

    def test_window_draft_flag_is_live_only_and_clears_after_send(self):
        tracker = self.manager.agent_windows
        identifier = uuid.uuid4().hex
        tracker.managed[identifier] = {"id": identifier, "file": "fixture.bat", "hwnd": 0,
                                       "closed": True, "started": 1}
        with patch.object(tracker, "desktop"):
            tracker.scan()
            self.assertFalse(tracker.snapshot[0]["draft"])
            tracker.set_draft(identifier, True)
            self.assertTrue(tracker.snapshot[0]["draft"])
            tracker.scan()
            self.assertTrue(tracker.snapshot[0]["draft"])
            self.assertNotIn("draft", tracker.managed[identifier])
            tracker.set_draft(identifier, False)
            self.assertFalse(tracker.snapshot[0]["draft"])
            tracker.set_draft(identifier, True)
            tracker.clear_drafts()
            self.assertFalse(tracker.snapshot[0]["draft"])

    def test_opens_only_the_directory_shown_on_a_window_record(self):
        tracker = self.manager.agent_windows
        identifier = uuid.uuid4().hex
        project = self.root / "Project source"
        project.mkdir()
        tracker.snapshot = [{"id": identifier, "cwd": str(self.root), "agentCwd": str(project), "closed": False}]

        def open_directory(path):
            return self.manager.manage_agent_script({
                "operation": "open-window-directory", "id": identifier, "directory": str(path),
            })

        with patch.object(pm.os, "startfile") as startfile:
            self.assertEqual(open_directory(project), {"opened": str(project)})
            startfile.assert_called_once_with(str(project))
            with self.assertRaisesRegex(pm.ManagerError, "agent_window_directory_changed"):
                open_directory(self.root)
            tracker.snapshot[0].update(closed=True, agentCwd="")
            self.assertEqual(open_directory(self.root), {"opened": str(self.root)})
            tracker.snapshot[0]["cwd"] = str(project / "missing")
            with self.assertRaisesRegex(pm.ManagerError, "agent_window_directory_missing"):
                open_directory(project / "missing")
            self.assertEqual(startfile.call_count, 2)

    def test_task_color_survives_foreground_auto_read_and_ignores_stale_ack(self):
        tracker = self.manager.agent_windows
        key = uuid.uuid4().hex
        tracker.managed[key] = {"id":key, "file":"test.bat", "hwnd":70, "started":1,
                                "profile":["codex",str(self.root)]}
        with patch.object(tracker, "desktop") as desktop, patch.object(tracker, "read_reply") as hook:
            desktop.active_window.return_value = 70
            desktop.owns.return_value = True
            desktop.get_property.return_value = None
            desktop.title.return_value = "codex"
            hook.return_value = (0, "")
            tracker.scan()
            start = time.time_ns() // 1_000_000
            tracker.submitted(key, 70, 35, "sent", start)
            self.assertEqual(tracker.snapshot[0]["workState"], "working")
            self.assertFalse(tracker.snapshot[0]["workMatched"])
            tracker.message_progress(key, 34, "waiting")
            self.assertFalse(tracker.snapshot[0]["workMatched"])
            tracker.message_progress(key, 35, "waiting")
            self.assertTrue(tracker.snapshot[0]["workMatched"])
            tracker.raw_foreground_since -= 10
            hook.return_value = (start+5, "")
            tracker.scan()
            self.assertFalse(tracker.snapshot[0]["unreadReply"])
            self.assertEqual(tracker.snapshot[0]["workState"], "done")
            self.assertFalse(tracker.snapshot[0]["workMatched"])
            self.manager.window_messages(dict(operation="read",window=key,at=start+5))
            tracker.acknowledge_work(key, start)
            tracker.scan()
            self.assertEqual(tracker.snapshot[0]["workState"], "done")
            with patch.object(tracker, "focus", return_value=True):
                self.manager.manage_agent_script(dict(operation="view-window-reply",id=key,workAt=start+5))
            tracker.scan()
            self.assertEqual(tracker.snapshot[0]["workState"], "")
            tracker.submitted(key,70,36,"sent",start+10)
            tracker.submitted(key,70,37,"sent",start+11)
            hook.return_value = (start+12, "")
            tracker.scan()
            tracker.message_progress(key, 36, "done")
            self.assertEqual(tracker.snapshot[0]["workState"], "working")
            tracker.message_progress(key,37,"done")
            self.assertEqual(tracker.snapshot[0]["workState"], "done")
            desktop.owns.return_value = False
            tracker.scan()
            self.assertEqual(tracker.snapshot[0]["workState"], "")
            self.assertTrue(tracker.snapshot[0]["closed"])

    def test_work_requires_explicit_signals_and_timeouts_never_mean_done(self):
        from agent_windows import window_work
        row = {"title":"Codex"}
        row["work"] = window_work(row,"Codex ⠙",0,1000)
        self.assertEqual(row["work"]["state"],"working")
        row["title"] = "Codex ⠋"
        row["work"] = window_work(row,"Codex",0,2000)
        row["title"] = "Codex"
        self.assertEqual(window_work(row,"Codex",0,12000)["state"],"unknown")
        row["work"] = window_work(row,"Codex · Waiting for approval",0,3000)
        self.assertEqual(row["work"]["state"],"attention")
        row["work"] = window_work(row,"Codex · 正在运行",0,4000)
        self.assertEqual(row["work"]["state"],"working")
        self.assertEqual(window_work(row,"Fix waiting for approval text",0,6000)["state"],"working")
        self.assertEqual(window_work(row,"Codex",0,190000)["state"],"unknown")
        self.assertEqual(window_work(row,"Codex",191000,192000)["state"],"done")

    def test_codex_title_activity_without_a_session_expires_after_a_quiet_title(self):
        from agent_windows import window_work
        row = {"profile": ["codex", str(self.root)], "title": "Codex"}
        row["work"] = window_work(row, "Codex ⠙", 0, 1000)
        row["title"] = "Codex ⠙"
        row["work"] = window_work(row, "Codex", 0, 2000)
        row["title"] = "Codex"
        self.assertEqual(window_work(row, "Codex", 0, 9999)["state"], "working")
        self.assertEqual(window_work(row, "Codex", 0, 10001), {})
        row["work"]["state"] = "unknown"
        self.assertEqual(window_work(row, None, 0, 12000)["state"], "unknown")
        self.assertEqual(window_work(row, "Codex ⠙", 0, 12000)["state"], "working")
        self.assertEqual(window_work(row, "Codex · Waiting for approval", 0, 12000)["state"], "attention")
        self.assertEqual(window_work(row, "Codex", 11000, 12000)["state"], "done")
        row["work"]["message"] = 12
        row["work"] = window_work(row, "Codex ⠙", 0, 12000)
        row["title"] = "Codex ⠙"
        row["work"] = window_work(row, "Codex", 0, 13000)
        row["title"] = "Codex"
        self.assertEqual(window_work(row, "Codex", 0, 22000), dict(row["work"], state="unknown", message=12))

    def test_scan_clears_persisted_title_warning_and_keeps_traceable_windows(self):
        from agent_windows import WindowStream
        tracker = self.manager.agent_windows
        sid = str(uuid.uuid4())
        work = {"state": "unknown", "at": 1000, "quiet": 2000}
        def register(**overrides):
            key = uuid.uuid4().hex
            tracker.managed[key] = dict({"id": key, "file": "test.bat", "started": 1,
                                         "hwnd": 80 + len(tracker.managed), "title": "Codex",
                                         "profile": ["codex", str(self.root)], "work": work}, **overrides)
            return key
        clear = register()
        keep = [register(work=dict(work, message=12)), register(replySession=sid),
                register(arguments="resume " + sid), register(profile=["claude", str(self.root)])]
        stream = WindowStream()
        with patch.object(tracker, "desktop") as desktop, patch.object(tracker, "read_reply", return_value=(0, "")):
            desktop.active_window.return_value = 0
            desktop.owns.return_value = True
            desktop.get_property.return_value = None
            desktop.title.return_value = ""
            with patch.object(tracker, "tab_titles", return_value={}):
                tracker.scan()
            self.assertTrue(all(row["workState"] == "unknown" for row in tracker.snapshot))
            stream.update(tracker.snapshot)
            desktop.title.return_value = "Codex"
            tracker.scan()
            changes = stream.update(tracker.snapshot)
        self.assertEqual(tracker.managed[clear]["work"], {})
        self.assertEqual([(r["id"], r["workState"]) for r in changes["updates"] if "workState" in r], [(clear, "")])
        self.assertEqual(tracker.managed[keep[0]]["work"], dict(work, message=12))
        self.assertTrue(all(tracker.managed[key]["work"] == work for key in keep[1:]))

    def test_work_fallback_only_accepts_new_replies_in_the_identified_session(self):
        from wt_sessions import terminal_outcome
        sid = str(uuid.uuid4())
        folder = self.root/"sessions"/"2026"/"12"/"19"
        folder.mkdir(parents=True)
        path = folder/("fixture-"+sid+".jsonl")
        stamp = pm.datetime.now().astimezone().isoformat()
        now = time.time_ns() // 1_000_000
        def line(kind, **extra):
            return json.dumps(dict(timestamp=stamp,type=kind,payload=extra))+"\n"
        path.write_text(line("session_meta",id=sid)+line("event_msg",type="task_complete",
                                                         last_agent_message="private reply"),encoding="utf8")
        self.assertEqual(terminal_outcome("codex", str(self.root), sid, now-100),"done")
        self.assertIsNone(terminal_outcome("codex", str(self.root), sid, now+100))
        with path.open("a",encoding="utf8") as stream:
            stream.write(line("event_msg",type="turn_aborted"))
        self.assertIsNone(terminal_outcome("codex", str(self.root), sid, now-100))

    def test_submission_progress_for_matched_interrupted_and_completed_turns(self):
        tracker = self.manager.agent_windows
        key, sid = uuid.uuid4().hex, str(uuid.uuid4())
        target = dict(id=key,profile=["codex",str(self.root)],arguments="resume "+sid,
                      started=1,file="qa.bat",hwnd=95,closed=False)
        tracker.managed[key] = target
        tracker.snapshot = [target.copy()]
        h = self.manager.history
        folder = self.root/"sessions"/"2026"/"12"/"19"
        folder.mkdir(parents=True)
        path = folder/("fixture-"+sid+".jsonl")
        def event(kind, **fields):
            stamp = pm.datetime.now().astimezone().isoformat()
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(dict(type=kind,payload=fields,timestamp=stamp))+"\n")
        event("session_meta",id=sid)
        for end, expected in [("turn_aborted", "unknown"), ("task_complete", "done")]:
            mid = h.record(target, "test "+end, "sent")
            tracker.submitted(key,95,mid,"sent",time.time_ns()//1_000_000)
            event("event_msg",type="task_started",turn_id=end)
            event("response_item",type="message",role="user",content=[dict(type="input_text",text="test "+end)])
            self.manager.reply_sync.sync_once()
            self.assertTrue(tracker.managed[key]["work"].get("matched"))
            event("event_msg",type=end,turn_id=end,last_agent_message="verified" if end=="task_complete" else None)
            self.manager.reply_sync.sync_once()
            self.assertEqual(tracker.snapshot[0]["workState"],expected)
            self.assertNotIn("verified", str(tracker.snapshot))

    def test_long_submission_keeps_syncing_and_finishes_without_another_send(self):
        from agent_windows import window_work
        tracker, sync, history = self.manager.agent_windows, self.manager.reply_sync, self.manager.history
        key, sid = uuid.uuid4().hex, str(uuid.uuid4())
        start = time.time_ns() // 1_000_000 - 2 * 3_600_000
        row = dict(id=key, profile=["codex", str(self.root)], arguments="resume " + sid, title="Codex ⠋",
                   hwnd=77, started=start, file="test.bat")
        tracker.managed[key] = row
        tracker.snapshot = [row.copy()]
        folder = self.root / "sessions" / "2026" / "12" / "24"
        folder.mkdir(parents=True)
        path = folder / ("fixture-" + sid + ".jsonl")

        def append(at, kind, **payload):
            stamp = pm.datetime.fromtimestamp(at / 1000).astimezone().isoformat()
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(dict(timestamp=stamp, type=kind, payload=payload)) + "\n")

        with patch("time.time_ns", return_value=start * 1_000_000):
            mid = history.record(row, "long task", "sent")
        tracker.submitted(key, 77, mid, "sent", start)
        append(start, "session_meta", id=sid)
        append(start + 100, "event_msg", type="task_started", turn_id="long")
        append(start + 200, "response_item", type="message", role="user",
               content=[dict(type="input_text", text="long task")])
        self.assertEqual(sync.sync_once(), 15)
        self.assertTrue(tracker.snapshot[0]["workMatched"])
        silent = dict(row, title="Codex")
        self.assertEqual(window_work(silent, "Codex", 0, start + 3_600_000)["state"], "working")
        # Only the live submission can extend the retry period for old history.
        row["closed"] = True
        self.assertIsNone(sync.sync_once())
        row["closed"] = False
        with patch.dict(row, work=dict(row["work"], message=mid + 1)):
            self.assertIsNone(sync.sync_once())

        notifications = []
        tracker.history_observer = notifications.append
        with patch.object(tracker, "desktop") as desktop, patch.object(tracker, "read_reply", return_value=(0, "")):
            desktop.owns.return_value = True
            desktop.active_window.return_value = 0
            desktop.get_property.return_value = None
            desktop.title.return_value = "Codex"
            tracker.scan()
            self.assertEqual(notifications, [key])
            self.assertEqual(sync.sync_once(), 2)
            quiet = row["work"]["quiet"]
            self.assertEqual(window_work(row, "Codex", 0, quiet + 31_000)["state"], "unknown")
            with patch("time.time_ns", return_value=(quiet + 10_000) * 1_000_000):
                tracker.scan()
                self.assertEqual(notifications, [key])
                self.assertEqual(tracker.snapshot[0]["workState"], "working")
                append(quiet + 9500, "event_msg", type="task_complete", turn_id="long", last_agent_message="done")
                self.assertIsNone(sync.sync_once())
                tracker.scan()
        self.assertEqual(tracker.snapshot[0]["workState"], "done")
        self.assertEqual(history.pending(), [])

    def test_codex_delayed_opening_input_recovers_the_reply_and_window_status(self):
        from wt_sessions import SessionReader, fingerprint
        tracker, sync, history = self.manager.agent_windows, self.manager.reply_sync, self.manager.history
        key, sid = uuid.uuid4().hex, str(uuid.uuid4())
        row = dict(id=key, profile=["codex", str(self.root)], arguments="resume " + sid,
                   hwnd=77, started=1, file="test.bat")
        tracker.managed[key] = row
        tracker.snapshot = [row.copy()]
        mid = history.record(row, "opening input", "sent")
        sent = history.pending()[0]["created"]
        tracker.submitted(key, 77, mid, "uncertain", sent)
        folder = self.root / "sessions" / "2026" / "12" / "24"
        folder.mkdir(parents=True)
        path = folder / ("fixture-" + sid + ".jsonl")

        def append(delta, kind, **payload):
            timestamp = pm.datetime.fromtimestamp((sent + delta) / 1000).astimezone().isoformat()
            with path.open("a", encoding="utf8") as output:
                output.write(json.dumps(dict(timestamp=timestamp, type=kind, payload=payload)) + "\n")

        append(-1000, "session_meta", id=sid)
        append(15, "event_msg", type="task_started", turn_id="first")
        append(37543, "compacted")
        sync.sync_once()
        self.assertEqual(tracker.snapshot[0]["workState"], "unknown")
        append(37895, "response_item", type="message", role="user",
               content=[dict(type="input_text", text="opening input")])
        sync.sync_once()
        self.assertTrue(tracker.snapshot[0]["workMatched"])
        append(60000, "event_msg", type="user_message", message="later input")
        append(60862, "event_msg", type="task_complete", turn_id="first", last_agent_message="actual final")
        sync.sync_once()
        sync.sync_once()
        self.assertEqual(tracker.snapshot[0]["workState"], "done")
        with history.connection() as db:
            saved = db.execute("SELECT r.body FROM responses r JOIN response_links l ON r.turn=l.turn "
                               "WHERE l.message=?", (mid,)).fetchall()
        self.assertEqual([r[0] for r in saved], ["actual final"])

        # A different prompt or a later input in the same turn cannot use the turn's start.
        requests = [(1, fingerprint("later input"), sent), (2, fingerprint("unrelated"), sent)]
        self.assertEqual(SessionReader("codex", sid, path).read(requests), {})
        duplicates = [(mid, fingerprint("opening input"), sent + mid) for mid in (1, 2)]
        self.assertEqual(SessionReader("codex", sid, path).read(duplicates), {})

        # Older Codex logs can carry the opening prompt only as a user_message.
        append(100000, "event_msg", type="turn_started", turn_id="second")
        append(150000, "event_msg", type="user_message", message="event only")
        append(151000, "event_msg", type="turn_complete", turn_id="second", last_agent_message="second final")
        reader = SessionReader("codex", sid, path)
        self.assertEqual(reader.read([(3, fingerprint("event only"), sent + 100000)])[3][2], "second final")

    def test_codex_history_navigation_returns_to_idle_only_for_finished_title_activity(self):
        from wt_sessions import terminal_outcome
        tracker = self.manager.agent_windows
        sync = self.manager.reply_sync
        key, sid = uuid.uuid4().hex, str(uuid.uuid4())
        profile = ["codex", str(self.root)]
        row = dict(id=key, profile=profile, arguments="resume " + sid, hwnd=41, started=1)
        tracker.managed[key] = row
        tracker.snapshot = [row.copy()]
        folder = self.root / "sessions" / "2026" / "12" / "19"
        folder.mkdir(parents=True)
        path = folder / ("fixture-" + sid + ".jsonl")
        now = time.time_ns() // 1_000_000
        def event(delta, kind="event_msg", **payload):
            stamp = pm.datetime.fromtimestamp((now + delta) / 1000).astimezone().isoformat()
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(dict(type=kind, payload=payload, timestamp=stamp)) + "\n")
        event(-30000, "session_meta", id=sid)
        event(-20000, type="task_complete", last_agent_message="older reply")
        row["work"] = dict(state="working", at=now, quiet=now+7600)
        check = lambda delta: sync.check_terminal_outcomes({key: row.copy()}, now+delta)
        self.assertEqual(check(7600), 2)
        self.assertEqual(row["work"]["state"], "working")
        check(9800)
        self.assertEqual(row["work"], {})
        self.assertEqual(tracker.snapshot[0]["workState"], "")
        # Restart with a persisted warning and no corresponding submission.
        row["work"] = dict(state="unknown", at=now, quiet=now+7600)
        check(30000)
        self.assertEqual(row["work"], {})
        # An unverified send or a shared session must not be cleared by a stale transcript.
        row["work"] = dict(state="unknown", at=now, quiet=now+7700, message=19)
        check(32000)
        self.assertEqual(row["work"]["message"], 19)
        row["work"] = dict(state="working", at=now, quiet=now+7800)
        sync.check_terminal_outcomes({key: row.copy(), "other": dict(row, hwnd=42)}, now+10400)
        self.assertEqual(row["work"]["state"], "working")
        event(3000, type="task_started", turn_id="new")
        self.assertIsNone(terminal_outcome(*profile, sid, now))
        self.assertIsNone(terminal_outcome(*profile, sid, now+6000))
        check(10400)
        self.assertEqual(row["work"]["state"], "working")
        event(4000, type="thread_rolled_back", num_turns=1)
        original = row.copy()
        check(10500)
        self.assertEqual(row["work"], {})
        # A delayed final event can also resolve a title-only warning.
        event(15000, type="task_started", turn_id="late")
        row["work"] = dict(state="unknown", at=now+15000, quiet=now+20000)
        self.assertEqual(check(29000), 2)
        self.assertEqual(row["work"]["state"], "unknown")
        event(30000, type="task_complete", turn_id="late", last_agent_message="late reply")
        check(31000)
        self.assertEqual(row["work"]["state"], "done")
        tracker.submitted(key, 41, 20, "sent", now+32000)
        tracker.terminal_result(key, original, "idle")
        self.assertEqual(row["work"]["message"], 20)

    def test_codex_cancel_and_rollback_leave_the_history_and_next_turn_intact(self):
        tracker, sync, history = self.manager.agent_windows, self.manager.reply_sync, self.manager.history
        key, sid = uuid.uuid4().hex, str(uuid.uuid4())
        row = dict(id=key, profile=["codex", str(self.root)], arguments="resume " + sid, hwnd=77, started=1)
        tracker.managed[key] = row
        tracker.snapshot = [row.copy()]
        folder = self.root / "sessions" / "2026" / "12" / "19"
        folder.mkdir(parents=True)
        path = folder / ("fixture-" + sid + ".jsonl")
        def append(kind="event_msg", **payload):
            stamp = pm.datetime.now().astimezone().isoformat()
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(dict(type=kind, payload=payload, timestamp=stamp)) + "\n")
        def submit(text):
            mid = history.record(row, text, "sent")
            tracker.submitted(key, 77, mid, "sent", time.time_ns() // 1_000_000)
            append(type="task_started", turn_id=text)
            append("response_item", type="message", role="user", content=[dict(type="input_text", text=text)])
            sync.sync_once()
            return mid
        append("session_meta", id=sid)
        first = submit("first")
        append(type="turn_aborted", reason="interrupted", turn_id="first")
        sync.sync_once()
        self.assertEqual(sync.hints[first], (key, "cancelled"))
        self.assertEqual(row["work"], {})
        second = submit("second")
        append(type="turn_aborted", turn_id="second")
        sync.sync_once()
        self.assertEqual(row["work"]["state"], "unknown")
        append(type="thread_rolled_back", num_turns=1)
        sync.sync_once()
        self.assertEqual(sync.hints[second], (key, "cancelled"))
        self.assertEqual(row["work"], {})
        third = submit("third")
        tracker.message_progress(key, second, "cancelled")
        self.assertEqual(row["work"]["message"], third)
        append(type="task_complete", turn_id="third", last_agent_message="actual answer")
        sync.sync_once()
        self.assertEqual(row["work"]["state"], "done")
        self.assertEqual({record["id"] for record in history.pending()}, {first, second})
        self.assertEqual(len(history.search()["items"]), 3)

    def test_reply_hook_is_idempotent_and_marks_only_its_window_unread(self):
        from agent_reply_signal import install_reply_hook, record_reply

        profile = self.root / "codex-profile"
        profile.mkdir()
        hooks_file = profile / "hooks.json"
        existing = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "existing-hook"}]}]}}
        hooks_file.write_bytes(pm.encode_json(existing))
        self.assertTrue(install_reply_hook("codex", str(profile), pm.atomic_write))
        before = hooks_file.read_bytes()
        self.assertTrue(install_reply_hook("codex", str(profile), pm.atomic_write))
        self.assertEqual(hooks_file.read_bytes(), before)
        self.assertEqual(json.loads(before)["hooks"]["Stop"][0], existing["hooks"]["Stop"][0])

        tracker = self.manager.agent_windows
        first, second = uuid.uuid4().hex, uuid.uuid4().hex
        tracker.managed[first] = {"id": first, "file": "first.bat", "hwnd": 100, "started": 1,
                                  "profile": ["codex", str(profile)]}
        tracker.managed[second] = {"id": second, "file": "second.bat", "hwnd": 200, "started": 2}
        tracker.state_path(first).write_bytes(b"{}")
        seen = []
        tracker.reply_observer = seen.append
        with patch.object(tracker, "desktop") as desktop:
            desktop.owns.return_value = True
            desktop.title.return_value = "Fixture"
            desktop.active_window.return_value = 200
            session = str(uuid.uuid4())
            payload = {"turn_id": "fixture-turn", "last_assistant_message": "private response",
                       "session_id": session.upper()}
            record_reply("codex", tracker.state_path(first), payload)
            tracker.scan()
            self.assertEqual(tracker.managed[first]["replySession"], session)
            self.assertNotIn(session, str(tracker.snapshot).lower())
            self.assertEqual(seen, [first])
            self.assertEqual([row["id"] for row in tracker.snapshot if row["unreadReply"]], [first])
            self.assertNotIn(b"private response", tracker.state_path(first).with_suffix(".reply.json").read_bytes())
            record_reply("codex", tracker.state_path(first), payload)
            tracker.scan()
            self.assertEqual(seen, [first])
            tracker.acknowledge_reply(first)
            self.assertFalse(any(row["unreadReply"] for row in tracker.snapshot))

    def test_window_image_replaces_emoji_and_survives_restore(self):
        identifier = uuid.uuid4().hex
        tracker = self.manager.agent_windows
        tracker.managed[identifier] = {"id": identifier, "file": "fixture.bat", "alias": "Keep", "emoji": "🚀",
                                       "hwnd": 0, "closed": True, "started": 1}
        image = base64.b64encode(bytes((10, 20, 30, 255)) * 1600).decode("ascii")

        def save(**fields):
            return self.manager.manage_agent_script({"operation": "rename-window", "id": identifier,
                                                     "alias": "Keep", **fields})

        with patch.object(tracker, "desktop"), patch.object(tracker, "start"):
            with self.assertRaisesRegex(pm.ManagerError, "invalid_agent_window_icon"):
                save(iconImage="abc")
            with self.assertRaisesRegex(pm.ManagerError, "invalid_agent_window_icon"):
                save(iconImage=image, emoji="🚀")
            save(iconImage=image)
            self.assertEqual(tracker.record(identifier)["emoji"], "")
            save()
            self.assertEqual(tracker.record(identifier)["iconImage"], image)
            self.assertTrue(tracker.launch("fixture.bat", identifier, restoring=True))
            self.assertEqual(tracker.pending[identifier][0]["iconImage"], image)
            tracker.cancel(identifier)
            save(emoji="🧪")
            self.assertEqual(tracker.record(identifier)["emoji"], "🧪")
            self.assertEqual(tracker.record(identifier)["iconImage"], "")

    def test_focus_agent_window_uses_terminal_when_windows_denies_direct_activation(self):
        identifier = uuid.uuid4().hex
        handle = 123
        tracker = self.manager.agent_windows
        tracker.managed[identifier] = {"hwnd": handle}
        with (patch.object(tracker, "desktop") as desktop,
              patch.object(pm.shutil, "which", return_value=r"C:\Terminal\wt.exe"),
              patch.object(pm.subprocess, "Popen") as launch):
            desktop.owns.return_value = True
            desktop.focus.return_value = False
            desktop.active_window.side_effect = [None, handle]
            desktop.owner_executable.return_value = None
            self.assertEqual(self.manager.manage_agent_script({"operation": "focus-window", "id": identifier}),
                             {"focused": True})
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0], [r"C:\Terminal\wt.exe", "--window", pm.window_marker(identifier),
                                                       "focus-tab", "--target", "0"])
            desktop.flash_window.assert_not_called()
            desktop.owns.return_value = False
            with self.assertRaisesRegex(pm.ManagerError, "agent_window_closed"):
                self.manager.manage_agent_script({"operation": "focus-window", "id": identifier})
            launch.assert_called_once()

    def test_closing_preserves_the_checkpoint_and_restore_uses_same_profile(self):
        entry = self.manager.choose(self.manager.model()["entries"], "in-term-2-socks")
        script = self.generate(entry)
        reference = Path(script["path"]).relative_to(self.root).as_posix()
        identifier = uuid.uuid4().hex
        tracker = self.manager.agent_windows
        tracker.managed[identifier] = {"id": identifier, "file": reference, "started": 1, "hwnd": 123,
                                       "alias": "Work", "emoji": "\U0001f41b", "profile": ["codex", script["home"]]}
        tracker.state_path(identifier).write_bytes(pm.encode_json({"cwd": str(self.root)}))
        with (patch.object(tracker, "desktop") as desktop, patch.object(tracker, "start"),
              patch.object(pm.subprocess, "Popen") as launch):
            desktop.owns.return_value = True
            desktop.title.return_value = "Working terminal"
            tracker.scan()
            self.assertEqual(self.manager.manage_agent_script({"operation": "close-window", "id": identifier}),
                             {"requested": True})
            desktop.request_close.assert_called_once_with(123)
            self.assertFalse(tracker.snapshot[0]["closed"])
            desktop.owns.return_value = False
            tracker.scan()
            self.assertTrue(tracker.snapshot[0]["closed"])
            self.assertEqual(tracker.snapshot[0]["alias"], "Work")
            restored_tracker = pm.AgentWindows(tracker.registry, tracker.write, tracker.tab_titles, desktop=desktop)
            self.assertEqual(restored_tracker.archived(identifier)["cwd"], str(self.root))
            arguments = f'--dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust resume {uuid.uuid4()}'
            self.manager.manage_agent_script({"operation": "save-window-arguments", "id": identifier, "arguments": arguments})
            self.assertEqual(tracker.snapshot[0]["arguments"], arguments)
            self.assertEqual(self.manager.manage_agent_script({"operation": "get-window-arguments", "id": identifier}),
                             {"arguments": arguments})
            self.manager.manage_agent_script({"operation": "restore-window", "id": identifier})
            self.assertEqual(tracker.pending[identifier][0]["emoji"], "\U0001f41b")
            env = launch.call_args.kwargs["env"]
            self.assertEqual(env["PROXY_DESK_AGENT_WINDOW"], identifier)
            self.assertEqual(json.loads(env["PROXY_DESK_AGENT_WINDOW_RESTORE"])["launchArgs"], arguments.split())
            self.assertNotEqual(env["PROXY_DESK_AGENT_WINDOW_STATE"], str(tracker.state_path(identifier)))
            with self.assertRaisesRegex(pm.ManagerError, "agent_window_not_archived"):
                self.manager.manage_agent_script({"operation": "restore-window", "id": identifier})
            tracker.cancel(identifier)
            self.manager.manage_agent_script({"operation": "save-window-arguments", "id": identifier, "arguments": "  "})
            self.manager.manage_agent_script({"operation": "restore-window", "id": identifier})
            env = launch.call_args.kwargs["env"]
            self.assertEqual(json.loads(env["PROXY_DESK_AGENT_WINDOW_RESTORE"]), {"cwd": str(self.root)})
            tracker.cancel(identifier)

    def test_minimize_all_only_targets_open_owned_windows(self):
        tracker = self.manager.agent_windows
        rows = {hwnd: uuid.uuid4().hex for hwnd in range(1, 7)}
        for hwnd, identifier in rows.items():
            tracker.managed[identifier] = {"hwnd": hwnd, "closed": hwnd == 4}
        iconic = {3}

        def minimize(hwnd):
            if hwnd == 6:
                return False
            iconic.add(hwnd)
            return True

        with patch.object(tracker, "desktop") as desktop:
            desktop.owns.side_effect = lambda hwnd, identifier: hwnd != 5 and rows.get(hwnd) == identifier
            desktop.is_iconic.side_effect = iconic.__contains__
            desktop.request_minimize.side_effect = minimize
            self.assertEqual(self.manager.manage_agent_script({"operation": "minimize-windows"}),
                             {"minimized": 2, "failed": 1})
            self.assertEqual([call.args[0] for call in desktop.request_minimize.call_args_list], [1, 2, 6])
            desktop.request_close.assert_not_called()
            desktop.request_minimize.reset_mock()
            del tracker.managed[rows[6]]
            self.assertEqual(self.manager.manage_agent_script({"operation": "minimize-windows"}),
                             {"minimized": 0, "failed": 0})
            desktop.request_minimize.assert_not_called()
            self.assertFalse(tracker.managed[rows[1]]["closed"])

    def test_window_argument_parsing_migration_and_forgetting_live_record(self):
        self.assertEqual(pm.parse_launch_arguments(r'--cd "D:\Project with spaces" ""'), ["--cd", r"D:\Project with spaces", ""])
        with self.assertRaises(ValueError):
            pm.parse_launch_arguments('--cd "unterminated directory')
        tracker = self.manager.agent_windows
        identifier, previous_session = uuid.uuid4().hex, str(uuid.uuid4())
        row = {"id": identifier, "hwnd": 123, "started": 1, "file": "fixture.bat", "profile": ["codex", str(self.root)],
               "sessionId": previous_session, "sessionCwd": str(self.root)}
        tracker.write(tracker.registry, [row])
        with patch.object(tracker, "desktop") as desktop:
            migrated = pm.AgentWindows(tracker.registry, tracker.write, tracker.tab_titles, desktop=desktop)
            desktop.owns.return_value = True
            desktop.title.return_value = "Live"
            migrated.scan()
            self.assertEqual(migrated.record(identifier)["arguments"], f"resume {previous_session}")
            self.assertTrue(migrated.forget(identifier))
            self.assertFalse(migrated.snapshot)
            self.assertFalse(migrated.forget(identifier))
            desktop.request_close.assert_not_called()
            self.assertEqual(json.loads(tracker.registry.read_bytes()), [])

    def test_codex_window_directory_uses_the_exact_saved_session(self):
        identifier = str(uuid.uuid4())
        session_directory = r"D:\Projects\Demo"
        shell_directory = r"D:\Projects"
        database = self.root / "state_5.sqlite"
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT)")
            connection.execute("INSERT INTO threads VALUES (?, ?)", (identifier, "\\\\?\\" + session_directory))
            connection.commit()
        finally:
            connection.close()
        tracker = self.manager.agent_windows
        row = {"profile": ["codex", str(self.root)], "cwd": shell_directory,
               "arguments": f"--dangerously-bypass-hook-trust resume {identifier}"}
        self.assertEqual(tracker.agent_directory("window", row, 1), session_directory)
        self.assertEqual(row["cwd"], shell_directory)
        row["arguments"] = f'resume {identifier} --cd "D:\My Project"'
        self.assertEqual(tracker.agent_directory("window", row, 2), r"D:\My Project")
        row["arguments"] = f"-c tui.resume_cwd='current' resume {identifier}"
        self.assertEqual(tracker.agent_directory("window", row, 3), shell_directory)
        row["arguments"] = f"resume {uuid.uuid4()}"
        self.assertEqual(tracker.agent_directory("window", row, 4), "")

    def test_launcher_delete_rolls_back_on_catalog_failure_and_accepts_legacy_location(self):
        entry = self.manager.choose(self.manager.model()["entries"], "in-term-2-socks")
        script = Path(self.generate(entry)["path"])
        reference = script.relative_to(self.root).as_posix()
        catalog = self.manager.read_agent_catalog()
        original = script.read_bytes()
        atomic_write = pm.atomic_write

        def reject_catalog(path, data):
            if path.name == pm.AGENT_ENVIRONMENTS:
                raise PermissionError("catalog is locked")
            atomic_write(path, data)

        with patch.object(pm, "atomic_write", side_effect=reject_catalog):
            with self.assertRaisesRegex(pm.ManagerError, "script_delete_failed"):
                self.manager.manage_agent_script({"operation": "delete", "file": reference,
                                                  "revision": self.manager.revision()})
        self.assertEqual(script.read_bytes(), original)
        self.assertEqual(self.manager.read_agent_catalog(), catalog)
        self.assertFalse((self.root / pm.JOURNAL).exists())
        legacy = script.rename(self.root / script.name)
        unrelated = script.with_name("startWtByProxy-unrelated-Codex.bat")
        unrelated.write_bytes(original)
        with self.assertRaisesRegex(pm.ManagerError, "not_found"):
            self.manager.manage_agent_script({"operation": "delete", "file": unrelated.relative_to(self.root).as_posix(),
                                              "revision": self.manager.revision()})
        self.manager.manage_agent_script({"operation": "delete", "file": legacy.name,
                                          "revision": self.manager.revision()})
        self.assertFalse(legacy.exists())
        self.assertTrue(unrelated.is_file())

    def test_window_message_history_survives_rename_close_and_record_removal(self):
        history = self.manager.history
        first = {"id": uuid.uuid4().hex, "title": "Window", "alias": "old"}
        second = {"id": uuid.uuid4().hex, "title": "Window", "alias": "other"}
        mid = history.record(first, "ABC\n中文 100%_ ", "sent")
        history.record(second, "DEF", "failed")
        tracker = self.manager.agent_windows
        tracker.managed[first["id"]] = dict(first, alias="工程", closed=True)
        tracker.snapshot = [tracker.managed[first["id"]]]
        self.manager.refresh_message_counts()
        self.assertEqual(tracker.snapshot[0]["messageCount"], 1)
        search = lambda **kw: self.manager.window_messages({"operation": "search", **kw})["items"]
        self.assertEqual(search(query="工程 中文 abc %_")[0]["id"], mid)
        self.assertEqual(search(window=second["id"], query="abc"), [])
        self.assertEqual(search(mode="attention")[0]["status"], "failed")
        self.assertEqual(len(search(window=first["id"])), 1)
        self.assertTrue(tracker.forget(first["id"]))
        self.manager.window_messages({"operation": "favorite", "id": mid, "value": True})
        self.assertEqual(pm.MessageHistory(self.root).search(mode="favorites")["items"][0]["id"], mid)
        self.assertEqual(search(query="old")[0]["id"], mid)
        with self.assertRaisesRegex(pm.ManagerError, "invalid_request"):
            self.manager.window_messages({"operation": "delete", "id": mid})
        self.manager.window_messages({"operation": "delete", "id": mid, "confirmed": True})
        self.assertEqual(search(window=first["id"]), [])
        self.assertEqual((self.root / pm.CONFIG).read_bytes(), self.initial)

    def test_codex_history_replies_use_index_and_survive_restart_and_shared_deletion(self):
        from wt_sessions import session_file
        sid, key = str(uuid.uuid4()), uuid.uuid4().hex
        home = self.root / "profile"
        folder = home / "sessions" / "2026" / "12" / "10"
        folder.mkdir(parents=True)
        target = dict(id=key, profile=["codex", str(home)], closed=True, file="sample.bat",
                      started=1, hwnd=0, arguments="resume " + sid)
        tracker = self.manager.agent_windows
        tracker.managed[key] = target
        tracker.scan()
        h = self.manager.history
        first = h.record(target, "first question", "sent")
        second = h.record(target, "follow up", "sent")
        h.record(target, "failed", "failed")
        h.record(target, "duplicate", "uncertain")
        h.record(target, "duplicate", "sent")
        file = folder / ("new-" + sid + ".jsonl")
        file.touch()
        (folder / ("old-" + sid + ".jsonl")).touch()
        self.assertIsNone(session_file("codex", str(home), sid))
        db = sqlite3.connect(home / "state_5.sqlite")
        db.execute("CREATE TABLE threads (id TEXT,rollout_path TEXT)")
        db.execute("INSERT INTO threads VALUES(?,?)", (sid, str(file)))
        db.commit()
        db.close()
        stamp = pm.datetime.now().astimezone().isoformat()
        def line(kind, **fields):
            return json.dumps(dict(type=kind, timestamp=stamp, payload=fields)) + "\n"
        def prompt(text):
            return line("response_item", type="message", role="user", content=[dict(type="input_text", text=text)])
        file.write_text(line("session_meta", id=sid) + line("event_msg", type="task_started", turn_id="a") +
                        prompt("first question") + prompt("follow up") +
                        line("response_item", type="message", role="assistant", phase="commentary",
                             content=[dict(type="output_text", text="hidden progress")]), encoding="utf8")
        self.manager.reply_sync.sync_once()
        self.assertFalse(h.search(mode="replies")["items"])
        reader = next(iter(self.manager.reply_sync.readers.values()))
        previous = reader.offset
        with file.open("a", encoding="utf8") as stream:
            stream.write(line("event_msg", type="task_complete", turn_id="a", last_agent_message="Final 例子"))
            stream.write(line("event_msg", type="task_started", turn_id="b") + prompt("duplicate") +
                         line("event_msg", type="task_complete", turn_id="b", last_agent_message="ambiguous"))
        self.manager.reply_sync.sync_once()
        self.assertGreater(reader.offset, previous)
        self.assertNotIn("a", reader.answers)
        self.assertGreater(tracker.snapshot[0]["historyVersion"], 0)
        self.assertNotIn("Final", str(tracker.snapshot))
        self.assertEqual(len(h.search(mode="replies", query="final 例")["items"]), 2)
        self.assertFalse(h.search(query="hidden progress")["items"])
        self.assertEqual(h.quote(first, reply=True), "Final 例子")
        self.assertEqual(h.quote(second), "follow up")
        self.assertTrue(tracker.forget(key))
        h.change(first)
        self.assertEqual(pm.MessageHistory(self.root).quote(second, reply=True), "Final 例子")
        h.change(second)
        with h.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM responses").fetchone()[0], 0)
        self.assertTrue(file.exists())

    def test_claude_gemini_session_identity_tools_and_stream_resume(self):
        from wt_sessions import SessionReader, fingerprint, millis, session_file
        sid = str(uuid.uuid4())
        timestamp = "2026-12-18T10:15:00Z"
        question = [(1, fingerprint("Q"), millis(timestamp))]
        for agent, relative in [("claude", f"projects/demo/{sid}.jsonl"),
                                ("gemini", f".gemini/tmp/proj/chats/session-date-{sid[:8]}.jsonl")]:
            file = self.root / relative
            file.parent.mkdir(parents=True)
            if agent == "claude":
                events = [
                    dict(type="user", sessionId=sid, message={"content": "Q"}),
                    dict(type="assistant", sessionId=sid, isSidechain=True,
                         message={"stop_reason": "end_turn", "content": "wrong"}),
                    dict(type="user", sessionId=sid, message={"content": [{"type":"tool_result"}]}),
                    dict(type="assistant", sessionId=sid, message={"stop_reason":"end_turn", "content":[
                        {"type":"thinking", "text":"hidden"}, {"type":"text","text":"answer"}]})]
            else:
                events = [dict(sessionId=sid), dict(type="user", content=[{"text":"Q"}]),
                          dict(type="gemini", toolCalls=[{}], content="tool"),
                          dict(type="gemini", content="answer", thoughts=["hidden"])]
            raw = "".join(json.dumps(dict(item, timestamp=timestamp)) + "\n" for item in events).encode()
            file.write_bytes(raw[:-5])
            self.assertEqual(session_file(agent, str(self.root), sid), file)
            reader = SessionReader(agent, sid, file)
            self.assertFalse(reader.read(question))
            with file.open("ab") as stream:
                stream.write(raw[-5:])
            self.assertEqual(reader.read(question)[1][2], "answer")
            runtime = uuid.uuid4().hex
            windows = self.manager.agent_windows
            windows.managed[agent] = dict(embeddedId=runtime, profile=[agent,str(self.root)], arguments="")
            lookup = dict(operation="previous-prompt", id=runtime, latest=True)
            self.assertFalse(self.manager.terminal_action(lookup))
            windows.state_path(runtime).with_suffix(".reply.json").write_text(
                json.dumps(dict(agent=agent,session=sid)),encoding="utf8")
            turn = self.manager.terminal_action(lookup)
            self.assertEqual((turn["prompt"],turn["answer"]),("Q","answer"))
            self.assertNotIn("previous",turn)
            self.assertEqual(self.manager.terminal_action(dict(operation="previous-prompt",id=runtime,key=turn["key"])),turn)
            windows.managed[agent]["arguments"] = "--resume " + str(uuid.uuid4())
            self.assertFalse(self.manager.terminal_action(lookup))
            self.assertFalse(SessionReader(agent, sid, file).read([(1, fingerprint("Q"), 2)]))
            self.assertIsNone(session_file(agent, str(self.root), "../secret"))

    def test_legacy_gemini_rechecks_same_file_for_new_requests_and_rewrites(self):
        from wt_sessions import SessionReader, fingerprint, millis
        sid = str(uuid.uuid4())
        stamp = "2026-12-18T10:15:00Z"
        path = self.root / "session.json"
        events = [dict(type="user", timestamp=stamp, content="One"),
                  dict(type="gemini", timestamp=stamp, content="First answer"),
                  dict(type="user", timestamp=stamp, content="Two")]
        path.write_text(json.dumps(dict(sessionId=sid, messages=events)), encoding="utf8")
        requests = [(1, fingerprint("One"), millis(stamp))]
        reader = SessionReader("gemini", sid, path)
        self.assertEqual(reader.read(requests)[1][2], "First answer")
        requests.append((2, fingerprint("Two"), millis(stamp)))
        self.assertEqual(reader.read(requests)[1][2], "First answer")
        self.assertEqual(reader.pending, {2})
        events.append(dict(type="gemini", timestamp=stamp, content="Second answer"))
        path.write_text(json.dumps(dict(sessionId=sid, messages=events)), encoding="utf8")
        self.assertEqual(reader.read(requests)[2][2], "Second answer")

    def test_agy_reply_only_decodes_completed_visible_steps(self):
        from wt_sessions import SessionReader, fingerprint
        def number(n):
            return bytes([n]) if n < 128 else bytes([(n & 127) | 128]) + number(n >> 7)
        def proto(*pairs):
            return b"".join(number(k * 8) + number(v) if isinstance(v, int)
                            else number(k * 8 + 2) + number(len(v)) + v for k, v in pairs)
        path = self.root / "session.db"
        sid = str(uuid.uuid4())
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE trajectory_meta(cascade_id TEXT)")
        db.execute("INSERT INTO trajectory_meta VALUES(?)", (sid,))
        db.execute("CREATE TABLE steps(idx,step_type,status,step_format,step_payload)")
        for idx, (kind, data) in enumerate([(14, proto((2,b"Q"))),
                (15,proto((1,b"tool"), (7,b"call"), (8,b"tool"))),
                (15,proto((1,b"visible"), (3,b"not visible"), (8,b"visible")))]):
            timestamp = proto((1, 1700000000))
            payload = proto((1,kind),(4,3),(5,proto((1,timestamp))),
                            (19 if kind == 14 else 20,data))
            db.execute("INSERT INTO steps VALUES(?,?,3,0,?)", (idx,kind,payload))
        db.commit()
        db.close()
        reader = SessionReader("antigravity", sid, path)
        prompts = [(2, fingerprint("Q"), 1700000000000)]
        self.assertEqual(reader.read(prompts)[2][2], "visible")
        self.assertEqual(reader.offset, 3)
        runtime = uuid.uuid4().hex
        self.manager.agent_windows.managed["agy"] = dict(embeddedId=runtime, profile=["antigravity",""],
                                                        arguments="--resume " + sid)
        with patch("terminal_history.session_file",return_value=path) as find:
            turn = self.manager.terminal_action(dict(operation="previous-prompt",id=runtime,latest=True))
            find.assert_called_once_with("antigravity","",sid)
            self.assertEqual((turn["prompt"],turn["answer"]),("Q","visible"))
        with self.assertRaises(ValueError):
            SessionReader("antigravity", str(uuid.uuid4()), path).read(prompts)

    @unittest.skipUnless(os.name == "nt", "Windows GDI+")
    def test_reply_image_preview_restricted_to_local_project(self):
        from wt_sessions import reply_images
        folder = self.root / "demo"
        folder.mkdir()
        image = folder / "demo.png"
        image.write_bytes((pm.ROOT / "static/img/codex.png").read_bytes())
        (self.root / "outside.png").write_bytes(image.read_bytes())
        answer = "![inside](demo.png) ![off](../outside.png) ![off](https://invalid/test.png)"
        pictures = reply_images(answer, str(folder), self.root)
        self.assertEqual([p[0] for p in pictures], [str(image)])
        h = self.manager.history
        target = {"id": uuid.uuid4().hex}
        mid = h.record(target, "Q", "sent")
        h.attach(target["id"], {mid:("turn","codex",answer,1234)}, {"turn":pictures})
        picture = h.search(mode="images")["items"][0]["reply"]["images"][0]
        self.assertEqual(h.image(picture["id"], "original", True)[0], image.read_bytes())
        h.change(mid)
        with self.assertRaises(LookupError):
            h.image(picture["id"], "thumbnail", True)
        self.assertTrue(image.exists())

    def test_history_cursor_and_literal_search(self):
        target = {"id": uuid.uuid4().hex}
        for n in range(32):
            self.manager.history.record(target, f"message {n}", "uncertain")
        first = self.manager.history.search()
        self.assertTrue(first["more"])
        self.manager.history.record(target, "new", "sent")
        second = self.manager.history.search(before=first["items"][-1]["id"])
        self.assertEqual([row["body"] for row in second["items"]], ["message 1", "message 0"])
        self.assertFalse(second["more"])
        self.assertEqual(self.manager.history.search(query="%")["items"], [])

    def test_history_filters_count_distinct_replies_and_include_removed_windows(self):
        history = self.manager.history
        one = {"id": uuid.uuid4().hex, "alias": "工作台", "title": "main"}
        two = {"id": uuid.uuid4().hex, "alias": "Docs", "title": "session"}
        ids = [history.record(one, f"第{i}条", "sent") for i in range(2)]
        history.attach(one["id"], {mid: ("shared", "codex", "ＷＴ 窗口 data-set", 2500) for mid in ids}, {})
        pending = history.record(two, "no response", "sent")
        history.record(two, "failed", "failed")
        self.manager.agent_windows.managed[two["id"]] = dict(two, profile=["claude", "demo"])
        with history.connection() as db:
            db.execute("UPDATE messages SET created=1000 WHERE id=?", (ids[0],))

        def search(**filters):
            return self.manager.window_messages(dict(operation="search", summary=True, **filters))

        result = search(query="dataset WT窗口 工作台", agent="codex")
        self.assertEqual(result["counts"], dict(messages=2, replies=1, windows=1))
        self.assertEqual({row["id"] for row in result["windows"]}, {one["id"], two["id"]})
        self.assertEqual(search(since=2000)["counts"], dict(messages=3, replies=1, windows=2))
        self.assertEqual(search(agent="claude", mode="unlinked")["items"][0]["id"], pending)
        self.assertEqual(search(agent="claude", mode="attention")["counts"]["messages"], 1)
        self.assertFalse(search(window=one["id"], agent="claude")["items"])
        self.assertEqual(search(before=ids[1])["counts"]["messages"], 4)
        for bad in (dict(agent="other"), dict(agent=[]), dict(since=True), dict(since=-1), dict(mode="old")):
            with self.assertRaisesRegex(pm.ManagerError, "invalid_request"):
                search(**bad)

    @unittest.skipUnless(os.name == "nt", "Windows terminal input")
    def test_composer_keeps_row_and_editor_active_during_pointer_travel(self):
        from unittest.mock import Mock
        from wt_composer import Composer
        editor = Composer.__new__(Composer)
        editor.target = {"rowBounds": [-510, 110, -40, 200]}
        editor.layout = {}
        editor.root = root = Mock()
        root.winfo_rootx.return_value, root.winfo_rooty.return_value = 50, 100
        root.winfo_width.return_value, root.winfo_height.return_value = 500, 200
        editor.busy = editor.gesture = False
        editor.dismiss = None
        editor.attachments = Mock(viewer=None)
        editor.hide, editor.desktop, editor.wrapper = Mock(), Mock(), 123
        editor.desktop.active_window.return_value = 123

        def move(x, y=120):
            root.winfo_pointerxy.return_value = (x, y)
            editor.on_leave(None)

        move(-500)
        move(-41)
        root.after.assert_not_called()
        move(-40)
        root.after.assert_called_once_with(300, editor.dismiss_if_outside)
        move(10)
        self.assertEqual(root.after.call_count, 1)
        move(-110)
        root.after_cancel.assert_called_once()
        move(15)
        move(70)
        self.assertIsNone(editor.dismiss)
        move(650)
        root.winfo_pointerxy.return_value = (-150, 156)
        editor.dismiss_if_outside()
        editor.hide.assert_not_called()
        move(-150, 201)
        editor.dismiss_if_outside()
        editor.hide.assert_called_once_with(restore=True)

    @unittest.skipUnless(os.name == "nt", "Windows terminal input")
    def test_composer_pin_cancels_dismissal_and_preserves_each_windows_layout(self):
        from unittest.mock import Mock
        from wt_composer import Composer
        editor = Composer.__new__(Composer)
        editor.root = root = Mock()
        editor.target = {"id": "first", "english": False}
        editor.layout_path = self.root / "layout.json"
        editor.layout = {"position": [40, 60], "size": [420, 190]}
        editor.layouts = {"second": {"position": [120, 90]}}
        editor.dismiss = "closing"
        editor.pointer_timer = "tracking"
        editor.busy = editor.gesture = False
        editor.attachments = Mock(viewer=None)
        editor.pin_button, editor.pin_hint, editor.text = Mock(), Mock(), Mock()
        editor.owns_target = Mock(return_value=True)
        editor.pointer_inside = Mock(return_value=False)
        editor.hide = Mock()
        editor.toggle_pin()
        root.after_cancel.assert_any_call("closing")
        root.after_cancel.assert_any_call("tracking")
        editor.on_leave(None)
        editor.dismiss_if_outside()
        editor.hide.assert_not_called()
        self.assertIsNone(editor.dismiss)
        editor.text.focus_set.assert_called_once()
        saved = json.loads(editor.layout_path.read_text("utf8"))
        self.assertTrue(saved["first"]["pinned"])
        self.assertEqual(saved["second"], {"position": [120, 90]})
        editor.toggle_pin()
        root.after.assert_any_call(300, editor.dismiss_if_outside)
        saved = json.loads(editor.layout_path.read_text("utf8"))
        self.assertEqual(saved["first"], {"position": [40, 60], "size": [420, 190]})
        editor.toggle_pin()
        editor.owns_target.return_value = False
        editor.track_pointer()
        editor.hide.assert_called_once_with(restore=False)

    @unittest.skipUnless(os.name == "nt", "Windows terminal input")
    def test_native_draft_retries_on_dismiss_after_storage_failure(self):
        import io
        from unittest.mock import Mock
        from wt_composer import Composer

        editor = Composer.__new__(Composer)
        editor.history = self.manager.history
        identifier = uuid.uuid4().hex
        editor.target = {"id": identifier}
        editor.text, editor.toast = Mock(), Mock()
        editor.text.get.return_value = "draft"
        editor.text.index.return_value = "1.3"
        editor.drafts, editor.unsaved_drafts, editor.draft_timer = {}, set(), None
        with patch("sys.stdout", new=io.StringIO()) as output:
            with patch.object(editor.history, "save_draft", side_effect=sqlite3.OperationalError("busy")):
                editor.persist_draft()
            self.assertEqual(editor.drafts[identifier], ("draft", "1.3"))
            self.assertIn(identifier, editor.unsaved_drafts)
            editor.persist_draft()
            self.assertEqual(editor.history.draft(identifier), ("draft", "1.3"))
            self.assertFalse(editor.unsaved_drafts)
            self.assertEqual(json.loads(output.getvalue()), {"id": identifier, "draft": True})
            editor.history.record(editor.target, "draft", "sent")
            with patch.object(editor.history, "save_draft") as save:
                editor.persist_draft(keep=False, already_cleared=True)
                save.assert_not_called()
            self.assertFalse(editor.drafts)
            self.assertFalse(editor.history.draft_ids())

    @unittest.skipUnless(os.name == "nt", "Windows terminal input")
    def test_native_composer_reports_counts_without_sending_message_text_to_event_stream(self):
        import io
        from types import SimpleNamespace
        from wt_composer import Composer

        target = {"id": uuid.uuid4().hex, "title": "Demo", "alias": "Window"}
        editor = Composer.__new__(Composer)
        editor.history = self.manager.history
        editor.target = target
        editor.submission = "private text"
        self.manager.agent_windows.snapshot = [target]
        with patch("sys.stdout", new=io.StringIO()) as output:
            editor.record_submission("sent")
            editor.record_submission("uncertain")
            self.assertEqual(json.loads(output.getvalue()), {"id": target["id"], "history": True})
            process = SimpleNamespace(stdout=io.BytesIO(output.getvalue().encode()))
        self.manager.window_composer = process
        self.manager.watch_composer_drafts(process)
        self.assertEqual(self.manager.agent_windows.snapshot[0]["messageCount"], 1)
        self.assertNotIn("private text", str(self.manager.agent_windows.snapshot))
        self.assertEqual(self.manager.history.search()["items"][0]["status"], "sent")

    def test_inline_editor_protects_drafts_and_refuses_duplicate_or_recycled_targets(self):
        from unittest.mock import Mock
        manager = self.manager
        tracker = manager.agent_windows
        tracker.desktop = Mock()
        tracker.desktop.get_property.return_value = None
        tracker.desktop.owns.return_value = True
        identifier, other = uuid.uuid4().hex, uuid.uuid4().hex
        for hwnd, key in enumerate([identifier, other], 1):
            tracker.managed[key] = dict(id=key, hwnd=hwnd, file="QA.bat", started=1)
        tracker.snapshot = list(tracker.managed.values())
        tracker.history_observer = Mock()

        def call(op, **args):
            return manager.window_messages(dict(operation=op, window=identifier, **args))

        draft = call("draft")
        text = "first line\n中文"
        saved = call("save-draft", text=text, revision=draft["revision"], caret="2.2")
        with self.assertRaisesRegex(pm.ManagerError, "chat_conflict"):
            call("save-draft", text="old", revision=draft["revision"], caret="1.3")
        self.assertEqual(manager.history.draft(identifier), (text, "2.2"))
        self.assertNotIn("first line", json.dumps(tracker.snapshot))
        with patch.object(manager, "deliver_inline") as deliver:
            for invalid in ("", "\n", "xx\t", "a"*4001):
                with self.assertRaisesRegex(pm.ManagerError, "chat_invalid"):
                    call("send", text=invalid, token=draft["token"])
            tracker.managed[identifier]["stateToken"] = uuid.uuid4().hex
            with self.assertRaisesRegex(pm.ManagerError, "chat_changed"):
                call("send", text=text, token=saved["token"])
            token = call("draft")["token"]
            with patch.object(tracker, "composing", return_value=True):
                with self.assertRaisesRegex(pm.ManagerError, "chat_busy"):
                    call("send", text=text, token=token)
            deliver.assert_not_called()
            for status in ["failed", "uncertain"]:
                deliver.return_value = status
                self.assertEqual(call("send", text=text, token=token)["status"], status)
                self.assertEqual(manager.history.draft(identifier)[0], text)

            def finish(row, value):
                self.assertEqual((row["id"], value), (identifier, text))
                with self.assertRaisesRegex(pm.ManagerError, "chat_busy"):
                    call("send", text=value, token=token)
                manager.window_messages(dict(operation="save-draft", window=other, text="parallel",
                                             caret="1.8", revision=draft["revision"]))
                return "sent"
            deliver.side_effect = finish
            result = call("send", text=text, token=token)
            self.assertEqual(result["status"], "sent")
            with self.assertRaisesRegex(pm.ManagerError, "chat_conflict"):
                call("send", text=text, token=token)
        self.assertEqual(manager.history.draft_ids(), {other})
        self.assertEqual(tracker.history_observer.call_count, 3)
        manager.history.attach(identifier, {result["id"]: ("reply", "codex", "answer", 42)}, {})
        tracker.managed[identifier]["replyAt"] = 42
        recent = call("conversations")["items"]
        self.assertEqual(len(recent), 1)
        self.assertEqual((recent[0]["snippet"], recent[0]["answer"], recent[0]["unread"]), (text, "answer", 1))
        call("read", at=41)
        self.assertNotIn("replySeenAt", tracker.managed[identifier])
        call("read", at=42)
        self.assertEqual(tracker.managed[identifier]["replySeenAt"], 42)

    @unittest.skipUnless(os.name == "nt", "Windows image codecs")
    def test_inline_editor_paste_and_draft_image_scope(self):
        from unittest.mock import Mock
        tracker = self.manager.agent_windows
        tracker.desktop = Mock()
        tracker.desktop.get_property.return_value = None
        identifier = uuid.uuid4().hex
        tracker.managed[identifier] = dict(id=identifier, hwnd=1, file="QA.bat")
        def call(op, **args):
            return self.manager.window_messages(dict(operation=op, window=identifier, **args))
        draft = call("draft")
        image = (pm.ROOT / "static/img/codex.png").read_bytes()
        with patch("wt_composer.clipboard_file_paths", return_value=[]), \
                patch("wt_composer.clipboard_png_bytes", return_value=image):
            path, = call("paste-files", token=draft["token"])["paths"]
        self.assertTrue(Path(path).is_relative_to(self.root / "data/screenshots"))
        with self.assertRaisesRegex(pm.ManagerError, "message_image_missing"):
            call("draft-image", path=path)
        data = call("save-draft", text='"' + path + '"', caret="1.0", revision=draft["revision"])
        self.assertEqual(data["images"], [path])
        self.assertEqual(call("draft-image", path=path)[1], "image/png")
        with patch("wt_images.reveal_image") as reveal:
            call("draft-image", action="reveal", path=path)
            reveal.assert_called_once_with(path)
        call("save-draft", text="", caret="1.0", revision=data["revision"])
        self.assertEqual(Path(path).read_bytes(), image)

    def test_background_agent_requires_unique_matching_process_tree(self):
        import wt_delivery as delivery
        programs = {1: ("PowerShell.exe", 0), 2: ("cmd.exe", 1), 3: ("node.exe", 2),
                    4: ("codex.exe", 3), 5: ("claude.exe", 4), 6: ("agy.exe", 8), 8: ("pwsh.exe", 0)}
        info = {pid: dict(Name=name, ParentProcessId=parent) for pid, (name, parent) in programs.items()}
        self.assertEqual(delivery.agent_chain(info, 1, "codex"), [4, 3, 2, 1])
        self.assertEqual(delivery.agent_chain(info, 8, "antigravity"), [6, 8])
        self.assertIsNone(delivery.agent_chain(info, 1, "claude"))
        self.assertIsNone(delivery.agent_chain(info, 2, "codex"))
        info[7] = dict(Name="CODEX.EXE", ParentProcessId=1)
        self.assertIsNone(delivery.agent_chain(info, 1, "codex"))
        info[7]["Name"] = "agy.exe"
        self.assertIsNone(delivery.agent_chain(info, 1, "codex"))
        self.assertIsNone(delivery.background_agent(dict(profile=["gemini", "qa"])))
        self.assertTrue(delivery.valid_submission("文本🙂\n" * 1000))
        for value in ("", " " * 4, "x" * 4001, "\ud800", "\x1b[201~", "a\rb", "\t", None):
            self.assertFalse(delivery.valid_submission(value))

    def test_background_submit_checks_again_before_enter_and_never_replays(self):
        from unittest.mock import Mock
        import wt_delivery as delivery
        for checks, writes, expected in (
            ([False], [], "failed"), ([True, False], [True], "uncertain"),
            ([True, OSError()], [True], "uncertain"), ([True], [False], "uncertain"),
            ([True, True], [True, False], "uncertain"), ([True, True], [True, True], "sent")
        ):
            console = Mock()
            console.check.side_effect = checks
            console.write.side_effect = writes
            with patch.object(delivery.time, "sleep") as pause:
                self.assertEqual(delivery.submit(console, "中文🙂\nline two"), expected)
            self.assertEqual(console.check.call_count, len(checks))
            self.assertEqual(console.write.call_count, len(writes))
            console.close.assert_called_once()
            if writes:
                paste = console.write.call_args_list[0].args[0]
                chars = b"".join(e.key.char.to_bytes(2, "little") for e in paste)
                self.assertEqual(chars.decode("utf-16-le"), "\x1b[200~中文🙂\rline two\x1b[201~")
            if len(checks) == 2:
                pause.assert_called_once_with(delivery.ENTER_DELAY)
            if len(writes) == 2:
                keys = console.write.call_args_list[1].args[0]
                self.assertEqual([(e.key.vk, e.key.down) for e in keys], [(13, 1), (13, 0)])

    def test_background_console_rejects_changed_agent_shell_and_confirmation(self):
        from unittest.mock import Mock
        import wt_delivery as delivery
        console = delivery.Console.__new__(delivery.Console)
        pin = dict(console=25, chain=[[4, 123], [1, 987]])
        console.job = dict(id=uuid.uuid4().hex, hwnd=15, agent="codex", pin=pin)
        console.handle = 100
        console.desktop = Mock()
        console.window = Mock(return_value=25)
        console.prompt_clear = Mock(return_value=True)
        def members(values, size):
            values[0], values[1] = 4, 1
            return 2
        console.members = members
        console.get_mode = Mock(return_value=True)
        with patch.object(delivery, "identify", return_value=pin) as lookup:
            self.assertTrue(console.check())
            lookup.return_value = dict(pin, chain=[[4, 124], [1, 987]])
            self.assertFalse(console.check())
            lookup.return_value = pin
            console.prompt_clear.return_value = False
            self.assertFalse(console.check())
            console.prompt_clear.return_value = True
            console.get_mode.side_effect = lambda _, mode: setattr(mode._obj, "value", 6) or True
            self.assertFalse(console.check())
            console.get_mode.side_effect = None
            console.members = lambda values, size: 0
            self.assertFalse(console.check())
        for line in ("  Enter to confirm · Esc to cancel", "❯ 1. Yes, proceed", "❯ 1. Yes", "› Allow once",
                     "按回车确认", "Select login method"):
            self.assertRegex(line, delivery.PROMPT_HINT)
        self.assertNotRegex("› explain how to press Enter to confirm\n? for shortcuts", delivery.PROMPT_HINT)

    def test_background_native_and_web_sends_share_only_the_target_lock(self):
        import io
        from unittest.mock import Mock
        import wt_delivery as delivery
        m = self.manager
        tracker = m.agent_windows
        tracker.desktop = Mock()
        tracker.desktop.owns.return_value = True
        tracker.desktop.get_property.return_value = None
        a, b = uuid.uuid4().hex, uuid.uuid4().hex
        for hwnd, key, agent in [(1, a, "codex"), (2, b, "claude")]:
            tracker.managed[key] = dict(id=key, hwnd=hwnd, file="QA.bat", started=1, profile=[agent, "qa"])
            m.history.save_draft(key, "message " + key)
        tracker.snapshot = list(tracker.managed.values())
        tracker.history_observer = Mock()
        process = m.window_composer = Mock()
        process.poll.return_value = None
        process.stdin = io.BytesIO()
        tokens = {key: m.chat_token(tracker.managed[key]) for key in (a, b)}
        def send(key):
            return m.window_messages(dict(operation="send", window=key, token=tokens[key], text="message " + key))
        def deliver(desktop, row, text):
            self.assertEqual(text, "message " + row["id"])
            self.assertTrue(tracker.delivery_busy(a))
            if row["id"] == b:
                self.assertTrue(tracker.delivery_busy(b))
                return "uncertain"
            with self.assertRaisesRegex(pm.ManagerError, "chat_busy"):
                send(a)
            self.assertEqual(send(b)["status"], "uncertain")
            return "sent"
        update = dict(id=a, job=uuid.uuid4().hex, token=tokens[a], revision=m.history.revision("message " + a))
        with patch.object(delivery, "deliver", side_effect=deliver) as worker:
            m.send_composer_draft(process, dict(update, revision="stale"))
            worker.assert_not_called()
            m.send_composer_draft(process, update)
            m.send_composer_draft(process, update)
            self.assertEqual(worker.call_count, 2)
            tracker.managed[b]["profile"] = ["gemini", "qa"]
            with self.assertRaisesRegex(pm.ManagerError, "chat_changed"):
                send(b)
        tracker.desktop.active_window.assert_not_called()
        statuses = [json.loads(line)["status"] for line in process.stdin.getvalue().splitlines()]
        self.assertEqual(statuses, ["failed", "sent", "failed"])
        self.assertEqual(m.history.draft_ids(), {b})
        self.assertFalse(tracker.delivering)
        self.assertFalse(any(item["delivering"] for item in tracker.snapshot))

    def test_inline_worker_rechecks_focus_and_only_returns_to_the_original_browser(self):
        from unittest.mock import Mock
        from wt_composer import TerminalDelivery
        delivery = TerminalDelivery.__new__(TerminalDelivery)
        delivery.target = {"hwnd": 11}
        delivery.is_active = Mock(side_effect=[True, True, True, False])
        delivery.paste_terminal = Mock(return_value=True)
        with patch("wt_composer.pane_signature", return_value="visible"), patch("wt_composer.time.sleep"), \
                patch("wt_composer.send_keys") as enter:
            self.assertEqual(delivery.deliver("sample"), "uncertain")
            enter.assert_not_called()
        tracker = self.manager.agent_windows
        tracker.desktop = desktop = Mock()
        desktop.get_property.return_value = None
        desktop.owner_executable.return_value = "msedge.exe"
        key = uuid.uuid4().hex
        row = tracker.managed[key] = {"id":key,"hwnd":11}
        with patch.object(tracker, "focus", return_value=True), patch("subprocess.run") as worker:
            worker.return_value = Mock(stdout=b"sent\n", returncode=0)
            desktop.active_window.side_effect = [10, 11, 10, 13]
            for _ in range(2):
                self.assertEqual(self.manager.deliver_inline(row, "draft text"), "sent")
            desktop.focus.assert_called_once_with(10)
            self.assertNotIn("draft text", str(worker.call_args.args))
            self.assertEqual(json.loads(worker.call_args.kwargs["input"])["hwnd"], 11)

    def test_history_quote_goes_only_to_selected_live_composer(self):
        tracker = self.manager.agent_windows
        first, destination = uuid.uuid4().hex, uuid.uuid4().hex
        mid = self.manager.history.record({"id": first}, "keep\nthis", "failed")
        tracker.managed[destination] = {"hwnd": 30, "file": "demo.bat", "alias": "Demo"}
        request = {"operation": "compose-window", "quoteId": mid, "id": destination, "x": 100, "y": 200}
        with patch.object(tracker, "desktop") as desktop, patch.object(self.manager, "send_window_composer") as send:
            desktop.focus.return_value = desktop.owns.return_value = True
            self.manager.manage_agent_script(request)
            output = send.call_args.args[0]
            self.assertEqual((output["id"], output["quote"]), (destination, "keep\nthis"))
            self.assertNotIn("submit", output)
            tracker.managed[destination]["closed"] = True
            with self.assertRaisesRegex(pm.ManagerError, "agent_window_closed"):
                self.manager.manage_agent_script(request)
            self.assertEqual(send.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Windows GDI+")
    def test_message_image_preview_reveal_change_and_removal(self):
        from wt_images import image_refs

        path = self.root / "测试 截图.png"
        path.write_bytes((pm.ROOT / "static" / "img" / "codex.png").read_bytes())
        other = self.root / "fake.jpg"
        other.write_text("ordinary text", "utf-8")
        self.assertFalse(image_refs(r"\\server\share\image.png"))
        history = self.manager.history
        body = f'截图 "{path}" {other}'
        mid = history.record({"id": uuid.uuid4().hex}, body, "sent")
        self.assertEqual(history.quote(mid), body)
        images = history.search(mode="images")["items"][0]["images"]
        self.assertEqual([i["path"] for i in images], [str(path)])
        key = images[0]["id"]
        thumb = history.image(key, "thumbnail")
        self.assertTrue(thumb[0].startswith(b"\x89PNG"))
        self.assertEqual(history.image(key, "original")[0], path.read_bytes())
        with patch("wt_messages.reveal_image") as show:
            self.manager.window_messages({"operation": "reveal", "id": key, "path": str(other)})
            show.assert_called_once_with(path)
        path.write_bytes((pm.ROOT / "static" / "img" / "gemini.png").read_bytes())
        for operation, identifier in [("reveal", key), ("original", key), ("quote", mid)]:
            with self.assertRaisesRegex(pm.ManagerError, "message_image_missing"):
                self.manager.window_messages({"operation": operation, "id": identifier})
        self.assertEqual(history.image(key, "thumbnail"), thumb)
        history.change(mid)
        self.assertTrue(path.is_file())
        with self.assertRaises(LookupError):
            history.image(key, "thumbnail")

    def test_state_coalesces_display_snapshots_but_revalidates_actions_and_config(self):
        data = {"processes": [], "listeners": [], "programs": []}
        with patch.object(self.manager, "network_snapshot", return_value=data) as read, \
                patch.object(self.manager, "agent_script_app_details", return_value={"paths": {}, "icons": {"editor": ""}}), \
                patch.object(pm.time, "monotonic", return_value=10) as clock:
            self.manager.state()
            self.manager.state()
            self.assertEqual(read.call_count, 1)
            self.manager.runtime()
            self.assertEqual(read.call_count, 2)
            (self.root / pm.CONFIG).write_bytes(self.initial + b" ")
            self.manager.state()
            self.assertEqual(read.call_count, 3)
            clock.return_value = 12
            self.manager.state()
            self.assertEqual(read.call_count, 4)

    def test_slow_snapshot_does_not_hold_edit_lock(self):
        started, resume = threading.Event(), threading.Event()
        def snapshot():
            started.set()
            resume.wait(4)
            return {}
        with patch.object(self.manager, "network_snapshot", side_effect=snapshot):
            with pm.ThreadPoolExecutor(max_workers=1) as workers:
                job = workers.submit(self.manager.state)
                try:
                    self.assertTrue(started.wait(2))
                    acquired = pm.LOCK.acquire(timeout=.5)
                    if acquired:
                        pm.LOCK.release()
                    self.assertTrue(acquired)
                finally:
                    resume.set()
                self.assertIn("status", job.result(timeout=10))

    @unittest.skipUnless(os.name == "nt", "Windows native network status")
    def test_native_listener_owner_and_powershell_fallback(self):
        import workbench_network as native
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            data = native.network_snapshot(self.root / pm.CONFIG)
            owner = self.manager.listener_for(data, *listener.getsockname())
            self.assertEqual(owner["OwningProcess"], os.getpid())
            self.assertFalse(data["processes"])
            self.assertTrue(any(row["ProcessId"] == os.getpid() for row in data["programs"]))
        with patch.object(native, "network_snapshot", side_effect=OSError()), \
                patch.object(self.manager, "powershell_network_snapshot", return_value={"fallback": True}):
            self.assertTrue(self.manager.network_snapshot()["fallback"])

    def test_diagnostics_record_slow_requests_without_private_data(self):
        diag = pm.Diagnostics(self.root, 1234)
        secret = "confidential-test-input"
        with patch.object(pm.time, "monotonic", return_value=100) as clock:
            diag.last_tick = 100
            with diag.request("GET", "/api/state?token=" + secret):
                clock.return_value = 103
                diag.last_tick = 102.9
                diag.tick()
                diag.dump("duplicate")
            with diag.request("POST", "/api/" + secret):
                clock.return_value = 105
            with diag.request("GET", "/api/agent-windows?token=" + secret):
                clock.return_value = 160
        contents = diag.path.read_text("utf-8")
        self.assertIn("reason=slow-request", contents)
        self.assertIn("slow request GET state elapsed=3000ms", contents)
        self.assertIn("slow request POST other", contents)
        self.assertNotIn("slow request GET agent-windows", contents)
        self.assertNotIn("duplicate", contents)
        self.assertNotIn(secret, contents)
        self.assertFalse(diag.active)

    def test_http_api_rejects_cross_origin_missing_token_and_file_reads(self):
        server = pm.LocalServer(("127.0.0.1", 0), pm.Handler)
        server.manager, server.token = self.manager, "test-token"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with opener.open(base + "/api/health") as response:
                self.assertEqual(json.load(response)["app"], "socks2vless-manager")
            with opener.open(base + "/api/session") as response:
                session = json.load(response)
            self.assertEqual(session["version"], pm.PRODUCT_VERSION)
            started = pm.datetime.fromisoformat(session["startedAt"])
            self.assertIsNotNone(started.tzinfo)
            self.assertLessEqual(started.timestamp(), time.time())
            with opener.open(base + "/api/session") as response:
                self.assertEqual(json.load(response)["startedAt"], session["startedAt"])
            for headers in ({"Content-Type": "application/json"},
                            {"Content-Type": "application/json", "X-Manager-Token": "test-token", "Origin": "https://example.com"}):
                req = urllib.request.Request(base + "/api/parse", data=b"{}", headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    opener.open(req)
                self.assertEqual(error.exception.code, 403)
            for path in ("/chain-new.json", "/backups/manifest.json", "/../chain-new.json", "/data/messages.db",
                         "/data/screenshots/test.png", "/api/window-messages"):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    opener.open(base + path)
                self.assertEqual(error.exception.code, 404)
            req = urllib.request.Request(base + "/api/window-messages", data=b'{"operation":"search"}',
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as error:
                opener.open(req)
            self.assertEqual(error.exception.code, 403)
            req = urllib.request.Request(base + "/api/parse", data=pm.encode_json({"line": "192.0.2.1:1080:u:p"}),
                                         headers={"Content-Type": "application/json", "X-Manager-Token": "test-token"})
            with opener.open(req) as response:
                self.assertEqual(json.load(response)["host"], "192.0.2.1")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_manager_launcher_reuses_existing_server(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        command = [sys.executable, str(pm.ROOT / "proxy-manager.py"), "--no-browser", "--root", str(self.root), "--port", str(port)]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, creationflags=pm.NO_WINDOW)
            try:
                for _ in range(50):
                    try:
                        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=.3) as response:
                            self.assertEqual(json.load(response)["root"], str(self.root.resolve()))
                        break
                    except OSError:
                        if process.poll() is not None:
                            output.seek(0)
                            self.fail(output.read().decode("utf-8", errors="replace"))
                        time.sleep(.05)
                else:
                    self.fail("Manager server did not start")
                second = subprocess.run(command, capture_output=True, timeout=5, creationflags=pm.NO_WINDOW)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertIn(b"already running", second.stdout)
                self.assertIsNone(process.poll())
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
