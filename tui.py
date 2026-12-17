"""Interface ncurses optimisee pour le switcher VPN OpenCode/DeepSeek.

- Redraw minimal (pas de flicker)
- Gestion du redimensionnement de terminal (KEY_RESIZE)
- Affichage en temps real : etat VPN, IP, statut DeepSeek, liste serveurs, logs
"""

import curses
import logging
import threading
import time
from collections import deque
from typing import List, Optional

from config import Config
from deepseek_monitor import DeepSeekMonitor, STATUS_EXHAUSTED, STATUS_OK, STATUS_ERROR, STATUS_DAILY_QUOTA, STATUS_UNKNOWN
from vpngate import VpnGateClient, VpnServer
from openvpn_mgr import OpenVPNManager

logger = logging.getLogger("vpnswitcher.tui")

LOG_MAX = 300


class LogBuffer:
    def __init__(self, max_lines: int = LOG_MAX):
        self.lines: deque = deque(maxlen=max_lines)

    def add(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.lines.append(f"[{ts}] {message}")
        logger.info(message)

    def get(self) -> List[str]:
        return list(self.lines)


class TUI:
    def __init__(self, stdscr, config: Config):
        self.stdscr = stdscr
        self.config = config
        self.logs = LogBuffer()
        self.vpn = OpenVPNManager(config.openvpn_path, config.vpn_config_dir)
        self.gate = VpnGateClient(cache_ttl=config.vpn_gate_cache_ttl)
        self.monitor = DeepSeekMonitor(
            log_dirs=config.opencode_log_dirs,
            api_key=None,  # pas de cle API necessaire pour OpenCode gratuit
            use_api_check=False,
        )
        self.servers: List[VpnServer] = []
        self.selected_idx = 0
        self.scroll_offset = 0
        self.running = True
        self.status_message = "Initialisation..."
        self.msg_timeout = 0.0
        self.deepseek_status = STATUS_UNKNOWN
        self.deepseek_msg = "Non verifie"
        self.current_ip = "Inconnu"
        self.vpn_state = "DECONNECTE"
        self._needs_full_redraw = True
        self._last_draw = 0.0
        self._draw_interval = 0.1  # max 10 redraws/sec
        # Attributs pour le statut daily quota
        self._last_daily_detail = ""
        self._last_reset_time = ""
        self._last_mins_until_reset = None

        # Couleurs
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_GREEN, -1)    # OK / connecte
        curses.init_pair(2, curses.COLOR_RED, -1)      # ERREUR / epuise
        curses.init_pair(3, curses.COLOR_YELLOW, -1)   # ATTENTION
        curses.init_pair(4, curses.COLOR_CYAN, -1)     # INFO
        curses.init_pair(5, curses.COLOR_MAGENTA, -1)  # Selection

        self.stdscr.nodelay(True)
        curses.curs_set(0)
        self.stdscr.keypad(True)
        curses.mousemask(0)

    # ------------------------------------------------------------------ #
    # Logs / statut
    # ------------------------------------------------------------------ #
    def log(self, message: str) -> None:
        self.logs.add(message)
        self.status_message = message
        self.msg_timeout = time.time() + 5
        self._needs_full_redraw = True

    def set_status(self, message: str, timeout: float = 5.0) -> None:
        self.status_message = message
        self.msg_timeout = time.time() + timeout
        self._needs_full_redraw = True

    # ------------------------------------------------------------------ #
    # Donnees
    # ------------------------------------------------------------------ #
    def refresh_servers(self, force: bool = False) -> None:
        self.log("Recuperation liste VPN Gate...")
        try:
            self.servers = self.gate.get_servers(
                countries=self.config.preferred_countries or None,
                force_refresh=force,
            )
            if self.selected_idx >= len(self.servers):
                self.selected_idx = max(0, len(self.servers) - 1)
            self.log(f"{len(self.servers)} serveurs disponibles")
        except Exception as exc:  # pylint: disable=broad-except
            self.log(f"Erreur VPN Gate: {exc}")

    def check_deepseek(self, force_api: bool = False) -> None:
        self.log("Verification tokens DeepSeek (OpenCode)...")
        status = self.monitor.check(force_api=force_api)
        self.deepseek_status = status.status
        self.deepseek_msg = status.message
        
        # Stocker les infos daily quota pour l'affichage
        if status.status == STATUS_DAILY_QUOTA:
            self._last_daily_detail = status.detail or ""
            self._last_reset_time = status.reset_time_str or ""
            self._last_mins_until_reset = status.minutes_until_reset
        else:
            self._last_daily_detail = ""
            self._last_reset_time = ""
            self._last_mins_until_reset = None
        
        self.log(f"DeepSeek: {status.status} - {status.message} [{status.source}]")
        self._needs_full_redraw = True

    def refresh_ip(self) -> Optional[str]:
        ip = self.vpn.get_public_ip()
        if ip:
            self.current_ip = ip
        return ip

    # ------------------------------------------------------------------ #
    # Actions VPN
    # ------------------------------------------------------------------ #
    def connect_selected(self) -> None:
        if not self.servers:
            self.set_status("Aucun serveur disponible", 3)
            return
        server = self.servers[self.selected_idx]
        try:
            config_path = self.gate.save_config(server, self.config.vpn_config_dir)
            self.log(f"Connexion a {server.display_name}...")
            self.vpn.connect(server.display_name, config_path, timeout=45)
            ip = self.vpn.current.ip_after if self.vpn.current else None
            if ip:
                self.current_ip = ip
                self.vpn_state = "CONNECTE"
                self.log(f"VPN connecte. IP: {ip}")
            else:
                self.log("VPN lance mais IP non confirmee")
        except Exception as exc:  # pylint: disable=broad-except
            self.log(f"Erreur connexion VPN: {exc}")
            self.gate.mark_ip_failed(server.ip)

    def disconnect_vpn(self) -> None:
        self.vpn.disconnect()
        self.vpn_state = "DECONNECTE"
        self.current_ip = "Inconnu"
        self.log("VPN deconnecte")

    def auto_cycle(self) -> None:
        """Passe au serveur suivant si les tokens sont epuises."""
        if self.deepseek_status != STATUS_EXHAUSTED:
            return
        if not self.servers:
            return
        # Trouver le prochain serveur disponible (pas en cooldown)
        start = self.selected_idx
        for offset in range(1, len(self.servers) + 1):
            idx = (start + offset) % len(self.servers)
            srv = self.servers[idx]
            if srv.available:
                self.selected_idx = idx
                break
        else:
            self.log("Tous les serveurs sont en cooldown, attente...")
            return

        self.log(f"Tokens epuises -> rotation vers {self.servers[self.selected_idx].display_name}")
        self.vpn.disconnect()
        time.sleep(2)
        self.connect_selected()

    # ------------------------------------------------------------------ #
    # Dessin
    # ------------------------------------------------------------------ #
    def _color_for_status(self, status: str) -> int:
        if status == STATUS_OK:
            return curses.color_pair(1)
        if status == STATUS_EXHAUSTED:
            return curses.color_pair(2)
        if status == STATUS_DAILY_QUOTA:
            return curses.color_pair(3)  # Yellow pour quota quotidien
        if status == STATUS_ERROR:
            return curses.color_pair(2)
        return curses.color_pair(3)

    def _draw_header(self, width: int) -> None:
        self.stdscr.addstr(0, 0, " " * width, curses.A_REVERSE)
        title = " VPN Switcher OpenCode / DeepSeek / VPN Gate "
        self.stdscr.addstr(
            0, max(0, (width - len(title)) // 2),
            title, curses.A_REVERSE | curses.A_BOLD,
        )

        y = 1
        vpn_color = curses.color_pair(1) if self.vpn_state == "CONNECTE" else curses.color_pair(2)
        self.stdscr.addstr(y, 2, f"VPN: {self.vpn_state}", vpn_color | curses.A_BOLD)
        self.stdscr.addstr(y, 22, f"IP: {self.current_ip}", curses.color_pair(4))

        ds_color = self._color_for_status(self.deepseek_status)
        self.stdscr.addstr(
            y + 1, 2, f"DeepSeek: {self.deepseek_status.upper()}", ds_color | curses.A_BOLD
        )
        # Affichage du message et du temps restant selon le type de statut
        msg = self.deepseek_msg
        if self.deepseek_status == STATUS_DAILY_QUOTA and self.deepseek_status:
            # Extraire le temps restant du detail si disponible
            detail = getattr(self, '_last_daily_detail', '') or ''
            reset_time = getattr(self, '_last_reset_time', '') or ''
            if minutes := getattr(self, '_last_mins_until_reset', None):
                msg += f" (reset dans {minutes} min)"
            elif reset_time:
                msg += f" (reset à {reset_time})"
        self.stdscr.addstr(y + 1, 24, msg[: width - 28], curses.color_pair(4))

        serveurs_txt = "Chargement..." if not getattr(self, '_servers_loaded', False) else f"{len(self.servers)}"
        self.stdscr.addstr(
            y + 2, 2,
            f"Auto: {'ON' if self.config.auto_switch else 'OFF'} | "
            f"Intervalle: {self.config.check_interval}s | "
            f"Serveurs: {serveurs_txt}",
            curses.color_pair(4),
        )
        self.stdscr.hline(y + 3, 0, curses.ACS_HLINE, width)

    def _draw_server_list(self, y_start: int, height: int, width: int) -> None:
        self.stdscr.addstr(
            y_start, 2,
            "Serveurs VPN Gate (fleches/Enter=connecter):",
            curses.A_BOLD | curses.color_pair(4),
        )
        list_height = height - y_start - 2
        visible = self.servers[self.scroll_offset : self.scroll_offset + list_height]

        for i, server in enumerate(visible):
            idx = self.scroll_offset + i
            cooldown_tag = " [COOLDOWN]" if not server.available else ""
            line = (
                f"{idx+1}. {server.country_short:>2} | {server.score:>5} | "
                f"{server.speed_mbps:>6.1f} Mbps | {server.hostname[:34]}{cooldown_tag}"
            )
            if idx == self.selected_idx:
                attr = curses.color_pair(5) | curses.A_REVERSE
            elif not server.available:
                attr = curses.color_pair(2)
            else:
                attr = curses.color_pair(1) if server.score > 500 else curses.A_NORMAL
            try:
                self.stdscr.addstr(y_start + 1 + i, 2, line[: width - 4], attr)
            except curses.error:
                pass

    def _draw_logs(self, y_start: int, height: int, width: int) -> None:
        self.stdscr.addstr(y_start, 2, "Logs:", curses.A_BOLD | curses.color_pair(4))
        log_lines = self.logs.get()
        visible = log_lines[-(height - y_start - 1):]
        for i, line in enumerate(visible):
            try:
                self.stdscr.addstr(y_start + 1 + i, 2, line[: width - 4], curses.A_NORMAL)
            except curses.error:
                pass

    def _draw_footer(self, height: int, width: int) -> None:
        self.stdscr.hline(height - 2, 0, curses.ACS_HLINE, width)
        help_text = (
            "[q] Quitter  [r] Rafraichir  [c] Connecter  [d] Deconnecter  "
            "[a] Auto  [t] Test DeepSeek  [i] IP  [f] Filtrer pays"
        )
        self.stdscr.addstr(height - 1, 2, help_text[: width - 4], curses.color_pair(4))
        if self.status_message and time.time() < self.msg_timeout:
            self.stdscr.addstr(
                height - 3, 2, self.status_message[: width - 4],
                curses.color_pair(3) | curses.A_BOLD,
            )

    def draw(self, force: bool = False) -> None:
        now = time.time()
        if not force and not self._needs_full_redraw and now - self._last_draw < self._draw_interval:
            return
        self._last_draw = now
        self._needs_full_redraw = False

        self.stdscr.erase()
        height, width = self.stdscr.getmaxyx()
        if height < 15 or width < 60:
            self.stdscr.addstr(0, 0, "Terminal trop petit (min 60x15)")
            self.stdscr.refresh()
            return

        self._draw_header(width)
        list_y = 6
        self._draw_server_list(list_y, height, width)
        log_y = list_y + 2 + min(len(self.servers), height - list_y - 2) + 1
        self._draw_logs(log_y, height, width)
        self._draw_footer(height, width)
        self.stdscr.noutrefresh()
        curses.doupdate()

    # ------------------------------------------------------------------ #
    # Boucle principale
    # ------------------------------------------------------------------ #
    def _load_servers_async(self) -> None:
        """Charge la liste des serveurs dans un thread pour ne pas bloquer l'IHM."""
        try:
            self.refresh_servers()
        except Exception as exc:  # pylint: disable=broad-except
            self.log(f"Erreur chargement serveurs: {exc}")
        self._servers_loaded = True

    def run(self) -> None:
        self._servers_loaded = False
        self.check_deepseek()
        self.refresh_ip()

        # Lancer le chargement des serveurs en arriere-plan
        loader_thread = threading.Thread(target=self._load_servers_async, daemon=True)
        loader_thread.start()

        while self.running:
            now = time.time()
            self.draw()

            # Verification periodique des tokens
            if now - getattr(self, "_last_check", 0) >= self.config.check_interval:
                self.check_deepseek()
                if self.config.auto_switch and self.deepseek_status == STATUS_EXHAUSTED:
                    self.log("Tokens epuises -> changement d'IP...")
                    self.auto_cycle()
                self._last_check = now
                self.refresh_ip()

            try:
                key = self.stdscr.getch()
            except curses.error:
                key = -1

            if key == -1:
                time.sleep(0.05)
                continue

            if key in (ord("q"), ord("Q"), 3):  # q ou Ctrl+C
                self.running = False
            elif key in (ord("r"), ord("R")):
                self.refresh_servers(force=True)
            elif key in (ord("c"), ord("C"), curses.KEY_ENTER, 10, 13):
                self.connect_selected()
            elif key in (ord("d"), ord("D")):
                self.disconnect_vpn()
            elif key in (ord("a"), ord("A")):
                self.config.auto_switch = not self.config.auto_switch
                self.log(f"Auto-switch {'active' if self.config.auto_switch else 'desactive'}")
            elif key in (ord("t"), ord("T")):
                self.check_deepseek(force_api=True)
            elif key in (ord("i"), ord("I")):
                ip = self.refresh_ip()
                self.log(f"IP publique: {ip or 'indisponible'}")
            elif key in (ord("f"), ord("F")):
                self._prompt_countries()
            elif key == curses.KEY_RESIZE:
                self._needs_full_redraw = True
            elif key in (curses.KEY_UP, ord("k")):
                if self.selected_idx > 0:
                    self.selected_idx -= 1
                    if self.selected_idx < self.scroll_offset:
                        self.scroll_offset = self.selected_idx
            elif key in (curses.KEY_DOWN, ord("j")):
                if self.selected_idx < len(self.servers) - 1:
                    self.selected_idx += 1
                    max_visible = self.stdscr.getmaxyx()[0] - 10
                    if self.selected_idx >= self.scroll_offset + max_visible:
                        self.scroll_offset = self.selected_idx - max_visible + 1
            elif key in (curses.KEY_NPAGE,):
                h = self.stdscr.getmaxyx()[0]
                self.selected_idx = min(len(self.servers) - 1, self.selected_idx + h - 6)
            elif key in (curses.KEY_PPAGE,):
                self.selected_idx = max(0, self.selected_idx - (self.stdscr.getmaxyx()[0] - 6))

        self.vpn.disconnect()

    # ------------------------------------------------------------------ #
    # Sous-menus
    # ------------------------------------------------------------------ #
    def _prompt_countries(self) -> None:
        curses.echo()
        curses.curs_set(1)
        height, width = self.stdscr.getmaxyx()
        box = curses.newwin(5, width - 4, height // 2 - 2, 2)
        box.border()
        box.addstr(1, 2, "Codes pays preferes (ex: JP,SG,US) ou vide pour tous:")
        box.addstr(2, 2, ", ".join(self.config.preferred_countries))
        box.refresh()
        try:
            box.addstr(3, 2, "> ")
            box.refresh()
            s = self.stdscr.getstr(3, 4, 80).decode("utf-8", errors="replace")
        except (curses.error, OSError):
            s = ""
        finally:
            curses.noecho()
            curses.curs_set(0)

        if s.strip():
            self.config.preferred_countries = [c.strip().upper() for c in s.split(",") if c.strip()]
        else:
            self.config.preferred_countries = []
        self.refresh_servers(force=True)
        self.log(f"Filtres pays: {self.config.preferred_countries or 'tous'}")
