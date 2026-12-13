#!/usr/bin/env python3
"""生成局域网自签 TLS 证书（批卅Ⓐ②）：CN/SAN = www.desktop.dev。

用法:  python3 scripts/gen_tls_cert.py [--state-dir DIR] [--ip 192.168.x.x]
产物:  <state-dir>/tls/cert.pem + key.pem，并打印可直接粘进 config.toml 的 [tls] 段。
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import os
import subprocess
import sys
from pathlib import Path

HOSTS = ["desktop.dev", "www.desktop.dev"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", default="",
                    help="缺省＝服务真正会读的那座证书目录，不必自己拼路径")
    ap.add_argument("--ip", default="", help="额外写进 SAN 的局域网 IP")
    ap.add_argument("--days", type=int, default=825)
    args = ap.parse_args()

    # 本脚本不自己猜状态目录：
    # 白话——证书要签在服务真正会去读的那一座里，签错地方等于白签，还会误导出「重签一张」。
    if args.state_dir:
        tls_dir = Path(args.state_dir).expanduser() / "tls"
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from edesk.backends.tls_cert import cert_dir
        tls_dir = cert_dir()
    tls_dir.mkdir(parents=True, exist_ok=True)
    cert, key = tls_dir / "cert.pem", tls_dir / "key.pem"

    sans = [f"DNS:{h}" for h in HOSTS] + ["IP:127.0.0.1"]
    if args.ip:
        sans.append(f"IP:{ipaddress.ip_address(args.ip)}")
    cmd = [
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert),
        "-days", str(args.days), "-subj", "/CN=www.desktop.dev",
        "-addext", "subjectAltName=" + ",".join(sans),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    except FileNotFoundError:
        print("缺 openssl：sudo apt install openssl（或自带于 libc 发行版）", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(exc.stderr.decode(errors="replace"), file=sys.stderr)
        return 1

    expire = datetime.date.today() + datetime.timedelta(days=args.days)
    print(f"OK  {cert}\n    {key}   有效期至 {expire}")
    print("\n粘进 config.toml：\n[tls]\nenabled = true")
    if args.ip:
        print(f"\n各设备 hosts 追加：{args.ip}  www.desktop.dev  desktop.dev")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
