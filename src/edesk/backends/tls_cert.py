"""局域网证书：本地根 CA + 叶证书，开机首启自动补齐（批㊺② 起，2026-12-05 改成 CA 形态）。

批卅Ⓐ② 只留了 ``scripts/gen_tls_cert.py`` 一条人工通道，而 ``api.listeners``
在证书缺席时是**静默降级**——于是「把 [tls] 打开」根本不等于手机能连上：
8443 压根没起，面板上也没有任何一处说为什么。本模块把生成这一步搬进启动路径，
并把失败原因如实写进日志与审计，而不是假装 HTTPS 存在。

2026-12-05 用户口径「不要登录，在局域网内签个证」，选的形态是**本地 CA + 掌机装根
证书**。所以这里不再是一张自签叶证书（那种每张都得在设备上单独点「信任」，换一张
再点一次），而是：

- 一条长期根 CA（``ca-key.pem`` / ``ca-cert.pem``，十年）——**只在设备上装这一次**；
- 一张由它签名的短命叶证书（``cert.pem`` / ``key.pem``），SAN 带本机局域网 IP；
  DHCP 换了地址、或叶证书临近到期，只需要重签叶证书，根证书不动，
  于是设备上那一次信任一直有效。这是 CA 形态相对纯自签的唯一但足够的收益。

口令与身份无关：叶证书只提供传输加密 + 「你连的确实是这台机器」的弱背书，
背书的可信度全部来自用户肯不肯把那一条根装进设备。因此缺席时补一套比拒绝启动
有用，失败时也只需报清楚，不该拖垮热点恢复那条路。
"""

from __future__ import annotations

import datetime
import ipaddress
import logging
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("edesk.tls")

#: 与 scripts/gen_tls_cert.py 同表；改这里必须同步改那边的 hosts 提示。
HOSTS = ("desktop.dev", "www.desktop.dev")
VALID_DAYS = 825
PEM_NAME = "cert.pem"
KEY_NAME = "key.pem"

#: 根 CA 落点名。``CA_PEM_NAME`` 就是要装进设备的那一条（`--install` 提示里念它）。
CA_PEM_NAME = "ca-cert.pem"
CA_KEY_NAME = "ca-key.pem"
CA_SUBJECT = "/CN=edesk LAN CA"
#: 附加 SAN 地址清单（每行一个 IP）。``python -m edesk tls --ip`` 写它，
#: 启动时自动重签也读它，两者共用一份真相。
EXTRA_NAME = "san-extra.txt"
CA_VALID_DAYS = 3650
#: 叶证书寿命。公网根签的 TLS 服务器证书上限是 398 天（CA/Browser Forum 基线要求），
#: 本地根理论上豁免，但钉在同一档免得日后换设备踩到别的实现的下限。
LEAF_VALID_DAYS = 397
#: 剩余寿命低于这个数就重签（``ensure_cert`` 每次启动都会查，所以不用人跑命令）。
_RESIGN_BEFORE_SECONDS = 30 * 86400


def cert_dir() -> Path:
    """证书落点：环境变量 > /var/lib/edesk/tls（可写才要）> 用户 state 目录。

    开发机上 ``/var/lib`` 不可写，而 ``__main__._paths()`` 在有 override 时本来
    就把整套 state 挪进用户目录——证书跟着走，否则 Windows/WSL 侧永远命中不了。
    """
    override = os.environ.get("EDESK_STATE_DIR")
    if override:
        return Path(override).expanduser() / "tls"
    system = Path("/var/lib/edesk/tls")
    if _writable(system):
        return system
    user = Path.home() / ".local" / "state"
    return user / "edesk" / "tls"


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".edesk-write-test"
        probe.touch()
        probe.unlink()
        return True
    except OSError:
        return False


def lan_addresses() -> list[str]:
    """本机局域网 IPv4，写进 SAN。

    用的是 UDP「假连接」：不发包、不握手，只让内核挑出默认路由上的源地址，
    所以断网时它抛错而不是偷偷发流量。逐接口枚举留给 ``--ip`` 人工补，
    多网卡机器上这一条**待核**。
    """
    addrs: list[str] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        addrs.append(probe.getsockname()[0])
    except OSError:
        log.info("默认路由量不到 IPv4；SAN 只带本机回环与域名")
    finally:
        probe.close()
    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
        ip = info[4][0]
        if ip not in addrs and not ipaddress.ip_address(ip).is_loopback:
            addrs.append(ip)
    return addrs


