"""批㊺②：首启自签证书 + HTTPS 监听真的能起来。

只测「能不能拿到一对可用的 PEM」，不测 openssl 自身的密码学。
没有 openssl 的机器整类跳过，不算失败——那正是 ``ensure_cert`` 要如实
报告而不是假装成功的那条分支。
"""

from __future__ import annotations

import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from edesk.api import listeners
from edesk.api.listeners import build_ssl_context
from edesk.backends import tls_cert
from edesk.config import default_config

HAS_OPENSSL = shutil.which("openssl") is not None


@unittest.skipUnless(HAS_OPENSSL, "这台机器没有 openssl")
class TestEnsureCert(unittest.TestCase):
    def test_creates_pair_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            pair = tls_cert.ensure_cert(target, ip="192.168.4.24")
            self.assertIsNotNone(pair)
            cert, key = pair  # type: ignore[misc]
            self.assertTrue(cert.is_file() and key.is_file())
            # 签出来的必须真能被服务端加载，否则「文件在」只是一半的真相
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))

    def test_reuses_existing_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            first = tls_cert.ensure_cert(target)
            self.assertIsNotNone(first)
            bytes_before = (target / tls_cert.PEM_NAME).read_bytes()
            self.assertEqual(tls_cert.ensure_cert(target), first)
            self.assertEqual((target / tls_cert.PEM_NAME).read_bytes(), bytes_before)

    def test_san_carries_the_lan_ip(self) -> None:
        sans = tls_cert.subject_alt_names("203.0.113.9")
        self.assertIn("IP:203.0.113.9", sans)
        self.assertIn("DNS:www.desktop.dev", sans)
        self.assertIn("IP:127.0.0.1", sans)


@unittest.skipUnless(HAS_OPENSSL, "这台机器没有 openssl")
class TestLocalCa(unittest.TestCase):
    """2026-12-05 改成「本地 CA + 叶证书」：设备只装那一条根，之后换 IP 只重签叶。

    这两条是这个形态存在的理由，所以必须机验而不是只看文件在不在：
    ① 叶证书真能被根验过（否则设备上装了根仍然报「不受信任」）；
    ② 重签叶证书时根的字节一个字没变（变了就等于要用户在设备上重装一次）。
    """

    def test_leaf_verifies_against_the_local_ca(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            cert, key = tls_cert.ensure_cert(target, ip="192.168.4.24")  # type: ignore[misc]
            ca, _ = tls_cert.ca_paths(target)
            self.assertTrue(ca.is_file())
            proc = subprocess.run(
                ["openssl", "verify", "-CAfile", str(ca), str(cert)],
                capture_output=True)
            self.assertEqual(proc.returncode, 0,
                             proc.stdout.decode(errors="replace")
                             + proc.stderr.decode(errors="replace"))
            self.assertIn("IP:192.168.4.24", tls_cert._leaf_sans(cert) or [])

    def test_resign_for_new_ip_keeps_the_ca_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            tls_cert.ensure_cert(target, ip="10.0.0.5")
            ca, ca_key = tls_cert.ca_paths(target)
            ca_before = ca.read_bytes()
            leaf_before = (target / tls_cert.PEM_NAME).read_bytes()
            # 换了地址 → 叶证书必须重签（SAN 不含新地址的话，掌机连上就是域名不匹配）
            tls_cert.ensure_cert(target, ip="10.0.0.9")
            self.assertNotEqual((target / tls_cert.PEM_NAME).read_bytes(), leaf_before)
            self.assertEqual(ca.read_bytes(), ca_before)
            self.assertTrue(ca_key.is_file())
            sans = tls_cert._leaf_sans(target / tls_cert.PEM_NAME) or []
            self.assertIn("IP:10.0.0.9", sans)
            # 老地址不是抹掉而是留着（union 语义）：DHCP 常在两三台地址之间来回跳，
            # 一张带几个 IP 的叶证书没有代价，抹掉却让旧地址那台设备立刻报域名不匹配。
            self.assertIn("IP:10.0.0.5", sans)
            self.assertEqual(tls_cert.extra_ips(target), ["10.0.0.5", "10.0.0.9"])

    def test_legacy_self_signed_leaf_gets_chained(self) -> None:
        """老机器上留着一张纯自签叶证书（2026-12-05 之前那一路签的），根是缺席的。

        那种证书哪怕 SAN 完全对得上也不能复用：设备装了新根仍然认它不了，用户会
        看到「证书不受信任」却查不出为什么。所以「有叶无根」必须补根并重签叶。
        """
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            tls_cert.ensure_cert(target, ip="10.0.0.5")
            ca, _ = tls_cert.ca_paths(target)
            leaf = target / tls_cert.PEM_NAME
            # 模拟老状态：留着叶与私钥，把根删掉
            ca.unlink()
            ca.with_name(tls_cert.CA_PEM_NAME[:-4] + ".srl").unlink(missing_ok=True)
            before = leaf.read_bytes()
            self.assertTrue(tls_cert.ensure_cert(target, ip="10.0.0.5"))
            self.assertTrue(ca.is_file(), "根缺席时要把根补回来")
            self.assertNotEqual(leaf.read_bytes(), before, "老自签叶证书要被重新链到根上")
            proc = subprocess.run(["openssl", "verify", "-CAfile", str(ca), str(leaf)],
                                  capture_output=True)
            self.assertEqual(proc.returncode, 0)

    def test_same_ip_reuses_leaf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            tls_cert.ensure_cert(target, ip="10.0.0.5")
            leaf = (target / tls_cert.PEM_NAME).read_bytes()
            self.assertEqual(tls_cert.ensure_cert(target, ip="10.0.0.5"),
                             (target / tls_cert.PEM_NAME, target / tls_cert.KEY_NAME))
            self.assertEqual((target / tls_cert.PEM_NAME).read_bytes(), leaf)

    @unittest.skipIf(sys.platform.startswith("win"),
                     "Windows 上 chmod 是空操作（私钥权限由 NTFS ACL 管），这一条只能在 POSIX 侧量")
    def test_private_keys_are_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            tls_cert.ensure_cert(target, ip="10.0.0.5")
            ca, _ = tls_cert.ca_paths(target)
            for path in (ca.with_name(tls_cert.CA_KEY_NAME), target / tls_cert.KEY_NAME):
                mode = path.stat().st_mode & 0o777
                self.assertEqual(mode, 0o600, f"{path.name} 权限 {oct(mode)}，私钥不该给别人读")


    def test_explicit_ip_survives_a_later_sign_without_it(self) -> None:
        """启动路径调的是 ``ensure_cert()``（不带 ip），它必须还记得手给的地址。

        这台机器的服务跑在 WSL2 里：``lan_addresses()`` 在 WSL 内量到的是 172.24.x.x
        那张虚拟网卡，而掌机连的是 Windows 的局域网地址。如果那份地址只活在命令行的一次
        调用里，下一次开机自动重签就把它抹掉，用户看到的是「昨天还信任、今天域名不匹配」。
        """
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tls"
            tls_cert.ensure_cert(target, ip="192.168.3.77")
            self.assertEqual(tls_cert.extra_ips(target), ["192.168.3.77"])
            # 模拟「重启后按 WSL 视角自动重签」：不带 ip，且强制重签
            (target / tls_cert.PEM_NAME).unlink()
            (target / tls_cert.KEY_NAME).unlink()
            tls_cert.ensure_cert(target)
            sans = tls_cert._leaf_sans(target / tls_cert.PEM_NAME) or []
            self.assertIn("IP:192.168.3.77", sans)


class TestEnsureCertDegradation(unittest.TestCase):
    def test_missing_openssl_returns_none_not_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tls_cert.shutil, "which", return_value=None):
            self.assertIsNone(tls_cert.ensure_cert(Path(tmp) / "tls"))

    def test_unwritable_dir_returns_none(self) -> None:
        with mock.patch.object(tls_cert, "_writable", return_value=False), \
                mock.patch.object(tls_cert.shutil, "which",
                                  return_value="/usr/bin/openssl"):
            self.assertIsNone(tls_cert.ensure_cert(Path("/nonexistent-root/tls")))


