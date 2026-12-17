"""Gestion OpenVPN optimisee pour la rotation d'IP.

- Lance/arrete OpenVPN avec un fichier .ovpn
- Verifie l'IP publique avant et apres connexion
- Detecte la montee du tunnel via le changement d'IP
- Cooldown entre rotations pour eviter de spammer les relais
- Nettoyage propre a l'arret
"""

import logging
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.request import urlopen
from urllib.error import URLError, HTTPError

logger = logging.getLogger("vpnswitcher.openvpn_mgr")

PUBLIC_IP_URLS = [
    "https://api.ipify.org?format=text",
    "https://ifconfig.me/ip",
]


@dataclass
class VpnConnection:
    server_name: str
    config_path: str
    ip_before: Optional[str]
    ip_after: Optional[str] = None
    process: Optional[subprocess.Popen] = None
    connected: bool = False
    connected_at: Optional[float] = None
    log_thread: Optional[threading.Thread] = None
    stop_logs: threading.Event = field(default_factory=threading.Event)


class OpenVPNManager:
    def __init__(
        self,
        openvpn_path: str = "openvpn",
        config_dir: str = "vpn_configs",
        connection_timeout: int = 45,
        ip_check_timeout: int = 8,
    ):
        self.openvpn_path = openvpn_path
        self.config_dir = config_dir
        self.connection_timeout = connection_timeout
        self.ip_check_timeout = ip_check_timeout
        self._current: Optional[VpnConnection] = None

    @property
    def is_available(self) -> bool:
        return bool(
            __import__("shutil").which(self.openvpn_path)
            or os.path.exists(self.openvpn_path)
        )

    @property
    def current(self) -> Optional[VpnConnection]:
        return self._current

    def get_public_ip(self, timeout: int = 8) -> Optional[str]:
        last_err = ""
        for url in PUBLIC_IP_URLS:
            try:
                with urlopen(url, timeout=timeout) as resp:
                    ip = resp.read().decode("utf-8", errors="replace").strip()
                if ip and self._looks_like_ip(ip):
                    return ip
            except (URLError, HTTPError, OSError) as exc:
                last_err = str(exc)
                continue
        logger.debug("IP publique introuvable: %s", last_err)
        return None

    @staticmethod
    def _looks_like_ip(value: str) -> bool:
        parts = value.split(".")
        if len(parts) == 4:
            return all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)
        return ":" in value

    def _drain_logs(self, proc: subprocess.Popen, stop: threading.Event) -> None:
        """Lit les logs OpenVPN en arrière-plan pour éviter le blocage du pipe."""
        try:
            for line in iter(proc.stdout.readline, b""):
                if stop.is_set():
                    break
                if line:
                    logger.debug("[openvpn] %s", line.decode("utf-8", errors="replace").strip())
        except OSError:
            pass

    def connect(
        self,
        server_name: str,
        config_path: str,
        timeout: Optional[int] = None,
    ) -> VpnConnection:
        """Lance OpenVPN et attend que l'IP publique change."""
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"Configuration introuvable: {config_path}")
        if not self.is_available:
            raise RuntimeError(
                "OpenVPN introuvable. Installez-le : sudo apt install openvpn"
            )

        self.disconnect()

        ip_before = self.get_public_ip(timeout=self.ip_check_timeout)
        logger.info("IP avant connexion VPN: %s", ip_before or "inconnue")

        cmd = [
            self.openvpn_path,
            "--config", config_path,
            "--daemon",
            "--log", os.path.join(self.config_dir, "openvpn.log"),
            "--verb", "3",
            "--auth-nocache",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            cmd = [c for c in cmd if c != "--daemon"]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )

        conn = VpnConnection(
            server_name=server_name,
            config_path=config_path,
            ip_before=ip_before,
            process=proc,
        )
        conn.log_thread = threading.Thread(
            target=self._drain_logs, args=(proc, conn.stop_logs), daemon=True
        )
        conn.log_thread.start()

        deadline = time.time() + (timeout or self.connection_timeout)
        ip_after = None
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"OpenVPN arrete prematurement (code {proc.returncode})"
                )
            ip_after = self.get_public_ip(timeout=self.ip_check_timeout)
            if ip_after and ip_after != ip_before:
                break
            time.sleep(3)

        conn.ip_after = ip_after
        conn.connected = ip_after is not None and ip_after != ip_before
        conn.connected_at = time.time() if conn.connected else None
        self._current = conn

        if conn.connected:
            logger.info(
                "VPN connecte: %s -> IP %s (etait %s)",
                server_name, ip_after, ip_before,
            )
        else:
            logger.warning(
                "VPN lance mais IP publique inchangee/non confirmee (avant: %s, apres: %s)",
                ip_before, ip_after,
            )
        return conn

    def disconnect(self) -> None:
        """Arrete la connexion OpenVPN en cours proprement."""
        if not self._current:
            return
        conn = self._current
        logger.info("Arret VPN %s", conn.server_name)
        conn.stop_logs.set()
        if conn.process:
            try:
                conn.process.send_signal(signal.SIGTERM)
                conn.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                try:
                    conn.process.kill()
                except OSError:
                    pass
            except OSError:
                pass
        self._current = None

    def rotate(
        self,
        server_name: str,
        config_path: str,
        timeout: Optional[int] = None,
    ) -> VpnConnection:
        """Change de serveur : deconnecte, attend, puis reconnecte."""
        logger.info("Rotation VPN vers %s", server_name)
        self.disconnect()
        time.sleep(2)
        return self.connect(server_name, config_path, timeout=timeout)