def subject_alt_names(ip: str = "", directory: Path | None = None) -> list[str]:
    """SAN 清单单独成函数：不签证书也能核对「手机要连的那个地址在不在里面」。

    除了这次显式给的 ``ip`` 与量到的地址，还并上 ``san-extra.txt`` 里记住的地址
    （见 :func:`remember_ip`）——没有那一份，掌机连的那个 Windows 侧局域网 IP 会在
    下一次启动自动重签时被抹掉，变成「昨天还好、今天域名不匹配」。
    """
    addrs = [ip] if ip else lan_addresses()
    for extra in extra_ips(directory):
        if extra not in addrs:
            addrs.append(extra)
    sans = [f"DNS:{h}" for h in HOSTS] + ["IP:127.0.0.1"]
    sans += [f"IP:{a}" for a in addrs if a and a != "127.0.0.1"]
    return sans


def extra_ips(directory: Path | None = None) -> list[str]:
    """``san-extra.txt`` 里记住的附加地址；文件不在＝空表（不是错误）。"""
    path = (directory or cert_dir()) / EXTRA_NAME
    try:
        return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except OSError:
        return []


def remember_ip(ip: str, directory: Path | None = None) -> None:
    """把显式指定的地址记进证书目录，之后每次自动重签都带上。

    为什么必须记：这台机器的服务跑在 WSL2 里，``lan_addresses()`` 在 WSL 内量到的是
    ``172.24.x.x`` 那一张虚拟网卡，而掌机真正连的是 Windows 的局域网地址。只签一次
    不带进目录，下次启动按 WSL 视角重签就把那个地址抹了。

    语义是**并集**而不是替换：地址在清单里越攒越多，旧 IP 也继续能用。DHCP 常在同一批
    地址之间来回跳，多带两个 IP 的叶证书没有代价；抹掉旧地址反而会让按旧地址连入的设备
    当场报域名不匹配。清单要清空就删 ``san-extra.txt``。
    """
    if not ip:
        return
    target = directory or cert_dir()
    have = extra_ips(target)
    if ip in have:
        return
    have.append(ip)
    path = target / EXTRA_NAME
    try:
        path.write_text("\n".join(have) + "\n", encoding="ascii")
        log.info("已把 %s 记进 %s，以后自动重签都带上", ip, path)
    except OSError as exc:
        log.warning("附加地址记不下来（%s），下次重签会丢 %s", exc, ip)


def _openssl(args: list[str]) -> subprocess.CompletedProcess:
    """一条 openssl 命令：成功返回 CompletedProcess，失败抛 CalledProcessError。"""
    return subprocess.run(["openssl", *args], check=True, capture_output=True)


def _text(proc: subprocess.CompletedProcess) -> str:
    return proc.stdout.decode(errors="replace")


# ---------------------------------------------------------------------------
# 根 CA
# ---------------------------------------------------------------------------


def ca_paths(directory: Path | None = None) -> tuple[Path, Path]:
    target = directory or cert_dir()
    return target / CA_PEM_NAME, target / CA_KEY_NAME


def ensure_ca(directory: Path | None = None) -> tuple[Path, Path] | None:
    """有则复用、无则现签一条本地根。

    根一旦签下去就别再动：设备侧那一次「信任根」绑的就是它。所以这一条只在
    文件缺席时才写盘，重签叶证书永远不碰它。
    """
    cert, key = ca_paths(directory)
    if cert.is_file() and key.is_file():
        return cert, key
    cmd = [
        "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert),
        "-days", str(CA_VALID_DAYS), "-subj", CA_SUBJECT,
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
    ]
    try:
        _openssl(cmd)
    except (subprocess.CalledProcessError, OSError) as exc:
        log.warning("根 CA 签不出来：%s", _reason(exc))
        return None
    _seal(key)
    log.info("本地根 CA 已生成：%s（把它装进设备，只需装这一次）", cert)
    return cert, key