class TestBuildContext(unittest.TestCase):
    """钉 ``api.listeners`` 命名空间里的名字：那两个函数是 ``from ... import``
    进来的，钉 ``backends.tls_cert`` 上的同名属性对监听器不可见（第一版就栽在
    这里——测试绿了，测的却是开发机上那对真证书）。"""

    def test_disabled_skips_everything(self) -> None:
        config = default_config()
        config.tls.enabled = False
        with mock.patch.object(listeners, "ensure_cert") as ensure:
            self.assertIsNone(build_ssl_context(config))
            ensure.assert_not_called()

    @unittest.skipUnless(HAS_OPENSSL, "这台机器没有 openssl")
    def test_enabled_generates_and_loads(self) -> None:
        config = default_config()
        config.tls.enabled = True
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(listeners, "cert_dir",
                                   return_value=Path(tmp) / "tls"):
                context = build_ssl_context(config)
            self.assertIsInstance(context, ssl.SSLContext)
            self.assertTrue((Path(tmp) / "tls" / tls_cert.PEM_NAME).is_file())

    def test_enabled_but_unsignable_degrades(self) -> None:
        """证书目录空着且签不出来＝如实不开，而不是拿别处的证书顶上。

        两样都得钉：不钉 ``cert_dir`` 的话开发机 ``~/.local/state/edesk/tls``
        里那对真证书会让 ``is_file()`` 直接命中，压根走不到降级分支。
        """
        config = default_config()
        config.tls.enabled = True
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(listeners, "cert_dir",
                                  return_value=Path(tmp) / "tls"), \
                mock.patch.object(listeners, "ensure_cert", return_value=None):
            self.assertIsNone(build_ssl_context(config))


if __name__ == "__main__":
    unittest.main()
