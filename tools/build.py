"""Build the deterministic, dependency-free ShipReceipt Python zipapp."""
import argparse
import hashlib
import io
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def build():
    package = ROOT / "shipreceipt"
    files = {"__main__.py": b"from shipreceipt.cli import main\nraise SystemExit(main())\n"}
    modules = ("__init__.py", "__main__.py", "cli.py", "collector.py", "core.py", "local.py", "report.py")
    fixture = ("example/evidence.json", "example/expected.txt", "example/downloaded.txt")
    for name in (*modules, *fixture):
        files["shipreceipt/" + name] = (package / name).read_bytes()
    for name in ("LICENSE", "NOTICE.md"):
        files[name] = (ROOT / name).read_bytes()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)
    return output.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output
    data = build()
    try:
        with out.open("xb") as stream:
            stream.write(data)
    except OSError as exc:
        parser.exit(2, "build: " + str(exc) + "\n")
    # Preserve exact filenames in redirected checksums on legacy code pages.
    sys.stdout.reconfigure(encoding=None if sys.stdout.isatty() else "utf-8", errors="backslashreplace")
    print(hashlib.sha256(data).hexdigest(), out.name)
