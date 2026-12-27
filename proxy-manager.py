"""Loopback-only Xray configuration manager. Python 3.11+, no dependencies."""
from __future__ import annotations

import argparse
import base64
import copy
import ctypes
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from agent_windows import (
    AgentWindows, WindowStream, WINDOW_ARGUMENT_AGENTS, managed_launcher, parse_launch_arguments, valid_window_emoji,
    valid_window_icon, window_marker,
)
from antigravity_acp import APP_DATA_DIR as ACP_DATA_DIR
from wt_messages import MessageHistory
import wt_delivery
from terminal_host import TerminalClient, dimensions, embedded_script
from terminal_history import TerminalHistory, terminal_navigation
from win_conpty import AVAILABLE as CONPTY_AVAILABLE
from wt_sessions import ReplySync
from workbench_safety import blockers
import workbench_data
import workbench_onboarding as onboarding
from workbench_diagnostics import Diagnostics, trace_event
from null_browser import (
    ASSOCSTR_EXECUTABLE, ASSOCSTR_PROGID, NullBrowser, NullBrowserError, is_null_browser, query_association,
)

ROOT = Path(__file__).resolve().parent
PRODUCT_VERSION = "v0.5.0"
CONFIG = "chain-new.json"
AGENT_CONFIG = "agent-homes.json"
AGENT_ENVIRONMENTS = "agent-environments.json"
AGENT_SCRIPT_APPS = "agent-script-apps.json"
AGENT_SCRIPT_DIRECTORY = "startWtByProxyBat"
NODE_NOTES = "node-notes.json"
NODE_DISPLAY = "node-display.json"
PROFILE_DIRECTORY = "agent-profiles"
LEGACY_PROFILE_BASE = Path(r"D:\AgentProfiles")
DEFAULT_PROFILE_BASE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AgentEnvironmentManager" / PROFILE_DIRECTORY
AGENTS = {"claude": ("Claude", "CLAUDE_CONFIG_DIR"),
          "codex": ("Codex", "CODEX_HOME"),
          "gemini": ("Gemini", "GEMINI_CLI_HOME"),
          "antigravity": ("Antigravity", None),
          "antigravity-acp": ("Antigravity-ACP", "GEMINI_HOME")}
PROFILE_PREFIXES = {"claude": ".claude", "codex": ".codex", "gemini": "gemini",
                    "antigravity-acp": "agy"}
DEFAULT_PORT = 18765
DEFAULT_CORE = Path(r"D:\v2rayN-With-Core\bin\Xray\xray.exe")
CORE_PATH_FILE = "chain-new.xray-path"
PRODUCT_NAME = "Agent环境管理器"
PRODUCT_ICON = ROOT / "static" / "img" / "ai-environment-manager.ico"
UPSTREAM_TAG = "v2rayn"
UPSTREAM_TEST_RESULTS = "upstream-test-results.json"
UPSTREAM_CLIENTS = {
    "v2rayn.exe": "v2rayN", "clash verge.exe": "Clash Verge Rev", "clash-verge.exe": "Clash Verge Rev",
    "clash-verge-service.exe": "Clash Verge Rev", "clash-verge-service-win.exe": "Clash Verge Rev",
    "mihomo.exe": "Mihomo", "verge-mihomo.exe": "Mihomo", "clash-meta.exe": "Mihomo",
    "sing-box.exe": "sing-box", "xray.exe": "Xray", "v2ray.exe": "V2Ray",
}
UPSTREAM_GUI_APPS = {"v2rayn.exe", "clash verge.exe", "clash-verge.exe"}
SCRIPT_PREFIX = "startWtByProxy-"
JOURNAL = ".proxy-manager-transaction.json"
TERMINAL_POLICY_SCRIPTS = ("use-proxy-new.ps1", "agent-login-isolation.ps1", "agent-window-session.ps1")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_BODY = 1024 * 1024
LOCK = threading.RLock()


class ManagerError(Exception):
    def __init__(self, code, detail="", status=400):
        self.code, self.detail, self.status = code, str(detail), status
        super().__init__(f"{code}: {detail}")


def encode_json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def atomic_write(path, data):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=".proxy-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run_process(args, timeout=30):
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout,
                                creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ManagerError("process_failed", str(exc)) from exc
    # PowerShell helper scripts explicitly emit UTF-8 to redirected stdout.
    output = (result.stdout + result.stderr).decode("utf-8-sig", errors="replace").strip()
    if result.returncode:
        raise ManagerError("process_failed", output or f"exit {result.returncode}")
    return output


def powershell(source, timeout=30):
    prefix = "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
    return run_process(["powershell", "-NoProfile", "-Command", prefix + source], timeout)


def terminal_tab_titles(handles):
    # When captions are set to the generic Windows Terminal name, read the active tab.
    numbers = ",".join(str(number) for number in sorted(handles))
    source = """
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$condition = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::TabItem)
$titles = @{}
foreach ($number in @(__HANDLES__)) {
    try {
        $window = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$number)
        foreach ($tab in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)) {
            $selection = $null
            if ($tab.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$selection) -and $selection.Current.IsSelected) {
                $titles[[string]$number] = $tab.Current.Name
                break
            }
        }
    } catch {}
}
ConvertTo-Json -InputObject $titles -Compress
"""
    try:
        titles = json.loads(powershell(source.replace("__HANDLES__", numbers), 2.5))
        return {int(hwnd): title for hwnd, title in titles.items() if isinstance(title, str)} if isinstance(titles, dict) else {}
    except (ManagerError, ValueError):
        return {}


def parse_ipip_location(output):
    match = re.fullmatch(r"当前\s*IP[：:]\s*(\S+)\s+来自于[：:]\s*([^\r\n]+)", output.strip())
    if not match:
        raise ManagerError("invalid_response")
    return ip_address(match[1]), match[2].strip()


def proxy_location(proxy, expected):
    output = run_process(["curl.exe", "--disable", "--proxy", proxy, "--noproxy", "localhost,127.0.0.1",
                          "--fail", "--silent", "--show-error", "--connect-timeout", "5", "--max-time", "12",
                          "https://myip.ipip.net"], 15)
    ip, location = parse_ipip_location(output)
    if ip != expected:
        raise ManagerError("invalid_response")
    return location


def windows_arguments(command):
    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_void_p
    count = ctypes.c_int()
    arguments = split(command, ctypes.byref(count))
    if not arguments:
        return []
    try:
        return arguments[:count.value]
    finally:
        free(arguments)


def executable_icon(executable):
    path = Path(executable)
    if not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive) or path.suffix.lower() != ".exe":
        return ""
    try:
        modified = path.stat().st_mtime_ns
    except OSError:
        return ""
    return read_executable_icon(str(path), modified)


@lru_cache(maxsize=32)
def read_executable_icon(path, _modified):
    # Reject executables without their own icon instead of returning the generic EXE icon.
    count_icons = ctypes.windll.shell32.ExtractIconExW
    count_icons.argtypes = (wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
    count_icons.restype = wintypes.UINT
    if count_icons(path, -1, None, None, 0) in (0, 0xFFFFFFFF):
        return ""
    source = """$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$icon = [System.Drawing.Icon]::ExtractAssociatedIcon($env:PROXY_DESK_ICON_EXE)
if ($null -eq $icon) { exit 1 }
$bitmap = $icon.ToBitmap()
$buffer = New-Object System.IO.MemoryStream
try {
    $bitmap.Save($buffer, [System.Drawing.Imaging.ImageFormat]::Png)
    [Console]::Write([Convert]::ToBase64String($buffer.ToArray()))
} finally {
    $buffer.Dispose()
    $bitmap.Dispose()
    $icon.Dispose()
}
"""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", source],
            env={**os.environ, "PROXY_DESK_ICON_EXE": path},
            capture_output=True, creationflags=NO_WINDOW, timeout=4, check=True,
        )
        encoded = result.stdout.decode("ascii").strip()
        if len(encoded) <= 32768 and base64.b64decode(encoded, validate=True).startswith(b"\x89PNG\r\n\x1a\n"):
            return encoded
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ""


def run_batch(path, timeout=50, core=None):
    # cmd's outer quote pair must reach cmd literally, rather than CRT \" escaping.
    environment = os.environ.copy()
    environment.pop("NoDefaultCurrentDirectoryInExePath", None)
    if core is not None:
        environment["PROXY_DESK_XRAY"] = str(core)
    command = f'cmd.exe /d /s /c ""{Path(path)}" < NUL"'
    try:
        # A background Xray may inherit extra handles from cmd/PowerShell.
        # Redirect to a file, never PIPE: an inherited pipe can prevent communicate() from returning.
        with tempfile.TemporaryFile() as output_file:
            result = subprocess.run(command, stdout=output_file, stderr=subprocess.STDOUT,
                                    timeout=timeout, creationflags=NO_WINDOW, env=environment)
            output_file.seek(0)
            output = output_file.read().decode("utf-8-sig", errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ManagerError("process_failed", str(exc)) from exc
    if result.returncode:
        raise ManagerError("process_failed", output or f"exit {result.returncode}")
    return output


def port_number(value):
    try:
        if isinstance(value, bool) or str(value) != str(int(value)):
            raise ValueError()
        number = int(value)
        if not 1 <= number <= 65535:
            raise ValueError()
        return number
    except (ValueError, TypeError):
        raise ManagerError("invalid_port", value)


def normalized_ip(value):
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return None
    return None if getattr(address, "scope_id", None) is not None else str(address)


def ip_address(value):
    result = normalized_ip(value)
    if result is None:
        raise ManagerError("invalid_ip", value)
    return result


def upstream_address(value):
    if not isinstance(value, str):
        raise ManagerError("invalid_host")
    host = value.strip()
    address = normalized_ip(host)
    if address:
        return address
    try:
        domain = host.encode("idna").decode("ascii").lower().removesuffix(".")
    except UnicodeError:
        raise ManagerError("invalid_host") from None
    if (len(domain) > 253 or re.fullmatch(r"[0-9.]+", domain) or
            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in domain.split("."))):
        raise ManagerError("invalid_host")
    return domain


def parse_node_line(line):
    line = str(line).strip()
    if line.startswith("["):
        match = re.fullmatch(r"\[([^]]+)]:(\d+):([^:]*):(.*)", line)
        if not match:
            raise ManagerError("invalid_node_line")
        host, port, user, password = match.groups()
    else:
        fields = line.split(":", 3)
        if len(fields) != 4:
            raise ManagerError("invalid_node_line")
        host, port, user, password = fields
    address = ip_address(host) if line.startswith("[") else upstream_address(host)
    return {"host": address, "port": port_number(port),
            "username": user, "password": password}


def agent_home_paths(value):
    if not isinstance(value, dict) or value.keys() - AGENTS.keys():
        raise ManagerError("invalid_agent_home")
    result = {}
    for agent, raw in value.items():
        if not isinstance(raw, str):
            raise ManagerError("invalid_agent_home")
        path = raw.strip()
        if not path:
            continue
        if (not PureWindowsPath(path).is_absolute() or
                any(c in path for c in '\r\n\x00<>"|?*') or
                ":" in path[2:]):
            raise ManagerError("invalid_agent_home", AGENTS[agent][1])
        result[agent] = path
    return result


def agent_script_name(launcher_stem, agent, home):
    directory = PureWindowsPath(home).name.lstrip(".")
    prefix = PROFILE_PREFIXES.get(agent, agent).lstrip(".")
    directory = re.sub(r"^" + re.escape(prefix) + r"(?:[-_ ]+|$)", "", directory, count=1, flags=re.IGNORECASE)
    suffix = f"-{directory}" if directory else ""
    return launcher_stem + f"-{AGENTS[agent][0]}{suffix}.bat"


def is_agent_export(name):
    labels = "|".join(re.escape(label) for label, _ in AGENTS.values())
    return bool(re.search(rf"-(?:{labels})(?:-.+)?\.bat$", name, re.IGNORECASE))


def agent_script_reference(filename):
    if not isinstance(filename, str) or any(character in filename for character in '\r\n\0"<>|?*:'):
        raise ManagerError("invalid_request")
    reference = PureWindowsPath(filename)
    if (reference.anchor or len(reference.parts) not in (1, 2)
            or (len(reference.parts) == 2 and reference.parts[0].casefold() != AGENT_SCRIPT_DIRECTORY.casefold())
            or not reference.name.casefold().startswith(SCRIPT_PREFIX.casefold()) or not is_agent_export(reference.name)):
        raise ManagerError("invalid_request")
    return reference


