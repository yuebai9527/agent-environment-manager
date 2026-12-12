"""Register a per-user HTTP/HTTPS handler and guide changes in Windows Settings."""

import ctypes
from ctypes import wintypes
import json
import msvcrt
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote
import winreg


APP_NAME = "Proxy Desk NullBrowser"
PROG_ID = "ProxyDesk.NullBrowser.URL"
CLIENT_KEY = r"Software\Clients\StartMenuInternet\ProxyDesk.NullBrowser"
CLASSES_KEY = r"Software\Classes" + "\\" + PROG_ID
REGISTERED_APPS = r"Software\RegisteredApplications"
SETTINGS_URI = "ms-settings:defaultapps"
PROTOCOLS = ("http", "https")
ASSOCF_IS_PROTOCOL = 0x1000
ASSOCSTR_EXECUTABLE = 2
ASSOCSTR_FRIENDLYAPPNAME = 4
ASSOCSTR_PROGID = 20
SHCNE_ASSOCCHANGED = 0x08000000
SHCNF_FLUSH = 0x1000


class NullBrowserError(Exception):
    pass


def query_association(protocol, kind):
    query = ctypes.windll.shlwapi.AssocQueryStringW
    query.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
                      wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    query.restype = ctypes.c_long
    size = wintypes.DWORD(0)
    query(ASSOCF_IS_PROTOCOL, kind, protocol, None, None, ctypes.byref(size))
    if not 0 < size.value <= 32768:
        return ""
    buffer = ctypes.create_unicode_buffer(size.value)
    result = query(ASSOCF_IS_PROTOCOL, kind, protocol, None, buffer, ctypes.byref(size))
    return buffer.value if result == 0 else ""


def current_associations():
    result = {}
    for protocol in PROTOCOLS:
        prog_id = query_association(protocol, ASSOCSTR_PROGID)
        name = APP_NAME if is_null_browser(prog_id) else query_association(protocol, ASSOCSTR_FRIENDLYAPPNAME)
        result[protocol] = {"id": prog_id, "name": name or prog_id}
    return result


def is_null_browser(prog_id):
    return prog_id.casefold() == PROG_ID.casefold()


def registered_app(prog_id, protocol):
    """Find an installed registered app that advertises the saved association."""
    for hive, parameter in ((winreg.HKEY_CURRENT_USER, "registeredAppUser"),
                            (winreg.HKEY_LOCAL_MACHINE, "registeredAppMachine")):
        try:
            with winreg.OpenKey(hive, REGISTERED_APPS) as apps:
                names = [winreg.EnumValue(apps, index)[:2] for index in range(winreg.QueryInfoKey(apps)[1])]
        except OSError:
            continue
        for name, capabilities in names:
            if not isinstance(capabilities, str):
                continue
            try:
                with winreg.OpenKey(hive, capabilities + r"\URLAssociations") as key:
                    claimed, _ = winreg.QueryValueEx(key, protocol)
            except OSError:
                continue
            if isinstance(claimed, str) and claimed.casefold() == prog_id.casefold():
                return parameter, name
    return None


def open_default_settings(target=None):
    if target and sys.getwindowsversion().build >= 22000:
        parameter, name = target
        try:
            os.startfile(f"{SETTINGS_URI}?{parameter}={quote(name, safe='')}")
            return
        except OSError:
            pass
    os.startfile(SETTINGS_URI)


def write_registration(pythonw, handler):
    command = f'"{pythonw}" -I "{handler}" "%1"'
    capabilities = CLIENT_KEY + r"\Capabilities"
    settings = (
        (CLASSES_KEY, {"": APP_NAME, "URL Protocol": "", "FriendlyTypeName": APP_NAME}),
        (CLASSES_KEY + r"\DefaultIcon", {"": f'"{pythonw}",0'}),
        (CLASSES_KEY + r"\shell\open\command", {"": command}),
        (CLIENT_KEY, {"": APP_NAME}),
        (CLIENT_KEY + r"\DefaultIcon", {"": f'"{pythonw}",0'}),
        (CLIENT_KEY + r"\shell\open\command", {"": f'"{pythonw}" -I "{handler}"'}),
        (capabilities, {"ApplicationName": APP_NAME,
                        "ApplicationDescription": "Silently handles HTTP and HTTPS links for Proxy Desk.",
                        "ApplicationIcon": f'"{pythonw}",0'}),
        (capabilities + r"\URLAssociations", dict.fromkeys(PROTOCOLS, PROG_ID)),
        # Publish the registration after its handler and capabilities exist.
        (REGISTERED_APPS, {APP_NAME: capabilities}),
    )
    for path, values in settings:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            for name, value in values.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_FLUSH, None, None)


class NullBrowser:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else (
            Path(os.environ["LOCALAPPDATA"]) / "ProxyDesk" / "NullBrowser")
        self.snapshot = self.directory / "previous-browser.json"
        self.log = self.directory / "urls.txt"

    def read_snapshot(self):
        try:
            saved = json.loads(self.snapshot.read_text(encoding="utf-8"))
            for protocol in PROTOCOLS:
                item = saved[protocol]
                if (not isinstance(item["name"], str) or not isinstance(item["id"], str)
                        or not item["id"] or is_null_browser(item["id"])):
                    return None
            return {protocol: saved[protocol] for protocol in PROTOCOLS}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def write_file(self, filename, data):
        fd, temp = tempfile.mkstemp(prefix=".null-browser-", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(temp, filename)
        finally:
            Path(temp).unlink(missing_ok=True)

    def status(self):
        current = current_associations()
        saved = self.read_snapshot()
        active = [p for p in PROTOCOLS if is_null_browser(current[p]["id"])]
        if active:
            self.install_handler()
        restored = bool(saved and all(current[p]["id"].casefold() == saved[p]["id"].casefold()
                                      for p in PROTOCOLS))
        return {"current": current, "saved": saved, "active": active, "restored": restored,
                "logging": True}

    def install_handler(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        handler = self.directory / "handler.pyw"
        source = Path(__file__).with_name("null-browser-handler.pyw").read_bytes()
        if not handler.is_file() or handler.read_bytes() != source:
            self.write_file(handler, source)
        return handler

    def prepare_enable(self):
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.is_file():
            raise NullBrowserError("null_browser_pythonw_missing")
        previous = self.status()
        if not previous["active"] and not all(previous["current"][p]["id"] for p in PROTOCOLS):
            raise NullBrowserError("null_browser_association_unknown")
        if previous["active"] and not previous["saved"]:
            raise NullBrowserError("null_browser_snapshot_missing")
        self.directory.mkdir(parents=True, exist_ok=True)
        if not previous["active"]:
            self.write_file(self.snapshot, json.dumps(previous["current"], ensure_ascii=False).encode("utf-8"))
        handler = self.install_handler()
        write_registration(pythonw, handler)
        open_default_settings(("registeredAppUser", APP_NAME))
        return self.status()

    def guide_restore(self):
        status = self.status()
        target = None
        missing = []
        if status["saved"]:
            for protocol in PROTOCOLS:
                previous = status["saved"][protocol]["id"]
                if status["current"][protocol]["id"].casefold() == previous.casefold():
                    continue
                app = registered_app(previous, protocol)
                if app is None:
                    missing.append(protocol)
                elif target is None:
                    target = app
        if not status["restored"]:
            open_default_settings(target)
        return {**status, "missing": missing}

    def open_log(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self.log.touch(exist_ok=True)
        os.startfile(str(self.log))

    def clear_log(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "urls.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                for path in (self.log, self.directory / "urls.previous.txt"):
                    path.unlink(missing_ok=True)
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
