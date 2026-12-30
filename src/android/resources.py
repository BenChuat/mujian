"""Retain OkHttp's classpath resource and the exact corresponding PSL rules in a DEX-only build."""
import gzip
import struct
from pathlib import Path
import sys
from zipfile import ZipFile

PREFIX = "okhttp3/internal/publicsuffix/"


def unpack(jar, dest):
    with ZipFile(jar) as deps:
        blob = deps.read(PREFIX + "publicsuffixes.gz")
        notice = deps.read(PREFIX + "NOTICE")
    with ZipFile(dest, "a") as apk:
        apk.writestr(PREFIX+"publicsuffixes.gz", blob)
        apk.writestr(PREFIX+"NOTICE", notice)
        # OkHttp stores two lists of UTF-8 rules prefixed by their big-endian lengths.
        data=gzip.decompress(blob)
        n=struct.unpack(">I", data[:4])[0]
        m=struct.unpack(">I", data[4+n:8+n])[0]
        regular=data[4:4+n]
        exceptions=data[8+n:]
        if m!=len(exceptions) or not regular.endswith(b"\n") or not exceptions.endswith(b"\n"):
            raise ValueError("Unexpected public suffix list layout")
        header=(b"// The Public Suffix List, rules distributed with OkHttp 4.12.0\n"
                b"// https://publicsuffix.org/ - Mozilla Public License 2.0, https://mozilla.org/MPL/2.0/\n")
        raw=header+regular+b"".join(b"!"+rule+b"\n" for rule in exceptions.splitlines())
        apk.writestr("assets/third-party/public_suffix_list.dat", raw)


if __name__=="__main__":
    unpack(Path(sys.argv[1]),Path(sys.argv[2]))