def host_port(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def normalize_note(note):
    if not isinstance(note, str) or len(note) > 500:
        raise ManagerError("invalid_note")
    return note.strip()


def update_node_note(notes, node_id, note):
    note = normalize_note(note)
    if note:
        notes[node_id] = note
    else:
        notes.pop(node_id, None)


def local_endpoint_text(inbound):
    """Format the local listener with its own credentials, if configured."""
    settings = inbound.get("settings") or {}
    accounts = settings.get("accounts")
    if accounts is None:
        accounts = settings.get("users") or []
    username, password = "", ""
    if inbound["protocol"] == "socks" and settings.get("auth") != "password":
        accounts = []
    elif inbound["protocol"] == "socks" and not accounts:
        return None
    if accounts:
        username = accounts[0].get("user", "")
        password = accounts[0].get("pass", "")
    return f"{host_port(inbound['listen'], inbound['port'])}:{username}:{password}"


class Manager:
    def __init__(self, root=ROOT, core=None, profile_base=DEFAULT_PROFILE_BASE):
        self.root = Path(root).resolve()
        self.core_override = Path(core).absolute() if core is not None else None
        self.profile_base = Path(profile_base)
        self.agent_script_dir = self.root / AGENT_SCRIPT_DIRECTORY
        self.backups = self.root / "backups"
        self.fresh_config = False
        self.null_browser = NullBrowser()
        self.upstream_verification = None
        self.window_composer = None
        self.terminals = TerminalClient(self.root)
        self.terminal_history = TerminalHistory()
        self.terminal_records_lock = threading.RLock()
        self.legacy_directory_check = 0
        self.recent_submissions = {}
        self.inline_delivery = threading.Lock()
        self.window_language = "zh"
        self.agent_windows = AgentWindows(self.root / ".proxy-manager-agent-windows.json",
                                          lambda path, data: atomic_write(path, encode_json(data)), terminal_tab_titles)
        self.agent_windows.reply_observer = self.notify_agent_reply
        attached = self.agent_windows.attached_terminals()
        if attached:
            try:
                active = self.terminals.call({"operation":"poll"})
                if "sessions" in active:
                    self.agent_windows.sync_terminals(active["sessions"], reconcile=attached)
            except (OSError, EOFError):
                pass  # A temporarily unavailable host must not release a live record.
        self.history = MessageHistory(self.root)
        self.reply_sync = ReplySync(self.agent_windows, self.history)
        self.node_display_cache = None
        self.display_snapshot_lock = threading.Lock()
        self.display_snapshot = None
        self.network_generation = 0
        self.diagnostics = None
        self.refresh_draft_flags()
        self.refresh_message_counts()
        # Complete a file rollback if an earlier save was interrupted.
        if (self.root / JOURNAL).exists():
            record = json.loads((self.root / JOURNAL).read_text("utf-8"))
            self.restore_files(record["backup"])
            (self.root / JOURNAL).unlink()

    def load(self):
        return json.loads((self.root / CONFIG).read_text("utf-8-sig"))

    def initialize_config(self):
        """Create an empty direct configuration on first run only."""
        config = {"log": {"loglevel": "warning"}, "inbounds": [],
                  "outbounds": [{"tag": UPSTREAM_TAG, "protocol": "freedom"}],
                  "routing": {"domainStrategy": "AsIs", "rules": []}}
        try:
            with (self.root / CONFIG).open("xb") as stream:
                stream.write(encode_json(config))
            self.fresh_config = True
        except FileExistsError:
            pass
        self.load()

    def node_credentials(self, payload):
        with LOCK:
            node = self.choose(self.model()["nodes"], payload.get("id"))
            return {key: node[key] for key in ("username", "password")}

    def local_endpoint(self, payload):
        with LOCK:
            entry = self.choose(self.model()["entries"], payload.get("id"))
            protocol = payload.get("protocol")
            if protocol not in ("http", "socks") or protocol not in entry["localEndpoints"]:
                raise ManagerError("not_found", status=404)
            return {"text": entry["localEndpoints"][protocol]}

    def manage_null_browser(self, payload):
        with LOCK:
            operation = payload.get("operation")
            try:
                if operation == "status":
                    status = self.null_browser.status()
                elif operation == "enable":
                    status = self.null_browser.prepare_enable()
                elif operation == "restore":
                    status = self.null_browser.guide_restore()
                elif operation == "open-log":
                    self.null_browser.open_log()
                    return {"opened": True}
                elif operation == "clear-log":
                    self.null_browser.clear_log()
                    return {"cleared": True}
                else:
                    raise ManagerError("invalid_request")
            except NullBrowserError as exc:
                raise ManagerError(str(exc)) from exc
            except OSError as exc:
                raise ManagerError("null_browser_operation_failed", exc) from exc
        status["icons"] = {}
        for protocol, association in status["current"].items():
            identifier = association["id"].casefold()
            if identifier and not is_null_browser(identifier):
                executable = query_association(protocol, ASSOCSTR_EXECUTABLE)
                if query_association(protocol, ASSOCSTR_PROGID).casefold() == identifier:
                    status["icons"][protocol] = executable_icon(executable)
        return status

    def terminal_script_policy(self, payload):
        with LOCK:
            paths = {name: self.root / name for name in TERMINAL_POLICY_SCRIPTS}
            if any(not path.resolve().is_relative_to(self.root) for path in paths.values()):
                raise ManagerError("invalid_request")
            literals = {name: "'" + str(path).replace("'", "''") + "'" for name, path in paths.items()}
            files = ", ".join(literals.values())
            inspect = (
                "$ErrorActionPreference = 'Stop'; "
                # Diagnose the policy inherited by a newly opened, ordinary terminal.
                "Remove-Item Env:PSExecutionPolicyPreference -ErrorAction SilentlyContinue; "
                "$scopes = @{}; Get-ExecutionPolicy -List | ForEach-Object { "
                "$scopes[[string]$_.Scope] = [string]$_.ExecutionPolicy }; "
                f"$marked = @(foreach ($file in @({files})) {{ "
                "if ((Get-Content -LiteralPath $file -Stream Zone.Identifier -ErrorAction SilentlyContinue) "
                r"-match '^\s*ZoneId\s*=\s*[34]\s*$') { [IO.Path]::GetFileName($file) } }); "
                "[pscustomobject]@{account=[Security.Principal.WindowsIdentity]::GetCurrent().Name; "
                "effective=[string](Get-ExecutionPolicy); scopes=$scopes; marked=$marked} | ConvertTo-Json -Compress"
            )
            observed = json.loads(powershell(inspect))
            scopes = observed["scopes"]
            group_managed = any(scopes[key] != "Undefined" for key in ("MachinePolicy", "UserPolicy"))
            policy = observed["effective"]
            change_policy = not group_managed and policy == "Restricted"
            blocked_files = [name for name in TERMINAL_POLICY_SCRIPTS if name in observed["marked"]]
            unblock = blocked_files if not group_managed and policy in ("Restricted", "RemoteSigned") else []
            status = {"account": observed["account"], "policy": policy, "groupManaged": group_managed,
                      "changePolicy": change_policy, "unblock": unblock,
                      "blocked": policy in ("Restricted", "AllSigned") or policy == "RemoteSigned" and bool(blocked_files)}
            confirmation = hashlib.sha256(encode_json(status)).hexdigest() if change_policy or unblock else None
            if "confirm" not in payload:
                return {**status, "confirmation": confirmation}
            if not confirmation or payload["confirm"] != confirmation:
                raise ManagerError("terminal_policy_changed", status=409)

            commands = ["$ErrorActionPreference = 'Stop'"]
            commands.extend(f"Unblock-File -LiteralPath {literals[name]}" for name in unblock)
            if change_policy:
                commands.extend((
                    "Remove-Item Env:PSExecutionPolicyPreference -ErrorAction SilentlyContinue",
                    "Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force",
                    "if ((Get-ExecutionPolicy) -ne 'RemoteSigned') { throw 'RemoteSigned is not effective' }",
                ))
            powershell("; ".join(commands))
            return {"repaired": True}

    def script_files(self):
        return sorted(self.root.glob(f"{SCRIPT_PREFIX}*.bat"))

    def revision(self):
        digest = hashlib.sha256()
        paths = [self.root / CONFIG, *self.script_files(), *sorted(self.agent_script_dir.glob(f"{SCRIPT_PREFIX}*.bat"))]
        paths.extend(self.root / name for name in (AGENT_CONFIG, NODE_NOTES, AGENT_ENVIRONMENTS, CORE_PATH_FILE)
                     if (self.root / name).exists())
        for path in paths:
            digest.update(path.name.encode("utf-8"))
            digest.update(path.read_bytes())
        return digest.hexdigest()

    def check_revision(self, revision):
        if revision != self.revision():
            raise ManagerError("stale_config", status=409)

    def node_notes(self):
        try:
            return json.loads((self.root / NODE_NOTES).read_text("utf-8-sig"))
        except FileNotFoundError:
            return {}

    def model(self, config=None, *, include_launchers=True):
        config = self.load() if config is None else config
        notes = self.node_notes()
        nodes, entries = [], []
        upstreams = {o.get("streamSettings", {}).get("sockopt", {}).get("dialerProxy")
                     for o in config.get("outbounds", [])}
        for outbound in config.get("outbounds", []):
            if outbound.get("protocol") != "socks" or outbound.get("tag") == UPSTREAM_TAG or outbound.get("tag") in upstreams:
                continue
            servers = outbound.get("settings", {}).get("servers", [])
            if len(servers) != 1 or len(servers[0].get("users", [])) > 1:
                continue
            server = servers[0]
            user = (server.get("users") or [{}])[0]
            nodes.append({"id": outbound["tag"], "host": server["address"],
                          "addressKey": upstream_address(server["address"]), "expectedIp": normalized_ip(server["address"]),
                          "port": server["port"], "username": user.get("user", ""),
                          "password": user.get("pass", ""), "note": notes.get(outbound["tag"], ""), "entries": []})
        node_map = {n["id"]: n for n in nodes}
        inbounds = {i.get("tag"): i for i in config.get("inbounds", [])}
        for rule in config.get("routing", {}).get("rules", []):
            if rule.get("outboundTag") not in node_map:
                continue
            # Only expose unconditional mappings; preserve advanced rules unchanged.
            if set(rule) - {"type", "inboundTag", "outboundTag"} or rule.get("type") != "field":
                continue
            tags = rule.get("inboundTag", [])
            selected = [inbounds[t] for t in tags if t in inbounds]
            socks = [i for i in selected if i.get("protocol") == "socks"]
            http = [i for i in selected if i.get("protocol") == "http"]
            if len(socks) != 1 or len(http) > 1 or len(selected) != len(socks) + len(http):
                continue
            listens = {normalized_ip(i.get("listen")) for i in selected}
            if len(listens) != 1 or None in listens or ipaddress.ip_address(next(iter(listens))).is_unspecified:
                continue
            # A shared inbound cannot be safely edited as an independent entry.
            if any(sum(t in r.get("inboundTag", []) for r in config["routing"]["rules"]) != 1 for t in tags):
                continue
            entry = {"id": socks[0]["tag"], "nodeId": rule["outboundTag"],
                     "kind": "terminal" if http else "socks", "tags": tags,
                     "localHost": next(iter(listens)),
                     "socksPort": socks[0]["port"], "httpPort": http[0]["port"] if http else None,
                     "socksNoAuth": socks[0].get("settings", {}).get("auth", "noauth") == "noauth",
                     "localEndpoints": {i["protocol"]: local_endpoint_text(i) for i in socks + http}}
            entries.append(entry)
            node_map[entry["nodeId"]]["entries"].append(entry["id"])
        stems = self.agent_launcher_stems(nodes, entries)
        agent_scripts = []
        paths = [*self.script_files(), *self.agent_script_dir.glob(f"{SCRIPT_PREFIX}*.bat")] if include_launchers else ()
        for path in paths:
            launcher = self.read_agent_launcher(path) if is_agent_export(path.name) else None
            if launcher:
                agent, _, _, info = launcher
                added_at = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
                agent_scripts.append((added_at, path, agent))
        agent_scripts.sort(key=lambda item: (item[0], str(item[1])))
        for entry in entries:
            if entry["kind"] == "terminal":
                identity = json.dumps([entry["nodeId"], entry["id"]]).encode()
                entry["launchKey"] = hashlib.sha256(identity).hexdigest()[:24]
            entry["launcherStem"] = stems.get(entry["id"])
            entry["agentScriptAgents"] = {str(path.relative_to(self.root)): agent for _, path, agent in agent_scripts
                                          if entry["launcherStem"] and path.name.startswith(entry["launcherStem"] + "-")}
            entry["agentScripts"] = list(entry["agentScriptAgents"])
        return {"nodes": nodes, "entries": entries,
                "unmanagedInbounds": len(inbounds) - sum(len(e["tags"]) for e in entries)}

    @staticmethod
    def agent_launcher_stems(nodes, entries):
        hosts = {}
        for node in nodes:
            host = node["addressKey"].replace(":", "_")
            if len(host) > 110:
                host = f"{host[:92]}-{hashlib.sha256(host.encode('ascii')).hexdigest()[:16]}"
            hosts[node["id"]] = host
        terminals = [e for e in entries if e["kind"] == "terminal"]
        names = {}
        for entry in terminals:
            host = hosts[entry["nodeId"]].replace(":", "_")
            same_host = [e for e in terminals if hosts[e["nodeId"]] == hosts[entry["nodeId"]]]
            suffix = f"-{entry['socksPort']}" if len(same_host) > 1 else ""
            names[entry["id"]] = f"{SCRIPT_PREFIX}{host}{suffix}"
        return names

    def open_folder(self, payload):
        folders = {"profiles": self.profile_base, "workbench": self.root, "agent-scripts": self.agent_script_dir}
        folder = payload.get("folder")
        if not isinstance(folder, str) or folder not in folders:
            raise ManagerError("invalid_request")
        path = folders[folder]
        if not path.is_dir():
            raise ManagerError("folder_missing", str(path))
        try:
            os.startfile(str(path.resolve()))
        except OSError as exc:
            raise ManagerError("folder_open_failed", str(exc))
        return {"opened": str(path)}

    def refresh_draft_flags(self):
        try:
            self.agent_windows.restore_drafts(self.history.draft_ids())
        except (sqlite3.Error, OSError):
            pass

    def refresh_message_counts(self):
        try:
            with LOCK:
                self.agent_windows.update_message_counts(self.history.counts())
        except (sqlite3.Error, OSError):
            pass  # A damaged history file must not prevent normal terminal use.

    @staticmethod
    def chat_token(row):
        value = (row["id"], row.get("hwnd"), row.get("stateToken"), row.get("started"), row.get("embeddedId"),
                 wt_delivery.background_agent(row))
        return hashlib.sha256(repr(value).encode()).hexdigest()

    def chat_target(self, identifier, token):
        row = self.agent_windows.record(identifier)
        if row and row.get("embeddedId"):
            if self.chat_token(row) != token:
                raise ManagerError("chat_changed", status=409)
            return row
        if (not row or row.get("closed") or not self.agent_windows.desktop or
                not self.agent_windows.desktop.owns(row["hwnd"], identifier) or
                self.chat_token(row) != token):
            raise ManagerError("chat_changed", status=409)
        if self.agent_windows.composing(row["hwnd"]):
            raise ManagerError("chat_busy", status=409)
        return row

    def deliver_inline(self, row, text):
        """Choose one delivery path before writing anything to the verified window."""
        tracker, hwnd = self.agent_windows, row["hwnd"]
        desktop = tracker.desktop
        if wt_delivery.background_agent(row):
            return wt_delivery.deliver(desktop, row, text)
        previous = desktop.active_window()
        browser = desktop.owner_executable(previous) if previous else None
        restore = browser and Path(browser).name.lower() in {
            "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "vivaldi.exe", "opera.exe"
        }
        try:
            if not tracker.focus(row["id"], self.summon_agent_window):
                return "failed"
            self.chat_target(row["id"], self.chat_token(row))
            data = json.dumps({"id": row["id"], "hwnd": hwnd, "text": text}).encode()
            try:
                proc = subprocess.run([sys.executable, str(ROOT / "wt_composer.py"), "--inline"],
                                      input=data, capture_output=True, creationflags=NO_WINDOW, timeout=20)
            except OSError:
                return "failed"
            except subprocess.TimeoutExpired:
                return "uncertain"
            status = proc.stdout.decode("ascii", "ignore").strip()
            return status if not proc.returncode and status in ("sent", "failed") else "uncertain"
        finally:
            # Never take focus back from a different app the user just switched to.
            if (restore and desktop.active_window() == hwnd and desktop.owns(hwnd, row["id"])
                    and desktop.owner_executable(previous) == browser):
                desktop.focus(previous)

    def send_inline(self, identifier, payload):
        text = payload.get("text")
        if not wt_delivery.valid_submission(text):
            raise ManagerError("chat_invalid")
        if not self.agent_windows.set_delivery(identifier, True):
            raise ManagerError("chat_busy", status=409)
        foreground = False
        try:
            row = self.chat_target(identifier, payload.get("token"))
            background = bool(wt_delivery.background_agent(row))
            if not background:
                foreground = self.inline_delivery.acquire(False)
                if not foreground:
                    raise ManagerError("chat_busy", status=409)
            # No retry may submit a stale (or already delivered) draft.
            if self.history.draft(identifier)[0] != text:
                raise ManagerError("chat_conflict", status=409)
            started = time.time_ns() // 1_000_000
            if row.get("embeddedId"):
                with self.terminal_records_lock:
                    self.chat_target(identifier, payload.get("token"))
                    try:
                        result = self.terminals.call({"operation":"chat","id":row["embeddedId"],
                                                      "recordId":identifier,"text":text})
                    except (EOFError, OSError) as exc:
                        raise ManagerError("chat_uncertain", status=503) from exc
                    if "error" in result:
                        raise ManagerError(result["error"], status=409)
                    status = result.get("status", "uncertain")
                    self.recent_submissions[identifier] = time.monotonic()
            else:
                status = self.deliver_inline(row, text)
            try:
                mid = self.history.record(row, text, status, embedded_at=started) if row.get("embeddedId") else self.history.record(row, text, status)
            except (OSError, sqlite3.Error) as exc:
                raise ManagerError("chat_uncertain", status=503) from exc
            if not row.get("embeddedId"):
                self.agent_windows.submitted(identifier, row["hwnd"], mid, status, started)
            self.agent_windows.set_draft(identifier, bool(self.history.draft(identifier)[0]))
            self.refresh_message_counts()
            if self.agent_windows.history_observer:
                self.agent_windows.history_observer(identifier)
            return {"status": status, "id": mid, "background": background}
        finally:
            if foreground:
                self.inline_delivery.release()
            self.agent_windows.set_delivery(identifier, False)

    def chat_operation(self, operation, payload):
        from wt_images import image_refs, render_image, reveal_image
        tracker = self.agent_windows
        if operation == "conversations":
            with tracker.condition:
                unseen = {key: row.get("replySeenAt", 0) for key, row in tracker.managed.items()
                          if row.get("replyAt", 0) > row.get("replySeenAt", 0)}
            return {"items": self.history.conversations(unseen)}
        identifier = payload.get("window")
        if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
            raise ManagerError("invalid_request")
        row = tracker.record(identifier)
        if not row:
            raise ManagerError("agent_window_closed", status=404)
        if operation == "read":
            tracker.acknowledge_work(identifier, payload.get("workAt"))
            if row.get("replyAt") == payload.get("at"):
                tracker.acknowledge_reply(identifier)
            return {}
        if operation == "send":
            return self.send_inline(identifier, payload)
        if operation == "draft-image":
            path = payload.get("path")
            if path not in [ref[2] for ref in image_refs(self.history.draft(identifier)[0])]:
                raise ManagerError("message_image_missing", status=404)
            if payload.get("action") == "reveal":
                reveal_image(path)
                return {}
            size = 4096 if payload.get("action") == "original" else 180
            return render_image(path, size, size), "image/png"
        if operation in ("pick-files", "paste-files"):
            self.chat_target(identifier, payload.get("token"))
            if operation == "pick-files":
                initial = Path(row.get("cwd") or self.root)
                return self.pick_windows_path("chat-files", "Add files" if payload.get("english") is True else "添加文件", initial)
            return self.clipboard_paths()
        if operation == "save-draft":
            text, caret = payload.get("text"), payload.get("caret")
            revision = payload.get("revision")
            if (not isinstance(text, str) or len(text) > 64000 or not isinstance(caret, str)
                    or not re.fullmatch(r"\d{1,6}\.\d{1,6}", caret) or not isinstance(revision, str)):
                raise ManagerError("invalid_request")
            if tracker.delivery_busy(identifier) or (not row.get("closed") and tracker.composing(row["hwnd"])):
                raise ManagerError("chat_busy", status=409)
            try:
                self.history.save_draft(identifier, text, caret, expected=revision)
            except ValueError as exc:
                raise ManagerError("chat_conflict", status=409) from exc
            tracker.set_draft(identifier, bool(text))
        else:
            text, caret = self.history.draft(identifier)
        return {"text": text, "caret": caret, "revision": self.history.revision(text),
                "images": list(dict.fromkeys(ref[2] for ref in image_refs(text))),
                "token": self.chat_token(row) if row.get("embeddedId") or not row.get("closed") else ""}

    def window_messages(self, payload):
        operation = payload.get("operation")
        try:
            if operation in ("conversations", "draft", "save-draft", "send", "pick-files",
                             "paste-files", "draft-image", "read"):
                return self.chat_operation(operation, payload)
            if operation == "search":
                window, query = payload.get("window", ""), payload.get("query", "")
                mode, before = payload.get("mode", "all"), payload.get("before", 0)
                agent, since = payload.get("agent", ""), payload.get("since", 0)
                if (not isinstance(window, str) or window and not re.fullmatch(r"[0-9a-f]{32}", window)
                        or not isinstance(query, str) or len(query) > 256
                        or mode not in ("all", "replies", "unlinked", "favorites", "images", "attention")
                        or not isinstance(agent, str) or agent and agent not in AGENTS
                        or type(since) is not int or not 0 <= since < 2**63
                        or type(before) is not int or not 0 <= before < 2**63):
                    raise ManagerError("invalid_request")
                names = None
                if query:
                    with self.agent_windows.condition:
                        names = {key: row.get("alias", "") + "\n" + row.get("title", "")
                                 for key, row in self.agent_windows.managed.items()}
                agents = {}
                if agent:
                    with self.agent_windows.condition:
                        agents = {key: row["profile"][0] for key, row in self.agent_windows.managed.items()
                                  if row.get("profile")}
                if payload.get("sync") is True:
                    self.reply_sync.schedule()
                result = self.history.search(window, query, mode, before, names=names, agents=agents,
                                             agent=agent, since=since, summary=payload.get("summary") is True,
                                             inclusive=payload.get("inclusive") is True,
                                             active_turns=self.reply_sync.pending_terminals)
                hints = self.reply_sync.hints
                for item in result["items"]:
                    if "reply" not in item and item["status"] != "failed":
                        hint = hints.get(item["id"])
                        item.setdefault("matchState", hint[1] if hint else "unlinked")
                return result
            key = payload.get("id")
            if type(key) is not int or not 0 < key < 2**63:
                raise ManagerError("invalid_request")
            if operation in ("thumbnail", "original", "reveal"):
                return self.history.image(key, operation, payload.get("reply") is True)
            if operation == "quote":
                return {"text": self.history.quote(key, payload.get("reply") is True)}
            if operation == "favorite" and type(payload.get("value")) is bool:
                self.history.change(key, payload["value"])
                return {}
            if operation == "delete" and payload.get("confirmed") is True:
                self.history.change(key)
                self.refresh_message_counts()
                return {}
            raise ManagerError("invalid_request")
        except LookupError as exc:
            raise ManagerError("message_gone", status=404) from exc
        except OSError as exc:
            raise ManagerError("message_image_missing", status=404) from exc
        except sqlite3.Error as exc:
            raise ManagerError("message_store_unavailable", status=503) from exc

    def manage_agent_script(self, payload):
        if payload.get("operation") in ("restore-window", "forget-window", "save-window-arguments", "rename-window"):
            with self.terminal_records_lock:
                return self._manage_agent_script(payload)
        return self._manage_agent_script(payload)

    def _manage_agent_script(self, payload):
        operation = payload.get("operation")
        if operation == "delete":
            return self.delete_agent_script(payload)
        if operation == "minimize-windows":
            if not self.agent_windows.desktop:
                raise ManagerError("agent_window_operation_failed")
            return self.agent_windows.minimize_all()
        if operation == "open-window-directory":
            identifier = payload.get("id")
            directory = payload.get("directory")
            if not isinstance(identifier, str) or not isinstance(directory, str):
                raise ManagerError("invalid_request")
            if self.agent_windows.displayed_directory(identifier) != directory:
                raise ManagerError("agent_window_directory_changed", status=409)
            path = Path(directory)
            try:
                if not path.is_absolute() or not path.is_dir():
                    raise ManagerError("agent_window_directory_missing", directory, status=404)
                os.startfile(directory)
            except OSError as exc:
                raise ManagerError("folder_open_failed", str(exc)) from exc
            return {"opened": directory}
        if operation == "rename-window":
            identifier, alias = payload.get("id"), payload.get("alias")
            if not isinstance(identifier, str):
                raise ManagerError("invalid_request")
            if not isinstance(alias, str) or len(alias) > 80 or any(ord(char) < 32 or ord(char) == 127 for char in alias):
                raise ManagerError("invalid_agent_window_alias")
            emoji = payload.get("emoji")
            if "emoji" in payload and not valid_window_emoji(emoji):
                raise ManagerError("invalid_agent_window_emoji")
            icon_image = payload.get("iconImage")
            if ("iconImage" in payload and not valid_window_icon(icon_image)) or (emoji and icon_image):
                raise ManagerError("invalid_agent_window_icon")
            try:
                renamed = self.agent_windows.rename(identifier, alias.strip(), emoji, icon_image)
            except OSError as exc:
                raise ManagerError("agent_window_alias_failed", str(exc)) from exc
            if not renamed:
                raise ManagerError("agent_window_closed", status=404)
            return {"alias": alias.strip()}
        if operation in ("focus-window", "compose-window", "view-window-reply"):
            identifier = payload.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
                raise ManagerError("invalid_request")
            if operation == "compose-window" and (self.inline_delivery.locked() or self.agent_windows.delivery_busy(identifier)):
                raise ManagerError("chat_busy", status=409)
            quote = ""
            if operation == "compose-window" and "quoteId" in payload:
                quote = self.window_messages({"operation": "quote", "id": payload["quoteId"],
                                              "reply": payload.get("quoteReply") is True})["text"]
            focused = self.agent_windows.focus(identifier, self.summon_agent_window)
            if focused is None:
                raise ManagerError("agent_window_closed", status=404)
            if operation == "compose-window":
                self.open_window_composer(identifier, payload, quote)
            elif operation == "view-window-reply" and focused:
                self.agent_windows.acknowledge_reply(identifier)
            if focused and operation in ("compose-window", "view-window-reply"):
                self.agent_windows.acknowledge_work(identifier, payload.get("workAt"))
            return {"focused": focused}
        if operation in ("close-window", "restore-window", "get-window-arguments",
                         "save-window-arguments", "forget-window"):
            identifier = payload.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
                raise ManagerError("invalid_request")
            try:
                if operation == "close-window":
                    sent = self.agent_windows.close_window(identifier)
                    if sent is None:
                        raise ManagerError("agent_window_closed", status=404)
                    if not sent:
                        raise ManagerError("agent_window_close_failed")
                    return {"requested": True}
                if operation == "forget-window":
                    if payload.get("closedOnly") and not self.agent_windows.archived(identifier):
                        raise ManagerError("agent_window_not_archived", status=409)
                    if not self.agent_windows.forget(identifier):
                        raise ManagerError("agent_window_record_unavailable", status=409)
                    if self.window_composer and self.window_composer.poll() is None:
                        self.send_window_composer({"notification": "forget", "id": identifier})
                    self.history.save_draft(identifier, "")
                    return {"removed": True}
                if operation in ("get-window-arguments", "save-window-arguments"):
                    record = self.agent_windows.record(identifier)
                    if not record:
                        raise ManagerError("agent_window_record_unavailable", status=404)
                    if operation == "get-window-arguments":
                        return {"arguments": record.get("arguments", "")}
                    value = payload.get("arguments")
                    try:
                        words = parse_launch_arguments(value)
                    except ValueError as exc:
                        raise ManagerError("invalid_agent_window_arguments") from exc
                    value = value.strip() if words else ""
                    profile = record.get("profile")
                    if value:
                        _, launcher = self.terminal_launcher(record["file"])
                        if not launcher or launcher[0] not in WINDOW_ARGUMENT_AGENTS:
                            raise ManagerError("agent_window_arguments_unsupported")
                        profile = list(launcher[:2])
                    if not self.agent_windows.save_arguments(identifier, value, profile):
                        raise ManagerError("agent_window_record_unavailable", status=409)
                    return {"saved": True}
                saved = self.agent_windows.archived(identifier)
                if not saved:
                    raise ManagerError("agent_window_not_archived", status=409)
                if "preview" in payload and payload["preview"] != self.terminal_preview(saved):
                    raise ManagerError("terminal_record_changed", status=409)
                if saved["file"].startswith(AGENT_SCRIPT_DIRECTORY + "/desk-"):
                    path, launcher = self.terminal_launcher(saved["file"], saved)
                    return {"managed":self.run_agent_launcher(path, launcher, saved)}
                return self.open_agent_script({"operation": "run", "file": saved["file"]}, restore=saved)
            except OSError as exc:
                raise ManagerError("agent_window_operation_failed", str(exc)) from exc
        if operation not in ("apps", "pick-app", "save-apps"):
            return self.open_agent_script(payload)
        defaults = self.agent_script_defaults()
        if operation == "pick-app":
            field = payload.get("field")
            if field not in ("terminal", "editor"):
                raise ManagerError("invalid_request")
            apps = self.agent_script_apps()
            title = {
                "terminal": ("Select a Windows Terminal wt.exe", "选择 Windows Terminal 的 wt.exe"),
                "editor": ("Select a text editor executable", "选择文本编辑器 EXE"),
            }[field][payload.get("language") != "en"]
            initial = Path(apps[field] or defaults[field]).parent
            return self.pick_windows_path("exe", title, initial if initial.is_absolute() else self.root)
        if operation == "save-apps":
            field = payload.get("field")
            if field is None:
                updates = {key: self.validate_script_app(key, payload.get(key)) for key in defaults}
            elif field in ("terminal", "editor"):
                path = payload.get("path")
                if isinstance(path, str) and os.path.normcase(path.strip().strip('"')) == os.path.normcase(defaults[field]):
                    path = ""
                updates = {field: self.validate_script_app(field, path)}
            else:
                raise ManagerError("invalid_request")
            with LOCK:
                apps = self.agent_script_apps()
                apps.update(updates)
                atomic_write(self.root / AGENT_SCRIPT_APPS, encode_json(apps))
        else:
            apps = self.agent_script_apps()
        details = self.agent_script_app_details(apps, defaults)
        return {"values": apps, "defaults": defaults, **details, "editorIcon": details["icons"]["editor"]}

    def open_window_composer(self, identifier, payload, quote=""):
        row = self.agent_windows.record(identifier)
        desktop = self.agent_windows.desktop
        if not row or row.get("closed") or not desktop.owns(row["hwnd"], identifier):
            raise ManagerError("agent_window_closed", status=404)
        anchor = [payload.get(key) for key in ("x", "y")]
        anchor.append(payload.get("below", anchor[1]))
        if any(type(value) is not int or not -100_000 <= value <= 100_000 for value in anchor):
            raise ManagerError("invalid_request")
        message = {"id": identifier, "hwnd": row["hwnd"], "anchor": anchor, "alias": row.get("alias", ""),
                   "title": row.get("title") or Path(row["file"]).name, "english": payload.get("language") == "en",
                   "emoji": row.get("emoji", "")}
        if wt_delivery.background_agent(row):
            message["deliveryToken"] = self.chat_token(row)
        bounds = payload.get("rowBounds")
        if (isinstance(bounds, list) and len(bounds) == 4
                and all(type(n) is int and -100_000 <= n <= 100_000 for n in bounds)
                and bounds[0] < bounds[2] and bounds[1] < bounds[3]):
            message["rowBounds"] = bounds
        image = row.get("iconImage", "")
        if image and valid_window_icon(image):
            message.update(emoji="", emojiPreview=image)
        elif message["emoji"]:
            preview = payload.get("emojiPreview")
            if preview and valid_window_icon(preview):
                message["emojiPreview"] = preview
        self.window_language = "en" if message["english"] else "zh"
        if quote:
            message["quote"] = quote
        self.send_window_composer(message)

    def notify_agent_reply(self, identifier):
        row = self.agent_windows.record(identifier)
        if not row or row.get("closed"):
            return
        try:
            self.send_window_composer({
                "notification": "reply", "id": identifier, "hwnd": row["hwnd"],
                "title": row.get("alias") or row.get("title") or Path(row["file"]).stem,
                "emoji": row.get("emoji", ""), "iconImage": row.get("iconImage", ""),
                "english": self.window_language == "en",
            })
        except ManagerError:
            pass  # The unread state is still available in the workbench.

    def send_window_composer(self, message):
        with LOCK:
            try:
                if not self.window_composer or self.window_composer.poll() is not None:
                    self.refresh_draft_flags()
                    python = Path(sys.executable).with_name("pythonw.exe")
                    layout = self.root / ".proxy-manager-composer-layout.json"
                    self.window_composer = subprocess.Popen([str(python), str(ROOT / "wt_composer.py"), str(layout)],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=NO_WINDOW)
                    threading.Thread(target=self.watch_composer_drafts, args=(self.window_composer,),
                                     daemon=True, name="workbench-composer-drafts").start()
                self.window_composer.stdin.write(encode_json(message).replace(b"\n", b" ") + b"\n")
                self.window_composer.stdin.flush()
            except OSError as exc:
                raise ManagerError("agent_window_operation_failed", str(exc)) from exc

    def send_composer_draft(self, process, update):
        """A send survives opening a different editor. Never trust a client supplied HWND."""
        identifier = update["id"]
        result = {"notification": "delivery", "id": identifier, "job": update["job"], "status": "failed"}
        try:
            row = self.agent_windows.record(identifier)
            if not row or not wt_delivery.background_agent(row):
                return
            text = self.history.draft(identifier)[0]
            if self.history.revision(text) != update.get("revision"):
                return
            result["status"] = self.send_inline(identifier, {"token": update.get("token"), "text": text})["status"]
        except ManagerError as error:
            if error.code == "chat_uncertain":
                result["status"] = "uncertain"
        except Exception:
            result["status"] = "uncertain"
        finally:
            with LOCK:
                if self.window_composer is process and process.poll() is None:
                    try:
                        process.stdin.write(encode_json(result).replace(b"\n", b" ") + b"\n")
                        process.stdin.flush()
                    except (OSError, ValueError):
                        pass

    def watch_composer_drafts(self, process):
        try:
            with process.stdout:
                for line in process.stdout:
                    try:
                        update = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(update, dict) or not isinstance(update.get("id"), str):
                        continue
                    if update.get("send") is True and isinstance(update.get("job"), str):
                        threading.Thread(target=self.send_composer_draft, args=(process, update),
                                         name="wt-background-submit", daemon=True).start()
                        continue
                    if update.get("history") is True:
                        if all(type(update.get(k)) is int for k in ("hwnd", "message", "started")):
                            self.agent_windows.submitted(update["id"], update["hwnd"], update["message"],
                                                         update.get("status"), update["started"])
                        self.refresh_message_counts()
                        if self.agent_windows.history_observer:
                            self.agent_windows.history_observer(update["id"])
                        continue
                    if type(update.get("draft")) is not bool:
                        continue
                    with LOCK:
                        if self.window_composer is not process:
                            return
                        self.agent_windows.set_draft(update["id"], update["draft"])
        finally:
            with LOCK:
                if self.window_composer is process:
                    self.refresh_draft_flags()

    def summon_agent_window(self, identifier, hwnd):
        try:
            desktop = self.agent_windows.desktop
            owner = desktop.owner_executable(hwnd)
            sibling = Path(owner).with_name("wt.exe") if owner else None
            terminal = str(sibling) if sibling and sibling.is_file() else (
                self.validate_script_app("terminal", self.agent_script_apps()["terminal"]) or shutil.which("wt.exe"))
            if not terminal or not desktop.owns(hwnd, identifier):
                return False
            subprocess.Popen([terminal, "--window", window_marker(identifier), "focus-tab", "--target", "0"],
                             creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ManagerError):
            return False
        return True

    def agent_script_defaults(self):
        terminal = shutil.which("wt.exe")
        return {"terminal": os.path.abspath(terminal) if terminal else "", "editor": self.agent_script_editor()}

    @staticmethod
    def agent_script_app_details(apps, defaults):
        paths = {field: apps.get(field) or default for field, default in defaults.items()}
        return {"paths": paths, "icons": {field: executable_icon(path) for field, path in paths.items()}}

    def agent_script_apps(self):
        try:
            values = json.loads((self.root / AGENT_SCRIPT_APPS).read_text("utf-8"))
        except FileNotFoundError:
            values = {}
        except ValueError as exc:
            raise ManagerError("script_apps_invalid") from exc
        fields = ("terminal", "editor")
        if not isinstance(values, dict) or any(not isinstance(values.get(field, ""), str) for field in fields):
            raise ManagerError("script_apps_invalid")
        return {field: values.get(field, "") for field in fields}

    @staticmethod
    def validate_script_app(field, value):
        if not isinstance(value, str):
            raise ManagerError("invalid_request")
        value = value.strip().strip('"')
        if not value:
            return ""
        path = Path(value)
        if (not path.is_absolute() or path.suffix.casefold() != ".exe"
                or (field == "terminal" and path.name.casefold() != "wt.exe") or not path.is_file()):
            raise ManagerError(f"script_{field}_invalid", value)
        return str(path)

    def agent_script_path(self, reference):
        directory = self.root if len(reference.parts) == 1 else self.agent_script_dir
        path = directory / reference.name
        try:
            if path.resolve() != path:
                raise ManagerError("invalid_request")
        except (OSError, RuntimeError) as exc:
            raise ManagerError("script_open_failed", str(exc)) from exc
        return path

    def delete_agent_script(self, payload):
        reference = agent_script_reference(payload.get("file"))
        with LOCK:
            revision = payload.get("revision")
            self.check_revision(revision)
            scripts = (file for entry in self.model()["entries"] for file in entry["agentScripts"])
            linked = next((file for file in scripts if PureWindowsPath(file) == reference), None)
            if linked is None:
                raise ManagerError("not_found", reference, 404)
            path = self.agent_script_path(PureWindowsPath(linked))
            catalog = self.read_agent_catalog()
            remaining = {file: script for file, script in catalog["scripts"].items()
                         if PureWindowsPath(file) != reference}
            changes = {path.relative_to(self.root).as_posix(): None}
            if len(remaining) != len(catalog["scripts"]):
                catalog["scripts"] = remaining
                changes[AGENT_ENVIRONMENTS] = encode_json(catalog)
            self.check_revision(revision)
            try:
                backup = self.commit(changes, "delete-agent-script")
            except OSError as exc:
                raise ManagerError("script_delete_failed", str(exc)) from exc
            return {"backup": backup, "revision": self.revision()}

    def open_agent_script(self, payload, restore=None):
        operation = payload.get("operation")
        if operation not in ("run", "edit", "folder"):
            raise ManagerError("invalid_request")
        reference = agent_script_reference(payload.get("file"))
        path = self.agent_script_path(reference)
        directory = path.parent
        registered = any(PureWindowsPath(item) == reference for item in self.read_agent_catalog()["scripts"])
        launcher = self.read_agent_launcher(path) if operation == "run" or not registered else None
        if not registered and not launcher:
            raise ManagerError("not_found", reference, 404)
        if operation == "folder":
            if not directory.is_dir():
                raise ManagerError("folder_missing", directory, 404)
        elif not path.is_file():
            raise ManagerError("not_found", path, 404)
        try:
            if operation == "folder":
                os.startfile(str(directory))
            elif operation == "edit":
                editor = self.validate_script_app("editor", self.agent_script_apps()["editor"])
                subprocess.Popen([editor or self.agent_script_editor(), str(path)], cwd=directory)
            else:
                if restore:
                    managed = self.run_agent_launcher(path, launcher, restore)
                elif any(key in payload for key in ("alias","emoji","iconImage")):
                    managed = self.run_agent_launcher(path, launcher, identity=self.terminal_identity(payload))
                else:
                    managed = self.run_agent_launcher(path, launcher)
                return {"opened": str(path), "managed": managed}
        except OSError as exc:
            raise ManagerError("script_open_failed", str(exc)) from exc
        return {"opened": str(directory if operation == "folder" else path)}

    def clipboard_paths(self):
        from wt_composer import clipboard_file_paths, save_clipboard_screenshot
        paths = clipboard_file_paths()
        if not paths:
            screenshot = save_clipboard_screenshot(self.root)
            if not screenshot:
                raise ManagerError("chat_clipboard")
            paths = [screenshot]
        return {"paths": paths}

    @staticmethod
    def restore_settings(restore, profile):
        if not restore:
            return {}
        settings = {"cwd": restore.get("cwd", "")}
        try:
            arguments = parse_launch_arguments(restore.get("arguments", ""))
        except ValueError as exc:
            raise ManagerError("invalid_agent_window_arguments") from exc
        if arguments:
            if not profile or profile[0] not in WINDOW_ARGUMENT_AGENTS:
                raise ManagerError("agent_window_arguments_unsupported")
            if restore.get("profile") != profile:
                raise ManagerError("agent_window_profile_changed")
            settings.update(launchArgs=arguments, argumentCwd=restore.get("argumentCwd", ""))
        return settings

    @staticmethod
    def terminal_preview(row):
        return {key: row.get(key, "") for key in ("file", "cwd", "arguments")}

    @staticmethod
    def work_directory(raw, *, create=False, inspect=False):
        if not isinstance(raw, str) or not re.match(r"^[A-Za-z]:[\\/]", raw) or (
                re.search(r'[\x00-\x1f<>:"|?*]', raw[2:]) or len(raw) > 2048):
            raise ManagerError("invalid_work_directory")
        path = Path(raw)
        if any(part == ".." or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
               for part in path.parts[1:]):
            raise ManagerError("invalid_work_directory")
        try:
            exists = path.is_dir()
            if not exists:
                if path.exists() or path.is_symlink() or not path.anchor or not Path(path.anchor).is_dir():
                    raise ManagerError("invalid_work_directory")
                parent = next((p for p in path.parents if p.exists()), None)
                if not parent or not parent.is_dir():
                    raise ManagerError("invalid_work_directory")
                if create:
                    path.mkdir(parents=True, exist_ok=True)
                elif not inspect:
                    raise ManagerError("folder_missing", path)
            elif create:
                raise ManagerError("terminal_record_changed", status=409)
        except (ValueError, OSError) as exc:
            raise ManagerError("invalid_work_directory", str(path)) from exc
        return {"path": str(path), "exists": exists}

    def migrate_terminal_records(self):
        """Promote verified launcher records without executing or changing the BAT files."""
        tracker = self.agent_windows
        with self.terminal_records_lock, LOCK, tracker.condition:
            candidates = [r for r in tracker.managed.values() if r["file"].lower().endswith(".bat")]
            if not candidates:
                return 0
            model = self.model()
            targets = self.agent_targets(model)
            catalog = self.agent_catalog(model)
            stored = self.read_agent_catalog()
            scripts = {os.path.normcase(path): data for path, data in catalog["scripts"].items()}
            updated = tracker.managed.copy()
            changes = 0
            for row in candidates:
                try:
                    path = self.agent_script_path(agent_script_reference(row["file"]))
                    info = scripts.get(os.path.normcase(row["file"]))
                    if not info or path.parent != self.agent_script_dir:
                        continue
                    entry = self.choose(model["entries"], info["entryId"])
                    node = self.choose(model["nodes"], entry["nodeId"])
                    env = stored["environments"].get(info["environmentId"])
                    if not env or not entry.get("launchKey") or targets[entry["id"]] != info["target"]:
                        continue
                    profile = [env["agent"], env["home"]]
                    if row.get("profile") and list(row["profile"][:2]) != profile:
                        continue
                    if env["home"] and not Path(env["home"]).is_dir():
                        continue
                    launcher = self.read_agent_launcher(path)
                    if not launcher or list(launcher[:2]) != profile:
                        continue
                    actual = launcher[2].strip()
                    template = self.agent_launcher(entry, node, *profile)[0].decode("ascii").replace("\r\n","\n").strip()
                    # Older exports used an absolute working directory and chain path.
                    prior = template.replace(' -d "%~dp0.." ', f' -d {self.root.parent} ').replace(
                        r"%~dp0..\start-chain-new.bat", str(self.root / "start-chain-new.bat"))
                    legacy_browser = profile[0] == "claude" and actual == self.legacy_browser(prior) and actual != prior
                    if actual not in (template, prior) and not legacy_browser:
                        continue  # User-written setup must continue to run from its source.
                    reference = f'{AGENT_SCRIPT_DIRECTORY}/desk-{entry["launchKey"]}-{env["id"]}'
                    record = dict(row, file=reference, profile=profile)
                    if not row.get("cwd"):
                        record["cwd"] = str(self.root if actual == template else self.root.parent)
                    if legacy_browser:
                        record["legacyBrowser"] = True
                    updated[row["id"]] = record
                    changes += 1
                except (OSError, ValueError, TypeError, KeyError, ManagerError):
                    continue
            if changes:
                snapshot = self.root / "data" / ("terminal-records-before-direct-" +
                            datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
                snapshot.parent.mkdir(exist_ok=True)
                atomic_write(snapshot, tracker.registry.read_bytes())
                tracker.save_registry(updated.values())
                tracker.managed = updated
            return changes

    @staticmethod
    def legacy_browser(text):
        return text.replace(r"BROWSER=%~dp0..\no-browser.exe",
                            r"BROWSER=Z:\Program Files\Google\Chrome\Application\chrome.exe")

    def direct_launcher(self, reference):
        # A stable record key, never a script path supplied by the browser.
        match = re.fullmatch(r"startWtByProxyBat/desk-([a-f0-9]{24})-([a-f0-9]{24})", reference)
        if not match:
            raise ManagerError("invalid_request")
        model = self.model(include_launchers=False)
        entry = next((item for item in model["entries"] if item.get("launchKey") == match[1]), None)
        env = self.read_agent_catalog()["environments"].get(match[2])
        if not env:
            # The current Windows profile and old, unregistered profiles have no stored entry.
            env = self.agent_catalog(model)["environments"].get(match[2])
        if not entry or not env or env.get("agent") not in AGENTS:
            raise ManagerError("term_launch_changed", status=409)
        agent, home = env["agent"], env["home"]
        if home and not Path(home).is_dir():
            raise ManagerError("folder_missing", home)
        if agent in PROFILE_PREFIXES and not home:
            raise ManagerError("invalid_agent_home")
        node = self.choose(model["nodes"], entry["nodeId"])
        content, _ = self.agent_launcher(entry, node, agent, home, native=env.get("native", False))
        if self.agent_script_dir.resolve() != self.agent_script_dir:
            raise ManagerError("invalid_request")
        self.agent_script_dir.mkdir(exist_ok=True)
        return self.root / reference, (agent, home, content.decode("ascii"))

    def terminal_launcher(self, reference, record=None):
        if isinstance(reference, str) and reference.startswith(AGENT_SCRIPT_DIRECTORY + "/desk-"):
            path, launcher = self.direct_launcher(reference)
            if record and record.get("legacyBrowser") and launcher[0] == "claude":
                launcher = (*launcher[:2], self.legacy_browser(launcher[2]))
            return path, launcher
        path = self.agent_script_path(agent_script_reference(reference))
        launcher = self.read_agent_launcher(path)
        if not launcher:
            raise ManagerError("agent_window_restore_unsupported")
        return path, launcher

    @staticmethod
    def terminal_identity(payload):
        alias = payload.get("alias", "")
        if not isinstance(alias, str) or len(alias) > 80 or not all(c.isprintable() for c in alias):
            raise ManagerError("invalid_agent_window_alias")
        fields = {"alias": alias.strip()}
        if "emoji" in payload or "iconImage" in payload:
            emoji, image = payload.get("emoji", ""), payload.get("iconImage", "")
            if not valid_window_emoji(emoji):
                raise ManagerError("invalid_agent_window_emoji")
            if not valid_window_icon(image) or (emoji and image):
                raise ManagerError("invalid_agent_window_icon")
            fields.update(emoji=emoji, iconImage=image)
        return fields

    def direct_settings(self, payload):
        with LOCK:
            self.check_revision(payload.get("revision"))
            key, env = payload.get("entryKey"), payload.get("environmentId")
            if not isinstance(key, str) or not isinstance(env, str):
                raise ManagerError("invalid_request")
            path, launcher = self.direct_launcher(f"{AGENT_SCRIPT_DIRECTORY}/desk-{key}-{env}")
            cwd = self.work_directory(payload.get("cwd"), create=payload.get("createDirectory") is True)
            return path, launcher, cwd["path"]

    @staticmethod
    def open_terminal_path(raw):
        """Treat terminal output as untrusted data. Never invoke a file's registered open verb."""
        if (not isinstance(raw, str) or len(raw) > 2048 or not re.match(r"^[A-Za-z]:[\\/]", raw)
                or re.search(r'[\x00-\x1f<>:"|?*]', raw[2:])):
            raise ManagerError("terminal_link_invalid")
        path = Path(raw)
        if (any(part == ".." or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                for part in path.parts[1:]) or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 5, 6)):
            raise ManagerError("terminal_link_invalid")
        try:
            # Reject junctions and symlinks before following them to a network location.
            current = Path(path.anchor)
            for part in path.parts[1:]:
                current /= part
                if current.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ManagerError("terminal_link_invalid")
            folder = path.is_dir()
            if not folder and not path.is_file():
                raise ManagerError("terminal_link_missing", raw)
        except OSError as exc:
            raise ManagerError("terminal_link_missing", raw) from exc

        windows = Path(os.environ["SystemRoot"])
        extension = path.suffix.casefold()
        # For unrecognized types, reveal the entry without running it.
        command = [windows / "explorer.exe", "/select,", str(path)]
        action = "reveal"
        if folder:
            command, action = [windows / "explorer.exe", str(path)], "folder"
        elif extension in {".htm", ".html", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif",
                           ".bmp", ".pdf", ".mp4", ".webm"}:
            for app in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                browser = next((Path(os.environ[key]) / app for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
                                if os.environ.get(key) and (Path(os.environ[key]) / app).is_file()), None)
                if browser:
                    command, action = [browser, path.as_uri()], "preview"
                    break
        elif extension in {".txt", ".md", ".log", ".json", ".toml", ".ini", ".yml", ".yaml",
                           ".py", ".js", ".css", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".cs"}:
            command, action = [windows / "System32/notepad.exe", str(path)], "text"
        try:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
            raise ManagerError("terminal_link_failed", raw) from exc
        return {"opened": action}

    def onboarding_action(self, payload):
        operation = payload.get("operation")
        if operation == "discover":
            return onboarding.discover(self, ManagerError)
        if operation == "dismiss":
            (self.root / onboarding.HANDOFF).unlink(missing_ok=True)
            return {}
        if operation == "register":
            # Re-inspect the whole selection before making one atomic catalog update.
            items = payload.get("profiles")
            if not isinstance(items, list) or not 1 <= len(items) <= 64:
                raise ManagerError("invalid_request")
            with LOCK:
                self.check_revision(payload.get("revision"))
                stored = self.read_agent_catalog()
                ids = []
                for item in items:
                    if not isinstance(item, dict):
                        raise ManagerError("invalid_request")
                    agent, home = self.detect_agent_environment(item.get("home"))
                    if agent != item.get("agent") or str(home) != item.get("home"):
                        raise ManagerError("environment_directory_changed")
                    env = self.agent_environment(agent, str(home), datetime.now().isoformat(timespec="microseconds"))
                    if any(e.get("home") and Path(e["home"]) == home for e in stored["environments"].values()):
                        raise ManagerError("environment_exists")
                    env["native"] = agent != "antigravity-acp"
                    stored["environments"][env["id"]] = env
                    ids.append(env["id"])
                self.check_revision(payload.get("revision"))
                atomic_write(self.root / AGENT_ENVIRONMENTS, encode_json(stored))
                return {"ids": ids}
        if operation in ("sessions", "activity"):
            with LOCK:
                self.check_revision(payload.get("revision"))
                env = self.agent_catalog(self.model())["environments"].get(payload.get("environmentId"))
                if not env or not self.agent_environment_directory(env).is_dir():
                    raise ManagerError("term_launch_changed")
            if operation == "sessions":
                return {"sessions": onboarding.sessions(env["agent"], env["home"])}
            return {"state": self.session_activity(env["agent"], payload.get("sid"))}
        if operation in ("export-preview", "export"):
            return self.export_terminal(payload)
        raise ManagerError("invalid_request")

    def session_activity(self, agent, sid):
        if not onboarding.session_id(sid):
            raise ManagerError("invalid_request")
        with self.agent_windows.condition:
            for row in self.agent_windows.managed.values():
                if (row.get("embeddedId") or not row.get("closed")) and (
                        sid in (row.get("embeddedSession"), row.get("replySession")) or
                        sid in row.get("arguments", "")):
                    return "active"
        try:
            return onboarding.activity(agent, sid, powershell)
        except ManagerError:
            return "unknown"

    def guided_launch(self, payload, launcher):
        agent, home = launcher[:2]
        if agent not in WINDOW_ARGUMENT_AGENTS or not onboarding.installed(agent):
            raise ManagerError("guide_cli_missing")
        sid = payload.get("sid")
        settings = {"startAgent": True}
        if sid:
            sid = onboarding.session_id(sid)
            found = next((s for s in onboarding.sessions(agent, home) if s["sid"] == sid), None)
            if not found or (found["cwd"] and Path(found["cwd"]) != Path(payload.get("cwd", ""))):
                raise ManagerError("terminal_record_changed", status=409)
            if self.session_activity(agent, sid) != "free":
                raise ManagerError("guide_session_busy", status=409)
            settings["launchArgs"] = ["resume" if agent == "codex" else "--resume", sid]
        return settings

    def export_terminal(self, payload):
        identifier = payload.get("id")
        if not isinstance(identifier, str) or not re.fullmatch("[a-f0-9]{32}", identifier):
            raise ManagerError("invalid_request")
        with self.terminal_records_lock, LOCK:
            self.check_revision(payload.get("revision"))
            record = self.agent_windows.record(identifier)
            if not record:
                raise ManagerError("agent_window_record_unavailable")
            # Always regenerate from a known node and environment. Never copy arbitrary BAT commands.
            ref = record["file"]
            model = self.model(include_launchers=False)
            if not ref.startswith(AGENT_SCRIPT_DIRECTORY + "/desk-"):
                catalog = self.agent_catalog(model)
                script = catalog["scripts"].get(ref)
                old = next((e for e in model["entries"] if script and e.get("launchKey")
                            and e["id"] == script["entryId"]), None)
                if not old or script["target"] != self.agent_targets(model).get(old["id"]):
                    raise ManagerError("agent_window_restore_unsupported")
                ref = f"{AGENT_SCRIPT_DIRECTORY}/desk-{old['launchKey']}-{script['environmentId']}"
            _, launcher = self.direct_launcher(ref)
            agent, home, text = launcher
            if record.get("profile") != [agent, home]:
                raise ManagerError("agent_window_profile_changed")
            key = ref.split("/")[-1].split("-")[1]
            entry = next(e for e in model["entries"] if e.get("launchKey") == key)
            node = self.choose(model["nodes"], entry["nodeId"])
            options = self.restore_settings(record, [agent, home])
            directory = options.get("argumentCwd") or self.agent_windows.displayed_directory(identifier) or options.get("cwd")
            options["cwd"] = self.work_directory(directory)["path"]
            options["startAgent"] = bool(record.get("startAgent"))
            options.update(nodeTag=node["id"], nodeHost=node["host"], nodePort=node["port"])
            encoded = base64.b64encode(json.dumps(options, ensure_ascii=False).encode()).decode("ascii")
            lines = text.splitlines()
            index = next(i for i, line in enumerate(lines) if line.startswith("wt.exe "))
            lines[index] += " -DeskLaunchBase64 " + encoded
            if len(lines[index]) > 7600:
                raise ManagerError("export_too_long")
            content = ("\r\n".join(lines) + "\r\n").encode("ascii")
            name = record.get("alias") or Path(options["cwd"]).name or agent
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", f"PTY-{name[:42]}-{AGENTS[agent][0]}-{node['host'][:48]}")
            target = self.agent_script_dir / (stem + ".bat")
            suffix = 1
            while target.exists():
                suffix += 1
                target = self.agent_script_dir / f"{stem}-{suffix}.bat"
            digest = hashlib.sha256(content + str(target).encode()).hexdigest()
            result = {"preview": digest, "path": str(target), "agent": agent, "host": node["host"],
                      "home": home or str(Path.home() / ".gemini/antigravity-cli"), "cwd": options["cwd"],
                      "arguments": record.get("arguments", ""), "startAgent": options["startAgent"]}
            if payload["operation"] == "export":
                if payload.get("preview") != digest:
                    raise ManagerError("terminal_record_changed", status=409)
                try:
                    with target.open("xb") as stream:
                        stream.write(content)
                except OSError as exc:
                    raise ManagerError("export_failed", exc) from exc
            return result

    def terminal_action(self, payload):
        if payload.get("operation") == "input" and isinstance(payload.get("data"), str) and any(
                k in payload["data"] for k in ("\r", "\n", "[13;28;13;1;")):
            with self.terminal_records_lock, self.agent_windows.condition:
                for key, row in self.agent_windows.managed.items():
                    if row.get("embeddedId") and row["embeddedId"] == payload.get("id"):
                        self.recent_submissions[key] = time.monotonic()
        if payload.get("operation") in ("start", "start-wt", "close", "rename"):
            with self.terminal_records_lock:
                return self._terminal_action(payload)
        return self._terminal_action(payload)

    def _terminal_action(self, payload):
        if not CONPTY_AVAILABLE:
            raise ManagerError("terminal_unavailable")
        operation = payload.get("operation")
        message = {"operation": operation}
        identifier = payload.get("id")
        if operation == "pick-cwd":
            initial = Path(payload.get("cwd") or self.root.parent) if isinstance(payload.get("cwd"), str) else self.root.parent
            if not re.match(r"^[A-Za-z]:[\\/]", str(initial)) or "\x00" in str(initial):
                initial = self.root.parent
            return self.pick_windows_path("cwd", "Choose working directory" if payload.get("english") else "选择工作目录", initial)
        if operation == "check-cwd":
            return self.work_directory(payload.get("cwd"), inspect=True)
        if operation == "start-wt":
            identity = self.terminal_identity(payload)
            path, launcher, cwd = self.direct_settings(payload)
            try:
                return {"managed":self.run_agent_launcher(path, launcher, cwd=cwd, identity=identity)}
            except OSError as exc:
                raise ManagerError("script_open_failed", str(exc)) from exc
        if operation not in ("start", "poll") and not (
                isinstance(identifier, str) and re.fullmatch("[a-f0-9]{32}", identifier)):
            raise ManagerError("invalid_request")
        try:
            if operation == "recent":
                return self.terminal_history.recent(identifier, dimensions(payload))
            if operation == "checkpoint":
                # A tab opened before this update can still poll in the
                # background. Do not let it replace a mouse-aware snapshot.
                if payload.get("screenFormat") != 2:
                    return {"saved": False}
                return self.terminal_history.save(identifier, payload, dimensions(payload))
            if operation == "older":
                return self.terminal_history.older(identifier, payload.get("before"))
            if operation == "previous-prompt":
                return terminal_navigation(self.agent_windows, identifier, payload)
            if operation == "open-link":
                sessions = self.terminals.call({"operation": "poll", "wait": False})["sessions"]
                if not any(row["id"] == identifier for row in sessions):
                    raise ManagerError("terminal_missing")
                return self.open_terminal_path(payload.get("path"))
            if operation in ("start", "resize"):
                cols, rows = dimensions(payload)
                message.update(cols=cols, rows=rows)
            if operation == "start":
                restore = None
                replace = payload.get("replace")
                if replace is not None and not identifier:
                    raise ManagerError("invalid_request")
                if identifier is not None:
                    if not isinstance(identifier, str) or not re.fullmatch("[a-f0-9]{32}", identifier):
                        raise ManagerError("invalid_request")
                    if replace is not None:
                        restore = self.agent_windows.record(identifier)
                        if (not restore or not replace or restore.get("embeddedId") != replace or
                                not any(s["id"] == replace and s["closed"] and s["exit"]
                                        for s in self.terminals.call({"operation":"poll"})["sessions"])):
                            raise ManagerError("agent_window_record_unavailable", status=409)
                    else:
                        restore = self.agent_windows.archived(identifier)
                    if not restore:
                        raise ManagerError("agent_window_record_unavailable", status=409)
                    preview = self.terminal_preview(restore)
                    if payload.get("preview") != preview:
                        raise ManagerError("terminal_record_changed", status=409)
                cwd = ""
                guided = {}
                if restore:
                    message["alias"] = restore.get("alias", "")
                else:
                    message.update(self.terminal_identity(payload))
                if not restore and "entryKey" in payload:
                    if payload.get("startAgent") is True:
                        self.check_revision(payload.get("revision"))
                        _, candidate = self.direct_launcher(f"{AGENT_SCRIPT_DIRECTORY}/desk-{payload['entryKey']}-{payload.get('environmentId')}")
                        guided = self.guided_launch(payload, candidate)
                    path, launcher, cwd = self.direct_settings(payload)
                elif restore:
                    path, launcher = self.terminal_launcher(restore["file"], restore)
                else:
                    path, launcher = self.terminal_launcher(agent_script_reference(payload.get("file")).as_posix())
                try:
                    script = embedded_script(launcher[2])
                except ValueError as exc:
                    raise ManagerError("agent_window_restore_unsupported") from exc
                message.update(recordId=identifier or uuid.uuid4().hex,
                               file=path.relative_to(self.root).as_posix(), agent=launcher[0], script=script,
                               restore={"cwd":cwd, **guided} if cwd else self.restore_settings(restore, list(launcher[:2])))
                if restore:
                    image = restore.get("iconImage", "")
                    emoji = restore.get("emoji", "")
                    message["iconImage"] = image if valid_window_icon(image) else ""
                    message["emoji"] = emoji if valid_window_emoji(emoji) else ""
            elif operation == "poll":
                attached = self.agent_windows.attached_terminals()
                cursors = payload.get("cursors", {})
                if not isinstance(cursors, dict) or len(cursors) > 4:
                    raise ManagerError("invalid_request")
                message.update(cursors=cursors, version=payload.get("version"), wait=payload.get("wait") is True,
                               knownIcons=payload.get("knownIcons", []))
            else:
                message["id"] = identifier
                if operation == "input":
                    data = payload.get("data")
                    if not isinstance(data, str) or not 0 < len(data) <= 65536:
                        raise ManagerError("invalid_request")
                    message["data"] = data
                elif operation == "rename":
                    if "alias" not in payload:
                        raise ManagerError("invalid_agent_window_alias")
                    message.update(self.terminal_identity(payload))
                elif operation == "seen":
                    message["at"] = payload.get("at")
                elif operation == "paste-files":
                    sessions = self.terminals.call({"operation": "poll"})["sessions"]
                    if not any(row["id"] == identifier and not row["closed"] for row in sessions):
                        raise ManagerError("terminal_missing")
                    return self.clipboard_paths()
                elif operation not in ("close", "resize"):
                    raise ManagerError("invalid_request")
            result = self.terminals.call(message)
            if "error" in result:
                raise ManagerError(result["error"], status=409)
            if operation == "start" and result.get("recordId"):
                if guided:
                    result["startAgent"] = True
                    result["arguments"] = " ".join(guided.get("launchArgs", []))
                try:
                    self.agent_windows.attach_terminal(result, message["recordId"], list(launcher[:2]))
                except (OSError, ValueError):
                    self.terminals.call({"operation":"close", "id":result["id"]})
                    raise
                if replace:
                    self.terminals.call({"operation":"close", "id":replace})
                    self.terminal_history.forget(replace)
            elif operation == "poll":
                self.terminal_history.observe(result, attached)
                if time.monotonic() >= self.legacy_directory_check:
                    self.legacy_directory_check = time.monotonic() + 1
                    for session in result["sessions"]:
                        if "cwd" not in session and not session["closed"]:
                            session.update(self.agent_windows.shell_state(session["id"]))
                self.agent_windows.sync_terminals(result["sessions"], reconcile=attached)
            elif operation in ("close", "rename"):
                if operation == "close":
                    self.terminal_history.forget(identifier)
                self.agent_windows.sync_terminals([result], closing=identifier if operation == "close" else None)
                if operation == "rename" and result.get("recordId"):
                    self.agent_windows.rename(result["recordId"], message["alias"], message.get("emoji"), message.get("iconImage"))
            return result
        except (ValueError, TypeError) as exc:
            raise ManagerError("invalid_request") from exc
        except (OSError, EOFError) as exc:
            raise ManagerError("terminal_failed", status=503) from exc

    def run_agent_launcher(self, path, launcher, restore=None, *, cwd="", identity=None):
        terminal = self.validate_script_app("terminal", self.agent_script_apps()["terminal"])
        environment = os.environ.copy()
        if terminal:
            environment["PATH"] = str(Path(terminal).parent) + os.pathsep + environment.get("PATH", "")
            environment["NoDefaultCurrentDirectoryInExePath"] = "1"
        state_token = uuid.uuid4().hex
        identifier = restore["id"] if restore else state_token
        content = managed_launcher(launcher[2], identifier) if launcher and self.agent_windows.desktop else None
        profile = list(launcher[:2]) if launcher else None
        if (restore or cwd) and not content:
            raise ManagerError("agent_window_restore_unsupported")
        launch_settings = {"cwd":cwd} if cwd else self.restore_settings(restore, profile)
        wrapper = None
        checkpoint = None
        registered = False
        try:
            if content:
                # A sibling BAT keeps existing %~dp0 references and user shell setup intact.
                wrapper = path.with_name(f".proxy-manager-launch-{state_token}.bat")
                wrapper.write_bytes(content.replace("\n", "\r\n").encode("utf-8"))
                options = {}
                if cwd:
                    options["cwd"] = cwd
                if identity and any(identity.values()):
                    options["identity"] = identity
                registered = self.agent_windows.launch(path.relative_to(self.root).as_posix(), identifier, profile,
                                                       restoring=bool(restore), state_token=state_token, **options)
                if not registered:
                    wrapper.unlink(missing_ok=True)
                    raise ManagerError("agent_window_not_archived", status=409)
                checkpoint = self.agent_windows.state_path(state_token)
                checkpoint.write_bytes(b"{}")
                environment["PROXY_DESK_AGENT_WINDOW"] = identifier
                environment["PROXY_DESK_AGENT_WINDOW_LABEL"] = (AGENTS[launcher[0]][0] if path.name.startswith("desk-") else path.stem)
                environment["PROXY_DESK_AGENT_WINDOW_STATE"] = str(checkpoint)
                environment["PROXY_DESK_REPLY_PYTHON"] = str(Path(sys.executable).with_name("python.exe"))
                environment["PROXY_DESK_AGENT_WINDOW_RESTORE"] = json.dumps(launch_settings, ensure_ascii=False)
            environment["PROXY_DESK_AGENT_SCRIPT"] = str(wrapper or path)
            # Expand the path in a quoted CMD argument with delayed expansion disabled.
            command = 'cmd.exe /d /v:off /s /c ""%PROXY_DESK_AGENT_SCRIPT%""'
            process = subprocess.Popen(command, cwd=path.parent, env=environment, creationflags=NO_WINDOW)
        except OSError:
            if wrapper:
                if registered:
                    self.agent_windows.cancel(identifier)
                wrapper.unlink(missing_ok=True)
            if checkpoint:
                checkpoint.unlink(missing_ok=True)
            raise
        if wrapper:
            def clean_up():
                process.wait()
                try:
                    wrapper.unlink(missing_ok=True)
                except OSError:
                    pass

            threading.Thread(target=clean_up, daemon=True).start()
        return bool(wrapper)

    @staticmethod
    def agent_script_editor():
        return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe")

    def agent_launcher(self, entry, node, agent, home, *, native=False):
        expected = node["expectedIp"]
        exit_check = f"-ExpectedExitIp {expected}" if expected else "-DynamicExit"
        # Do not load shell profiles that might re-inject credentials or aliases.
        base = ('@echo off\r\n\r\n'
                'wt.exe -d "%~dp0.." powershell -NoProfile -NoExit -File "%~dp0..\\use-proxy-new.ps1" '
                f'-ProxyHost "{entry["localHost"]}" -SocksPort {entry["socksPort"]} '
                f'-HttpPort {entry["httpPort"]} -StartScript "%~dp0..\\start-chain-new.bat" '
                f'{exit_check} -VerifySocks')
        arguments = f" -AgentName {agent}"
        if home:
            encoded = base64.b64encode(home.encode("utf-8")).decode("ascii")
            arguments += f" -AgentHomeBase64 {encoded}"
            if agent != "antigravity-acp":
                arguments += " -NativeAgentLogin" if native else " -IsolateAgentLogin"
        if not native and agent in ("claude", "gemini"):
            browser = (r"%~dp0..\no-browser.exe"
                       if agent == "claude" else "www-browser")
            environment = f'setlocal\r\nset "BROWSER={browser}"\r\n'
            if agent == "gemini":
                environment += 'set "NO_BROWSER=true"\r\n'
            base = base.replace("@echo off\r\n", "@echo off\r\n" + environment, 1)
            base = base.replace("wt.exe -d ", "wt.exe new-tab --inheritEnvironment -d ", 1)
        text = base + arguments + "\r\n"
        client = None
        if agent == "antigravity-acp":
            helper_args = [encoded, str(entry["socksPort"]), str(entry["httpPort"])]
            if entry["localHost"] != "127.0.0.1":
                helper_args += ["--proxy-host", entry["localHost"]]
            helper = ROOT / "antigravity_acp.py"
            client = {"command": sys.executable, "args": ["-I", str(helper), *helper_args]}
            text = text.replace("@echo off\r\n", '@echo off\r\nif /I "%~1"=="--stdio" goto acp_stdio\r\n', 1)
            call = f'-I "%~dp0..\\antigravity_acp.py" {" ".join(helper_args)}'
            text += ("\r\nexit /b %errorlevel%\r\n\r\n:acp_stdio\r\n"
                     "where python.exe >NUL 2>NUL\r\nif errorlevel 1 goto acp_stdio_py\r\n"
                     f"python.exe {call}\r\nexit /b %errorlevel%\r\n"
                     f":acp_stdio_py\r\npy.exe -3 {call}\r\nexit /b %errorlevel%\r\n")
        return text.encode("ascii"), client

    def generate_agent_script(self, payload):
        with LOCK:
            self.check_revision(payload.get("revision"))
            config = self.load()
            model = self.model(config)
            entry = self.choose(model["entries"], payload.get("id"))
            agent = payload.get("agent")
            if entry["kind"] != "terminal" or not isinstance(agent, str) or agent not in AGENTS:
                raise ManagerError("invalid_agent_home")
            profile = None
            if agent in PROFILE_PREFIXES:
                values = agent_home_paths({agent: payload.get("home")})
                if not values:
                    raise ManagerError("invalid_agent_home")
                profile = Path(values[agent])
                if profile.exists():
                    raise ManagerError("profile_exists", profile)
            home_path = str(profile) if profile is not None else ""
            node = self.choose(model["nodes"], entry["nodeId"])
            content, client = self.agent_launcher(entry, node, agent, home_path)
            name = agent_script_name(entry["launcherStem"], agent, home_path)
            script = self.agent_script_dir / name
            exists_error = "agent_script_exists" if profile is not None else "antigravity_script_exists"
            if script.exists():
                raise ManagerError(exists_error, name)
            catalog = self.agent_catalog(model)
            now = datetime.now().isoformat(timespec="microseconds")
            environment = self.agent_environment(agent, home_path, now)
            catalog["environments"].setdefault(environment["id"], environment)
            if environment["id"] in catalog["excluded"]:
                catalog["excluded"].remove(environment["id"])
            relative = script.relative_to(self.root).as_posix()
            catalog["scripts"][relative] = {"environmentId": environment["id"], "entryId": entry["id"],
                                            "file": relative, "created": now,
                                            "target": self.agent_targets(model)[entry["id"]]}
            self.agent_script_dir.mkdir(parents=True, exist_ok=True)
            if profile is not None:
                try:
                    prepared_files = self.prepare_agent_profile(agent, profile)
                except FileExistsError:
                    raise ManagerError("profile_exists", profile)
            created = False
            try:
                # Exclusive creation also protects against a concurrent external file creation.
                with script.open("xb") as stream:
                    created = True
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                atomic_write(self.root / AGENT_ENVIRONMENTS, encode_json(catalog))
            except Exception as exc:
                if created:
                    script.unlink(missing_ok=True)
                if profile is not None:
                    self.cleanup_agent_profile(profile, prepared_files)
                if not created and isinstance(exc, FileExistsError):
                    raise ManagerError(exists_error, name) from exc
                raise
            config_dir = {"gemini": ".gemini", "antigravity-acp": ACP_DATA_DIR}.get(agent)
            return {"filename": name, "path": str(script),
                    "home": home_path, "configDir": str(profile / config_dir) if config_dir else home_path,
                    "variable": AGENTS[agent][1], "client": client, "revision": self.revision()}

    def agent_home_suggestions(self):
        return {agent: str(self.next_agent_profile(self.profile_base, prefix))
                for agent, prefix in PROFILE_PREFIXES.items()}

    @staticmethod
    def next_agent_profile(parent, prefix, reserved=()):
        number = 1
        while True:
            candidate = parent / f"{prefix}-{number}"
            if not candidate.exists() and not candidate.is_symlink() and os.path.normcase(str(candidate)) not in reserved:
                return candidate
            number += 1

    def pick_environment_folder(self, payload):
        mode = payload.get("mode")
        if mode not in ("parent", "register", "bat"):
            raise ManagerError("invalid_request")
        english = payload.get("language") == "en"
        if mode == "parent":
            title = "Select the parent folder" if english else "选择环境父目录"
        elif mode == "register":
            title = "Select an existing Agent environment" if english else "选择已有 Agent 环境目录"
        else:
            title = "Select an Agent BAT file" if english else "选择 Agent BAT 文件"
        initial = self.agent_script_dir if mode == "bat" else self.profile_base
        return self.pick_windows_path(mode, title, initial)

    def pick_windows_path(self, mode, title, initial):
        if not initial.is_dir():
            initial = initial.parent if initial.parent.is_dir() else self.root
        script = """
import json
import sys
import tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)
root.update()
try:
    options = {"parent": root, "title": sys.argv[2], "initialdir": sys.argv[1]}
    if sys.argv[3] == "chat-files":
        selected = filedialog.askopenfilenames(**options)
    elif sys.argv[3] in ("bat", "exe"):
        extension = sys.argv[3]
        selected = filedialog.askopenfilename(filetypes=[(extension.upper(), "*." + extension)], **options)
    else:
        selected = filedialog.askdirectory(mustexist=True, **options)
finally:
    root.destroy()
print(json.dumps(selected))
"""
        try:
            selected = json.loads(run_process([sys.executable, "-I", "-c", script, str(initial), title, mode], 600))
        except (ManagerError, ValueError) as exc:
            error = "script_picker_failed" if mode == "exe" else "environment_picker_failed"
            raise ManagerError(error, getattr(exc, "detail", "")) from exc
        if mode == "chat-files":
            return {"paths": [str(Path(item)) for item in selected]}
        return {"path": str(Path(selected)) if selected else ""}

    @staticmethod
    def agent_settings(path, loader):
        try:
            if not path.is_file() or path.stat().st_size > MAX_BODY:
                return {}
            value = loader(path.read_text("utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def detect_agent_environment(self, folder):
        value = agent_home_paths({"claude": folder}).get("claude")
        if not value or not Path(value).is_dir():
            raise ManagerError("folder_missing", value or "")
        selected = Path(value).resolve()
        subfolders = {".gemini": "gemini", ACP_DATA_DIR.casefold(): "antigravity-acp"}
        selected_agent = subfolders.get(selected.name.casefold())
        home = selected.parent if selected_agent else selected
        leaf = home.name.casefold()
        settings = self.agent_settings(home / "settings.json", json.loads)
        codex = self.agent_settings(home / "config.toml", tomllib.loads)
        gemini = home / ".gemini"
        gemini_settings = self.agent_settings(gemini / "settings.json", json.loads)
        acp = home / ACP_DATA_DIR
        acp_settings = self.agent_settings(acp / "settings.json", json.loads)
        acp_auth = acp_settings.get("auth")
        recognized = {
            "claude": settings.get("forceLoginMethod") in ("claudeai", "console") or
                      (home / ".claude.json").is_file() or
                      ((home / ".credentials.json").is_file() and bool(settings)) or
                      ((home / "projects").is_dir() and any((home / "projects").glob("*/*.jsonl"))) or
                      ((leaf == ".claude" or leaf.startswith((".claude-", ".claude_"))) and
                       (bool(settings.keys() & {"permissions", "hooks", "model", "env", "enabledPlugins"}) or
                        (home / ".credentials.json").is_file())),
            "codex": bool(codex.keys() & {"cli_auth_credentials_store", "forced_login_method", "model_provider",
                                        "model_providers", "sandbox_mode", "approval_policy"})
                     or ((leaf == ".codex" or leaf.startswith((".codex-", ".codex_"))) and
                         ("model" in codex or (home / "auth.json").is_file()))
                     or ((home / "sessions").is_dir() and any(home.glob("state_*.sqlite")))
                     or (bool(codex) and (home / "auth.json").is_file()),
            "gemini": bool(gemini_settings.keys() & {"security", "general", "ui", "advanced", "model", "tools", "mcpServers"}) or
                      (gemini / "oauth_creds.json").is_file(),
            "antigravity-acp": (isinstance(acp_auth, dict) and acp_auth.get("type") == "oauth-personal") or
                               (acp / "antigravity-oauth-token").is_file(),
        }
        matches = [agent for agent, found in recognized.items() if found and (not selected_agent or agent == selected_agent)]
        if not matches:
            raise ManagerError("unknown_environment_directory")
        if len(matches) > 1:
            raise ManagerError("ambiguous_environment_directory")
        return matches[0], home

    def inspect_existing_environment(self, payload):
        source = payload.get("source")
        if source == "directory":
            return self.detect_agent_environment(payload.get("path"))
        if source != "bat":
            raise ManagerError("invalid_request")
        value = agent_home_paths({"claude": payload.get("path")}).get("claude")
        if not value or Path(value).suffix.lower() != ".bat":
            raise ManagerError("invalid_agent_bat")
        launcher = self.read_agent_launcher(Path(value))
        if not launcher:
            raise ManagerError("invalid_agent_bat")
        declared_agent, home, _, _ = launcher
        if not home:
            raise ManagerError("system_agent_environment")
        agent, profile = self.detect_agent_environment(home)
        if agent != declared_agent:
            raise ManagerError("agent_bat_environment_mismatch")
        return agent, profile

    def proposed_agent_profile(self, payload, environments):
        agent = payload.get("agent")
        if not isinstance(agent, str) or agent not in PROFILE_PREFIXES:
            raise ManagerError("invalid_agent_home")
        value = agent_home_paths({agent: payload.get("parent")}).get(agent)
        if not value:
            raise ManagerError("folder_missing")
        parent = Path(value).resolve()
        if not parent.is_dir() and (parent != self.profile_base.resolve() or parent.exists()):
            raise ManagerError("folder_missing", parent)
        reserved = {os.path.normcase(os.path.realpath(item["home"]))
                    for item in environments.values() if item["home"]}
        return agent, self.next_agent_profile(parent, PROFILE_PREFIXES[agent], reserved)

    @staticmethod
    def agent_environment(agent, home, created):
        key = os.path.normcase(os.path.realpath(home)) if home else ""
        identifier = hashlib.sha256(f"{agent}\0{key}".encode("utf-8")).hexdigest()[:24]
        return {"id": identifier, "agent": agent, "home": home,
                "name": PureWindowsPath(home).name if home else "", "created": created}

    @staticmethod
    def agent_targets(model):
        nodes = {node["id"]: node for node in model["nodes"]}
        return {entry["id"]: {"host": nodes[entry["nodeId"]]["addressKey"],
                              **{key: entry[key] for key in ("localHost", "socksPort", "httpPort")}}
                for entry in model["entries"] if entry["kind"] == "terminal"}

    def read_agent_catalog(self):
        try:
            return json.loads((self.root / AGENT_ENVIRONMENTS).read_text("utf-8"))
        except FileNotFoundError:
            return {"environments": {}, "scripts": {}, "excluded": []}

    @staticmethod
    def read_agent_launcher(path):
        try:
            stat = path.stat()
            if stat.st_size > 65536:
                return None
            text = path.read_text("utf-8-sig")
        except (OSError, UnicodeError):
            return None
        if not re.search(r'(?i)-File\s+(?:"[^"\r\n]*use-proxy-new\.ps1"|[^\s"]*use-proxy-new\.ps1)(?=\s|$)', text):
            return None
        arguments = {match[1].lower(): match[2] or match[3]
                     for match in re.finditer(r'(?i)(?<!\S)-(AgentName|AgentHomeBase64)\s+(?:"([^"\r\n]+)"|([^\s"]+))', text)}
        agent = arguments.get("agentname", "").lower()
        if agent not in AGENTS:
            return None
        home = ""
        try:
            if agent in PROFILE_PREFIXES:
                home = base64.b64decode(arguments.get("agenthomebase64", ""), validate=True).decode("utf-8")
                home = agent_home_paths({agent: home})[agent]
        except (ValueError, KeyError, ManagerError):
            return None
        return agent, home, text, stat

    def legacy_agent_script(self, path, model, targets):
        launcher = self.read_agent_launcher(path)
        if not launcher:
            return None
        agent, home, text, stat = launcher
        arguments = {match[1].lower(): match[2] or match[3]
                     for match in re.finditer(r'(?i)(?<!\S)-(ProxyHost|SocksPort|HttpPort|ExpectedExitIp)\s+(?:"([^"\r\n]+)"|([^\s"]+))', text)}
        try:
            socks = port_number(arguments.get("socksport"))
            http = port_number(arguments.get("httpport"))
        except (ValueError, KeyError, ManagerError):
            return None
        bind = normalized_ip(arguments.get("proxyhost", "").strip("[]"))
        if not bind:
            return None
        expected = normalized_ip(arguments.get("expectedexitip"))
        created = datetime.fromtimestamp(getattr(stat, "st_birthtime", stat.st_ctime)).isoformat(timespec="seconds")
        environment = self.agent_environment(agent, home, created)
        target = {"host": expected or "", "localHost": bind, "socksPort": socks, "httpPort": http}
        entry_id = None
        for entry in model["entries"]:
            candidate = targets.get(entry["id"])
            if not candidate or any(candidate[key] != target[key] for key in ("localHost", "socksPort", "httpPort")):
                continue
            matches_host = expected == candidate["host"] if expected else path.name.lower().startswith(entry["launcherStem"].lower() + "-")
            if matches_host:
                entry_id = entry["id"]
                target = candidate
                break
        relative = path.relative_to(self.root).as_posix()
        return environment, {"environmentId": environment["id"], "entryId": entry_id,
                             "file": relative, "target": target, "created": created}

    def agent_catalog(self, model):
        catalog = self.read_agent_catalog()
        environments, scripts = catalog["environments"], catalog["scripts"]
        system = self.agent_environment("antigravity", "", "")
        environments.setdefault(system["id"], system)
        targets = self.agent_targets(model)
        for path in [*self.script_files(), *self.agent_script_dir.glob(f"{SCRIPT_PREFIX}*.bat")]:
            relative = path.relative_to(self.root).as_posix()
            if relative in scripts or not is_agent_export(path.name):
                continue
            legacy = self.legacy_agent_script(path, model, targets)
            if not legacy:
                continue
            environment, script = legacy
            if environment["id"] not in catalog["excluded"]:
                environments.setdefault(environment["id"], environment)
                scripts[relative] = script
        return catalog

    def agent_environments_view(self, model):
        catalog = self.agent_catalog(model)
        targets = self.agent_targets(model)
        scripts = {}
        for script in catalog["scripts"].values():
            current = targets.get(script["entryId"])
            if not (self.root / script["file"]).is_file():
                status = "fileMissing"
            elif script["entryId"] is None:
                status = "unlinked"
            elif current is None:
                status = "entryMissing"
            else:
                status = "ready" if current == script["target"] else "changed"
            scripts.setdefault(script["environmentId"], []).append({**script, "status": status})
        result = []
        for environment in catalog["environments"].values():
            directory = self.agent_environment_directory(environment)
            exists = directory.is_dir()
            result.append({**environment, "directory": str(directory), "directoryExists": exists,
                           "available": not environment["home"] or exists,
                           "scripts": sorted(scripts.get(environment["id"], []),
                                             key=lambda item: (item["created"], item["file"]))})
        return sorted(result, key=lambda item: (item["created"], item["name"]), reverse=True)

    @staticmethod
    def agent_environment_directory(environment):
        home = environment["home"]
        return Path(home) if home else Path.home() / ".gemini" / "antigravity-cli"

    def save_environment_note(self, stored, payload):
        identifier = payload.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ManagerError("invalid_request")
        environments = stored["environments"]
        environment = environments.get(identifier)
        if environment is None:
            environment = self.agent_catalog(self.model())["environments"].get(identifier)
        if environment is None:
            raise ManagerError("not_found", status=404)
        note = normalize_note(payload.get("note"))
        changed = environment.get("note", "") != note
        if changed:
            if note:
                environment["note"] = note
            else:
                environment.pop("note", None)
            environments[identifier] = environment
            self.check_revision(payload.get("revision"))
            atomic_write(self.root / AGENT_ENVIRONMENTS, encode_json(stored))
        return {"id": identifier, "note": note, "changed": changed, "revision": self.revision()}

    def manage_agent_environment(self, payload):
        operation = payload.get("operation")
        if operation == "pick-folder":
            return self.pick_environment_folder(payload)
        with LOCK:
            self.check_revision(payload.get("revision"))
            stored = self.read_agent_catalog()
            if operation == "save-note":
                return self.save_environment_note(stored, payload)
            catalog = stored
            if operation not in ("inspect", "preview-create", "register", "create"):
                config = self.load()
                model = self.model(config)
                catalog = self.agent_catalog(model)
            environments = stored["environments"]
            identifier = payload.get("id")
            environment = self.choose(list(catalog["environments"].values()), identifier) if identifier else None
            if operation == "open":
                if not environment:
                    raise ManagerError("not_found")
                path = self.agent_environment_directory(environment)
                if not path.is_dir():
                    raise ManagerError("folder_missing", path)
                try:
                    os.startfile(str(path))
                except OSError as exc:
                    raise ManagerError("folder_open_failed", str(exc)) from exc
                return {"opened": str(path)}
            if operation in ("preview", "generate"):
                if not environment:
                    raise ManagerError("not_found")
                return self.generate_environment_scripts(model, catalog, environment, payload)
            if operation == "relocate":
                if not environment or not environment["home"] or Path(environment["home"]).exists():
                    raise ManagerError("environment_directory_changed")
                agent, profile = self.detect_agent_environment(payload.get("path"))
                if agent != environment["agent"] or str(profile) != payload.get("expectedHome"):
                    raise ManagerError("environment_directory_changed")
                if any(e["home"] and Path(e["home"]) == profile for e in catalog["environments"].values()):
                    raise ManagerError("environment_exists")
                tracker = self.agent_windows
                with tracker.condition:
                    related = [r for r in tracker.managed.values() if r["file"].endswith("-"+identifier)]
                    if any(not r.get("closed") or r.get("embeddedId") for r in related):
                        raise ManagerError("close_terminals")
                    previous = workbench_data.snapshot(self, atomic_write)
                    environments[identifier] = dict(environment,home=str(profile))
                    changes = {r["id"]: dict(r,profile=[agent,str(profile)],arguments="",argumentCwd="") for r in related}
                    self.check_revision(payload.get("revision"))
                    atomic_write(self.root / AGENT_ENVIRONMENTS, encode_json(stored))
                    try:
                        if changes:
                            next_rows = {**tracker.managed,**changes}
                            tracker.save_registry(next_rows.values())
                            tracker.managed = next_rows
                            tracker.wake()
                    except Exception:
                        atomic_write(self.root / AGENT_ENVIRONMENTS,encode_json(workbench_data.read(self.root,previous)[1][AGENT_ENVIRONMENTS]))
                        raise
                return {"backup":previous}
            if operation == "inspect":
                agent, profile = self.inspect_existing_environment(payload)
                detected = self.agent_environment(agent, str(profile), "")
                if detected["id"] in environments or any(e["home"] and Path(e["home"])==profile for e in environments.values()):
                    raise ManagerError("environment_exists")
                return {"agent": agent, "home": str(profile), "name": detected["name"]}
            if operation == "preview-create":
                agent, profile = self.proposed_agent_profile(payload, environments)
                return {"agent": agent, "home": str(profile)}
            created_files = None
            if operation == "rename" and environment:
                name = payload.get("name", "")
                if not isinstance(name, str) or len(name.strip()) > 80:
                    raise ManagerError("invalid_environment_name")
                environment["name"] = name.strip() or (PureWindowsPath(environment["home"]).name if environment["home"] else "")
                environments[identifier] = environment
            elif operation in ("create", "register"):
                if operation == "create":
                    agent, profile = self.proposed_agent_profile(payload, environments)
                    if str(profile) != payload.get("expectedHome"):
                        raise ManagerError("environment_directory_changed")
                else:
                    agent, profile = self.inspect_existing_environment(payload)
                    if str(profile) != payload.get("expectedHome") or agent != payload.get("expectedAgent"):
                        raise ManagerError("environment_directory_changed")
                environment = self.agent_environment(agent, str(profile), datetime.now().isoformat(timespec="microseconds"))
                if operation == "register" and agent != "antigravity-acp":
                    environment["native"] = True
                if environment["id"] in environments or any(e["home"] and Path(e["home"])==profile for e in environments.values()):
                    raise ManagerError("environment_exists")
                environments[environment["id"]] = environment
                if operation == "create":
                    try:
                        created_files = self.prepare_agent_profile(agent, profile)
                    except FileExistsError:
                        raise ManagerError("environment_directory_changed") from None
                if environment["id"] in stored["excluded"]:
                    stored["excluded"].remove(environment["id"])
            elif operation == "remove":
                if not environment or not environment["home"]:
                    raise ManagerError("invalid_request")
                environments.pop(identifier, None)
                stored["excluded"].append(identifier)
            elif operation != "scan":
                raise ManagerError("invalid_request")
            try:
                self.check_revision(payload.get("revision"))
                atomic_write(self.root / AGENT_ENVIRONMENTS, encode_json(catalog if operation == "scan" else stored))
            except Exception:
                if created_files is not None:
                    self.cleanup_agent_profile(profile, created_files)
                raise
            return {"id": environment["id"] if environment else None, "revision": self.revision()}

    def generate_environment_scripts(self, model, catalog, environment, payload):
        selected = payload.get("entryIds")
        if not isinstance(selected, list) or not selected or any(not isinstance(item, str) for item in selected):
            raise ManagerError("no_agent_targets")
        entries = {entry["id"]: entry for entry in model["entries"] if entry["kind"] == "terminal"}
        targets = self.agent_targets(model)
        home, agent = environment["home"], environment["agent"]
        if home and not Path(home).is_dir():
            raise ManagerError("folder_missing", home)
        reserved = {path.name.casefold() for path in self.agent_script_dir.iterdir()} if self.agent_script_dir.is_dir() else set()
        planned = []
        for entry_id in dict.fromkeys(selected):
            if entry_id not in entries:
                raise ManagerError("not_found", entry_id)
            initial = agent_script_name(entries[entry_id]["launcherStem"], agent, home)
            name, suffix = initial, 2
            while name.casefold() in reserved:
                name = f"{initial[:-4]}-{suffix}.bat"
                suffix += 1
            reserved.add(name.casefold())
            planned.append({"entryId": entry_id, "filename": name, "target": targets[entry_id]})
        if payload["operation"] == "preview":
            return {"files": planned}
        nodes = {node["id"]: node for node in model["nodes"]}
        self.check_revision(payload.get("revision"))
        self.agent_script_dir.mkdir(exist_ok=True)
        written = []
        try:
            for item in planned:
                entry = entries[item["entryId"]]
                content, client = self.agent_launcher(entry, nodes[entry["nodeId"]], agent, home)
                path = self.agent_script_dir / item["filename"]
                relative = path.relative_to(self.root).as_posix()
                with path.open("xb") as stream:
                    written.append(path)
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                item.update(file=relative, client=client, agent=agent)
                catalog["scripts"][relative] = {"environmentId": environment["id"], "entryId": entry["id"],
                                                "file": relative, "target": item["target"],
                                                "created": datetime.now().isoformat(timespec="microseconds")}
            atomic_write(self.root / AGENT_ENVIRONMENTS, encode_json(catalog))
        except Exception:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        return {"files": planned, "revision": self.revision()}

    @staticmethod
    def prepare_agent_profile(agent, profile):
        profile.mkdir(parents=True, exist_ok=False)
        files = []
        try:
            if agent == "codex":
                files.append(profile / "config.toml")
                atomic_write(files[-1], b'cli_auth_credentials_store = "file"\nforced_login_method = "chatgpt"\n')
            elif agent == "claude":
                files.append(profile / "settings.json")
                atomic_write(files[-1], encode_json({"forceLoginMethod": "claudeai"}))
            elif agent == "antigravity-acp":
                app_data = profile / ACP_DATA_DIR
                app_data.mkdir()
                files.append(app_data / "settings.json")
                atomic_write(files[-1], encode_json({"auth": {"type": "oauth-personal"}}))
            else:
                (profile / ".gemini").mkdir()
                files.append(profile / ".gemini" / "settings.json")
                atomic_write(files[-1], encode_json({
                    "security": {"auth": {"selectedType": "oauth-personal", "enforcedType": "oauth-personal"}},
                    "advanced": {"excludedEnvVars": ["GEMINI_API_KEY", "GOOGLE_API_KEY",
                        "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_ACCESS_TOKEN",
                        "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_GCA",
                        "GEMINI_FORCE_ENCRYPTED_FILE_STORAGE", "GEMINI_FORCE_FILE_STORAGE",
                        "GEMINI_CLI_HOME"]}}))
                # Stop generic dotenv discovery at this private home, rather than a parent directory.
                files.append(profile / ".env")
                atomic_write(files[-1], b"# Isolated Gemini profile; intentionally empty.\n")
            return files
        except Exception:
            Manager.cleanup_agent_profile(profile, files)
            raise

    @staticmethod
    def cleanup_agent_profile(profile, files):
        # Remove only this attempt's known files and empty directories, never an existing profile.
        for path in files:
            path.unlink(missing_ok=True)
        for path in (profile / ".gemini", profile / ACP_DATA_DIR, profile):
            if path.is_dir():
                path.rmdir()

    def default_core(self):
        bundled = self.root / "xray.exe"
        if self.core_override:
            return self.core_override
        if bundled.is_file():
            return bundled
        found = shutil.which("xray.exe")
        return Path(found).absolute() if found else DEFAULT_CORE if DEFAULT_CORE.is_file() else bundled

    @property
    def core(self):
        try:
            return Path((self.root / CORE_PATH_FILE).read_text("utf-8-sig").strip())
        except FileNotFoundError:
            return self.default_core()

    @staticmethod
    def validate_core_path(core):
        if not core.is_absolute() or core.name.casefold() != "xray.exe" or not core.is_file():
            raise ManagerError("core_missing", core)

    def validate(self, config, core=None):
        ins = config.get("inbounds", [])
        outs = config.get("outbounds", [])
        for objects in (ins, outs):
            tags = [o.get("tag") for o in objects]
            if any(not t for t in tags) or len(tags) != len(set(tags)):
                raise ManagerError("duplicate_tag")
        ports = [port_number(i["port"]) for i in ins]
        if len(ports) != len(set(ports)):
            raise ManagerError("duplicate_port")
        intags, outtags = {i["tag"] for i in ins}, {o["tag"] for o in outs}
        for rule in config.get("routing", {}).get("rules", []):
            if any(t not in intags for t in rule.get("inboundTag", [])):
                raise ManagerError("invalid_route")
            if rule.get("outboundTag") and rule["outboundTag"] not in outtags:
                raise ManagerError("invalid_route")
        if not outs:
            raise ManagerError("invalid_route")
        core = self.core if core is None else core
        self.validate_core_path(core)
        fd, name = tempfile.mkstemp(suffix=".json", prefix="proxy-validate-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encode_json(config))
            run_process([str(core), "run", "-test", "-c", name], 15)
        except ManagerError as exc:
            if exc.code == "process_failed":
                raise ManagerError("validation_failed", exc.detail) from exc
            raise
        finally:
            os.unlink(name)

    def network_snapshot(self):
        if os.name == "nt":
            try:
                from workbench_network import network_snapshot
                return network_snapshot(self.root / CONFIG)
            except (ImportError, AttributeError, ValueError, OSError) as exc:
                if self.diagnostics:
                    self.diagnostics.log(f"native snapshot unavailable ({type(exc).__name__}), using PowerShell")
        return self.powershell_network_snapshot()

    def display_network_snapshot(self, key):
        # Coalesce concurrent UI refreshes. Actions, probes and apply always read fresh data.
        with self.display_snapshot_lock:
            cached = self.display_snapshot
            if cached and cached[0] == key and time.monotonic() - cached[1] < 1:
                return cached[2]
            snapshot = self.network_snapshot()
            self.display_snapshot = (key, time.monotonic(), snapshot)
            return snapshot

    def powershell_network_snapshot(self):
        path = str(self.root / CONFIG).replace("'", "''")
        source = ("$target='" + path + "'; "
                  "$pattern='(?i)(?:^|[\\s\\x22])'+[regex]::Escape($target)+'(?=$|[\\s\\x22])'; "
                  "$ps=@(Get-CimInstance Win32_Process -Filter \"Name='xray.exe'\" | "
                  "Where-Object {$_.CommandLine -match $pattern}); "
                  "$listeners=@(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
                  "Select-Object LocalAddress,LocalPort,OwningProcess); "
                  "$programs=@(Get-CimInstance Win32_Process -Property Name,ProcessId,ParentProcessId,ExecutablePath "
                  "-ErrorAction SilentlyContinue | Select-Object Name,ProcessId,ParentProcessId,ExecutablePath); "
                  "[pscustomobject]@{processes=@($ps | ForEach-Object { "
                  "[pscustomobject]@{pid=$_.ProcessId;created=$_.CreationDate.ToUniversalTime().ToString('o')} }); "
                  "listeners=$listeners;programs=$programs} | ConvertTo-Json -Depth 5 -Compress")
        return json.loads(powershell(source, 20))

    @staticmethod
    def upstream_server(config):
        for outbound in config.get("outbounds", []):
            if outbound.get("tag") == UPSTREAM_TAG and outbound.get("protocol") == "socks":
                servers = outbound.get("settings", {}).get("servers", [])
                return servers[0] if len(servers) == 1 else {}
        return {}

    @staticmethod
    def listener_for(snapshot, host, port):
        addresses = {host, "::" if ":" in host else "0.0.0.0"}
        if host.casefold() == "localhost":
            addresses.update(("127.0.0.1", "::1", "::"))
        listeners = [item for item in snapshot.get("listeners", [])
                     if item["LocalPort"] == port and item["LocalAddress"] in addresses]
        return next((item for item in listeners if item["LocalAddress"] == host), listeners[0] if listeners else None)

    @staticmethod
    def upstream_client(pid, programs):
        fallback = {}
        seen = set()
        while pid in programs and pid not in seen:
            seen.add(pid)
            program = programs[pid]
            filename = program["Name"].casefold()
            name = UPSTREAM_CLIENTS.get(filename)
            if name:
                identity = {"name": name, "executable": program.get("ExecutablePath") or ""}
                if filename in UPSTREAM_GUI_APPS:
                    return identity
                if not fallback or name == "Clash Verge Rev":
                    fallback = identity
            pid = program["ParentProcessId"]
        return fallback

    def upstream_application(self, pid, snapshot):
        programs = {program["ProcessId"]: program for program in snapshot.get("programs", [])}
        client = self.upstream_client(pid, programs)
        if not client and pid in programs:
            program = programs[pid]
            client = {"name": Path(program["Name"]).stem, "executable": program.get("ExecutablePath") or ""}
        path = Path(client.get("executable") or "")
        if client.get("name") == "Clash Verge Rev" and path.is_absolute() and path.name.casefold() not in UPSTREAM_GUI_APPS:
            gui = next((path.with_name(name) for name in ("clash-verge.exe", "Clash Verge.exe")
                        if path.with_name(name).is_file()), None)
            if gui:
                path = gui
        path_is_executable = path.is_absolute() and path.suffix.casefold() == ".exe"
        return {"name": client.get("name", ""), "applicationPath": str(path) if path_is_executable else "",
                "canOpenApp": path_is_executable and path.name.casefold() in UPSTREAM_GUI_APPS}

    def open_upstream_application(self, operation, expected):
        with LOCK:
            server = self.upstream_server(self.load())
        snapshot = self.network_snapshot()
        listener = self.listener_for(snapshot, server.get("address", ""), server.get("port"))
        if not listener or listener["OwningProcess"] in {item["pid"] for item in snapshot.get("processes", [])}:
            raise ManagerError("upstream_app_unavailable")
        app = self.upstream_application(listener["OwningProcess"], snapshot)
        path = Path(app["applicationPath"])
        if not path.is_absolute() or not path.is_file() or expected != app["applicationPath"]:
            raise ManagerError("upstream_app_unavailable")
        folder = operation == "open-app-folder"
        if not folder and not app["canOpenApp"]:
            raise ManagerError("upstream_app_unavailable")
        try:
            if folder:
                os.startfile(str(path.parent))
            else:
                os.startfile(str(path), cwd=str(path.parent))
        except OSError as exc:
            raise ManagerError("upstream_app_open_failed", str(exc)) from exc
        return {"opened": str(path.parent if folder else path)}

    @staticmethod
    def accepts_socks5(endpoint):
        try:
            with socket.create_connection(endpoint, timeout=0.5) as sock, sock.makefile("rb") as reply:
                sock.sendall(b"\x05\x01\x00")
                return reply.read(2) == b"\x05\x00"
        except OSError:
            return False

    def discover_upstreams(self):
        snapshot = self.network_snapshot()
        chain = {process["pid"] for process in snapshot.get("processes", [])}
        programs = {program["ProcessId"]: program for program in snapshot.get("programs", [])}
        candidates = {}
        for listener in snapshot.get("listeners", []):
            pid = listener["OwningProcess"]
            if pid in chain or programs.get(pid, {}).get("Name", "").casefold() not in UPSTREAM_CLIENTS:
                continue
            address = ipaddress.ip_address(listener["LocalAddress"].partition("%")[0])
            if address.is_unspecified:
                address = ipaddress.ip_address("::1" if address.version == 6 else "127.0.0.1")
            if address.is_loopback:
                candidates[str(address), listener["LocalPort"]] = self.upstream_client(pid, programs)
        endpoints = sorted(candidates, key=lambda item: (candidates[item]["name"].casefold(), item[1], item[0]))
        with ThreadPoolExecutor(max_workers=8) as pool:
            working = zip(endpoints, pool.map(self.accepts_socks5, endpoints))
            return [{"host": host, "port": port, "name": candidates[host, port]["name"],
                     "icon": executable_icon(candidates[host, port]["executable"])}
                    for (host, port), accepted in working if accepted]

    @staticmethod
    def probe_socks_exit(proxy):
        detail = ""
        location_error = ""
        for endpoint in ("https://myip.ipip.net", "https://api.ipify.org", "https://checkip.amazonaws.com"):
            geographic = endpoint == "https://myip.ipip.net"
            try:
                output = run_process(["curl.exe", "--disable", "--proxy", proxy, "--noproxy", "",
                                      "--fail", "--silent", "--show-error", "--connect-timeout", "3", "--max-time", "7",
                                      "--write-out", r"\n%{time_starttransfer}", endpoint], 9)
                body, separator, duration = output.rpartition("\n")
                body = body if separator else output
                if geographic:
                    ip, location = parse_ipip_location(body)
                    result = {"ip": ip, "location": location}
                else:
                    result = {"ip": ip_address(body), "locationError": location_error}
            except ManagerError as exc:
                detail = exc.detail or exc.code
                if geographic:
                    location_error = detail
                continue
            if separator and re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,9})?", duration.strip()):
                result["latencyMs"] = round(float(duration) * 1000)
            return result
        raise ManagerError("upstream_probe_failed", detail)

    @staticmethod
    def v2ray_node_config(pid, core, port):
        if core.name.casefold() != "xray.exe" or not core.is_absolute() or not core.is_file():
            raise ManagerError("v2ray_node_unsupported")
        output = powershell(
            f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
            "if ($p) { [pscustomobject]@{command=$p.CommandLine; "
            "created=$p.CreationDate.ToUniversalTime().ToString('o')} | ConvertTo-Json -Compress }", 6)
        if not output:
            raise ManagerError("v2ray_node_changed")
        process = json.loads(output)
        args = windows_arguments(process["command"] or "")[1:]
        config_paths = []
        for i, argument in enumerate(args):
            flag, separator, value = argument.partition("=")
            if flag.lstrip("-").casefold() == "confdir":
                raise ManagerError("v2ray_node_unsupported")
            if flag.lstrip("-").casefold() in ("c", "config") and flag.startswith("-"):
                config_paths.append(value if separator else args[i + 1] if i + 1 < len(args) else "")
        if len(config_paths) != 1 or not config_paths[0]:
            raise ManagerError("v2ray_node_unsupported")
        path = Path(config_paths[0])
        if not path.is_absolute():
            if path.name != str(path) or core.parent.parent.name.casefold() != "bin":
                raise ManagerError("v2ray_node_unsupported")
            path = core.parent.parent.parent / "binConfigs" / path
        if path.suffix.casefold() != ".json" or not path.is_file():
            raise ManagerError("v2ray_node_unsupported")
        marker = path.stat().st_mtime_ns
        created = datetime.fromisoformat(process["created"].replace("Z", "+00:00")).timestamp()
        if marker / 1_000_000_000 > created:
            raise ManagerError("v2ray_node_changed")
        config = json.loads(path.read_text("utf-8-sig"))
        if not any(item.get("port") == port and item.get("protocol") in ("mixed", "socks")
                   for item in config.get("inbounds", [])):
            raise ManagerError("v2ray_node_unsupported")
        outbounds = config.get("outbounds", [])
        node = next((item for item in outbounds if item.get("tag") == "proxy"), None)
        if not node or node.get("protocol") in (None, "freedom", "direct", "blackhole", "dns", "loopback"):
            raise ManagerError("v2ray_node_unsupported")
        if config.get("routing", {}).get("balancers") or config.get("routing", {}).get("script"):
            raise ManagerError("v2ray_node_unsupported")
        return path, marker, [node, *(item for item in outbounds if item is not node)]

    def probe_v2ray_node(self, snapshot, pid, port):
        programs = {program["ProcessId"]: program for program in snapshot.get("programs", [])}
        core = Path(programs.get(pid, {}).get("ExecutablePath") or "")
        config, marker, outbounds = self.v2ray_node_config(pid, core, port)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            probe_port = reserve.getsockname()[1]
        user, password = secrets.token_hex(12), secrets.token_hex(16)
        probe_config = {
            "log": {"access": "none", "error": "none", "loglevel": "none"},
            "inbounds": [{"tag": "probe", "listen": "127.0.0.1", "port": probe_port, "protocol": "socks",
                          "settings": {"auth": "password", "accounts": [{"user": user, "pass": password}]}}],
            "outbounds": outbounds,
            "routing": {"rules": [{"type": "field", "inboundTag": ["probe"], "outboundTag": "proxy"}]},
        }
        # Pass the selected node's credentials by pipe. The short-lived listener requires a random password.
        with subprocess.Popen([str(core), "run", "-c", "stdin:"], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
                              cwd=config.parent, env={**os.environ, "XRAY_LOCATION_ASSET": str(core.parent.parent)}) as process:
            try:
                process.stdin.write(encode_json(probe_config))
                process.stdin.close()
                deadline = time.monotonic() + 4
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        with socket.create_connection(("127.0.0.1", probe_port), timeout=0.25) as sock, sock.makefile("rb") as reply:
                            sock.sendall(b"\x05\x01\x02")
                            if reply.read(2) == b"\x05\x02":
                                sock.sendall(b"\x01" + bytes([len(user)]) + user.encode("ascii") +
                                             bytes([len(password)]) + password.encode("ascii"))
                                if reply.read(2) == b"\x01\x00":
                                    break
                    except OSError:
                        pass
                    time.sleep(0.08)
                else:
                    raise ManagerError("v2ray_node_start_failed")
                result = self.probe_socks_exit(f"socks5h://{user}:{password}@127.0.0.1:{probe_port}")
            finally:
                if process.poll() is None:
                    process.kill()
        if config.stat().st_mtime_ns != marker:
            raise ManagerError("v2ray_node_changed")
        return result

    def test_upstream(self, host, port, verify_v2ray=False):
        previous = self.upstream_verification
        if previous and previous[:2] == (host, port):
            self.upstream_verification = None
        snapshot = self.network_snapshot()
        listener = self.listener_for(snapshot, host, port)
        if not listener or listener["OwningProcess"] in {item["pid"] for item in snapshot.get("processes", [])}:
            raise ManagerError("upstream_not_listening", host_port(host, port))
        pid = listener["OwningProcess"]
        programs = {program["ProcessId"]: program for program in snapshot.get("programs", [])}
        app = self.upstream_client(pid, programs).get("name")
        is_v2ray = app == "v2rayN"
        test_node = verify_v2ray and is_v2ray
        try:
            result = self.probe_socks_exit(f"socks5h://{host_port(host, port)}")
        except ManagerError as exc:
            if not test_node:
                raise
            result = {"error": {"code": exc.code, "detail": exc.detail}}
        if test_node:
            try:
                result["v2rayNode"] = self.probe_v2ray_node(snapshot, pid, port)
            except ManagerError as exc:
                result["v2rayNode"] = {"error": {"code": exc.code}}
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                result["v2rayNode"] = {"error": {"code": "v2ray_node_unsupported"}}
        if verify_v2ray and app:
            result["app"] = app
        measured = time.monotonic()
        if (not verify_v2ray and is_v2ray and previous and previous[:3] == (host, port, pid)
                and measured - previous[3] < 300 and "v2rayNode" in previous[4]):
            result["v2rayNode"] = previous[4]["v2rayNode"]
            measured = previous[3]
        self.upstream_verification = (host, port, pid, measured, result)
        return result

    def upstream_test_records(self):
        try:
            records = json.loads((self.root / UPSTREAM_TEST_RESULTS).read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return records if isinstance(records, dict) else {}

    def record_upstream_test(self, host, port):
        started = time.time_ns()
        try:
            result = self.test_upstream(host, port, verify_v2ray=True)
        except ManagerError as exc:
            result = {"error": {"code": exc.code, "detail": exc.detail}}
        address = host_port(host, port)
        completed = {**result, "host": host, "port": port, "at": time.time_ns() // 1_000_000}
        with LOCK:
            records = self.upstream_test_records()
            previous = records.pop(address, None)
            if isinstance(previous, dict) and isinstance(previous.get("record"), dict) and isinstance(previous.get("started"), int):
                if previous["started"] > started:
                    return previous["record"]
            records[address] = {"started": started, "record": completed}
            atomic_write(self.root / UPSTREAM_TEST_RESULTS, encode_json(dict(list(records.items())[-32:])))
        return completed

    def manage_upstream(self, payload):
        operation = payload.get("operation")
        if operation == "detect":
            return {"candidates": self.discover_upstreams()}
        if operation in ("open-app", "open-app-folder"):
            return self.open_upstream_application(operation, payload.get("applicationPath"))
        if operation == "pick-core":
            title = "Select xray.exe" if payload.get("language") == "en" else "选择 xray.exe"
            return self.pick_windows_path("exe", title, self.core.parent)
        if operation not in ("test", "save"):
            raise ManagerError("invalid_request")
        direct = operation == "save" and payload.get("direct") is True
        host, port = "", None
        if not direct:
            raw_address = str(payload.get("host", "")).strip().strip("[]")
            try:
                address = ipaddress.ip_address("127.0.0.1" if raw_address.casefold() == "localhost" else raw_address)
            except ValueError as exc:
                raise ManagerError("upstream_local_required") from exc
            if not address.is_loopback:
                raise ManagerError("upstream_local_required")
            host, port = str(address), port_number(payload.get("port"))
        with LOCK:
            config = self.load()
            if operation == "save":
                self.check_revision(payload.get("revision"))
            if any(port_number(inbound["port"]) == port for inbound in config.get("inbounds", [])):
                raise ManagerError("upstream_local_loop")
        if operation == "test":
            return self.record_upstream_test(host, port)
        core_input = payload.get("core")
        if not isinstance(core_input, str):
            raise ManagerError("invalid_request")
        core = Path(core_input.strip().strip('"'))
        self.validate_core_path(core)
        current = self.upstream_server(config)
        endpoint_changed = (current.get("address", ""), current.get("port")) != (host, port)
        result = self.test_upstream(host, port) if not direct and (endpoint_changed or core == self.core) else {}
        with LOCK:
            self.check_revision(payload.get("revision"))
            outbound = next((out for out in config["outbounds"] if out.get("tag") == UPSTREAM_TAG), None)
            if outbound is None:
                outbound = {"tag": UPSTREAM_TAG, "protocol": "freedom"}
                config["outbounds"].append(outbound)
            if outbound["protocol"] == "freedom" or direct:
                if endpoint_changed:
                    outbound.clear()
                    outbound.update(tag=UPSTREAM_TAG, protocol="freedom" if direct else "socks")
                    if not direct:
                        outbound["settings"] = {"servers": [{"address": host, "port": port}]}
            else:
                servers = outbound.get("settings", {}).get("servers")
                if (outbound.get("protocol") != "socks" or not isinstance(servers, list)
                        or len(servers) != 1 or not isinstance(servers[0], dict)):
                    raise ManagerError("upstream_config_invalid")
                if endpoint_changed:
                    servers[0].update(address=host, port=port)
                    servers[0].pop("users", None)
            changes = {CONFIG: encode_json(config)} if endpoint_changed else {}
            if core != self.core:
                changes[CORE_PATH_FILE] = (str(core) + "\n").encode("utf-8")
                changes.setdefault(CONFIG, (self.root / CONFIG).read_bytes())
            if changes:
                self.validate(config, core)
                result["backup"] = self.commit(changes, "save-upstream")
            self.fresh_config = False
            result["revision"] = self.revision()
            return result

    def runtime(self, display_key=None):
        try:
            data = self.network_snapshot() if display_key is None else self.display_network_snapshot(display_key)
            processes = data.get("processes") or []
            listeners = data.get("listeners") or []
            pids = {p["pid"] for p in processes}
            chain_ports = sorted({l["LocalPort"] for l in listeners if l["OwningProcess"] in pids})
            config = self.load()
            configured = {i["port"] for i in config["inbounds"]}
            pending = False
            if processes:
                created = min(datetime.fromisoformat(p["created"]).timestamp() for p in processes)
                pending = (self.root / CONFIG).stat().st_mtime > created
                core_file = self.root / CORE_PATH_FILE
                pending = pending or (core_file.is_file() and core_file.stat().st_mtime > created)
            server = self.upstream_server(config)
            host, port = server.get("address", ""), server.get("port")
            listener = self.listener_for(data, host, port)
            pid = listener["OwningProcess"] if listener else None
            ready = bool(listener and pid not in pids)
            client = self.upstream_application(pid, data) if ready else {}
            verification = self.upstream_verification
            result = (verification[4] if ready and verification and verification[:3] == (host, port, pid)
                      and time.monotonic() - verification[3] < 300 else {})
            return {"running": bool(processes), "pids": sorted(pids), "ports": chain_ports,
                    "pending": pending, "ready": bool(processes) and configured.issubset(chain_ports),
                    "upstreamReady": ready,
                    "upstream": {**client, "icon": executable_icon(client.get("applicationPath", "")),
                                 "verified": bool(result.get("ip")), **result},
                    "error": None}
        except (ManagerError, OSError, ValueError, KeyError) as exc:
            return {"running": False, "pids": [], "ports": [], "pending": None,
                    "ready": False, "upstreamReady": False, "error": str(exc)}

    def allocate_port(self, config, start=20001):
        used = {i["port"] for i in config.get("inbounds", [])}
        for number in range(start, 65536):
            if number in used:
                continue
            with socket.socket() as probe:
                # Windows exclusive bind also rejects unrelated listeners.
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    probe.bind(("127.0.0.1", number))
                    return number
                except OSError:
                    continue
        raise ManagerError("no_free_port")

    def check_new_ports(self, old, new):
        previous = {i["port"] for i in old.get("inbounds", [])}
        for inbound in new.get("inbounds", []):
            port = inbound["port"]
            if port in previous:
                continue
            with socket.socket() as probe:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError:
                    raise ManagerError("port_busy", port)

    @staticmethod
    def choose(items, item_id):
        for item in items:
            if item["id"] == item_id:
                return item
        raise ManagerError("not_found", item_id, 404)

    def add_entry(self, config, node_id, kind, socks_port=None, http_port=None, reuse=None):
        if kind not in ("socks", "terminal"):
            raise ManagerError("invalid_entry")
        key = uuid.uuid4().hex[:10]
        rules = config.setdefault("routing", {}).setdefault("rules", [])
        if reuse:
            socks_tag = reuse["id"]
            tags = next(rule["inboundTag"] for rule in rules if socks_tag in rule.get("inboundTag", []))
        else:
            socks_tag = f"in-{key}-socks"
            socks_port = port_number(socks_port) if socks_port not in (None, "") else self.allocate_port(config, 20010 if kind == "terminal" else 20001)
            config["inbounds"].append({"tag": socks_tag, "listen": "127.0.0.1", "port": socks_port,
                                       "protocol": "socks", "settings": {"udp": True}})
            tags = [socks_tag]
            rules.append({"type": "field", "inboundTag": tags, "outboundTag": node_id})
        if kind == "terminal":
            http_port = port_number(http_port) if http_port not in (None, "") else self.allocate_port(config, 20010)
            http_tag = f"in-{key}-http"
            config["inbounds"].append({"tag": http_tag, "listen": "127.0.0.1", "port": http_port,
                                       "protocol": "http", "settings": {}})
            tags.append(http_tag)
        return socks_tag

    def save_entry(self, config, model, payload):
        node_id = payload.get("nodeId")
        self.choose(model["nodes"], node_id)
        entry_id = payload.get("id")
        entry = self.choose(model["entries"], entry_id) if entry_id else None
        kind = entry["kind"] if entry else payload.get("kind")
        reuse = None
        if payload.get("reuseSocksId"):
            reuse = self.choose(model["entries"], payload["reuseSocksId"])
            if (kind != "terminal" or reuse["kind"] != "socks" or reuse["nodeId"] != node_id
                    or not reuse["socksNoAuth"] or
                    (entry and (entry["nodeId"] != node_id or entry["localHost"] != reuse["localHost"]))):
                raise ManagerError("invalid_socks_reuse")
        if not entry:
            if reuse and reuse["localHost"] != "127.0.0.1":
                raise ManagerError("invalid_socks_reuse")
            self.add_entry(config, node_id, kind, payload.get("socksPort"), payload.get("httpPort"), reuse)
            return
        rules = config["routing"]["rules"]
        rule = next(r for r in rules if entry_id in r.get("inboundTag", []))
        for inbound in config["inbounds"]:
            if inbound["tag"] not in entry["tags"]:
                continue
            if inbound["protocol"] == "http":
                inbound["port"] = port_number(payload.get("httpPort"))
                if reuse:
                    target = next(r for r in rules if reuse["id"] in r.get("inboundTag", []))
                    target["inboundTag"].append(inbound["tag"])
                    rule["inboundTag"].remove(inbound["tag"])
            elif not reuse:
                inbound["port"] = port_number(payload.get("socksPort"))
        if not reuse:
            rule["outboundTag"] = node_id

    def remove_entry(self, config, entry):
        tags = set(entry["tags"])
        config["inbounds"] = [i for i in config["inbounds"] if i["tag"] not in tags]
        config["routing"]["rules"] = [r for r in config["routing"]["rules"]
                                           if not tags.intersection(r.get("inboundTag", []))]

    def mutate(self, action, payload):
        with LOCK:
            self.check_revision(payload.get("revision"))
            old = self.load()
            config = copy.deepcopy(old)
            model = self.model(config)
            notes = self.node_notes()
            old_notes = notes.copy()
            if action == "save-node":
                node_id = payload.get("id")
                host, port = upstream_address(payload.get("host")), port_number(payload.get("port"))
                node = self.choose(model["nodes"], node_id) if node_id else None
                if ((not node or node["addressKey"] != host) and
                        any(n["addressKey"] == host for n in model["nodes"])):
                    raise ManagerError("duplicate_node")
                user, password = str(payload.get("username", "")), str(payload.get("password", ""))
                if any(c in user + password for c in ("\r", "\n", "\x00")):
                    raise ManagerError("invalid_credentials")
                if bool(user) != bool(password):
                    raise ManagerError("invalid_credentials")
                if node_id:
                    outbound = next(o for o in config["outbounds"] if o["tag"] == node_id)
                    server = outbound["settings"]["servers"][0]
                    server.update(address=server["address"] if node["addressKey"] == host else host, port=port)
                    if user:
                        existing_user = (server.get("users") or [{}])[0]
                        existing_user.update(user=user, **{"pass": password})
                        server["users"] = [existing_user]
                    else:
                        server.pop("users", None)
                else:
                    if not any(o.get("tag") == UPSTREAM_TAG for o in config["outbounds"]):
                        raise ManagerError("upstream_missing")
                    node_id = "out-" + uuid.uuid4().hex[:10]
                    server = {"address": host, "port": port}
                    if user:
                        server["users"] = [{"user": user, "pass": password}]
                    config["outbounds"].append({"tag": node_id, "protocol": "socks",
                        "settings": {"servers": [server]}, "streamSettings": {"sockopt": {"dialerProxy": UPSTREAM_TAG}}})
                    create_socks = payload.get("createSocks", True)
                    create_terminal = payload.get("createTerminal", True)
                    share_socks = create_socks and create_terminal and payload.get("shareSocks") is True
                    if create_socks and not share_socks:
                        self.add_entry(config, node_id, "socks", payload.get("socksPort"))
                    if create_terminal:
                        socks_port = payload.get("socksPort" if share_socks else "terminalSocksPort")
                        self.add_entry(config, node_id, "terminal", socks_port, payload.get("httpPort"))
                if "note" in payload:
                    update_node_note(notes, node_id, payload["note"])
            elif action == "save-note":
                node = self.choose(model["nodes"], payload.get("id"))
                node_id = node["id"]
                update_node_note(notes, node_id, payload.get("note"))
            elif action == "delete-node":
                node = self.choose(model["nodes"], payload.get("id"))
                for entry in model["entries"]:
                    if entry["nodeId"] == node["id"]:
                        self.remove_entry(config, entry)
                if any(r.get("outboundTag") == node["id"] for r in config["routing"]["rules"]):
                    raise ManagerError("advanced_reference")
                if any(o.get("streamSettings", {}).get("sockopt", {}).get("dialerProxy") == node["id"] for o in config["outbounds"]):
                    raise ManagerError("advanced_reference")
                config["outbounds"] = [o for o in config["outbounds"] if o["tag"] != node["id"]]
                notes.pop(node["id"], None)
            elif action == "save-entry":
                if "agentHomes" in payload:
                    raise ManagerError("invalid_request")
                self.save_entry(config, model, payload)
            elif action == "delete-entry":
                self.remove_entry(config, self.choose(model["entries"], payload.get("id")))
            else:
                raise ManagerError("not_found", action, 404)
            changes = {NODE_NOTES: encode_json(notes)} if notes != old_notes else {}
            if action == "save-note" or (config == old and action == "save-node" and "note" in payload):
                self.check_revision(payload.get("revision"))
                backup = self.commit(changes, action, include_record=True) if changes else None
                return {"backup": backup["id"] if backup else None, "revision": self.revision(), "noteOnly": True,
                        "note": {"id": node_id, "text": notes.get(node_id, "")}, "backupRecord": backup}
            self.validate(config)
            self.check_new_ports(old, config)
            if config != old:
                changes[CONFIG] = encode_json(config)
            # Recheck external edits after validation, immediately before committing.
            self.check_revision(payload.get("revision"))
            backup = self.commit(changes, action)
            return {"backup": backup, "revision": self.revision()}

    def commit(self, changes, label, *, include_record=False):
        self.backups.mkdir(exist_ok=True)
        created = datetime.now()
        backup_id = created.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        directory = self.backups / backup_id
        directory.mkdir()
        manifest = {"label": label, "created": created.isoformat(timespec="microseconds"), "files": {}}
        # Include config even when backing up only scripts so every backup is restorable.
        changes = dict(changes)
        for name in {CONFIG, NODE_NOTES, CORE_PATH_FILE, *changes}:
            self.safe_file(name)
            path = self.root / name
            manifest["files"][name] = path.is_file()
            if path.is_file():
                backup_file = directory / name
                backup_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, backup_file)
        atomic_write(directory / "manifest.json", encode_json(manifest))
        atomic_write(self.root / JOURNAL, encode_json({"backup": backup_id}))
        try:
            for name, data in changes.items():
                path = self.root / name
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, data)
        except Exception:
            self.restore_files(backup_id)
            (self.root / JOURNAL).unlink(missing_ok=True)
            raise
        # If restoration itself failed, execution never reaches this unlink: startup recovers it.
        (self.root / JOURNAL).unlink(missing_ok=True)
        if include_record:
            return {"id": backup_id, "created": manifest["created"], "label": label}
        return backup_id

    @staticmethod
    def safe_file(name):
        if name in (CONFIG, AGENT_CONFIG, AGENT_ENVIRONMENTS, NODE_NOTES, CORE_PATH_FILE):
            return
        if re.fullmatch(r"startWtByProxy-[\w.:-]+\.bat", name) and Path(name).name == name:
            return
        try:
            reference = agent_script_reference(name)
        except ManagerError as exc:
            raise ManagerError("invalid_backup") from exc
        if reference.as_posix() != name:
            raise ManagerError("invalid_backup")

    def backup_manifest(self, backup_id):
        if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", str(backup_id)):
            raise ManagerError("invalid_backup")
        directory = self.backups / backup_id
        try:
            manifest = json.loads((directory / "manifest.json").read_text("utf-8"))
        except (OSError, ValueError):
            raise ManagerError("invalid_backup")
        for name in manifest["files"]:
            self.safe_file(name)
        return directory, manifest

    def restore_files(self, backup_id):
        directory, manifest = self.backup_manifest(backup_id)
        for name, existed in manifest["files"].items():
            path = self.root / name
            if path.parent != self.root and path.resolve() != path:
                raise ManagerError("invalid_backup")
            if existed:
                data = (directory / name).read_bytes()
                if not path.is_file() or path.read_bytes() != data:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write(path, data)
            else:
                path.unlink(missing_ok=True)

    def restore(self, payload):
        with LOCK:
            self.check_revision(payload.get("revision"))
            directory, manifest = self.backup_manifest(payload.get("backup"))
            config = json.loads((directory / CONFIG).read_text("utf-8-sig"))
            # Old backups omit the core path and may contain launchers.
            core = None
            if CORE_PATH_FILE in manifest["files"]:
                core = (Path((directory / CORE_PATH_FILE).read_text("utf-8-sig").strip())
                        if manifest["files"][CORE_PATH_FILE] else self.default_core())
            self.validate(config, core)
            changes = {name: (directory / name).read_bytes() if existed else None
                       for name, existed in manifest["files"].items()
                       if name in (CONFIG, NODE_NOTES, CORE_PATH_FILE)}
            changes = {name: data for name, data in changes.items()
                       if ((self.root / name).read_bytes() if (self.root / name).is_file() else None) != data}
            if CORE_PATH_FILE in changes:
                changes.setdefault(CONFIG, (directory / CONFIG).read_bytes())
            self.check_new_ports(self.load(), config)
            self.check_revision(payload.get("revision"))
            return {"backup": self.commit(changes, "restore"), "revision": self.revision()}

    def data_action(self, payload):
        operation = payload.get("operation")
        if operation == "index":
            # Read bounded batches of immutable snapshots without holding the live edit lock.
            keys = payload.get("ids")
            if not isinstance(keys, list) or len(keys) > 30 or not all(isinstance(k, str) for k in keys):
                raise ManagerError("invalid_request")
            index = {}
            for key in keys:
                try:
                    directory, manifest = self.backup_manifest(key)
                    config = json.loads((directory / CONFIG).read_text("utf-8-sig"))
                    model = self.model(config, include_launchers=False)
                    terms = [f'{node["host"]}:{node["port"]}' for node in model["nodes"]]
                    for entry in model["entries"]:
                        terms.extend(str(entry[k]) for k in ("socksPort", "httpPort") if entry.get(k))
                    if manifest["files"].get(NODE_NOTES):
                        notes = json.loads((directory / NODE_NOTES).read_text("utf-8-sig"))
                        terms.extend(str(notes.get(node["id"], "")) for node in model["nodes"])
                    index[key] = " ".join(terms)
                except (ManagerError, OSError, ValueError, TypeError, KeyError, AttributeError):
                    index[key] = ""
            return {"index": index}
        with self.terminal_records_lock, LOCK:
            if operation == "snapshot":
                with self.agent_windows.condition:
                    return {"backup": workbench_data.snapshot(self, atomic_write)}
            key = payload.get("backup")
            if operation == "preview":
                if str(key).startswith("desk-"):
                    try:
                        _, _, summary = workbench_data.read(self.root, key)
                    except (OSError, ValueError, TypeError, KeyError) as exc:
                        raise ManagerError("invalid_backup") from exc
                    return dict(summary, currentRecords=len(self.agent_windows.managed),
                                currentProfiles=len(self.read_agent_catalog()["environments"]))
                directory, manifest = self.backup_manifest(key)
                old = self.load()
                new = json.loads((directory/CONFIG).read_text("utf-8-sig"))
                def describe(config, notes):
                    model = self.model(config, include_launchers=False)
                    return {n["id"]:(n["host"], n["port"], n.get("username"), n.get("password"),
                            notes.get(n["id"]), [(e["localHost"],e["socksPort"],e["httpPort"])
                            for e in model["entries"] if e["nodeId"]==n["id"]]) for n in model["nodes"]}
                before = describe(old, self.node_notes())
                notes = json.loads((directory/NODE_NOTES).read_text("utf8")) if manifest["files"].get(NODE_NOTES) else {}
                after = describe(new, notes)
                def label(row):
                    ports = [str(port) for _,s,h in row[-1] for port in (s,h) if port]
                    return row[0] + (" · " + "/".join(ports) if ports else "")
                return {"added":[label(after[k]) for k in after.keys()-before.keys()],
                        "removed":[label(before[k]) for k in before.keys()-after.keys()],
                        "changed":[label(before[k])+" → "+label(after[k]) for k in before.keys() & after.keys()
                                   if before[k]!=after[k]],"core":CORE_PATH_FILE in manifest["files"] and
                        ((directory/CORE_PATH_FILE).read_bytes() if manifest["files"][CORE_PATH_FILE] else None) !=
                        ((self.root/CORE_PATH_FILE).read_bytes() if (self.root/CORE_PATH_FILE).is_file() else None),
                        "upstream":self.upstream_server(old)!=self.upstream_server(new)}
            if operation != "restore":
                raise ManagerError("invalid_request")
            self.check_revision(payload.get("revision"))
            self.require_idle()
            with self.agent_windows.condition:
                if any(not r.get("closed") or r.get("embeddedId") for r in self.agent_windows.managed.values()):
                    raise ManagerError("close_terminals")
                try:
                    source = workbench_data.read(self.root, key)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ManagerError("invalid_backup") from exc
                if source[2]["hashes"] != payload.get("hashes"):
                    raise ManagerError("invalid_backup")
                previous = workbench_data.snapshot(self, atomic_write)
                try:
                    workbench_data.install(self,source,atomic_write)
                except Exception:
                    workbench_data.install(self,workbench_data.read(self.root, previous),atomic_write)
                    raise
                return {"backup":previous}

    def backup_list(self):
        results = [(r["created"],0,r["id"],r) for r in workbench_data.listing(self.root)]
        for directory in self.backups.glob("*"):
            try:
                _, manifest = self.backup_manifest(directory.name)
                created = manifest["created"]
                # Older manifests record whole seconds, so use the file time to break ties.
                file_time = (directory / "manifest.json").stat().st_mtime_ns
                record = {"id": directory.name, "created": created, "label": manifest["label"]}
                results.append((created, file_time, directory.name, record))
            except (ManagerError, KeyError, OSError):
                continue
        results.sort(key=lambda item: item[:3], reverse=True)
        return [record for _, _, _, record in results]

    def node_display(self):
        path = self.root / NODE_DISPLAY
        try:
            stat = path.stat()
            signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            cached = self.node_display_cache
            if cached and cached[0] == signature:
                return copy.deepcopy(cached[1])
            data = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            self.node_display_cache = None
            return {"version": 0, "orderVersion": 0, "order": None, "tests": {}}
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or type(data.get("orderVersion")) is not int or not isinstance(data.get("tests"), dict)
                or (data.get("order") is not None and not isinstance(data["order"], list))):
            raise ManagerError("node_display_invalid")
        self.node_display_cache = (signature, copy.deepcopy(data))
        return data

    @staticmethod
    def normalize_node_test(record):
        if not isinstance(record, dict):
            return None
        at = record.get("at")
        started = record.get("startedAt", at)
        if (type(at) is not int or type(started) is not int
                or not 0 < started <= at <= time.time_ns() // 1_000_000 + 300_000):
            return None
        clean = {"at": at, "startedAt": started}
        revision = record.get("configRevision")
        if isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{64}", revision):
            clean["configRevision"] = revision

        def text_fields(source, names):
            return {name: source[name][:4000] for name in names if isinstance(source.get(name), str)}

        if isinstance(error := record.get("error"), dict):
            clean["error"] = text_fields(error, ("code", "detail"))
        elif isinstance(result := record.get("result"), dict):
            safe_result = text_fields(result, ("location", "locationError"))
            addresses = set()
            for kind in ("SOCKS", "HTTP"):
                probe = result.get(kind)
                if isinstance(probe, dict) and isinstance(probe.get("ok"), bool):
                    fields = text_fields(probe, ("ip", "expected", "error"))
                    if fields.get("ip"):
                        addresses.add(fields["ip"])
                    fields["ok"] = probe["ok"]
                    latency = probe.get("latencyMs")
                    if type(latency) is int and latency >= 0:
                        fields["latencyMs"] = latency
                    safe_result[kind] = fields
            if not ("SOCKS" in safe_result or "HTTP" in safe_result):
                return None
            if isinstance(locations := result.get("locations"), dict):
                safe_result["locations"] = {ip: text_fields(locations[ip], ("location", "error"))
                                            for ip in addresses if isinstance(locations.get(ip), dict)}
            clean["result"] = safe_result
        else:
            return None
        return clean

    def update_node_display(self, payload):
        operation = payload.get("operation")
        if operation not in ("order", "import", "test"):
            raise ManagerError("invalid_request")
        with LOCK:
            data = self.node_display()
            if operation == "order" and payload.get("orderVersion") != data["orderVersion"]:
                return {"conflict": True, "display": data}
            model = self.model()
            before = copy.deepcopy(data)
            if operation == "order" or (operation == "import" and data["order"] is None):
                order = payload.get("order")
                if isinstance(order, list):
                    allowed = {node["id"] for node in model["nodes"]}
                    filtered = list(dict.fromkeys(node for node in order if isinstance(node, str) and node in allowed))
                    if filtered or operation == "order":
                        data["order"] = filtered
                        if filtered != before["order"]:
                            data["orderVersion"] += 1
            if operation in ("import", "test") and isinstance(tests := payload.get("tests"), dict):
                allowed = {entry["id"] for entry in model["entries"]}
                for entry_id in allowed.intersection(tests):
                    record = self.normalize_node_test(tests[entry_id])
                    previous = data["tests"].get(entry_id)
                    if record and (not previous or (record["startedAt"], record["at"]) >
                                   (previous["startedAt"], previous["at"])):
                        data["tests"][entry_id] = record
            if data != before:
                data["version"] += 1
                atomic_write(self.root / NODE_DISPLAY, encode_json(data))
            return {"display": data}

    def config_fingerprint(self):
        fingerprint = hashlib.sha256((self.root / CONFIG).read_bytes())
        core_file = self.root / CORE_PATH_FILE
        if core_file.is_file():
            fingerprint.update(core_file.read_bytes())
        return fingerprint.hexdigest()

    def state(self):
        start = time.monotonic()
        with LOCK:
            key = (self.network_generation, self.config_fingerprint())
        # Neither a slow OS query nor extracting the upstream icon should hold the edit lock.
        status = self.runtime(display_key=key)
        sampled = time.monotonic()
        with LOCK:
            if key != (self.network_generation, self.config_fingerprint()):
                status = self.runtime()
            acquired = time.monotonic()
            result = self.model()
            # Creation appends to the configuration arrays; edits retain their slots.
            result["nodes"].reverse()
            for node in result["nodes"]:
                node.pop("username", None)
                node.pop("password", None)
            result["entries"].reverse()
            suggested = self.agent_home_suggestions()
            for entry in result["entries"]:
                entry["localEndpoints"] = dict.fromkeys(entry["localEndpoints"], True)
                if entry["kind"] == "terminal":
                    entry["suggestedHomes"] = suggested
            server = self.upstream_server(self.load())
            host = server.get("address") or ""
            port = server.get("port")
            record_host = "127.0.0.1" if host.casefold() == "localhost" else normalized_ip(host) or host
            history = self.upstream_test_records().get(host_port(record_host, port)) if host else None
            result.update(revision=self.revision(), status=status, backups=self.backup_list(),
                          onboarding=True, coreAvailable=self.core.is_file(),
                          handoff=onboarding.has_handoff(self.root),
                          configPath=str(self.root / CONFIG), corePath=str(self.core), agentScriptGeneration=True,
                          needsSetup=not result["nodes"] and (self.fresh_config or not self.core.is_file()),
                          upstreamSettings={"host": host, "port": port},
                          upstreamLastTest=history.get("record") if isinstance(history, dict) else None,
                          agentLoginIsolation=True, agentProfilePathInput=True, profileBase=str(self.profile_base),
                          agentTypes=list(AGENTS), agentEnvironments=self.agent_environments_view(result), agentEnvironmentNotes=True,
                          suggestedAgentHomes=suggested, agentDirectoryPicker=True, agentLaunchersOnly=True,
                          agentScriptActions=False, agentScriptDelete=False, agentWindows=bool(self.agent_windows.desktop),
                          agentWindowAliases=True, agentWindowRecovery=True, agentWindowArguments=True,
                          agentWindowDirectoryLinks=True,
                          taskProtection=True, terminalLinks=True, embeddedTerminals=CONPTY_AVAILABLE, terminalHostActive=self.terminals.active(),
                          terminalDirectory=str(self.root.parent),
                          windowsBuild=sys.getwindowsversion().build,
                          windowMessages=True, windowReplies=True, windowChat=True,
                          nodeWorkspace=True, nodeDetails=True,
                          configRevision=self.config_fingerprint(), nodeDisplay=True)
        assembled = time.monotonic()
        try:
            apps = self.agent_script_app_details(self.agent_script_apps(), self.agent_script_defaults())
        except (ManagerError, OSError):
            apps = {"icons": {"terminal": "", "editor": ""}, "paths": {}}
        result["scriptAppIcons"] = apps["icons"]
        result["scriptAppPaths"] = apps["paths"]
        result["scriptEditorIcon"] = apps["icons"]["editor"]
        end = time.monotonic()
        if self.diagnostics and end - start >= .5:
            self.diagnostics.log(f"state snapshot={(sampled-start)*1000:.0f}ms "
                                 f"lock/recheck={(acquired-sampled)*1000:.0f}ms "
                                 f"model={(assembled-acquired)*1000:.0f}ms apps={(end-assembled)*1000:.0f}ms")
        return result

    def active_tasks(self):
        pending = set(self.reply_sync.pending_terminals)
        recent = self.recent_submissions.copy()
        pending.update(key for key, stamp in recent.items() if time.monotonic() - stamp < 5)
        return blockers(self.agent_windows, self.terminals, pending)

    def require_idle(self):
        waiting = self.active_tasks()
        if waiting:
            raise ManagerError("tasks_running", ", ".join(r["label"] for r in waiting), status=409)

    def apply(self, payload):
        with self.terminal_records_lock, LOCK:
            self.require_idle()
            self.check_revision(payload.get("revision"))
            self.validate(self.load())
            before = self.runtime()
            if before["error"]:
                raise ManagerError("process_failed", before["error"])
            # Keep an exact pre-restart snapshot for a user-triggered rollback.
            self.require_idle()
            snapshot = self.commit({}, "before-apply")
            self.network_generation += 1
            stop = self.root / "stop-chain-new.bat"
            start = self.root / "start-chain-new.bat"
            outputs = []
            try:
                for script in (stop, start):
                    if not script.is_file():
                        raise ManagerError("not_found", script)
                outputs.append(run_batch(stop))
                outputs.append(run_batch(start, core=self.core))
                status = self.runtime()
                if status["error"] or not status["ready"]:
                    raise ManagerError("not_ready", status["error"] or status["ports"])
                return {"backup": snapshot, "status": status, "output": "\n".join(outputs)}
            except ManagerError as exc:
                # Do not claim the currently saved config is a previous working version.
                # The UI exposes backups; restoration is explicit and independently validated.
                raise ManagerError("apply_failed", f"{exc.detail}\nBackup: {snapshot}") from exc

    def record_node_test(self, payload):
        started = time.time_ns() // 1_000_000
        with LOCK:
            self.check_revision(payload.get("revision"))
            entry = self.choose(self.model()["entries"], payload.get("id"))
            fingerprint = self.config_fingerprint()
        try:
            record = {"result": self.test_entry(payload)}
        except ManagerError as error:
            record = {"error": {"code": error.code, "detail": error.detail}}
        record.update(startedAt=started, at=time.time_ns() // 1_000_000, configRevision=fingerprint)
        with LOCK:
            self.check_revision(payload.get("revision"))
            display = self.update_node_display({"operation": "test", "tests": {entry["id"]: record}})
        return display

    def test_entry(self, payload):
        with LOCK:
            self.check_revision(payload.get("revision"))
            model = self.model()
            entry = self.choose(model["entries"], payload.get("id"))
            node = self.choose(model["nodes"], entry["nodeId"])
            status = self.runtime()
            if status["pending"]:
                raise ManagerError("pending_test")
            if not status["running"]:
                raise ManagerError("not_running")
        socks_address = host_port(entry["localHost"], entry["socksPort"])
        proxies = {"SOCKS": f"socks5://{socks_address}"}
        if entry["kind"] == "terminal":
            proxies["HTTP"] = f"http://{host_port(entry['localHost'], entry['httpPort'])}"
        result = {}
        for kind, proxy in proxies.items():
            failures = []
            for endpoint in ("https://api.ipify.org", "https://checkip.amazonaws.com"):
                try:
                    text = run_process(["curl.exe", "--disable", "--proxy", proxy, "--noproxy", "localhost,127.0.0.1",
                                        "--fail", "--silent", "--show-error", "--connect-timeout", "5", "--max-time", "12",
                                        "--write-out", r"\n%{time_starttransfer}", endpoint], 15)
                    body, separator, duration = text.rpartition("\n")
                    actual = ip_address(body if separator else text)
                    expected = node["expectedIp"]
                    probe = {"ip": actual, "expected": expected, "ok": expected is None or actual == expected}
                    if separator and re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,9})?", duration.strip()):
                        probe["latencyMs"] = round(float(duration) * 1000)
                    result[kind] = probe
                    break
                except ManagerError as exc:
                    failures.append(exc.detail or exc.code)
            else:
                result[kind] = {"ok": False, "error": "\n".join(failures)}
        locations = {}
        for kind in reversed(proxies):
            actual = result[kind].get("ip")
            if not actual or locations.get(actual, {}).get("location"):
                continue
            try:
                locations[actual] = {"location": proxy_location(proxies[kind], actual)}
            except ManagerError as exc:
                locations[actual] = {"error": exc.detail or exc.code}
        result["locations"] = locations
        primary = locations.get(result.get("HTTP", result["SOCKS"]).get("ip"), {})
        if "location" in primary:
            result["location"] = primary["location"]
        elif "error" in primary:
            result["locationError"] = primary["error"]
        with LOCK:
            # Refuse to attach a result to an entry edited while requests were in flight.
            self.check_revision(payload.get("revision"))
        return result


class LocalServer(ThreadingHTTPServer):
    # Windows SO_REUSEADDR can allow a second process to bind the same port.
    allow_reuse_address = False
    request_queue_size = 64
    managed = False
    stop_requested = False
    diagnostics = None
    workers = 4

    def serve_forever(self, poll_interval=.5):
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        # Keep a few workers warm so a health check needn't start a new Windows
        # thread. A long-lived event stream must never queue other requests.
        self.available = threading.BoundedSemaphore(self.workers)
        self.requests = queue.SimpleQueue()
        if self.diagnostics:
            self.diagnostics.last_tick = time.monotonic()
        for number in range(self.workers):
            threading.Thread(target=self.worker, daemon=True, name=f"http-{number}").start()
        try:
            super().serve_forever(poll_interval)
        finally:
            for _ in range(self.workers):
                self.requests.put(None)

    def process_request(self, request, client_address):
        request.settimeout(15)
        if self.available.acquire(False):
            self.requests.put((request, client_address, time.monotonic()))
        else:
            super().process_request(request, client_address)

    def worker(self):
        while (job := self.requests.get()) is not None:
            connection, address, accepted = job
            try:
                latency = time.monotonic() - accepted
                if latency > .5 and self.diagnostics:
                    self.diagnostics.log(f"slow dispatch elapsed={latency * 1000:.0f}ms")
                self.process_request_thread(connection, address)
            finally:
                self.available.release()

    def service_actions(self):
        if self.diagnostics:
            self.diagnostics.tick()

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        if hasattr(self, "manager"):
            if hasattr(self.manager, "reply_sync"):
                self.manager.reply_sync.close()
            self.manager.agent_windows.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalProxyManager/1"

    def log_message(self, fmt, *args):
        # Never log bodies, credentials, or security tokens.
        pass

    def send(self, status, data, content_type="application/json; charset=utf-8", cache="no-store"):
        body = encode_json(data) if isinstance(data, (dict, list)) else data
        styles = "'self'"
        if content_type.startswith("text/html") and b'nonce="terminal-style"' in body:
            nonce = secrets.token_urlsafe(24)
            body = body.replace(b'nonce="terminal-style"', f'nonce="{nonce}"'.encode())
            styles += f" 'nonce-{nonce}'"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", f"default-src 'self'; script-src 'self'; style-src {styles}; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        try:
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    def check_host(self):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected:
            raise ManagerError("forbidden", status=403)

    def do_GET(self):
        if self.server.diagnostics:
            with self.server.diagnostics.request("GET", self.path):
                return self.get_response()
        return self.get_response()

    def get_response(self):
        try:
            self.check_host()
            url = urlsplit(self.path)
            path = url.path
            if path == "/api/health":
                return self.send(200, {"app": "socks2vless-manager", "root": str(self.server.manager.root),
                                       "pid": os.getpid()})
            if path == "/api/state":
                return self.send(200, self.server.manager.state())
            if path == "/api/node-display":
                display = self.server.manager.node_display()
                since = parse_qs(url.query).get("since", [""])[0]
                return self.send(200, {} if since == str(display["version"]) else {"display": display})
            if path in ("/static/fonts/noto-emoji-18.ttf", "/static/fonts/CascadiaMono.ttf",
                        "/static/fonts/CascadiaMonoItalic.ttf"):
                return self.send(200, (ROOT / path[1:]).read_bytes(),
                                 "font/ttf", "public, max-age=86400")
            if path == "/api/session":
                return self.send(200, {"token": self.server.token, "managed": self.server.managed,
                                       "version": PRODUCT_VERSION, "startedAt": self.server.started_at})
            if path == "/api/agent-windows":
                supplied = parse_qs(url.query).get("token", [""])[0]
                if not secrets.compare_digest(supplied.encode("utf-8"), self.server.token.encode("ascii")):
                    raise ManagerError("forbidden", status=403)
                return self.stream_agent_windows(parse_qs(url.query).get("delta") == ["1"])
            if path.startswith("/api/i18n/"):
                language = path.rsplit("/", 1)[-1]
                if language not in ("zh", "en"):
                    raise ManagerError("not_found", status=404)
                resources = {}
                for line in (ROOT / "src" / f"messages_{language}.properties").read_text("utf-8").splitlines():
                    if line.strip() and not line.startswith("#"):
                        key, value = line.split("=", 1)
                        resources[key.strip()] = value.strip()
                return self.send(200, resources)
            files = {"/": ("proxy-manager.html", "text/html; charset=utf-8"),
                     "/static/js/terminals.js": ("static/js/terminals.js", "text/javascript; charset=utf-8"),
                     "/static/css/terminals.css": ("static/css/terminals.css", "text/css; charset=utf-8"),
                     "/static/js/proxy-manager.js": ("static/js/proxy-manager.js", "text/javascript; charset=utf-8"),
                     "/static/js/taskbar-clock.js": ("static/js/taskbar-clock.js", "text/javascript; charset=utf-8"),
                     "/static/js/wt-chat.js": ("static/js/wt-chat.js", "text/javascript; charset=utf-8"),
                     "/static/js/onboarding.js": ("static/js/onboarding.js", "text/javascript; charset=utf-8"),
                     "/static/css/onboarding.css": ("static/css/onboarding.css", "text/css; charset=utf-8"),
                     "/static/js/wt-messages.js": ("static/js/wt-messages.js", "text/javascript; charset=utf-8"),
                     "/static/css/wt-messages.css": ("static/css/wt-messages.css", "text/css; charset=utf-8"),
                     "/static/css/proxy-manager.css": ("static/css/proxy-manager.css", "text/css; charset=utf-8"),
                     "/help": ("help/zh.html", "text/html; charset=utf-8"),
                     "/help/en": ("help/en.html", "text/html; charset=utf-8"),
                     "/static/css/help.css": ("static/css/help.css", "text/css; charset=utf-8")}
            for asset in ("xterm.js", "addon-fit.js", "addon-search.js", "addon-unicode11.js",
                          "addon-webgl.js", "addon-web-links.js", "addon-serialize.js", "xterm.css"):
                mime = "text/css" if asset.endswith(".css") else "text/javascript"
                name = "static/vendor/xterm/" + asset
                files["/" + name] = (name, mime + "; charset=utf-8")
            files["/static/img/ai-environment-manager.ico"] = ("static/img/ai-environment-manager.ico", "image/x-icon")
            files["/static/emoji-catalog.json"] = ("static/emoji-catalog.json", "application/json; charset=utf-8")
            for image in ("claude-code", "codex", "gemini", "antigravity", "region-flags", "ai-environment-manager"):
                name = f"static/img/{image}.png"
                files[f"/{name}"] = (name, "image/png")
            for image in ("first-use", "overview", "add-node", "entries", "apply", "connection-test", "agent", "agent-registration", "restore"):
                name = f"help/screenshots/{image}.png"
                files[f"/{name}"] = (name, "image/png")
            if path not in files:
                raise ManagerError("not_found", status=404)
            name, mime = files[path]
            return self.send(200, (ROOT / name).read_bytes(), mime)
        except ManagerError as exc:
            self.send(exc.status, {"error": exc.code, "detail": exc.detail})
        except Exception as exc:
            self.send(500, {"error": "internal_error", "detail": str(exc)})

    def stream_agent_windows(self, delta=False):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.connection.settimeout(10)
        version = -1
        stream = WindowStream() if delta else None
        try:
            while True:
                updated, rows, closed = self.server.manager.agent_windows.changes(version, 12)
                if closed:
                    return
                data = ": heartbeat\n\n"
                if updated != version:
                    event = stream.update(rows) if stream else rows
                    data = f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                self.wfile.write(data.encode("utf-8"))
                self.wfile.flush()
                version = updated
        except (ConnectionError, TimeoutError):
            pass

    def do_POST(self):
        if self.server.diagnostics:
            with self.server.diagnostics.request("POST", self.path):
                return self.post_response()
        return self.post_response()

    def post_response(self):
        try:
            self.check_host()
            expected_origin = f"http://127.0.0.1:{self.server.server_port}"
            if self.headers.get("Origin") not in (None, expected_origin):
                raise ManagerError("forbidden", status=403)
            if not secrets.compare_digest(self.headers.get("X-Manager-Token", ""), self.server.token):
                raise ManagerError("forbidden", status=403)
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                raise ManagerError("invalid_request")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ManagerError("invalid_request")
            if not 0 < length <= MAX_BODY:
                raise ManagerError("invalid_request")
            try:
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError()
            except ValueError:
                raise ManagerError("invalid_request")
            action = urlsplit(self.path).path.removeprefix("/api/")
            manager = self.server.manager
            if action == "stop-workbench" and self.server.managed:
                with manager.terminal_records_lock, LOCK:
                    manager.require_idle()
                    self.server.stop_requested = True
                    self.send(200, {"stopped": True})
                    self.server.shutdown()
                return
            if action == "task-status":
                result = {"waiting": manager.active_tasks()}
            elif action == "parse":
                result = parse_node_line(payload.get("line", ""))
            elif action == "open-folder":
                result = manager.open_folder(payload)
            elif action == "agent-script" and payload.get("operation") not in ("delete", "run", "edit"):
                result = manager.manage_agent_script(payload)
            elif action == "onboarding":
                result = self.server.manager.onboarding_action(payload)
            elif action == "terminal":
                result = manager.terminal_action(payload)
            elif action == "window-messages":
                result = manager.window_messages(payload)
                if isinstance(result, tuple):
                    return self.send(200, *result)
            elif action == "terminal-script-policy":
                result = manager.terminal_script_policy(payload)
            elif action == "null-browser":
                result = manager.manage_null_browser(payload)
            elif action == "upstream":
                result = manager.manage_upstream(payload)
            elif action == "apply":
                result = manager.apply(payload)
            elif action == "workbench-data":
                result = manager.data_action(payload)
            elif action == "restore":
                result = manager.restore(payload)
            elif action == "test":
                result = manager.record_node_test(payload) if payload.get("record") is True else manager.test_entry(payload)
            elif action == "node-display" and payload.get("operation") in ("order", "import"):
                result = manager.update_node_display(payload)
            elif action == "agent-environment" and payload.get("operation") not in ("preview", "generate", "scan"):
                result = manager.manage_agent_environment(payload)
            elif action == "node-credentials":
                result = manager.node_credentials(payload)
            elif action == "local-endpoint":
                result = manager.local_endpoint(payload)
            elif action in ("save-node", "save-note", "delete-node", "save-entry", "delete-entry"):
                result = manager.mutate(action, payload)
            else:
                raise ManagerError("not_found", status=404)
            self.send(200, result)
        except ManagerError as exc:
            self.send(exc.status, {"error": exc.code, "detail": exc.detail})
        except Exception as exc:
            self.send(500, {"error": "internal_error", "detail": str(exc)})


def open_workbench_url(url):
    if is_null_browser(query_association("http", ASSOCSTR_PROGID)):
        print(f"NullBrowser handles HTTP. Open {url} in Chrome, Edge, or another browser.", flush=True)
    else:
        webbrowser.open(url)


def set_launcher_console_brand():
    if os.environ.get("PROXY_DESK_LAUNCHER_CONSOLE") != "1":
        return
    kernel32, user32 = ctypes.windll.kernel32, ctypes.windll.user32
    kernel32.SetConsoleTitleW.argtypes = (wintypes.LPCWSTR,)
    kernel32.SetConsoleTitleW(PRODUCT_NAME)
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    window = kernel32.GetConsoleWindow()
    if not window:
        return
    user32.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                 ctypes.c_int, ctypes.c_int, wintypes.UINT)
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SendMessageW.restype = wintypes.LPARAM
    for kind, size in ((0, 16), (1, 32)):
        handle = user32.LoadImageW(None, str(PRODUCT_ICON), 1, size, size, 0x0010)
        if handle:
            user32.SendMessageW(window, 0x0080, kind, handle)  # WM_SETICON


