"""Read-only UI smoke test on a connected Android device. Start from a main tab."""
import argparse
import re
import subprocess
import time
import xml.etree.ElementTree as ET


def check(adb, package):
    def run(*args):
        return subprocess.check_output([adb, *args], timeout=60)

    def screen(*labels):
        # UiAutomator may observe the end of a transition on slower emulators.
        # Never print the full hierarchy, which may contain personal data.
        for _ in range(4):
            time.sleep(0.6)
            raw = run("exec-out", "uiautomator", "dump", "/dev/tty")
            if b"</hierarchy>" not in raw:
                continue
            root = ET.fromstring(raw[raw.index(b"<hierarchy"):raw.index(b"</hierarchy>") + 12])
            items = {}
            for node in root.iter("node"):
                if "WebView" in node.get("class", ""):
                    raise AssertionError("An embedded browser was visible")
                if node.get("package") != package:
                    continue
                for field in ("text", "content-desc"):
                    label = node.get(field)
                    if label and node.get("enabled") == "true":
                        items[label] = node.get("bounds")
            if all(label in items for label in labels):
                print("Native view OK", " / ".join(labels), flush=True)
                return items
        raise AssertionError("Expected native controls in " + package + " for " + ", ".join(labels))

    def press(controls, label):
        x1, y1, x2, y2 = map(int, re.findall(r"-?\d+", controls[label]))
        run("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))

    controls = screen("文件", "我的")
    press(controls, "我的")
    press(screen("服务器", "使用指南", "检查更新"), "使用指南")
    press(screen("使用指南", "用示例练习"), "用示例练习")
    press(screen("演讲稿", "开始计时", "1 / 3", "下一页"), "下一页")
    press(screen("演讲稿", "2 / 3", "上一页"), "上一页")
    screen("演讲稿", "1 / 3")
    run("shell", "input", "keyevent", "BACK")
    screen("使用指南", "用示例练习")
    run("shell", "input", "keyevent", "BACK")
    screen("使用指南", "检查更新", "我的")
    stats = run("shell", "dumpsys", "meminfo", package)
    match = re.search(rb"WebViews:\s+(\d+)", stats)
    if match and int(match[1]):
        raise AssertionError("A WebView exists outside the visible hierarchy")
    if match:
        print("Android reports 0 WebViews")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--test", action="store_true", help="Use the QA package")
    args = parser.parse_args()
    check(args.adb, "cn.benchuat.mujian" + (".qa" if args.test else ""))
