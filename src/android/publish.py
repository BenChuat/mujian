"""Check an already signed APK and stage a local distribution directory. No network calls."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

CERTIFICATE = "7ff1bbfc8b1e2344c004343adb9645784c39f70f398c8b7d6736af53124f2a99"
TOOLS = Path(os.environ["ANDROID_HOME"]) / "build-tools/36.0.0"


def verify(apk):
    from verify_native import verify_native
    signatures = subprocess.check_output([TOOLS/"apksigner","verify","--print-certs",apk],text=True)
    if re.findall(r"^Signer #\d+ certificate SHA-256 digest: (\w+)$",signatures,re.M)!=[CERTIFICATE]:
        raise SystemExit("Unexpected release certificate")
    subprocess.run([TOOLS/"zipalign","-c","4",apk],check=True)
    output = subprocess.check_output([TOOLS/"aapt","dump","badging",apk],text=True)
    match = re.search(r"^package: name='cn\.benchuat\.mujian' versionCode='([0-9]+)' "
                      r"versionName='([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})'",output,re.M)
    minimum = re.search(r"^sdkVersion:'(\d+)'",output,re.M)
    if (not match or not minimum or "application-debuggable" in output
            or "android.permission.REQUEST_INSTALL_PACKAGES" not in output):
        raise SystemExit("Expected a non-debuggable Mujian release with the native updater")
    code, version, sdk = int(match[1]),match[2],int(minimum[1])
    if not 10000<code<=2100000000 or not 26<=sdk<=100:
        raise SystemExit("Invalid APK version or SDK")
    if code>=20000:
        verify_native(apk)
    return code,version,sdk


def atomic_write(path,data):
    with NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
        try:
            tmp.write(data)
            os.fchmod(tmp.fileno(),0o644)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name,path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def publish(source,folder):
    if not source.is_file() or not 0<source.stat().st_size<=32*1024*1024:
        raise SystemExit("Missing or oversized APK")
    notes = Path(__file__).with_name("whats-new.txt").read_text(encoding="utf-8").strip()
    if not 0<len(notes)<=700:
        raise SystemExit("Provide up to 700 characters in whats-new.txt")
    data = source.read_bytes()
    with TemporaryDirectory() as tmp:
        candidate=Path(tmp)/"release.apk"
        candidate.write_bytes(data)
        code,version,sdk=verify(candidate)
    sha=hashlib.sha256(data).hexdigest()
    release=dict(code=code,version=version,min_sdk=sdk,size=len(data),sha256=sha,notes=notes)
    pointer=folder/"mujian-android.json"
    dest=folder/f"mujian-{version}.apk"
    directory=os.open(folder,os.O_DIRECTORY|os.O_RDONLY)
    try:
        fcntl.flock(directory,fcntl.LOCK_EX)
        if pointer.exists():
            old=json.loads(pointer.read_bytes())
            if code<old["code"] or (code==old["code"] and sha!=old["sha256"]):
                raise SystemExit("Refusing downgrade or reusing an existing versionCode")
        if dest.exists() and dest.read_bytes()!=data:
            raise SystemExit("Use a new versionName for a new build")
        atomic_write(dest,data)
        atomic_write(dest.with_suffix(".apk.sha256"),f"{sha}  {dest.name}\n".encode())
        os.fsync(directory)
        atomic_write(pointer,(json.dumps(release,ensure_ascii=False)+"\n").encode())
        os.fsync(directory)
    finally:
        os.close(directory)
    print(f"Staged {dest.name} ({code})  SHA-256 {sha}")


if __name__=="__main__":
    publish(Path(sys.argv[1]),Path(sys.argv[2]))
