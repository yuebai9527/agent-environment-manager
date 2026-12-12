"""Launch AGY with an explicit local profile and unmodified ACP stdio."""

import argparse
import base64
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys


APP_DATA_DIR = "antigravity-acp"
TOKEN_FILE = "antigravity-oauth-token"
# This is the Windows build tested with both hidden ACP flags and forced file storage.
MIN_VERSION = (1, 5, 25)
AUTH_ENV_PREFIXES = ("AGY_", "GEMINI_", "GOOGLE_", "GOOGLEAPI_", "GCLOUD_", "CLOUDSDK_")


def find_agy():
    found = shutil.which("agy.exe")
    if found:
        return Path(found)
    local_data = os.environ.get("LOCALAPPDATA")
    if local_data:
        candidate = Path(local_data) / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            return candidate
    raise RuntimeError("Install Antigravity CLI (agy.exe) or add it to PATH.")


def launch(profile, socks_port, http_port, login=False, proxy_host="127.0.0.1"):
    app_data = profile / APP_DATA_DIR
    token = app_data / TOKEN_FILE
    if not profile.is_absolute() or not (app_data / "settings.json").is_file():
        raise RuntimeError("Antigravity ACP profile is missing. Generate a new Agent BAT.")
    if not login and not token.is_file():
        raise RuntimeError("Open the matching BAT and run agy-acp-login first.")

    executable = find_agy()
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(AUTH_ENV_PREFIXES)}
    host = str(ipaddress.ip_address(proxy_host))
    url_host = f"[{host}]" if ":" in host else host
    http_proxy = f"http://{url_host}:{http_port}"
    env.update(GEMINI_HOME=str(profile), AGY_CLI_FORCE_FILE_TOKEN_STORAGE="1",
               AGY_CLI_DISABLE_AUTO_UPDATE="true", HTTP_PROXY=http_proxy, HTTPS_PROXY=http_proxy,
               ALL_PROXY=f"socks5://{url_host}:{socks_port}", NO_PROXY="localhost,127.0.0.1,::1")
    version = subprocess.run([str(executable), "--version"], env=env, capture_output=True,
                             timeout=8, check=True)
    match = re.search(rb"\b(\d+)\.(\d+)\.(\d+)\b", version.stdout)
    if not match or tuple(map(int, match.groups())) < MIN_VERSION:
        raise RuntimeError("Antigravity ACP isolation requires agy 1.5.25 or newer on Windows.")

    try:
        with socket.create_connection((host, http_port), timeout=1):
            pass
    except OSError as exc:
        raise RuntimeError(f"Local HTTP proxy {url_host}:{http_port} is unavailable. Open the matching BAT first.") from exc

    command = [str(executable), "acp", "--gemini-dir", str(profile),
               "--app-data-dir", APP_DATA_DIR, "--login" if login else "--stdio"]
    # ACP clients exchange JSON on stdin/stdout; keep both handles inherited.
    result = subprocess.run(command, env=env)
    if login and result.returncode == 0 and not token.is_file():
        raise RuntimeError("Login did not create a token in this profile. Check the CLI login output.")
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("socks_port", type=int)
    parser.add_argument("http_port", type=int)
    parser.add_argument("--login", action="store_true")
    parser.add_argument("--proxy-host", type=ipaddress.ip_address, default="127.0.0.1")
    args = parser.parse_args()
    if not all(1 <= port <= 65535 for port in (args.socks_port, args.http_port)):
        parser.error("Proxy ports must be between 1 and 65535.")
    try:
        profile = Path(base64.b64decode(args.profile, validate=True).decode("utf-8"))
        return launch(profile, args.socks_port, args.http_port, login=args.login, proxy_host=str(args.proxy_host))
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
        print(f"Antigravity ACP: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
