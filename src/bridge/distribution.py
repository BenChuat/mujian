"""Deterministic, explicit SDK contents. Never package environment files or user data."""
import io
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SDK = (
    "README.md", "openapi.json", "js/mujian.js", "python/mujian_client.py", "python/pyproject.toml",
    "python/LICENSE", "python/NOTICE",
    "example/app.py", "example/index.html", "example/requirements.txt",
)


def pack(output, prefix, entries, *, root=ROOT):
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, source in sorted(entries):
            if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(root):
                raise ValueError(f"Invalid package entry: {name}")
            info = zipfile.ZipInfo(prefix + "/" + name, (2026, 1, 1, 0, 0, 0))
            info.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            archive.writestr(info, source.read_bytes(), compress_type=zipfile.ZIP_DEFLATED,
                             compresslevel=6)


NOTICES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md")


def sdk_zip():
    data = io.BytesIO()
    entries = [(name, ROOT / "sdk" / name) for name in SDK]
    pack(data, "mujian-sdk-v1", entries + [(name, ROOT / name) for name in NOTICES])
    return data.getvalue()
