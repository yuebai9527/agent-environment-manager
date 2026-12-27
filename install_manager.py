"""Check a Windows release in place. No changes unless an explicit installation flag is given."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
XRAY_API = "https://api.github.com/repos/XTLS/Xray-core/releases/latest"


def find_xray():
    setting = ROOT / "chain-new.xray-path"
    if setting.is_file():
        candidate = Path(setting.read_text("utf-8-sig").strip())
        if candidate.is_file() and candidate.name.lower() == "xray.exe":
            return str(candidate)
        raise SystemExit("Configured Xray path is missing. Choose xray.exe in the guide. No changes made.")
    local = ROOT / "xray.exe"
    if local.is_file():
        return str(local)
    legacy = Path(r"D:\v2rayN-With-Core\bin\Xray\xray.exe")
    return shutil.which("xray.exe") or (str(legacy) if legacy.is_file() else None)


def install_xray():
    if find_xray():
        return
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit("Choose an official Xray binary for your CPU in the setup guide.")
    with urllib.request.urlopen(XRAY_API, timeout=30) as response:
        release = json.load(response)
    asset = next(a for a in release["assets"] if a["name"] == "Xray-windows-64.zip")
    url = asset["browser_download_url"]
    if not url.startswith("https://github.com/XTLS/Xray-core/releases/download/") or not asset.get("digest"):
        raise SystemExit("Missing verified Xray asset metadata.")
    with tempfile.TemporaryDirectory(prefix="aem-install-",dir=ROOT) as tmp:
        archive = Path(tmp) / "xray.zip"
        with urllib.request.urlopen(url,timeout=90) as response, archive.open("xb") as output:
            shutil.copyfileobj(response, output)
        with archive.open("rb") as source:
            if "sha256:" + hashlib.file_digest(source, "sha256").hexdigest() != asset["digest"]:
                raise SystemExit("Xray digest mismatch. Nothing installed.")
        binary = Path(tmp) / "xray.exe"
        with zipfile.ZipFile(archive) as zf, zf.open("xray.exe") as src, binary.open("xb") as dest:
            shutil.copyfileobj(src, dest)
        # On Windows rename fails if another installation created the destination first.
        binary.rename(ROOT / "xray.exe")


def health():
    client = http.client.HTTPConnection("127.0.0.1",18765,timeout=2)
    try:
        try:
            client.connect()
        except ConnectionRefusedError:
            return False
        client.request("GET","/api/health")
        result = json.loads(client.getresponse().read(4096))
        if result.get("app") != "socks2vless-manager" or Path(result.get("root","")).resolve()!=ROOT:
            raise SystemExit("Port 18765 belongs to a different installation. Nothing was stopped.")
        return True
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-xray", action="store_true", help="Install an absent Xray from its verified GitHub release")
    parser.add_argument("--start", action="store_true", help="Open the workbench and check loopback health")
    parser.add_argument("--desktop", action="store_true", help="Create a shortcut if one does not exist")
    args = parser.parse_args()
    if os.name != "nt" or sys.version_info < (3,11):
        raise SystemExit("Requires Windows and Python 3.11+ with Tk.")
    import tkinter
    from workbench_launcher import chrome_path
    from workbench_onboarding import installed, COMMANDS
    from win_conpty import AVAILABLE
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if args.install_xray:
        install_xray()
    report = {"python":sys.version.split()[0],"pythonw":pythonw.is_file(),"tk":tkinter.TkVersion,
              "embeddedTerminal":bool(AVAILABLE),"chrome":bool(chrome_path()),"windowsTerminal":bool(shutil.which("wt.exe")),
              "xray":bool(find_xray()), "agents":{a:installed(a) for a in COMMANDS}}
    print(json.dumps(report))
    if not (args.start or args.desktop):
        return
    if not pythonw.is_file() or not AVAILABLE:
        raise SystemExit("Check pythonw.exe and Windows ConPTY support.")
    if args.start:
        health()
        subprocess.Popen([str(pythonw),str(ROOT/"workbench_launcher.py")],cwd=ROOT,creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(45):
            time.sleep(.5)
            if health():
                print("Ready: http://127.0.0.1:18765/")
                break
        else:
            raise SystemExit("Workbench not ready. Inspect the local launcher log.")
    if args.desktop:
        # Use Windows' actual desktop, including redirected desktops.
        source = r"""
$ErrorActionPreference='Stop'
$shell=New-Object -ComObject WScript.Shell
$title='Agent'+[char]0x73af+[char]0x5883+[char]0x7ba1+[char]0x7406+[char]0x5668
$path=Join-Path $shell.SpecialFolders.Item('Desktop') ($title+'.lnk')
if (!(Test-Path -LiteralPath $path)) {
  $lnk=$shell.CreateShortcut($path)
  $lnk.TargetPath=$env:AEM_PYTHONW
  $lnk.WorkingDirectory=$env:AEM_ROOT
  $lnk.Arguments='"'+(Join-Path $env:AEM_ROOT 'workbench_launcher.py')+'"'
  $lnk.IconLocation=(Join-Path $env:AEM_ROOT 'static\img\ai-environment-manager.ico')+',0'
  $lnk.Save()
}
"""
        subprocess.run(["powershell.exe","-NoProfile","-Command",source],check=True,
                       env=dict(os.environ,AEM_ROOT=str(ROOT),AEM_PYTHONW=str(pythonw)))


if __name__ == "__main__":
    main()