def ensure_launcher_shortcut(background=False):
    launcher = ROOT / "z-run-proxy-manager.bat"
    target = Path(sys.executable).with_name("pythonw.exe") if background else launcher
    shortcut = ROOT / f"{PRODUCT_NAME}.lnk"
    if not target.is_file() or not PRODUCT_ICON.is_file():
        return
    paths = {
        "shortcut": shortcut,
        "target": target,
        "arguments": subprocess.list2cmdline([str(ROOT / "workbench_launcher.py")]) if background else "",
        "legacyTarget": launcher,
        "directory": ROOT,
        "iconLocation": f"{PRODUCT_ICON},0",
        "description": PRODUCT_NAME,
    }
    variables = "; ".join("$" + key + "='" + str(value).replace("'", "''") + "'" for key, value in paths.items())
    powershell(variables + "; " + """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($shortcut)
if ((Test-Path -LiteralPath $shortcut) -and $link.Description -ne $description -and $link.TargetPath -ne $legacyTarget) {
    return
}
if ($link.TargetPath -ne $target -or $link.Arguments -ne $arguments -or $link.WorkingDirectory -ne $directory -or $link.IconLocation -ne $iconLocation) {
    $link.TargetPath = $target
    $link.Arguments = $arguments
    $link.WorkingDirectory = $directory
    $link.IconLocation = $iconLocation
    $link.Description = $description
    $link.Save()
}
""", timeout=5)


