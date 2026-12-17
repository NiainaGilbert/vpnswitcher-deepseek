"""Surveillance des tokens DeepSeek gratuits utilises par OpenCode.

Détection passive des logs OpenCode pour repérer :
1. L'épuisement général des tokens (402, quota, exhausted, etc.)
2. Le quota quotidien gratuit réinitialisable (message "free messages for today / replenished at")

Stratégie : ne pas consommer de tokens en faisant des appels API.
"""

import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

logger = logging.getLogger("vpnswitcher.deepseek_monitor")

# ===== Patterns de détection =====

# Patterns indiquant un épuisement général des tokens (ne dépend pas de l'heure)
EXHAUSTED_PATTERNS = [
    "402",
    "insufficient",
    "balance",
    "quota",
    "exceeded",
    "exhausted",
    "tokens",
    "rate limit",
    "ratelimit",
    "too many requests",
    "429",
    "unauthorized",
    "401",
    "invalid api key",
    "credits",
    "daily limit",
]

# Pattern spécifique au quota quotidien gratuit de OpenCode DeepSeek
# Format typique : "You have used your free message quota for today. They will be replenished at HH:MM"
DAILY_QUOTA_PATTERN = re.compile(
    r"free.?message.?quota.?for.?today[^\d]*(\d{1,2}):(\d{2})",
    re.IGNORECASE,
)
DAILY_QUOTA_PATTERN_ALT = re.compile(
    r"replenish[^\d]*(\d{1,2}):(\d{2})",
    re.IGNORECASE,
)
DAILY_QUOTA_KEYWORD_PATTERNS = [
    "free message quota",
    "free messages",
    "daily quota",
    "quotas reset",
    "will be replenished",
    "message limit",
]


# ===== Statuts =====
STATUS_OK = "ok"
STATUS_EXHAUSTED = "exhausted"
STATUS_DAILY_QUOTA = "daily_quota"  # Nouveau : quota quotidien, réinitialisable
STATUS_ERROR = "error"
STATUS_UNKNOWN = "unknown"


@dataclass
class DeepSeekStatus:
    status: str
    message: str
    source: str  # "logs", "api", "hybrid"
    detail: str = ""  # Pour le temps restant, etc.
    # Nouveaux champs pour l'affichage
    minutes_until_reset: Optional[int] = None  # Minutes jusqu'au reset du quota quotidien
    reset_time_str: str = ""  # Heure de reset formatée


# ===== Scanneur de logs OpenCode =====


class OpenCodeLogScanner:
    """Scanne les fichiers de logs d'OpenCode pour détecter les erreurs DeepSeek."""

    def __init__(self, log_dirs: List[str], max_lines: int = 300):
        self.log_dirs = [d for d in log_dirs if d]
        self.max_lines = max_lines

    def _find_log_files(self) -> List:
        """Trouve les fichiers de log OpenCode."""
        from pathlib import Path
        files: List = []
        for d in self.log_dirs:
            p = Path(d)
            if not p.exists():
                continue
            # Chercher récursivement les fichiers .log ou .txt
            if p.is_file():
                files.append(p)
            else:
                for f in p.rglob("*"):
                    if f.is_file() and f.suffix.lower() in (".log", ".txt", ""):
                        files.append(f)
        # Trier par date de modification desc (les plus récents d'abord)
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return files

    def _read_tail(self, path: Path) -> str:
        """Lit les dernières lignes d'un fichier sans charger tout en mémoire."""
        try:
            size = path.stat().st_size
            if size == 0:
                return ""
            read_size = min(size, 128 * 1024)
            with open(path, "rb") as f:
                f.seek(max(0, size - read_size))
                raw = f.read()
            text = raw.decode("utf-8", errors="replace")
            lines = text.splitlines()[-self.max_lines:]
            return "\n".join(lines)
        except OSError:
            return ""

    def scan(self) -> Optional[DeepSeekStatus]:
        """
        Scanne les logs et retourne un DeepSeekStatus si problème détecté,
        sinon None.
        """
        for path in self._find_log_files():
            text = self._read_tail(path)
            if not text:
                continue

            lower = text.lower()

            # 1. D'abord checker le quota quotidien gratuit (le message spécifique)
            for pattern in [DAILY_QUOTA_PATTERN, DAILY_QUOTA_PATTERN_ALT]:
                m = pattern.search(text)
                if m:
                    hour, minute = int(m.group(1)), int(m.group(2))
                    # Calculer minutes jusqu'au prochain reset à cette heure
                    now = time.time()
                    # Trouver la prochaine occurrence de cette heure
                    target_minutes = hour * 60 + minute
                    current_minutes = now // 60 % 1440  # minutes écoulées aujourd'hui
                    if target_minutes > current_minutes:
                        minutes_until = target_minutes - current_minutes
                    else:
                        # Passage minuit, ça sera pour demain
                        minutes_until = (24 * 60 - current_minutes) + target_minutes

                    reset_time = f"{hour:02d}:{minute:02d}"
                    logger.info(
                        "Quota quotidien détecté dans %s : reset à %s dans %d min",
                        path.name, reset_time, minutes_until,
                    )
                    return DeepSeekStatus(
                        status=STATUS_DAILY_QUOTA,
                        message=f"Quota quotidien épuisé, réinitialisation à {reset_time}",
                        source="logs",
                        detail=f"{minutes_until} min avant reset",
                        minutes_until_reset=minutes_until,
                        reset_time_str=reset_time,
                    )

            # 2. Vérifier les autres patterns de quota quotidien
            for kw in DAILY_QUOTA_KEYWORD_PATTERNS:
                if kw in lower:
                    logger.info("Pattern quota quotidien détecté (mot-clé) dans %s", path.name)
                    return DeepSeekStatus(
                        status=STATUS_DAILY_QUOTA,
                        message="Quota quotidien détecté dans les logs",
                        source="logs",
                        detail="Vérification manuelle recommandée",
                    )

            # 3. Vérifier l'épuisement général
            for pattern in EXHAUSTED_PATTERNS:
                if pattern in lower and "deepseek" in lower:
                    # Extraire un peu de contexte
                    for line in text.splitlines():
                        if pattern in line.lower() and "deepseek" in line.lower():
                            logger.warning(
                                "Épuisement des tokens détecté dans %s : %s", path.name, line.strip()
                            )
                            return DeepSeekStatus(
                                status=STATUS_EXHAUSTED,
                                message=f"Tokens épuisés : {line.strip()[:100]}",
                                source="logs",
                                detail="Impossible de recharger avant le prochain quota",
                            )
                    # Fallback si on trouve le pattern ailleurs dans le fichier
                    return DeepSeekStatus(
                        status=STATUS_EXHAUSTED,
                        message="Épuisement des tokens détecté dans les logs",
                        source="logs",
                        detail="Vérifier les logs OpenCode pour plus de détails",
                    )

        return None


