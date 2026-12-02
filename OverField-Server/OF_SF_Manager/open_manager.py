"""Open OF_SF_Manager on its own local administration origin."""
import argparse
from contextlib import closing
import http.client
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode, urlsplit
import webbrowser


def manager_url(address):
    address = address.strip()
    if not address.isascii() or any(ord(char) <= 32 for char in address):
        raise ValueError("管理地址包含无效字符。")
    url = urlsplit(address if "://" in address else "http://" + address)
    if (url.scheme not in {"http", "https"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.username is not None or url.password is not None or url.query or url.fragment
            or url.path not in {"", "/", "/admin/"} or url.port == 0):
        raise ValueError("请输入本机管理地址，例如 http://127.0.0.1:18882")
    return f"{url.scheme}://{url.netloc}/admin/"


def panel_available(url):
    address = urlsplit(url)
    connection = http.client.HTTPSConnection if address.scheme == "https" else http.client.HTTPConnection
    try:
        with closing(connection(address.hostname, address.port, timeout=2)) as client:
            client.request("GET", "/admin/")
            with client.getresponse() as response:
                return response.status == 200 and "text/html" in response.getheader("Content-Type", "")
    except (OSError, http.client.HTTPException):
        return False


def main():
    parser = argparse.ArgumentParser(description="打开区服管理端")
    parser.add_argument("address", nargs="?", help="区服本机管理地址")
    args = parser.parse_args()
    port = os.environ.get("OF_ADMIN_PORT") or "18882"
    try:
        url = manager_url(args.address or "http://127.0.0.1:" + port)
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    if not panel_available(url):
        selector = Path(__file__).resolve().with_name("connect.html")
        url = selector.as_uri() + "?" + urlencode({"server": url})
    if sys.platform == "win32":
        for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(key)
            if base:
                edge = Path(base) / "Microsoft/Edge/Application/msedge.exe"
                if edge.is_file():
                    subprocess.Popen([str(edge), "--app=" + url])
                    return 0
    if not webbrowser.open(url):
        print("请在服务器本机浏览器打开 " + url, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
