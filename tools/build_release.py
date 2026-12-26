"""Build an offline, deterministic Linux release from immutable tracked source."""
import argparse
import hashlib
import io
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATHS = ("codex_quota_guard", "experiments/phase5", "install-shadow.sh")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tracked(revision, paths, root=ROOT):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Require a full commit SHA")
    # Read committed blobs, not an archive transformed by core.autocrlf,
    # export attributes or the host's checkout conventions.
    raw = subprocess.check_output(
        ["git", "-C", str(root), "ls-tree", "-r", "-z", "--full-tree", revision, "--", *paths],
        timeout=30,
    )
    entries = {}
    for row in raw.split(b"\0"):
        if not row:
            continue
        metadata, filename = row.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        name = filename.decode("utf-8")
        path = PurePosixPath(name)
        if (mode not in (b"100644", b"100755") or kind != b"blob"
                or path.is_absolute() or ".." in path.parts or "\\" in name
                or name != path.as_posix() or name in entries):
            raise ValueError("Require regular, unique tracked files")
        entries[name] = subprocess.check_output(
            ["git", "-C", str(root), "cat-file", "blob", oid.decode("ascii")],
            timeout=30,
        )
    if any(not any(name == path or name.startswith(path + "/") for name in entries) for path in paths):
        raise ValueError("Missing reviewed release path")
    return entries


def zip_bytes(entries):
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for name, content in sorted(entries.items()):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content)
    return target.getvalue()


def source_bytes(revision, root=ROOT):
    return zip_bytes(tracked(revision, SOURCE_PATHS, root))


def guard_bytes(source):
    # Match the runtime's deterministic build_guard_bundle exactly.
    entries = {"__main__.py": b"from codex_quota_guard.__main__ import main\nraise SystemExit(main())\n"}
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        entries.update({
            name: archive.read(name) for name in archive.namelist()
            if re.fullmatch(r"codex_quota_guard/[^/]+\.py", name)
        })
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in sorted(entries.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            archive.writestr(info, data)
    return output.getvalue()


def package(output, root=ROOT):
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    entries = tracked(head, ("install.sh", "README.md", "LICENSE", "docs", "SECURITY.md", "THREAT_MODEL.md"), root)
    installer = entries["install.sh"].decode()
    def pin(name, size):
        match = re.search(rf"^{name}=([a-f0-9]{{{size}}})$", installer, re.M)
        if match is None:
            raise ValueError(f"Missing or malformed installer pin: {name}")
        return match.group(1)
    source = source_bytes(pin("revision", 40), root)
    guard = guard_bytes(source)
    if digest(source) != pin("source_pin", 64) or digest(guard) != pin("bundle", 64):
        raise ValueError("Reviewed source or Guard digest mismatch")
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        version = re.search(rb'^__version__ = "([0-9.]+)"$', archive.read("codex_quota_guard/__init__.py"), re.M).group(1).decode()
    entries["source.zip"] = source
    payload = zip_bytes(entries)
    name = f"cqg-{version}-linux-x86_64.zip"
    output.mkdir(parents=True, exist_ok=True)
    (output / name).write_bytes(payload)
    (output / "SHA256SUMS").write_text(f"{digest(payload)}  {name}\n", encoding="ascii", newline="\n")
    print(f"{digest(payload)}  {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    source = subs.add_parser("source")
    source.add_argument("--revision", required=True)
    source.add_argument("--output", type=Path, required=True)
    build = subs.add_parser("package")
    build.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "source":
        data = source_bytes(args.revision)
        args.output.write_bytes(data)
        print(f"source SHA-256: {digest(data)}\nGuard SHA-256: {digest(guard_bytes(data))}")
    else:
        package(args.output_dir)


if __name__ == "__main__":
    main()
