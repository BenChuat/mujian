"""Build deterministic self-host and SDK archives from explicitly approved paths."""
from hashlib import sha256
from pathlib import Path, PurePosixPath
import sys

from bridge.distribution import ROOT, SDK, NOTICES, pack, sdk_zip
from siteinfo import VERSION

FIXED = (
    ".dockerignore", ".env.example", ".gitignore", "compose.yaml", "requirements.txt",
    "app.py", "admin_overview.py", "siteinfo.py", "database.py", "catalog.py", "offline_catalog.py",
    "profiles.py", "rehearsal.py", "rooms.py", "worker.py", "deploy/backup.py",
    "packages/README.md", "geoip/README.md", "standalone/Web.Dockerfile", "standalone/Converter.Dockerfile",
    "standalone/setup.sh", "standalone/README.md", "standalone/snapshot.py", "standalone/launch.py",
    "standalone/bundle.py", "standalone/manage.py", "standalone/nginx.conf.example",
    "standalone/files.txt", "standalone/check.sh", "standalone/doctor.py", "third_party/Apache-2.0.txt", "third_party/PyWinRT-LICENSE.txt",
)


def files():
    selected = set((*FIXED, *NOTICES, *("sdk/"+p for p in SDK)))
    for line in (ROOT/"standalone/files.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        path = PurePosixPath(line)
        if (path.is_absolute() or any(p.startswith(".") for p in path.parts) or
                path.parts[0] not in {"bridge", "casting", "renderer", "offline_host",
                                      "templates", "static", "standalone"} or str(path) != line
                or "\\" in line or line in selected):
            raise ValueError("Unexpected path in self-host manifest: " + line)
        selected.add(line)
    for name in sorted(selected):
        yield name, ROOT/name
    yield "README.md", ROOT/"standalone/README.md"


def build(target):
    target.mkdir(parents=True,exist_ok=True)
    sdk=target/"mujian-sdk-v1.zip"
    service=target/f"mujian-selfhost-{VERSION}.zip"
    sdk.write_bytes(sdk_zip())
    pack(service,service.stem,list(files()))
    hashes="".join(f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in (sdk,service))
    (target/"SHA256SUMS").write_text(hashes, encoding="utf-8")
    print(hashes,end="")


if __name__=="__main__":
    build(Path(sys.argv[1] if len(sys.argv)>1 else "dist"))