def _seal(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _reason(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        return f"退出码 {exc.returncode}：{exc.stderr.decode(errors='replace').strip()[:400]}"
    return str(exc)


# ---------------------------------------------------------------------------
# 叶证书
# ---------------------------------------------------------------------------


def _leaf_sans(cert: Path) -> list[str] | None:
    """读回叶证书现有的 SAN，归一成 ``DNS:x`` / ``IP:x`` 形状；读不出返回 None。

    openssl 打的是 ``IP Address:1.2.3.4``，和我们传进去的 ``IP:1.2.3.4`` 不同形，
    不对齐就没法比「地址变了没有」。
    """
    try:
        out = _text(_openssl(["x509", "-in", str(cert), "-noout",
                              "-ext", "subjectAltName"]))
    except (subprocess.CalledProcessError, OSError):
        return None
    items: list[str] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("X509v3") or line.endswith(":"):
            continue
        for part in line.split(","):
            part = part.strip().replace("IP Address:", "IP:")
            if part:
                items.append(part)
    return items or None


def _leaf_fresh_enough(cert: Path) -> bool:
    """checkend 退出码 0＝离到期还远，1（或其它）＝快到了/读不出 → 重签。"""
    try:
        _openssl(["x509", "-in", str(cert), "-noout",
                  "-checkend", str(_RESIGN_BEFORE_SECONDS)])
        return True
    except (subprocess.CalledProcessError, OSError):
        return False


def _sign_leaf(directory: Path, ca: tuple[Path, Path], sans: list[str]) -> bool:
    """CSR → 用根签一张带 SAN 的叶证书。SAN 走扩展文件而不是 ``-addext``：
    ``openssl x509 -req`` 在 1.1.1 上不认 ``-addext``，WSL 之外的机器还在用那批。"""
    cert, key = directory / PEM_NAME, directory / KEY_NAME
    csr = directory / "leaf.csr"
    ext = directory / "leaf.ext"
    ext.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=" + ",".join(sans) + "\n",
        encoding="ascii",
    )
    try:
        _seal(key)
        _openssl(["req", "-new", "-newkey", "rsa:2048", "-nodes",
                  "-keyout", str(key), "-out", str(csr),
                  "-subj", f"/CN={HOSTS[1]}"])
        _openssl(["x509", "-req", "-in", str(csr),
                  "-CA", str(ca[0]), "-CAkey", str(ca[1]), "-CAcreateserial",
                  "-out", str(cert), "-days", str(LEAF_VALID_DAYS),
                  "-extfile", str(ext)])
    except (subprocess.CalledProcessError, OSError) as exc:
        log.warning("叶证书签不出来：%s", _reason(exc))
        return False
    finally:
        for tmp in (csr, ext):
            try:
                tmp.unlink()
            except OSError:
                pass
    _seal(key)
    expires = datetime.date.today() + datetime.timedelta(days=LEAF_VALID_DAYS)
    log.info("局域网叶证书已签发（SAN: %s；有效至 %s；由本地根签名）",
             ",".join(sans), expires)
    return True


def ensure_cert(directory: Path | None = None, ip: str = "") -> tuple[Path, Path] | None:
    """有则复用、无则现签；签不出来返回 None（调用方负责如实降级）。

    三种「复用」与「重签」的判据（2026-12-05 起）：

    1. 叶证书在、SAN 与这次要的完全一致、且离到期还远 → 原样复用（启动不重签，
       设备侧那一次信任不白装）；
    2. 地址变了（DHCP 换了 IP）或快到期 → **只重签叶证书**，根不动；
    3. 根不存在 → 先签根，再签叶。
    """
    target = directory or cert_dir()
    cert, key = target / PEM_NAME, target / KEY_NAME
    if shutil.which("openssl") is None:
        log.warning("缺 openssl 可执行文件，本地 CA 签不出来；HTTPS 监听不开")
        return None
    if ip and _writable(target):
        remember_ip(ip, target)
    want = subject_alt_names(ip, target)
    ca_pair = ca_paths(target)
    ca_ready = ca_pair[0].is_file() and ca_pair[1].is_file()
    if cert.is_file() and key.is_file() and ca_ready:
        if _leaf_fresh_enough(cert) and _leaf_sans(cert) == want:
            return cert, key
    elif not ca_ready and not _writable(target):
        log.warning("证书目录不可写：%s；HTTPS 监听不开", target)
        return None
    ca = ensure_ca(target)
    if ca is None:
        return None
    if not _sign_leaf(target, ca, want):
        return None
    extra = [ip] if ip else lan_addresses()
    if sys.platform.startswith("linux"):
        log.info("各设备 hosts 追加一条：%s  www.desktop.dev  desktop.dev",
                 extra[0] if extra else "<本机局域网 IP>")
    return cert, key


def status(directory: Path | None = None) -> dict:
    """给 ``python -m edesk tls`` 用的实况：不签任何东西，只回答现在是什么。"""
    target = directory or cert_dir()
    ca, ca_key = ca_paths(target)
    cert, key = target / PEM_NAME, target / KEY_NAME
    return {
        "dir": target,
        "ca": ca if ca.is_file() else None,
        "ca_key": ca_key if ca_key.is_file() else None,
        "leaf": cert if cert.is_file() else None,
        "leaf_key": key if key.is_file() else None,
        "sans": _leaf_sans(cert) if cert.is_file() else None,
        "wanted_sans": subject_alt_names("", target),
        "extra_ips": extra_ips(target),
    }
