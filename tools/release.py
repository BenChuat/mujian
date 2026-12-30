"""Build the reviewed release set locally from a clean tree. No uploader and no networking."""
import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from bridge.distribution import ROOT, NOTICES, pack
from siteinfo import VERSION
from standalone import bundle

INVENTORY = ROOT / "tools/source-files.txt"
# A second line of defense. Only named paths from the reviewed list are ever read.
PRIVATE = {
    ".git",".private",".venv","__pycache__","dist","build","node_modules","secrets",
    "out","runtime","backups","data","work","local.properties","install-code","site.json",
    "smtp-password","id_rsa","id_ed25519","signing.pass",".npmrc",".netrc",
}
FORBIDDEN = {
    ".db",".db-wal",".db-shm",".sqlite",".sqlite3",".sqlite-wal",".sqlite-shm",".bak",".dump",
    ".key",".pem",".der",".pfx",".crt",".p12",".jks",".keystore",".csr",".pass",".ovpn",".env",
    ".apk",".aab",".ipa",".exe",".jar",".class",".log",".lock",".whl",".tmp",".pyc",".dll",".so",
    ".pptx",".pptm",".ppt",".pdf",".docx",".xlsx",".zip",".tar",".gz",".tgz",".7z",".rar",
    ".sql",".csv",".xdb",
}
HINTS = (
    (re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),"private key"),
    (re.compile(rb"(?:github_pat_|gh[pousr]_|npm_)[A-Za-z0-9_]{32,}"),"access token"),
    (re.compile(rb"(?i)https?://[^\s/@]+:[^\s/@]+@[a-z0-9.]"),"embedded credentials"),
    (re.compile(rb"(?im)^\s*(?:SMTP_PASSWORD|ADMIN_PASSWORD|MUJIAN_APP_SECRET|GITHUB_TOKEN)\s*=\s*['\x22]?[a-zA-Z0-9_/+=-]{8,}\s*$"),"configured credential"),
    (re.compile(rb"/share/CACHEDEV[0-9]+_DATA/|/root/[.]codex/|/volume[0-9]+/(?:docker|homes)/"),"private deployment path"),
)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inspect_path(name):
    path=PurePosixPath(name)
    if (not path.parts or path.is_absolute() or path.as_posix()!=name or "\\" in name or ":" in name
            or any(v in ("..",".") or v.lower() in PRIVATE for v in path.parts)
            or any(v.startswith(".env") and name!=".env.example" for v in path.parts)
            or any(v.endswith((" ",".")) for v in path.parts)
            or path.suffix.lower() in FORBIDDEN or
            (path.parts[0] in {"geoip","packages"} and path.name!="README.md")):
        raise ValueError("Review excluded path "+name)
    candidate=ROOT/name
    if (not candidate.is_file() or candidate.resolve()!=candidate
            or candidate.stat().st_size>8_000_000):
        raise ValueError("Invalid source entry "+name)
    if candidate.suffix.lower() not in {".png",".webp",".jpg",".woff2"}:
        contents=candidate.read_bytes()
        contents.decode("utf-8")
        for pattern,kind in HINTS:
            if pattern.search(contents):
                raise ValueError(f"Review {kind} in {name} (matched content suppressed)")
    return candidate


def sources(check_git=True):
    manifest=[n for n in INVENTORY.read_text(encoding="utf-8").splitlines() if n and not n.startswith("#")]
    if len(set(n.casefold() for n in manifest))!=len(manifest) or manifest!=sorted(manifest):
        raise ValueError("Source inventory must be sorted and unique")
    needed=set((*NOTICES,"README.md","README.en.md","tools/source-files.txt","tools/release.py","SECURITY.md",
                "CONTRIBUTING.md","CONTRIBUTOR_AGREEMENT.md","BRAND.md","docs/licensing.md","docs/releasing.md",
                "docs/release-notes.md","android/build.sh","android/AndroidManifest.xml","android/resources.py",
                "android/test-address.sh","android/verify_native.py","android/publish.py","android/whats-new.txt",
                "windows/build.sh","windows/build.py","windows/runtime.lock.json","android/src/SiteAddress.java"))
    needed.update(f.relative_to(ROOT).as_posix() for _,f in bundle.files())
    if needed-set(manifest):
        raise ValueError("Missing release inputs: "+", ".join(sorted(needed-set(manifest))))
    for filename in ("LICENSE", "NOTICE"):
        if (ROOT / filename).read_bytes() != (ROOT / "sdk/python" / filename).read_bytes():
            raise ValueError(f"Synchronize sdk/python/{filename} with the project before distribution")
    if check_git and (ROOT/".git").exists():
        raw=subprocess.check_output(["git","ls-files","-z"],cwd=ROOT)
        tracked=set(raw.decode().strip("\0").split("\0"))
        extra=tracked.symmetric_difference(manifest)
        if extra:
            raise ValueError(f"{len(extra)} tracked paths differ from approved sources. Review the full local diff.")
        subprocess.run(["git","diff","--quiet","HEAD","--"],cwd=ROOT,check=True)
    return [(name,inspect_path(name)) for name in manifest]


