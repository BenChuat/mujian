"""Check every dex and resource, including code bundled by dependencies."""
import re
from pathlib import Path
import sys
from zipfile import ZipFile


def verify_native(apk):
    with ZipFile(apk) as bundle:
        entries = bundle.namelist()
        assets = [n for n in entries if n.lower().endswith((".html", ".htm", ".js", ".mjs", ".css"))]
        if assets:
            raise SystemExit("Web UI assets in native package: " + ", ".join(assets))
        dexes = [n for n in entries if re.fullmatch(r"classes[0-9]*\.dex", n)]
        for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
            if not bundle.read("assets/" + name):
                raise SystemExit("Missing " + name)
        for resource in ("okhttp3/internal/publicsuffix/publicsuffixes.gz",
                         "okhttp3/internal/publicsuffix/NOTICE", "assets/third-party/public_suffix_list.dat"):
            if not bundle.read(resource):
                raise SystemExit("Missing OkHttp resource: " + resource)
        if not dexes:
            raise SystemExit("Missing DEX")
        required = {"Pace", "PaceModel", "Controller", "Guide", "Home", "Reader", "Live", "Stage", "Updates", "Account$Profile", "Library$History", "Servers", "SiteBook", "ScanActivity", "SiteAddress"}
        for dex in dexes:
            code = bundle.read(dex)
            # Native 1.x cookie migration may use CookieManager only. A future
            # accidental dependency on a browser UI must fail the build.
            for name in (b"Landroid/webkit/WebView", b"Landroid/webkit/WebChromeClient",
                         b"Landroid/webkit/JavascriptInterface", b"Landroidx/browser/customtabs/",
                         b"Lorg/mozilla/geckoview/", b"android.intent.action.VIEW",
                         b"addJavascriptInterface", b"evaluateJavascript", b"loadDataWithBaseURL"):
                if name in code:
                    raise SystemExit(f"Unexpected browser entry in {dex}: {name!r}")
            for name in tuple(required):
                if ("Lcn/benchuat/mujian/" + name + ";").encode() in code:
                    required.remove(name)
        if required:
            raise SystemExit("Missing native screens: " + ", ".join(sorted(required)))
        if not all(any(Path(n).name == f"forest{i}.webp" for n in entries) for i in (1, 2, 3)):
            raise SystemExit("Bundled practice images missing")
        print(f"Native checks passed: {len(dexes)} DEX, no browser views or web assets, 3 offline slides")


if __name__ == "__main__":
    verify_native(sys.argv[1])