def watch_launcher(server, pid):
    from agent_windows import WindowsDesktop
    from workbench_launcher import wait_any

    desktop = WindowsDesktop()
    parent = desktop.open_process(0x00100000, False, pid)  # SYNCHRONIZE
    if not parent:
        raise SystemExit("Workbench launcher exited before the server started.")
    trace = desktop.new_event(None, False, False, trace_event(os.getpid()))

    def monitor():
        handles = (wintypes.HANDLE * 2)(parent, trace)
        try:
            while True:
                result = wait_any(2 if trace else 1, handles, False, 0xffffffff)
                if result == 1:
                    # Independent of TCP, HTTP workers and the configuration lock.
                    server.diagnostics.dump("launcher-timeout")
                else:
                    if result == 0:
                        server.shutdown()
                    return
        finally:
            if trace:
                desktop.close_handle(trace)
            desktop.close_handle(parent)

    threading.Thread(target=monitor, daemon=True, name="launcher-monitor").start()


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    set_launcher_console_brand()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--xray", type=Path)
    parser.add_argument("--profile-base", type=Path)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--launcher-pid", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    selected_root = args.root.resolve()
    if selected_root == ROOT and args.port == DEFAULT_PORT and (
            args.launcher_pid or os.environ.get("PROXY_DESK_LAUNCHER_CONSOLE") == "1"):
        try:
            ensure_launcher_shortcut(background=bool(args.launcher_pid))
        except ManagerError:
            print(f"{PRODUCT_NAME}启动快捷方式创建失败。", flush=True)
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = LocalServer(("127.0.0.1", args.port), Handler)
    except OSError:
        if args.launcher_pid:
            raise SystemExit(f"Unable to bind workbench port {args.port}.")
        # Reuse only this application serving this exact directory.
        import urllib.request
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url + "api/health", timeout=3) as response:
                health = json.load(response)
            if health.get("app") != "socks2vless-manager" or health.get("root") != str(selected_root):
                raise ValueError()
        except Exception:
            raise SystemExit(f"Port {args.port} is occupied by another service.")
        if not args.no_browser:
            open_workbench_url(url)
        print(f"{PRODUCT_NAME} already running: {url}", flush=True)
        return
    try:
        legacy = LEGACY_PROFILE_BASE.is_dir() and (selected_root / CONFIG).is_file()
        profile_base = args.profile_base or (LEGACY_PROFILE_BASE if legacy else DEFAULT_PROFILE_BASE)
        manager = Manager(selected_root, args.xray, profile_base)
        manager.initialize_config()
    except Exception:
        server.server_close()
        raise
    server.manager = manager
    server.diagnostics = manager.diagnostics = Diagnostics(manager.root, server.server_port)
    try:
        migrated = manager.migrate_terminal_records()
        if migrated:
            server.diagnostics.log(f"Converted {migrated} terminal records to direct launch")
    except (OSError, ValueError, TypeError, KeyError, ManagerError) as exc:
        server.diagnostics.log(f"Skipped terminal migration: {type(exc).__name__}")
    manager.reply_sync.diagnostics = server.diagnostics
    manager.agent_windows.history_observer = manager.reply_sync.schedule
    manager.agent_windows.terminal_observer = manager.reply_sync.finish_terminal
    if any(row.get("embeddedStarted") or not row.get("closed") and any((row.get("work") or {}).get(k) for k in ("message", "quiet"))
           for row in manager.agent_windows.managed.values()):
        manager.reply_sync.schedule()
    server.token = secrets.token_urlsafe(32)
    server.managed = bool(args.launcher_pid)
    print(f"{PRODUCT_NAME}: {url}\nConfig: {manager.root / CONFIG}\nCtrl+C to stop the manager (Xray keeps running).", flush=True)
    if not args.no_browser:
        open_workbench_url(url)
    try:
        if args.launcher_pid:
            watch_launcher(server, args.launcher_pid)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    if server.stop_requested:
        raise SystemExit(73)


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit) as exc:
        if os.environ.get("PROXY_DESK_LAUNCHER_CONSOLE") != "1" or not sys.stdin.isatty():
            raise
        exit_code = 1
        if isinstance(exc, SystemExit):
            if not exc.code:
                raise
            if isinstance(exc.code, int):
                exit_code = exc.code
            else:
                print(exc.code, file=sys.stderr, flush=True)
        else:
            sys.excepthook(*sys.exc_info())
        try:
            input("Press Enter to close...")
        except (EOFError, KeyboardInterrupt):
            pass
        raise SystemExit(exit_code) from None