def valid_zip(path):
    with ZipFile(path) as archive:
        names=archive.namelist()
        if len(names)!=len(set(names)) or archive.testzip():
            raise ValueError("Archive integrity check failed: "+path.name)
        for n in names:
            if n.startswith(("/","\\")) or ".." in PurePosixPath(n).parts or "\\" in n or ":" in n:
                raise ValueError("Unsafe ZIP entry in "+path.name)
        return set(names)


def add_android(folder,dest):
    # This step checks consistency only. android/publish.py must verify the signature first.
    release=folder/"mujian-android.json"
    meta=json.loads(release.read_text(encoding="utf-8"))
    manifest=(ROOT/"android/AndroidManifest.xml").read_text()
    version=re.search(r'android:versionName="([0-9.]+)"',manifest)[1]
    code=int(re.search(r'android:versionCode="([0-9]+)"',manifest)[1])
    apk=folder/f"mujian-{version}.apk"
    if release.is_symlink() or apk.is_symlink() or apk.stat().st_size>32*1024**2:
        raise ValueError("Invalid Android staging directory")
    expected=dict(code=code, version=version, min_sdk=26, size=apk.stat().st_size, sha256=digest(apk),
                  notes=(ROOT/"android/whats-new.txt").read_text(encoding="utf-8").strip())
    if meta!=expected:
        raise ValueError("Android distribution metadata does not match this source tree")
    with ZipFile(apk) as package:
        for name in NOTICES:
            if package.read("assets/"+name)!=(ROOT/name).read_bytes():
                raise ValueError(f"Stale APK asset {name}")
    shutil.copyfile(apk,dest/f"Mujian-{version}.apk")
    from zipfile import ZIP_DEFLATED
    with ZipFile(dest/f"mujian-android-{version}.zip","w",compression=ZIP_DEFLATED) as files:
        def write(name, value):
            info=ZipInfo(name, (2026,1,1,0,0,0))
            info.external_attr=0o100644 << 16
            files.writestr(info,value,compress_type=ZIP_DEFLATED,compresslevel=6)
        for path in (apk,release,ROOT/"packages/README.md",*(ROOT/n for n in NOTICES)):
            write(path.name,path.read_bytes())
        write("SHA256SUMS",f"{meta['sha256']}  {apk.name}\n{digest(release)}  {release.name}\n")


def add_windows(template,dest):
    # Accept runtime-only archives. A personal offline ZIP always contains deck data.
    names=valid_zip(template)
    allowed={"幕间放映.exe",*NOTICES}
    if template.is_symlink() or not allowed.union({"runtime/python.exe","runtime/PyWinRT-LICENSE.txt"}).issubset(names):
        raise ValueError("Expected a Windows x64 runtime template")
    if any(n not in allowed and not n.startswith("runtime/") for n in names):
        raise ValueError("Never distribute a private deck package")
    with ZipFile(template) as package:
        for name in NOTICES:
            if package.read(name)!=(ROOT/name).read_bytes():
                raise ValueError("Stale runtime notices")
    shutil.copyfile(template,dest/"windows-x64.zip")


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check",action="store_true",help="Check source inputs without creating archives")
    cli.add_argument("--out",type=Path,default=ROOT/"dist")
    cli.add_argument("--android",type=Path,help="Directory already verified with android/publish.py")
    cli.add_argument("--windows",type=Path,help="Newly built empty Windows runtime ZIP")
    opt=cli.parse_args()
    entries=sources()
    print(f"Approved source paths: {len(entries)}")
    if opt.check:
        return
    output=opt.out.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        cli.error("Choose a new or empty output directory")
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=output.parent,prefix=".mujian-staging-") as base:
        target=Path(base)
        bundle.build(target)
        pack(target/f"mujian-source-{VERSION}.zip","mujian",entries)
        if opt.android:
            add_android(opt.android,target)
        if opt.windows:
            add_windows(opt.windows,target)
        shutil.copyfile(ROOT/"docs/release-notes.md",target/"RELEASE_NOTES.md")
        for item in [*target.glob("*.zip"),*target.glob("*.apk")]:
            valid_zip(item)
        sums="".join(f"{digest(f)}  {f.name}\n" for f in sorted(target.iterdir()) if f.name!="SHA256SUMS")
        (target/"SHA256SUMS").write_text(sums,encoding="utf-8")
        output.mkdir(exist_ok=True)
        for f in sorted(target.iterdir()):
            f.rename(output/f.name)
    print("Local release files are ready. No files were uploaded.")
    print(sums,end="")


if __name__=="__main__":
    main()
