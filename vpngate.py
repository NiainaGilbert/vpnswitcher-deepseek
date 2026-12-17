"""Client API VPN Gate avec cache et selection intelligente de relais.

Optimisations :
- Cache TTL de la liste CSV (pas de re-téléchargement a chaque rotation)
- Filtrage par pays, score, vitesse, ping
- Marquage des serveurs en cooldown (apres un echec de connexion)
- Tri par score puis vitesse puis ping
"""

import base64
import csv
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

logger = logging.getLogger("vpnswitcher.vpngate")

VPNGATE_CSV_URL = "http://www.vpngate.net/api/iphone/"


@dataclass
class VpnServer:
    hostname: str
    ip: str
    score: int
    ping: int
    speed: int  # kbps
    country_long: str
    country_short: str
    num_vpn_sessions: int
    total_users: int
    total_traffic: int
    operating_system: str
    update_time: str
    operator: str
    message: str
    openvpn_config_b64: str

    openvpn_config: Optional[str] = None
    last_used: float = 0.0
    failed_count: int = 0
    cooldown_until: float = 0.0

    @property
    def display_name(self) -> str:
        return f"{self.country_short} | {self.hostname} | {self.ip}"

    @property
    def speed_mbps(self) -> float:
        return self.speed / 1000.0

    @property
    def available(self) -> bool:
        return time.time() > self.cooldown_until

    def decode_config(self) -> str:
        if self.openvpn_config is None:
            self.openvpn_config = base64.b64decode(
                self.openvpn_config_b64
            ).decode("utf-8", errors="replace")
        return self.openvpn_config

    def mark_failed(self, cooldown: int) -> None:
        self.failed_count += 1
        self.cooldown_until = time.time() + cooldown * (2 ** min(self.failed_count, 4))
        logger.warning(
            "Serveur %s marque en echec, cooldown %.0fs",
            self.display_name, self.cooldown_until - time.time(),
        )


class VpnGateClient:
    def __init__(
        self,
        csv_url: str = VPNGATE_CSV_URL,
        cache_ttl: int = 300,
        timeout: int = 15,
    ):
        self.csv_url = csv_url
        self.cache_ttl = cache_ttl
        self.timeout = timeout
        self._cache: Optional[List[VpnServer]] = None
        self._cache_time: float = 0.0
        self._failed_ips: Set[str] = set()

    def _fetch_raw(self) -> str:
        req = Request(self.csv_url, headers={"User-Agent": "OpenCodeVPNSwitcher/1.0"})
        with urlopen(req, timeout=self.timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def _parse(self, raw: str) -> List[VpnServer]:
        lines = [
            ln for ln in raw.splitlines()
            if ln.strip() and not ln.startswith("#")
        ]
        if not lines:
            return []

        reader = csv.reader(lines, delimiter=",")
        rows = list(reader)

        header_idx = 0
        for i, row in enumerate(rows):
            if row and row[0].startswith("*"):
                header_idx = i
                break

        servers: List[VpnServer] = []
        for row in rows[header_idx + 1:]:
            if len(row) < 15:
                continue
            try:
                servers.append(
                    VpnServer(
                        hostname=row[0].strip(),
                        ip=row[1].strip(),
                        score=int(row[2]) if row[2].isdigit() else 0,
                        ping=int(row[3]) if row[3].isdigit() else 0,
                        speed=int(row[4]) if row[4].isdigit() else 0,
                        country_long=row[5].strip(),
                        country_short=row[6].strip(),
                        num_vpn_sessions=int(row[7]) if row[7].isdigit() else 0,
                        total_users=int(row[8]) if row[8].isdigit() else 0,
                        total_traffic=int(row[9]) if row[9].isdigit() else 0,
                        operating_system=row[10].strip(),
                        update_time=row[11].strip(),
                        operator=row[12].strip(),
                        message=row[13].strip(),
                        openvpn_config_b64=row[14].strip(),
                    )
                )
            except (ValueError, IndexError):
                continue

        # Tri : score desc, puis vitesse desc, puis ping asc
        servers.sort(key=lambda s: (-s.score, -s.speed, s.ping))
        return servers

    def get_servers(
        self,
        countries: Optional[List[str]] = None,
        force_refresh: bool = False,
    ) -> List[VpnServer]:
        now = time.time()
        if (
            not force_refresh
            and self._cache is not None
            and now - self._cache_time < self.cache_ttl
        ):
            servers = self._cache
        else:
            try:
                raw = self._fetch_raw()
                servers = self._parse(raw)
                self._cache = servers
                self._cache_time = now
                logger.info("%d serveurs VPN Gate charges (cache %ds)",
                            len(servers), self.cache_ttl)
            except (URLError, HTTPError, OSError) as exc:
                logger.error("Erreur fetch VPN Gate: %s", exc)
                if self._cache is not None:
                    logger.info("Utilisation du cache en secours (%d serveurs)",
                                len(self._cache))
                    servers = self._cache
                else:
                    return []

        # Filtrer par pays
        result = servers
        if countries:
            upper = {c.upper() for c in countries}
            result = [s for s in result if s.country_short.upper() in upper]

        # Exclure les serveurs en cooldown ou deja marques fails recents
        result = [s for s in result if s.available and s.ip not in self._failed_ips]

        return result

    def save_config(self, server: VpnServer, directory: str) -> str:
        os.makedirs(directory, exist_ok=True)
        safe_name = "".join(
            c if c.isalnum() or c in "-._" else "_" for c in server.hostname
        )
        path = os.path.join(directory, f"{safe_name}.ovpn")
        with open(path, "w", encoding="utf-8") as f:
            f.write(server.decode_config())
        logger.info("Config .ovpn ecrite: %s", path)
        return path

    def mark_ip_failed(self, ip: str) -> None:
        self._failed_ips.add(ip)

    def clear_failed(self) -> None:
        self._failed_ips.clear()
