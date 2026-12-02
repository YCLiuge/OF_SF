"""Exercise the consolidated self-hosted operator UI in a disposable Edge profile and realm."""
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
import websocket

root = Path(__file__).resolve().parents[1]
server = root / "OverField-Server"
if (root / "of.py").is_file():
    server = root
elif not server.is_dir():
    server = root / "kit/OverField-Server"
sys.path.insert(0, str(server / "tests"))
from test_realm_admin_http import ports, request

profile, game, owner = ports()
token = secrets.token_urlsafe(40)
operator_password = secrets.token_urlsafe(24)
env = {k: v for k, v in os.environ.items() if not k.startswith("OF_")}
env.update(
    OF_ACCOUNT_REGISTRATION="open",
    OF_HTTP_PORT=str(profile),
    OF_GAME_PORT=str(game),
    OF_ADMIN_PORT=str(owner),
    OF_ADMIN_TOKEN=token,
)
browser = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"


def until(fn, seconds=35):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        try:
            value = fn()
            if value:
                return value
        except (OSError, ValueError):
            pass
        time.sleep(0.12)
    raise TimeoutError("Timed out waiting for browser acceptance step")


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    base = Path(tmp)
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-B", server / "of.py", "--state", base / "realm", "start"],
        env=env,
        cwd=server,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    edge = None
    try:
        until(lambda: request(owner, "GET", "/admin/v1/schema", token)[0] == 200)
        subprocess.run([sys.executable, "-B", server / "of.py", "--state", base / "realm",
                        "admin", "operators", "create", "qa-operator", "--password-stdin"],
                       input=operator_password + "\n", text=True, capture_output=True, env=env, check=True)
        profile_dir = base / "edge"
        edge = subprocess.Popen(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                "--user-data-dir=" + str(profile_dir),
                "--window-size=1360,900",
                f"http://127.0.0.1:{owner}/admin/",
            ],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        dev = until(lambda: (profile_dir / "DevToolsActivePort").read_text().splitlines()[0])

        def target():
            with urlopen(f"http://127.0.0.1:{dev}/json/list", timeout=2) as resp:
                return next(
                    (p["webSocketDebuggerUrl"] for p in json.load(resp) if p["url"] == f"http://127.0.0.1:{owner}/admin/"),
                    None,
                )

        ws = websocket.create_connection(until(target), suppress_origin=True, timeout=10)
        seq = 0

        def command(method, params={}):
            global seq
            seq += 1
            ws.send(json.dumps(dict(id=seq, method=method, params=params)))
            while True:
                data = json.loads(ws.recv())
                if data.get("id") == seq:
                    if "error" in data:
                        raise RuntimeError(data["error"]["message"])
                    return data["result"]

        def js(expr):
            data = command("Runtime.evaluate", dict(expression=expr, returnByValue=True, awaitPromise=True))
            assert "exceptionDetails" not in data, data.get("exceptionDetails", {}).get("text")
            return data["result"].get("value")

        until(lambda: js("document.body?.dataset.ready==='1'"))
        # Both the live login and the disconnected launcher use the same illustration.
        live_url = f"http://127.0.0.1:{owner}/admin/"
        selector_url = (server / "OF_SF_Manager/connect.html").resolve().as_uri()
        preview_dir = os.environ.get("OF_MANAGER_PREVIEW_DIR")
        for page, url, field in (("login", live_url, "admin-username"), ("connect", selector_url, "address")):
            command("Page.navigate", {"url": url})
            until(lambda: js(f"location.href === {json.dumps(url)} && !!document.getElementById('{field}')"))
            until(lambda: js("document.querySelector('.manager-cover img')?.naturalWidth === 2048"))
            for label, size in (("desktop", (1440, 900)), ("mobile", (390, 844))):
                width, height = size
                command("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
                assert js("document.documentElement.scrollWidth === innerWidth")
                assert js("document.querySelector('form button[type=submit]').getBoundingClientRect().right <= innerWidth")
                assert js("getComputedStyle(document.querySelector('.manager-cover img')).objectFit === 'cover'")
                if preview_dir:
                    pixels = command("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
                    dest = Path(preview_dir)
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / f"{page}-{label}.png").write_bytes(base64.b64decode(pixels["data"]))
        command("Emulation.clearDeviceMetricsOverride")
        command("Page.navigate", {"url": live_url})
        until(lambda: js("document.body?.dataset.ready === '1' && !!document.getElementById('login')"))
        assert js("document.getElementById('admin-password').type==='password' && document.getElementById('server-address').value===location.origin")
        js("document.getElementById('admin-username').value='root';"
           "document.getElementById('admin-password').value='OverField1314Nya';"
           "document.getElementById('login').requestSubmit()")
        until(lambda: js("document.getElementById('live-pill-text').textContent.includes('运行中')"))

        # Quick filter -> Notices Hub -> Publish & Clear-Images toggle
        js("var f=document.getElementById('filter');f.value='公告';f.dispatchEvent(new Event('input'));document.querySelector('[data-nav=\"notices\"]').click()")
        until(lambda: js("document.querySelector('#workbench h1')?.textContent==='公告与版本分发'"))
        js("Array.from(document.querySelectorAll('#workbench button')).find(b=>b.textContent.includes('发布新公告')).click()")
        until(lambda: js("!!document.getElementById('field-body')"))
        js("window.confirm=()=>true;document.getElementById('field-title').value='区服维护';document.getElementById('field-body').value='测试活动已开放。';document.querySelector('#workbench form.drawer').requestSubmit()")
        until(lambda: js("document.querySelector('#workbench').textContent.includes('区服维护')"))
        assert request(owner, "GET", "/admin/v1/operations/maintenance.list", token)[1]["result"]["notices"][0]["title"] == "区服维护"
        js("document.getElementById('filter').value='';document.getElementById('filter').dispatchEvent(new Event('input'))")
        js("document.querySelector('#workbench .world-row button').click()")
        until(lambda: js("!!document.getElementById('clear-images')"))
        assert js("document.getElementById('clear-images').click();document.getElementById('field-images').disabled")

        from admin_console_browser_checks import verify, verify_password_reset, verify_directory, verify_record_workflows

        def _call_op(method, name, data=None):
            for delay in (0, 0.12, 0.3, 0.6):
                if delay:
                    time.sleep(delay)
                code, body = request(owner, method, "/admin/v1/operations/" + name, token, data)
                if body.get("ok"):
                    return body["result"]
                if body.get("error", {}).get("code") != "state_busy":
                    raise RuntimeError(f"{name} failed ({code}): {body}")
            raise RuntimeError(f"{name} busy after retries: {body}")

        def get(name):
            return _call_op("GET", name)

        def post(name, data):
            return _call_op("POST", name, data)

        verify(js, until, get, post)
        verify_password_reset(js, until, lambda name, body: request(profile, "POST", "/local/v1/accounts/" + name, data=body))
        verify_directory(js, until)
        verify_record_workflows(js, until, get, post, base / "realm")

        js("document.querySelector('[data-nav=operators]').click()")
        until(lambda: js("!!document.querySelector('#workbench select')"))
        js("var a=document.querySelector('#workbench select');a.value='qa-operator';a.dispatchEvent(new Event('change'))")
        js("Array.from(document.querySelectorAll('.permissions-grid label')).find(n=>n.querySelector('strong').textContent==='events.get').querySelector('input').click()")
        js("document.querySelector('#workbench button.solid-btn').click()")
        until(lambda: js("document.getElementById('status').textContent.includes('权限已保存')"))

        # Mobile 390px zero horizontal overflow check
        command("Emulation.setDeviceMetricsOverride", dict(width=390, height=844, deviceScaleFactor=1, mobile=True))
        js("document.querySelector('[data-nav=\"rewards\"]').click()")
        until(lambda: js("!!document.querySelector('.picker-card')"))
        assert js("document.documentElement.scrollWidth<=document.documentElement.clientWidth")

        js("document.getElementById('logout').click()")
        until(lambda: js("document.getElementById('workspace').hidden && !document.getElementById('connect').hidden && document.getElementById('admin-password').value===''"))
        js("document.getElementById('admin-username').value='qa-operator';"
           "document.getElementById('admin-password').value=" + json.dumps(operator_password)
           + ";document.getElementById('login').requestSubmit()")
        until(lambda: js("!!document.querySelector('.granted-operation form, form.granted-operation')"))
        assert js("Array.from(document.querySelectorAll('[data-nav]'), x=>x.dataset.nav).join(',')==='granted'")
        js("document.querySelector('form.granted-operation').requestSubmit()")
        until(lambda: js("document.querySelector('form.granted-operation pre').textContent.includes('events')"))
        print("PASS Edge manager: ten core workbenches, role-specific operations, real grant, login, logout and mobile layout.")
        command("Browser.close")
    finally:
        if edge is not None and edge.poll() is None:
            try:
                edge.wait(6)
            except subprocess.TimeoutExpired:
                edge.terminate()
                edge.wait(10)
        if proc.poll() is None:
            try:
                request(owner, "POST", "/admin/v1/operations/realm.stop", token, {})
            except OSError:
                pass
            try:
                proc.wait(8)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(10)
