"""Launch and verify the loopback web, API, MCP and gateway as one owned release."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import time
from urllib.request import urlopen
from urllib.parse import urlsplit

from database import url
from release import PRIMARY, WEB_MODE, FLAGS, ROOT, now, read, require, run, slot_root, write

PORTS = (8800, 8840, 8841, 8842, 7110)
PS = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def legacy(profile, action):
    require(action in ("Stop", "Start", "Status", "Validate"), "invalid legacy action")
    from release import DEFAULT_PROFILE
    manager = Path(profile["repository_root"]) / "scripts/dev/run-recovered-dev-runtime.ps1"
    return run([PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", manager,
                "-Action", action, "-ProfileFile", DEFAULT_PROFILE], label="legacy-" + action, timeout=240)


def process_identity(pid):
    require(isinstance(pid, int) and pid > 4, "invalid managed PID")
    # A process that has already exited is a normal result, not a controller
    # failure. Keep the probe non-throwing for a missing/racing process.
    script = ("$ErrorActionPreference='SilentlyContinue'; $p=Get-Process -Id " + str(pid) +
              " -ErrorAction SilentlyContinue; if($p){try{"
              "@{pid=$p.Id;created=$p.StartTime.ToUniversalTime().Ticks.ToString();exe=$p.Path}"
              "|ConvertTo-Json -Compress}catch{}}; exit 0")
    raw = run([PS, "-NoProfile", "-NonInteractive", "-Command", script], timeout=15)
    return json.loads(raw) if raw else None


def stop_owned():
    path = ROOT / "processes.json"
    if not path.exists():
        require(not any(port_open(p) for p in PORTS), "unmanaged listeners present")
        return
    tracked = read(path)
    for proc in tracked["processes"]:
        current = process_identity(proc["pid"])
        require(current is None or current == proc, "managed PID identity changed; retaining process")
    for proc in reversed(tracked["processes"]):
        if process_identity(proc["pid"]) == proc:
            run(["taskkill.exe", "/PID", proc["pid"], "/T", "/F"], timeout=30)
    for _ in range(50):
        if not any(port_open(p) for p in PORTS):
            break
        time.sleep(.2)
    require(not any(port_open(p) for p in PORTS), "listener remained after owned stop")
    write(path, {"processes": [], "stopped": now()})


def ensure_postgres(profile):
    command = Path(profile["postgres_bin"]) / "pg_ctl.exe"
    args = [str(command), "-D", profile["postgres_cluster"]]
    if subprocess.run([*args, "status"], creationflags=FLAGS, capture_output=True).returncode == 0:
        return
    require(not port_open(profile["postgres_port"]), "PostgreSQL port belongs to another process")
    run([*args, "-l", str(ROOT / "logs/postgres.log"), "-o", "-h 127.0.0.1 -p 55439", "-w", "start"],
        label="postgres-start", timeout=90)


def http(path, port, *, timeout=4):
    with urlopen("http://127.0.0.1:" + str(port) + path, timeout=timeout) as r:
        require(r.status == 200 and urlsplit(r.url).port == port, "unexpected HTTP origin/status")
        return r.read()


def api_ready():
    try:
        result = json.loads(http("/healthz", 8840))
        return result.get("ok") is True and result.get("database_ready") is True
    except (ValueError, OSError, RuntimeError):
        return False


def attest(candidate, *, initial=False):
    require(api_ready() and all(port_open(p) for p in PORTS), "API, DB or expected local listener unavailable")
    if candidate.get("web_mode") == WEB_MODE:
        owner = json.loads(http("/__pdo_local_runtime.json", 8800))
        require(owner.get("web_mode") == WEB_MODE and owner.get("api_commit") == candidate["commit"]
                and Path(owner.get("web_root", "")) == PRIMARY / "apps/web", "unexpected local frontend owner")
        # An edit with a temporary compiler error belongs to Vite's overlay. It must not restart the API.
        if not initial:
            return
        # A first request can include Vite's cold dependency compilation.
        served = json.loads(http("/release.json", 8800, timeout=55))
        require(served.get("api_commit") == candidate["commit"] and served.get("entry") == "/src/main.tsx",
                "local development manifest mismatch")
    else:
        served = json.loads(http("/release.json", 8800))
        require(served == candidate, "browser address serves a different release")
    html = http("/", 8800)
    require(served["entry"].encode() in html, "HTML does not reference the reported JS")
    require(hashlib.sha256(http(served["entry"], 8800)).hexdigest() == served["entry_sha256"],
            "served JavaScript differs from the reported entry")


def environment(profile, candidate, database):
    api = slot_root(candidate["slot"]) / "src/services/api"
    env = dict(os.environ)
    for document in ("auth", "storage", "llm-providers"):
        data = json.loads(run(["sops", "--decrypt", "--output-type", "json",
                               api.parents[1] / ("secrets/dev/" + document + ".yaml")]))
        env.update({k: str(v) for k, v in data.items() if isinstance(v, (str, int, bool))})
    dburl = url(profile, database)
    node = profile["node_executable"]
    env.update(PDO_DATABASE_URL=dburl, DATABASE_URL=dburl, PDO_DATABASE_MODE="postgres", PDO_INTERNAL_OPEN="0",
        PDO_HOST="127.0.0.1", PDO_PORT="8840", PDO_MCP_HTTP_PORT="8841", PDO_MCP_SSE_PORT="8842",
        PDO_DATA_DIR=str(Path(profile["runtime_directory"]) / "runtime-data"), LOGFIRE_ENABLED="false",
        OTEL_TRACES_EXPORTER="jsonl", PDO_OTEL_JSONL_BATCH_ENABLED="true",
        PDO_PROVIDER_CATALOG_ENABLED="true", PDO_PROVIDER_API_RUNTIME_ENABLED="true",
        PDO_PROVIDER_CHAT_HARNESS_ENABLED="true", PDO_PROVIDER_NODE_EXECUTABLE=node,
        PDO_LOCAL_RUNTIME_GATEWAY_HOST="127.0.0.1", PDO_LOCAL_RUNTIME_GATEWAY_PORT="7110",
        PDO_LOCAL_RUNTIME_PUBLIC_TARGET="127.0.0.1:7110", PDO_LOCAL_RUNTIME_ALLOW_INSECURE_LOOPBACK="true",
        PDO_SESSION_TOKEN=secrets.token_hex(32), PATH=str(Path(node).parent) + os.pathsep + env["PATH"])
    env.pop("PDO_MIGRATION_DATABASE_URL", None)
    env.pop("PDO_E2E_LOGIN_PASSWORD", None)
    env.pop("PDO_E2E_LOGIN_EMAIL", None)
    return env


def launch(profile, candidate, database):
    require(not any(port_open(p) for p in PORTS), "release ports occupied")
    require("memory_runtime_launcher" not in profile and "memory_access_file" not in profile,
            "this installation's memory launcher needs a dedicated process binding")
    ensure_postgres(profile)
    base = slot_root(candidate["slot"])
    repo = base / "src"
    env = environment(profile, candidate, database)
    owned = []
    stamp = candidate["commit"][:10]
    def start(name, args, cwd, variables):
        log = ROOT / "logs" / (stamp + "-" + name + ".log")
        with log.open("ab") as output:
            p = subprocess.Popen([str(a) for a in args], cwd=cwd, env=variables, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=output, creationflags=FLAGS, close_fds=True)
        record = process_identity(p.pid)
        require(record, name + " exited before registration")
        owned.append(record)
        write(ROOT / "processes.json", {"commit": candidate["commit"], "processes": owned})
    py = base / "api-env/Scripts/python.exe"
    start("gateway", [py, "-m", "app.local_runtime_gateway.server"], repo / "services/api", env)
    start("api", [py, "-m", "app.cli"], repo / "services/api", env)
    for _ in range(120):
        if api_ready() and all(port_open(p) for p in PORTS if p != 8800):
            break
        time.sleep(.5)
    require(api_ready(), "candidate API did not become ready")
    web = repo / "apps/web"
    node = Path(profile["node_executable"])
    # The frontend receives no API credentials. Browser authentication stays on its existing origin.
    web_env = dict(os.environ, PATH=str(node.parent) + os.pathsep + os.environ["PATH"])
    if candidate.get("web_mode") == WEB_MODE:
        web = PRIMARY / "apps/web"
        web_env["VITE_PDO_API_ORIGIN"] = "http://127.0.0.1:8840"
        args = [node, "--max-http-header-size=1048576", Path(__file__).with_name("web-dev.mjs"),
                web, base / "prepared.json", "8800"]
    else:
        args = [node, "--max-http-header-size=1048576", web / "node_modules/vite/bin/vite.js",
                "preview", "--host", "127.0.0.1", "--port", "8800", "--strictPort"]
    start("web", args, web, web_env)
    for _ in range(50):
        if port_open(8800):
            break
        time.sleep(.2)
    attest(candidate, initial=True)