# ===== Vérification API légère (optionnelle, espacée) =====


DEEPSEEK_MODELS_URL = "https://api.deepseek.com/v1/models"


def check_api_light(timeout: int = 10) -> Tuple[str, str]:
    """Verification active legere (sans generation de tokens).
    Note : cette fonction consomme un petit montant de tokens, à utiliser
    avec modération.
    """
    try:
        req = Request(
            DEEPSEEK_MODELS_URL,
            headers={
                "User-Agent": "OpenCodeVPNSwitcher/1.0",
                # Pas de Bearer token par défaut pour ne pas consommer les quotas utilisateur
            },
        )
        # Si pas de clé, on essaie sans auth (peut renvoyer 401, c'est normal)
        try:
            with urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return STATUS_OK, "API DeepSeek accessible"
                return STATUS_OK, f"API repond (HTTP {resp.status})"
        except HTTPError as exc:
            if exc.code in (401, 402, 429):
                return STATUS_EXHAUSTED, f"HTTP {exc.code} - tokens limite"
            return STATUS_OK, f"HTTP {exc.code}"
        except Exception as exc:
            return STATUS_ERROR, str(exc)[:200]
    except Exception as exc:
        return STATUS_ERROR, str(exc)[:200]


# ===== Orchestrateur =====


class DeepSeekMonitor:
    """Orchestre la detection des tokens epuises (passive logs + optionnel API)."""

    def __init__(
        self,
        log_dirs: List[str],
        api_key: Optional[str] = None,
        use_api_check: bool = False,
        api_check_interval: int = 300,  # ne pas checker l'API trop souvent
    ):
        self.scanner = OpenCodeLogScanner(log_dirs)
        self.api_key = api_key
        self.use_api_check = use_api_check
        self.api_check_interval = api_check_interval
        self._last_api_check: float = 0.0
        self._last_status: DeepSeekStatus = DeepSeekStatus(
            STATUS_UNKNOWN, "Non verifie", "init"
        )

    def check(self, force_api: bool = False) -> DeepSeekStatus:
        """Verifie si les tokens DeepSeek d'OpenCode sont epuises.

        Priorite :
        1. Logs OpenCode (detection passive, ne consomme rien)
        2. API legere (optionnel, espace dans le temps)
        """
        # 1. Detection passive via logs (le plus important)
        status = self.scanner.scan()
        if status is not None:
            # Mettre à jour le statut global
            self._last_status = status
            logger.info("DeepSeek detecte (logs): %s - %s", status.status, status.message)
            return status

        # 2. Detection active optionnelle (espacée dans le temps)
        now = time.time()
        if self.use_api_check and self.api_key and (
            force_api or now - self._last_api_check >= self.api_check_interval
        ):
            api_status, api_msg = check_api_light()
            self._last_api_check = now
            # Construire un status combiné
            if api_status == STATUS_EXHAUSTED:
                self._last_status = DeepSeekStatus(
                    STATUS_EXHAUSTED, api_msg, "api"
                )
                logger.info("Verification API DeepSeek: %s - %s", api_status, api_msg)
                return self._last_status
            # Si API OK mais qu'on avait des logs avant, on garde le dernier
            self._last_status = DeepSeekStatus(
                STATUS_OK, "Aucune erreur detectee", "api"
            )
            logger.info("Verification API DeepSeek: OK")
            return self._last_status

        # Aucun signe d'epuisement
        self._last_status = DeepSeekStatus(
            STATUS_OK,
            "Aucune erreur DeepSeek detectee",
            self._last_status.source or "monitor",
        )
        return self._last_status

    @property
    def last_status(self) -> DeepSeekStatus:
        return self._last_status
