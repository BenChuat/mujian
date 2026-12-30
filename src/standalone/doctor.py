"""Read-only diagnostics for this instance. No outbound DNS or remote telemetry."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from urllib.request import ProxyHandler, build_opener


def check_web(report):
    from standalone import launch
    local = build_opener(ProxyHandler({}))

    def api(route):
        with local.open("http://127.0.0.1:8000/"+route, timeout=5) as response:
            return json.loads(response.read(16384))

    initialized = launch.SITE.is_file()
    status=api("healthz").get("status")
    report(status==("ok" if initialized else "setup"), "Web 服务与安装状态")
    if not initialized:
        report(launch.TOKEN.is_file(), "待初始化，请在部署终端查看安装码")
        return
    launch.activate("web")
    import siteinfo
    expected=siteinfo.describe()
    active=api("api/instance")
    report(active==expected, "公开站点信息与已保存的配置一致" if active==expected else "站点配置已变更，请重启 web 和 queue")
    if siteinfo.ORIGIN.startswith("https://"):
        report(True, "已配置 HTTPS 地址，请另行确认手机可访问并信任证书")
    else:
        report(False, "当前为本机体验模式，连接手机前请配置 HTTPS 地址与可信证书", optional=True)
    report(not siteinfo.CHANGES or bool(siteinfo.SOURCE), "修改版设置了源码入口，或本站为原版")
    report(not siteinfo.registration() or siteinfo.mail(), "注册开关与邮件配置一致")
    report(os.access(launch.ROOT, os.W_OK), "数据卷可写")
    free = shutil.disk_usage(launch.ROOT).free
    report(free >= 2*1024**3, "数据卷可用空间至少 2 GiB" if free >= 2*1024**3 else "数据卷剩余空间不足 2 GiB", optional=True)
    with closing(sqlite3.connect((launch.ROOT/"platform.db").as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
        report(conn.execute("SELECT 1 FROM users WHERE role='admin' AND disabled=0 LIMIT 1").fetchone() is not None,
               "存在可用的管理员账号")
    import catalog
    root=Path("/offline-distribution")
    if (root/"mujian-android.json").exists():
        report(catalog.android_package() is not None, "Android 安装文件与本地清单匹配")
    if os.getenv("PPT_WINDOWS_PACKAGES")=="1":
        import zipfile
        with zipfile.ZipFile(root/"windows-x64.zip") as archive:
            report({"幕间放映.exe","runtime/python.exe"}.issubset(archive.namelist()), "Windows 运行时模板")


def check_worker(role, report):
    report(os.access("/work", os.W_OK), "转换工作卷可写")
    if role=="queue":
        report(os.access("/data", os.W_OK), "队列可访问数据卷")
    else:
        import pypdfium2, reportlab.pdfgen.canvas, PIL.Image, lxml.etree
        report(bool(pypdfium2 and reportlab and PIL and lxml), "PDF 和图像依赖可用")
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            result=subprocess.run(["soffice","-env:UserInstallation="+Path(tmp).as_uri(),"--headless","--version"],
                                  capture_output=True,timeout=20)
        report(result.returncode==0 and b"LibreOffice" in result.stdout, "LibreOffice 可启动")


def main(role):
    failed=[]
    def report(ok, title, optional=False):
        tag="通过" if ok else "提示" if optional else "失败"
        print(f"[{role}] {tag}  {title}", flush=True)
        if not ok and not optional:
            failed.append(title)
    try:
        if role=="web":
            check_web(report)
        elif role in ("queue","converter"):
            check_worker(role,report)
        else:
            return 2
    except Exception as exc:
        report(False, f"检查未完成（{type(exc).__name__}），请查看该容器的本地配置和日志")
    return int(bool(failed))


if __name__=="__main__":
    sys.exit(main(sys.argv[1]))
