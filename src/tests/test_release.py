"""Local-only release checks. New packaging work must leave private paths outside the archive."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import io
import json
import re
import runpy
import struct
import zlib

from bridge.distribution import NOTICES, ROOT, pack
from standalone import bundle
from tools import release


class DistributionTests(unittest.TestCase):
    def test_public_docs_refer_to_files_in_the_release(self):
        published = {name for name, _ in release.sources(check_git=False)}
        for name in sorted(published):
            if not name.endswith(".md"):
                continue
            path = release.ROOT / name
            text = path.read_text(encoding="utf-8")
            targets = re.findall(r'\]\(([^ )\n]+)', text)
            targets.extend(re.findall(r'<(?:a|img|source)\b[^>]*?\s(?:href|src|srcset)="([^"\n]+)"', text))
            for target in targets:
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                file = (path.parent / target.split("#")[0]).resolve().relative_to(release.ROOT).as_posix()
                self.assertTrue(file in published or any(x.startswith(file + "/") for x in published),
                                f"Missing source link in {name}: {target}")

    def test_readme_downloads_match_the_release(self):
        version = release.VERSION
        expected = {
            f"mujian-source-{version}.zip", f"mujian-selfhost-{version}.zip",
            "mujian-sdk-v1.zip", "windows-x64.zip", "SHA256SUMS",
        }
        for name in ("README.md", "docs/README.en.md", "docs/release-notes.md"):
            with self.subTest(name=name):
                text = (release.ROOT / name).read_text(encoding="utf-8")
                links = re.findall(r'/releases/download/([^/]+)/([^"\s)]+)', text)
                self.assertEqual(set(links), {("v" + version, f) for f in expected})

    def test_release_metadata_and_tagged_documentation_match_the_server(self):
        version = release.VERSION
        tag = "v" + version
        project = "https://github.com/BenChuat/mujian"
        citation = (release.ROOT / "CITATION.cff").read_text()
        self.assertIn(f'version: "{version}"', citation.splitlines())
        self.assertIn(f'repository-artifact: "{project}/releases/tag/{tag}"', citation)
        self.assertIn(f'license-url: "{project}/blob/{tag}/LICENSE"', citation)
        example = (ROOT / ".env.example").read_text()
        self.assertIn(f"MUJIAN_TAG={version}", example)
        self.assertIn(f"MUJIAN_SOURCE_URL={project}/tree/{tag}", example)
        images = re.findall(r'\$\{MUJIAN_TAG:-([^}]+)\}', (ROOT / "compose.yaml").read_text())
        self.assertEqual(images, [version] * 3)
        self.assertIn(version, (ROOT / "standalone/README.md").read_text())
        notes = (release.ROOT / "docs/release-notes.md").read_text()
        targets = re.findall(re.escape(project) + r'/blob/([^/]+)/([^\s)#]+)', notes)
        self.assertIn((tag, "src/standalone/README.md"), targets)
        self.assertIn((tag, "src/sdk/README.md"), targets)
        approved = {name for name, _ in release.sources(check_git=False)}
        for ref, path in targets:
            self.assertEqual(ref, tag)
            self.assertIn(path, approved)

    def test_android_install_links_always_open_the_official_download_page(self):
        page = "https://ppt.benchuat.cn:9696/app"
        for name in ("README.md", "docs/README.en.md", "docs/release-notes.md",
                     "src/android/README.md", "src/standalone/README.md", "src/packages/README.md"):
            with self.subTest(name=name):
                text = (release.ROOT / name).read_text(encoding="utf-8")
                self.assertIn(f"]({page})", text)
                if name in ("README.md", "docs/README.en.md"):
                    self.assertIn(f'href="{page}"', text)
                self.assertNotRegex(text, r'(?i)https?://[^\s)"]+(?:\.apk|/android\b|/mujian-android-[\d.]+\.zip)')

    def test_source_archive_preserves_the_project_and_excludes_android_binaries(self):
        entries = release.sources(check_git=False)
        stream = io.BytesIO()
        pack(stream, "mujian", entries, root=release.ROOT)
        with ZipFile(stream) as archive:
            names = set(archive.namelist())
            for name in ("README.md", "docs/README.en.md", "LICENSE", "src/compose.yaml",
                         "src/standalone/setup.sh", "src/android/build.sh", "src/tools/source-files.txt"):
                self.assertIn("mujian/" + name, names)
            self.assertFalse(any(name.endswith((".apk", ".aab")) for name in names))
            self.assertEqual(archive.read("mujian/LICENSE").splitlines(),
                             archive.read("mujian/src/LICENSE").splitlines())

    def test_practice_images_can_be_generated_without_local_presentations(self):
        png = runpy.run_path(str(ROOT / "tests/diagnostics/practice_fixture.py"))["png"]
        for page in range(1, 8):
            content = png(page)
            self.assertEqual(content[:8], b"\x89PNG\r\n\x1a\n")
            width, height = struct.unpack(">II", content[16:24])
            self.assertEqual((width, height), (960, 540))
            data_size, = struct.unpack(">I", content[33:37])
            self.assertEqual(content[37:41], b"IDAT")
            self.assertEqual(len(zlib.decompress(content[41:41 + data_size])), height * (1 + 3 * width))

    def test_service_is_complete_and_deterministic(self):
        inputs = list(bundle.files())
        payloads = []
        for _ in (1,2):
            data=io.BytesIO()
            pack(data,"mujian",inputs)
            payloads.append(data.getvalue())
        self.assertEqual(payloads[0],payloads[1])
        with ZipFile(io.BytesIO(payloads[0])) as archive:
            self.assertIsNone(archive.testzip())
            names={name.removeprefix("mujian/") for name in archive.namelist()}
            for name in (*NOTICES,"static/instance.js","templates/about.html","static/practice-demo/1.svg",
                         "standalone/setup/install.css","standalone/manage.py","standalone/doctor.py",
                         "standalone/check.sh","standalone/launch.py","compose.yaml",".env.example",
                         "geoip/README.md","packages/README.md","renderer/convert.py","siteinfo.py"):
                self.assertIn(name,names)
            self.assertFalse(any(n.startswith(("android/","windows/","tests/",".git/","data/")) for n in names))
            self.assertFalse(any(Path(n).name in ("site.json",".env","install-code","platform.db") for n in names))
            self.assertEqual(len(names),len(inputs))
            for n in names:
                if n.startswith('static/') and n.endswith(".json"):
                    json.loads(archive.read("mujian/"+n))

    def test_reject_unexpected_sources_and_sensitive_input(self):
        with TemporaryDirectory() as td, patch.object(release,"ROOT",Path(td)):
            root=Path(td)
            for candidate in ("../other.py","/abs/path","android/out/app.apk","secrets/key","work/user.json",
                              ".env","private.p12","docs/slides.pptx","packages/extra.md","customer.sqlite3",
                              "geoip/addresses.xdb","src/geoip/addresses.xdb","src/packages/private.json",
                              "src/.env", "src/.env.local", "logs/test.log","x/y/../z.py","runtime/other.txt"):
                with self.subTest(candidate=candidate),self.assertRaises(ValueError):
                    release.inspect_path(candidate)
            (root/"valid.py").write_text("print(42)")
            self.assertEqual(root/"valid.py",release.inspect_path("valid.py"))
            (root/"alias.py").symlink_to("valid.py")
            with self.assertRaises(ValueError):
                release.inspect_path("alias.py")
            (root/"valid.py").write_text("ADMIN_PASSWORD="+"dummy"*6)
            with self.assertRaisesRegex(ValueError,"configured credential"):
                release.inspect_path("valid.py")

    def test_runtime_cannot_include_deck_payload(self):
        with TemporaryDirectory() as td:
            bad=Path(td)/"test.zip"
            with ZipFile(bad,"w") as template:
                for name in (*NOTICES,"幕间放映.exe","runtime/python.exe","runtime/PyWinRT-LICENSE.txt",
                             "deck.json","render/manifest.json"):
                    template.writestr(name,b"fake")
            with self.assertRaisesRegex(ValueError,"private deck"):
                release.add_windows(bad,Path(td))
            self.assertFalse((Path(td)/"windows-x64.zip").exists())

    def test_setup_and_converters_are_not_public(self):
        source=(ROOT/"compose.yaml").read_text()
        self.assertEqual(source.count("network_mode: none"),2)
        self.assertIn("LISTEN_ADDR:-127.0.0.1",source)
        self.assertNotIn("ADMIN_PASSWORD",source)
        self.assertNotIn("docker.sock",source)
        self.assertNotIn("/data",source.split("  converter:",1)[1])
        self.assertIn("read_only: true",source)
        self.assertIn("no-new-privileges:true",source)
        self.assertEqual((ROOT/"third_party/Apache-2.0.txt").read_text().strip(),
                         (ROOT/"android/res/raw/apache.txt").read_text().strip())
