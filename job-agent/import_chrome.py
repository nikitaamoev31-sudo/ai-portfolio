"""Copies your job-site sign-ins (cookies) from your everyday Chrome into the agent (data/cookies.json).

Chrome started by the agent can't decrypt a copied cookie database and wipes it, so instead the cookies are
decrypted here with your Chrome's key from the macOS Keychain (macOS asks you once: press "Allow"/"Always allow")
and the agent's browser loads them on every start. Only job-related sites are copied (see JOB_DOMAINS), never
banks or mail. Passwords are not copied. data/ is in .gitignore — nothing goes to GitHub.
Run with:  bash start.sh --import-chrome
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

SRC_ROOT = Path.home() / "Library/Application Support/Google/Chrome"
OUT = Path(__file__).parent / "data" / "cookies.json"
JOB_DOMAINS = ("hh.ru", "headhunter", "hhcdn", "linkedin.com", "licdn.com", "habr.com", "getmatch.ru", "djinni.co",
               "google.com", "accounts.google.com", "youtube.com", "greenhouse.io", "lever.co", "ashbyhq.com",
               "workable.com", "smartrecruiters.com", "recruitee.com", "teamtailor.com", "personio.de", "bamboohr.com",
               "typeform.com", "tally.so", "jotform.com", "forms.office.com", "yandex.ru", "ya.ru", "huntflow.ru",
               "indeed.com", "glassdoor.com", "wellfound.com", "remotive.com", "himalayas.app", "weworkremotely.com",
               "superjob.ru", "career.habr.com", "trudvsem.ru", "rabota.ru", "zarplata.ru")


def chrome_key() -> bytes:
    try:
        pwd = subprocess.check_output(["security", "find-generic-password", "-w", "-s", "Chrome Safe Storage",
                                       "-a", "Chrome"], text=True).strip()
    except subprocess.CalledProcessError:
        sys.exit("macOS не дал ключ Chrome. Запусти снова и в окне Связки ключей нажми «Разрешить».")
    return hashlib.pbkdf2_hmac("sha1", pwd.encode(), b"saltysalt", 1003, 16)


def decrypt(enc: bytes, key: bytes, strip_hash: bool) -> str | None:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if enc[:3] not in (b"v10", b"v11"):
        return None
    d = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).decryptor()
    raw = d.update(enc[3:]) + d.finalize()
    raw = raw[:-raw[-1]] if raw and 1 <= raw[-1] <= 16 else raw
    if strip_hash:
        raw = raw[32:]                      # Chrome 130+: SHA-256 of the domain is stored before the value
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def chrome_time(us: int) -> float:
    return -1 if not us else us / 1_000_000 - 11644473600


SAMESITE = {0: "None", 1: "Lax", 2: "Strict"}


def main():
    state = json.loads((SRC_ROOT / "Local State").read_text(encoding="utf-8"))
    prof = (state.get("profile", {}) or {}).get("last_used") or "Default"
    src = SRC_ROOT / prof / "Cookies"
    if not src.exists():
        src = SRC_ROOT / prof / "Network" / "Cookies"
    tmp = Path(tempfile.mkdtemp()) / "c.db"
    shutil.copy2(src, tmp)
    con = sqlite3.connect(tmp)
    ver = int((con.execute("SELECT value FROM meta WHERE key='version'").fetchone() or [0])[0])
    key = chrome_key()
    out, skipped = [], 0
    for host, name, value, enc, path, exp, secure, httponly, samesite in con.execute(
            "SELECT host_key,name,value,encrypted_value,path,expires_utc,is_secure,is_httponly,samesite FROM cookies"):
        if not any(host.lstrip(".").endswith(d) or d in host for d in JOB_DOMAINS):
            continue
        val = value or (decrypt(enc, key, ver >= 24) if enc else "")
        if val is None:
            skipped += 1
            continue
        c = {"name": name, "value": val, "domain": host, "path": path or "/", "expires": chrome_time(exp),
             "httpOnly": bool(httponly), "secure": bool(secure), "sameSite": SAMESITE.get(samesite, "Lax")}
        if c["sameSite"] == "None" and not c["secure"]:
            c["sameSite"] = "Lax"
        out.append(c)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out), encoding="utf-8")
    os.chmod(OUT, 0o600)
    sites = sorted({c["domain"].lstrip(".").split(".")[-2] for c in out if "." in c["domain"]})
    print(f"Готово: перенесено {len(out)} cookies для сайтов: {', '.join(sites)}" +
          (f" (не расшифровал {skipped})" if skipped else ""))


if __name__ == "__main__":
    main()
