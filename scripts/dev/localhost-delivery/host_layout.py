"""Keep the installation's original repository discovery roots when running from release slots."""
from pathlib import Path
import json
import tomllib

from release import require, run, slot_root


def preserve_host_paths(profile, candidate):
    base = slot_root(candidate["slot"])
    old = Path(profile["repository_root"]) / "services/api"
    old_config = tomllib.loads((old / "config.toml").read_text(encoding="utf-8-sig"))
    local = old / "config.local.toml"
    overrides = tomllib.loads(local.read_text(encoding="utf-8-sig")) if local.exists() else {}
    roots = overrides.get("home", {}).get("local_repository_roots", old_config.get("home", {}).get("local_repository_roots", []))
    roots = [str((old / Path(p).expanduser()).resolve()) for p in roots]
    target = base / "src/services/api/config.local.toml"
    # Render with the product's own TOML library. Rebuild from the original machine settings on every call.
    script = ("import json,sys,tomlkit;from pathlib import Path;"
              "src,dst=map(Path,sys.argv[1:3]);d=tomlkit.parse(src.read_text(encoding='utf-8-sig')) if src.exists() else tomlkit.document();"
              "d.setdefault('home',tomlkit.table())['local_repository_roots']=json.loads(sys.argv[3]);"
              "dst.write_text(tomlkit.dumps(d),encoding='utf-8')")
    run([base / "api-env/Scripts/python.exe", "-c", script, local, target, json.dumps(roots)])
    effective = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    require(effective["home"]["local_repository_roots"] == roots, "local discovery roots changed")
    require(effective.get("agents") == overrides.get("agents"), "local agents changed")


def finish_web(candidate):
    dist = slot_root(candidate["slot"]) / "src/apps/web/dist"
    htmlpath = dist / "index.html"
    html = htmlpath.read_text(encoding="utf-8")
    tag = '<meta name="pdo-local-revision" content="' + candidate["commit"] + '">'
    script = '<script src="/pdo-local-update.js" defer></script>'
    if tag not in html:
        require("</head>" in html, "invalid built HTML")
        htmlpath.write_text(html.replace("</head>", tag + script + "</head>", 1), encoding="utf-8")
    (dist / "pdo-local-update.js").write_bytes(Path(__file__).with_name("notify.js").read_bytes())
