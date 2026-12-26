"""Stage a disposable local editor fixture without launching VS Code or reading profiles."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import zipfile

from codex_quota_guard._files import UnsafeStore, _check_mount, _open_directory
from codex_quota_guard.management import _hook_entries, _managed_entries
from experiments.phase5.editor_fixture import LOCAL_MODEL, _TOOLS, store


def check_storage(directory: Path, archive: Path) -> dict:
    """Check the test's disk before creating a fixture or starting the installer."""
    fd = _open_directory(directory)
    try:
        _check_mount(fd, require_disk=True)
        space = os.fstatvfs(fd)
    finally:
        os.close(fd)
    with archive.open("rb") as stream, zipfile.ZipFile(stream) as package:
        block = space.f_frsize
        members = package.infolist()
        # Allow one staged VSIX and one installer copy, plus the expanded tree.
        expanded = sum(max(block, (member.file_size + block - 1) // block * block) for member in members)
        required = 2 * os.fstat(stream.fileno()).st_size + expanded
    available = space.f_bavail * block
    if available < required or (space.f_files and space.f_favail < len(members)):
        raise UnsafeStore(f"Insufficient fixture storage. Need {required} bytes plus valid inode capacity")
    return {"required_bytes": required, "free_bytes": available}


def wrapper_declarations(root, mode):
    packages = root / "packages"
    packages.mkdir(mode=0o700)
    bundle = packages / "guard.pyz"
    with zipfile.ZipFile(bundle, "x") as archive:
        archive.writestr("codex_quota_guard/__init__.py", "")
        archive.write(Path(__file__).with_name("wrapper_worker.py"), "codex_quota_guard/__main__.py")
    with open("/usr/bin/python3", "rb") as interpreter:
        pins = [hashlib.file_digest(interpreter, "sha256").hexdigest(), hashlib.sha256(bundle.read_bytes()).hexdigest()]
    return _managed_entries(root, "synthetic", mode == "shadow", pins)


def prepare(port: int, *, directory: Path = Path("/tmp"), suite: bool = False, wrapper=None) -> Path:
    if not 1024 <= port <= 65535:
        raise ValueError("Choose an unprivileged loopback port")
    root = Path(tempfile.mkdtemp(prefix="cqg-local-editor-", dir=directory))
    for name in ("home", "profile", "state", "workspace", "user-data", "extensions", "tmp"):
        (root / name).mkdir(mode=0o700)
    settings = root / "user-data/User"
    settings.mkdir(mode=0o700)
    (settings / "settings.json").write_text(json.dumps({
        "telemetry.telemetryLevel": "off", "extensions.autoUpdate": False,
        "extensions.autoCheckUpdates": False, "extensions.ignoreRecommendations": True,
        "update.mode": "none", "workbench.enableExperiments": False,
    }), encoding="utf-8")
    (root / "case").write_text("baseline\n", encoding="ascii")
    (root / "local-editor").touch(mode=0o600)
    store(root, set_value=(0, 25)).initialize()
    source = Path(__file__).resolve().parents[2]
    fixture = [sys.executable, "-m", "experiments.phase5.editor_fixture", str(root)]
    hook = shlex.join(["/usr/bin/env", f"PYTHONPATH={source}", *fixture, "hook"])
    target = root / "profile"
    if wrapper:
        suite = True
        declarations = wrapper_declarations(root, wrapper)
        (root / "wrapper-fixture").touch(mode=0o600)
    else:
        declarations = _hook_entries(hook, tools=_TOOLS)
        declarations["PreToolUse"]["hooks"][0]["timeout"] = 3
    hooks = target / "hooks.json"
    hooks.touch(mode=0o600)
    hooks.write_text(json.dumps({"hooks": {event: [group] for event, group in declarations.items()}}), encoding="utf-8")
    mcp = ", ".join(json.dumps(arg) for arg in [f"PYTHONPATH={source}", *fixture, "mcp"])
    config = target / "config.toml"
    config.touch(mode=0o600)
    catalog_config = ""
    if suite:
        catalog = target / "fixture-model.json"
        catalog.write_text(json.dumps({"models": [{
            "slug": LOCAL_MODEL, "display_name": "GPT-6.2-Sol", "description": "Synthetic offline qualification",
            "default_reasoning_level": "medium",
            "supported_reasoning_levels": [{"effort": "medium", "description": "Medium"}],
            "shell_type": "unified_exec", "visibility": "list", "minimal_client_version": [0, 1, 0],
            "supported_in_api": True, "priority": 0, "base_instructions": "Synthetic fixture",
            "support_verbosity": False, "apply_patch_tool_type": "freeform", "tool_mode": "direct",
            "truncation_policy": {"mode": "bytes", "limit": 10000}, "supports_image_detail_original": False,
            "context_window": 272000, "experimental_supported_tools": [], "use_responses_lite": False,
        }]}), encoding="utf-8")
        catalog_config = f"model_catalog_json = {json.dumps(str(catalog))}\n"
        (root / "editor-suite").touch(mode=0o600)
    config.write_text(f"""model_provider = "cqg_fixture"
model = "{LOCAL_MODEL}"
{catalog_config}web_search = "disabled"
sandbox_mode = "workspace-write"
approval_policy = "never"
check_for_update_on_startup = false
[analytics]
enabled = false
[features]
hooks = true
apps = false
plugins = false
code_mode = false
[model_providers.cqg_fixture]
name = "CQG local fixture"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[mcp_servers.cqg_fixture]
command = "/usr/bin/env"
args = [{mcp}]
""", encoding="utf-8")
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--archive", type=Path, help="reviewed VSIX for the full editor fixture")
    parser.add_argument("--check-storage", action="store_true", help="report disk capacity without writing")
    parser.add_argument("--suite", action="store_true", help="stage the offline tool qualification catalog")
    parser.add_argument("--wrapper", choices=("enforce", "shadow"))
    args = parser.parse_args()
    if args.check_storage and args.archive is None:
        parser.error("--check-storage requires --archive")
    try:
        if args.archive is not None:
            target = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
            space = check_storage(target, args.archive)
            if args.check_storage:
                print(json.dumps(space))
                sys.exit(0)
            print(prepare(args.port, directory=target, suite=args.suite, wrapper=args.wrapper))
        else:
            print(prepare(args.port, suite=args.suite, wrapper=args.wrapper))
    except (OSError, UnsafeStore, ValueError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Local fixture preparation failed: {error}\n")
