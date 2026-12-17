"""Configuration du switcher VPN pour les tokens DeepSeek gratuits d'OpenCode."""

import json
import os
from dataclasses import dataclass, field
from typing import List

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# API
VPNGATE_CSV_URL = "http://www.vpngate.net/api/iphone/"
PUBLIC_IP_URLS = [
    "https://api.ipify.org?format=text",
    "https://ifconfig.me/ip",
]

# Valeurs par defaut
DEFAULT_CHECK_INTERVAL = 60            # secondes entre deux verifications
DEFAULT_AUTO_SWITCH = True
DEFAULT_PREFERRED_COUNTRIES = ["JP", "SG", "KR", "US", "GB", "DE", "FR"]
DEFAULT_OPENVPN_PATH = "openvpn"
DEFAULT_VPN_CONFIG_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "vpn_configs"
)
DEFAULT_OPENCODE_LOG_DIRS = [
    os.path.expanduser("~/.local/share/opencode/logs"),
    os.path.expanduser("~/.opencode/logs"),
    os.path.expanduser("~/Library/Logs/OpenCode"),
]
VPN_GATE_CACHE_TTL = 300               # secondes (5 min)
SERVER_COOLDOWN = 120                  # secondes avant de re-tester un serveur epuise


@dataclass
class Config:
    check_interval: int = DEFAULT_CHECK_INTERVAL
    auto_switch: bool = DEFAULT_AUTO_SWITCH
    preferred_countries: List[str] = field(
        default_factory=lambda: list(DEFAULT_PREFERRED_COUNTRIES)
    )
    openvpn_path: str = DEFAULT_OPENVPN_PATH
    vpn_config_dir: str = DEFAULT_VPN_CONFIG_DIR
    opencode_log_dirs: List[str] = field(
        default_factory=lambda: list(DEFAULT_OPENCODE_LOG_DIRS)
    )
    vpn_gate_cache_ttl: int = VPN_GATE_CACHE_TTL
    server_cooldown: int = SERVER_COOLDOWN
    require_tls: bool = False

    def save(self, path: str = CONFIG_PATH) -> None:
        data = {
            "check_interval": self.check_interval,
            "auto_switch": self.auto_switch,
            "preferred_countries": self.preferred_countries,
            "openvpn_path": self.openvpn_path,
            "vpn_config_dir": self.vpn_config_dir,
            "opencode_log_dirs": self.opencode_log_dirs,
            "vpn_gate_cache_ttl": self.vpn_gate_cache_ttl,
            "server_cooldown": self.server_cooldown,
            "require_tls": self.require_tls,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    @classmethod
    def load(cls, path: str = CONFIG_PATH) -> "Config":
        if not os.path.exists(path):
            return cls()
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(**data)
