"""Change an installed site's settings from the operator's terminal, without reopening setup."""
import argparse
import fcntl
import getpass
import json
import sys

from standalone import launch


def summary():
    if not launch.SITE.is_file():
        raise ValueError("请先完成首次安装")
    c = json.loads(launch.SITE.read_text(encoding="utf-8"))
    return {
        "name": c["SITE_NAME"], "url": c["BASE_URL"],
        "userGB": int(c["USER_QUOTA_BYTES"]) // 10**9, "siteGB": int(c["SITE_QUOTA_BYTES"]) // 10**9,
        "gallery": c["MUJIAN_GALLERY"] == "1", "signup": c["MUJIAN_REGISTRATION"] == "1",
        "mail": bool(c.get("SMTP_HOST")), "smtpHost": c.get("SMTP_HOST", ""),
        "smtpSecurity": c.get("SMTP_SECURITY", "starttls"), "smtpPort": int(c.get("SMTP_PORT", 587)),
        "smtpUser": c.get("SMTP_USER", ""), "smtpFrom": c.get("SMTP_FROM", ""),
    }


def configure(fields, password=None):
    if not launch.SITE.is_file():
        raise ValueError("请先完成首次安装")
    with (launch.CONF / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = summary()
        proposed = {**current, **fields}
        if fields.get("mail") is False and "signup" not in fields:
            proposed["signup"] = False
        # Never silently send a saved password to a replacement mail provider.
        changed = any(proposed[k] != current[k] for k in ("smtpHost","smtpUser","smtpSecurity","smtpPort"))
        if proposed["mail"] and password is None and (changed or not current["mail"]):
            raise ValueError("配置或变更邮件服务时，请使用 --smtp-password 在终端输入新密码，可留空")
        if proposed["mail"]:
            proposed["smtpPassword"] = (password if password is not None else
                                        (launch.CONF / "smtp-password").read_text(encoding="utf-8"))
        config, _, secret = launch.validate(proposed, existing=True)
        old = (launch.CONF / "smtp-password").read_text(encoding="utf-8")
        try:
            if secret != old:
                launch.write_private(launch.CONF / "smtp-password", secret)
            launch.write_private(launch.SITE, json.dumps(config, ensure_ascii=False) + "\n")
        except OSError:
            if secret != old:
                launch.write_private(launch.CONF / "smtp-password", old)
            raise
    return summary()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag,dest in (("name","name"),("url","url"),("smtp-host","smtpHost"),("smtp-user","smtpUser"),
                      ("smtp-from","smtpFrom")):
        parser.add_argument("--"+flag, dest=dest)
    for flag,dest in (("user-gb","userGB"),("site-gb","siteGB"),("smtp-port","smtpPort")):
        parser.add_argument("--"+flag, dest=dest, type=int)
    parser.add_argument("--smtp-security",dest="smtpSecurity",choices=("starttls","ssl"))
    for opt in ("gallery","signup","mail"):
        parser.add_argument("--"+opt,choices=("on","off"))
    parser.add_argument("--smtp-password",action="store_true",help="Prompt locally. Never pass the password on the command line.")
    args = vars(parser.parse_args())
    ask = args.pop("smtp_password")
    fields = {k:v for k,v in args.items() if v is not None}
    for key in ("gallery","signup","mail"):
        if key in fields:
            fields[key] = fields[key] == "on"
    if ask and not sys.stdin.isatty():
        parser.error("--smtp-password 需要交互式终端")
    if fields or ask:
        configure(fields,getpass.getpass("SMTP password: ") if ask else None)
        print("已保存。请在部署目录执行 docker compose restart web queue 以生效。")
    visible = summary()
    for key in ("smtpUser","smtpFrom"):
        visible.pop(key, None)
    print(json.dumps(visible, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
