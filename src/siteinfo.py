"""Public instance metadata. No synchronous calls to a central service."""
import os
import re

VERSION = "1.0.0-beta.2"
NAME = os.getenv("SITE_NAME", "幕间")
ORIGIN = os.getenv("BASE_URL", "https://localhost").rstrip("/")
OFFICIAL = "https://ppt.benchuat.cn:9696"
REPOSITORY = os.getenv("MUJIAN_REPOSITORY", "").rstrip("/")
if REPOSITORY and not re.fullmatch(r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}", REPOSITORY):
    raise ValueError("MUJIAN_REPOSITORY must be the public HTTPS GitHub repository URL")
SOURCE = os.getenv("MUJIAN_SOURCE_URL", "").strip() or REPOSITORY
if SOURCE and not re.fullmatch(r"https://[a-zA-Z0-9._-]+(?::[1-9][0-9]{0,4})?(?:/[a-zA-Z0-9_./~%+-]*)?", SOURCE):
    raise ValueError("MUJIAN_SOURCE_URL must point to a public HTTPS source tree or archive")
CHANGES = os.getenv("MUJIAN_CHANGES", "").strip()


def gallery():
    return os.getenv("MUJIAN_GALLERY", "1") == "1"


def windows_packages():
    return os.getenv("PPT_WINDOWS_PACKAGES") == "1"


def registration():
    return os.getenv("MUJIAN_REGISTRATION", "1") == "1"


def mail():
    return bool(os.getenv("SMTP_HOST"))


def describe():
    return {"product":"mujian", "protocol":1, "version":VERSION, "name":NAME, "origin":ORIGIN,
            "capabilities":{"gallery":gallery(), "registration":registration() and mail(),
                            "mail":mail(), "cast":True, "practice":True, "native":True}}
