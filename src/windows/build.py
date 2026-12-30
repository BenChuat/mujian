"""Assemble a Windows x64 offline runtime from the pinned official CPython and PyPI artifacts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE = Path(__file__).resolve().parent


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(cache, entry):
    target = cache / entry["name"]
    if target.is_file() and sha256(target) == entry["sha256"]:
        return target
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
        staged = Path(stream.name)
    try:
        with urlopen(entry["url"], timeout=90) as response, staged.open("wb") as out:
            shutil.copyfileobj(response, out)
        if sha256(staged) != entry["sha256"]:
            raise ValueError("Checksum mismatch: " + entry["name"])
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    return target


def add(archive, name, data):
    meta = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
    meta.external_attr = 0o100644 << 16
    archive.writestr(meta, data, compress_type=ZIP_DEFLATED, compresslevel=6)


def input_files(source, wheel):
    with ZipFile(source) as package:
        for item in package.infolist():
            path = PurePosixPath(item.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in item.filename:
                raise ValueError("Unexpected runtime path: " + item.filename)
            if item.is_dir():
                continue
            if not wheel:
                if item.filename.endswith("._pth"):
                    yield "runtime/" + item.filename, b"python314.zip\r\n.\r\nLib/site-packages\r\n..\r\n"
                    continue
                yield "runtime/" + item.filename, package.read(item)
            else:
                if path.parts[0].endswith(".data"):
                    if path.parts[1] not in ("purelib", "platlib"):
                        continue
                    path = PurePosixPath(*path.parts[2:])
                yield "runtime/Lib/site-packages/" + str(path), package.read(item)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--go-license", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((SOURCE/"runtime.lock.json").read_text())
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    entries = [manifest["runtime"], *manifest["wheels"]]
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda entry: download(args.cache, entry), entries))
    with ExitStack() as cleanup:
        with tempfile.NamedTemporaryFile(dir=args.output.parent, prefix=".windows-", delete=False) as tmp:
            staged = Path(tmp.name)
        cleanup.callback(staged.unlink, missing_ok=True)
        with ZipFile(staged, "w") as archive:
            add(archive, "幕间放映.exe", args.launcher.read_bytes())
            add(archive, "runtime/GO-LICENSE.txt", args.go_license.read_bytes())
            add(archive, "runtime/PyWinRT-LICENSE.txt", (SOURCE.parent/"third_party/PyWinRT-LICENSE.txt").read_bytes())
            for notice in ("NOTICE", "LICENSE", "THIRD_PARTY_NOTICES.md"):
                add(archive, notice, (SOURCE.parent / notice).read_bytes())
            add(archive, "runtime/hotspot.py", (SOURCE/"hotspot.py").read_bytes())
            seen = set()
            for index, source in enumerate(paths):
                for name, contents in input_files(source, index != 0):
                    if name in seen:
                        raise ValueError(f"Duplicated runtime resource: {name}")
                    seen.add(name)
                    add(archive, name, contents)
        staged.chmod(0o644)
        os.replace(staged, args.output)
    print(f"{args.output}: {args.output.stat().st_size:,} bytes, SHA-256 {sha256(args.output)}")


if __name__ == "__main__":
    main()
