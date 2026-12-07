"""Compare offline operations with an original installation and a disposable realm."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from archive_retirement import connection
from archive_roundtrip import serving, test_ports


def run(args):
    original = args.legacy.resolve(strict=True)
    bundled = original / "runtime-win64" / "python.exe"
    python = bundled if sys.platform == "win32" and bundled.exists() else sys.executable
    direct = [str(python), "-B", str(original / "of.py")]
    wrapper = [sys.executable, "-B", str(ROOT / "tools/legacy_operations.py"), "--legacy", str(original)]
    result = {}
    with TemporaryDirectory(prefix="of-legacy-operations-") as tmp:
        root = Path(tmp)
        def invoke(command, *params, env=None):
            return subprocess.run([*command, *map(str, params)], cwd=root, capture_output=True,
                                  env=env, check=True, timeout=600).stdout

        if args.client:
            options = ["--client-root", args.client.resolve(), "--release", args.release]
            direct_json = json.loads(invoke(direct, "resource-check", *options))
            assert json.loads(invoke(wrapper, "resource-check", *options)) == direct_json
            result["resource_check"] = direct_json
            archives = []
            for i, program in enumerate((direct, wrapper)):
                output = root / f"release-{i}.zip"
                invoke(program, "resource-pack", *options, "--out", output)
                archives.append(hashlib.sha256(output.read_bytes()).hexdigest())
            assert archives[0] == archives[1]
            result["resource_pack_sha256"] = archives[0]

        state = root / "realm"
        profile = root / "synthetic.json"
        state_cmd = [*direct, "--state", str(state)]
        invoke(state_cmd, "create-player", "--nickname", "TestPlayer", "--out", profile)
        game, http = test_ports()
        env = dict(os.environ, OF_BIND="127.0.0.1", OF_GAME_HOST="127.0.0.1",
                   OF_GAME_PORT=str(game), OF_HTTP_PORT=str(http))
        with serving(state_cmd, env, root / ".realm.active"):
            options = ["--url", f"http://127.0.0.1:{http}", "--profile", profile]
            # First login initializes the stock character. Compare an existing
            # player's next session at both entry points.
            invoke(direct, "check-player", *options)
            output = invoke(direct, "check-player", *options)
            wrapped = invoke(wrapper, "check-player", *options)
            assert output == wrapped, (output, wrapped)
            assert b"Login confirmed" in output
            result["check_player"] = output.decode("ascii").strip()

        if args.psql:
            archive = root / "synthetic-backup.zip"
            invoke(state_cmd, "backup", archive)
            dsn = os.environ["OFSF_DATABASE_URL"]
            pg = urlsplit(dsn)
            name = "offline_report_" + uuid4().hex
            with connection(dsn) as admin:
                admin("CREATE DATABASE " + name)
                try:
                    pg_env = dict(os.environ, PGHOST=pg.hostname, PGPORT=str(pg.port or 5432),
                                  PGUSER=unquote(pg.username or ""), PGPASSWORD=unquote(pg.password or ""),
                                  PGDATABASE=name)
                    for operation in ("refresh", "verify"):
                        cmd = ["postgres-report", operation, archive, "--psql", args.psql.resolve()]
                        report = json.loads(invoke(direct, *cmd, env=pg_env))
                        assert report == json.loads(invoke(wrapper, *cmd, env=pg_env))
                        assert report["players"] == 1 and report["profiles"] == 1
                        result["postgres_report_" + operation] = report
                finally:
                    admin("DROP DATABASE " + name)
    print(json.dumps(result, indent=2))
    if args.report:
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", required=True, type=Path)
    parser.add_argument("--client", type=Path)
    parser.add_argument("--release", default="2026-11-25-19-54-41")
    parser.add_argument("--psql", type=Path, help="Enable report comparisons using a disposable PostgreSQL database")
    parser.add_argument("--report", type=Path, help="Write the compared outputs and ZIP digest")
    run(parser.parse_args())
