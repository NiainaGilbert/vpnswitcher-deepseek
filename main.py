#!/usr/bin/env python3
"""
Switcher VPN automatique pour les tokens DeepSeek gratuits d'OpenCode.

Surveille quand les tokens DeepSeek d'OpenCode sont epuises (via les logs
OpenCode ou une verification API legere) et bascule sur une autre IP via
un relais VPN Gate.

Usage:
    python3 main.py          # interface ncurses
    python3 main.py --cli    # boucle sans interface (cron/systemd)
"""

import argparse
import logging
import os
import signal
import sys
import time

from config import Config, CONFIG_PATH
from deepseek_monitor import DeepSeekMonitor, STATUS_EXHAUSTED, STATUS_OK, STATUS_ERROR, STATUS_DAILY_QUOTA
from vpngate import VpnGateClient
from openvpn_mgr import OpenVPNManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

logger = logging.getLogger("vpnswitcher")


def run_cli(config: Config) -> None:
    """Boucle sans interface : verifie les tokens et bascule VPN si epuises."""
    vpn = OpenVPNManager(config.openvpn_path, config.vpn_config_dir)
    gate = VpnGateClient(cache_ttl=config.vpn_gate_cache_ttl)
    monitor = DeepSeekMonitor(
        log_dirs=config.opencode_log_dirs,
        api_key=None,
        use_api_check=False,
    )
    running = True

    def stop(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    logger.info("Mode CLI demarre. Ctrl+C pour arreter.")

    while running:
        status = monitor.check()
        logger.info("DeepSeek: %s - %s", status.status, status.message)

        if status.status == STATUS_EXHAUSTED and config.auto_switch:
            logger.info("Tokens epuises, rotation VPN...")
            # ... (code existant inchangé)
            rotation_ok = False
            try:
                servers = gate.get_servers(
                    countries=config.preferred_countries or None,
                    force_refresh=True,
                )
                if not servers:
                    logger.warning("Aucun serveur VPN disponible")
                else:
                    server = servers[0]
                    cfg_path = gate.save_config(server, config.vpn_config_dir)
                    vpn.disconnect()
                    time.sleep(2)
                    conn = vpn.connect(server.display_name, cfg_path, timeout=45)
                    ip = conn.ip_after if conn else None
                    if ip:
                        logger.info(
                            "Bascule VPN vers %s (IP: %s)", server.display_name, ip
                        )
                        rotation_ok = True
                    else:
                        logger.warning(
                            "VPN lance mais IP non confirmee pour %s",
                            server.display_name,
                        )
            except Exception as exc:  # pylint: disable=broad-except
                logger.error("Erreur bascule VPN: %s", exc)

            if rotation_ok:
                time.sleep(config.check_interval)
            else:
                logger.info("Nouvelle tentative dans 10 secondes...")
                time.sleep(10)
        elif status.status == STATUS_DAILY_QUOTA:
            # Quota quotidien : ne pas changer d'IP (ça ne sert à rien)
            # Afficher le temps restant et attendre le reset
            detail = status.detail or ""
            mins = status.minutes_until_reset
            if mins is not None:
                logger.info(
                    "Quota quotidien épuisé, prochaine réinitialisation dans %d minute(s). VPN stable.",
                    mins,
                )
                # Attendre jusqu'au reset (ou un intervalle réduit)
                wait_time = max(60, mins * 60)  # Au moins 1 min, ou durée jusqu'au reset
                logger.info("En attente de %s secondes...", wait_time)
                time.sleep(wait_time)
            else:
                logger.info(
                    "Quota quotidien épuisé, en attente de la réinitialisation..."
                )
                time.sleep(config.check_interval * 2)  # Attente plus longue
        else:
            time.sleep(config.check_interval)

    vpn.disconnect()
    logger.info("Arret propre.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="VPN Switcher pour tokens DeepSeek gratuits d'OpenCode"
    )
    parser.add_argument(
        "--cli", action="store_true", help="Mode sans interface ncurses (boucle)"
    )
    parser.add_argument(
        "--config", default=CONFIG_PATH, help="Chemin du fichier config.json"
    )
    args = parser.parse_args()

    config = Config.load(args.config)

    if args.cli:
        run_cli(config)
        return

    ncurses_ok = False
    try:
        import curses
        from tui import TUI

        def launcher(stdscr):
            app = TUI(stdscr, config)
            app.run()
            config.save(args.config)

        # Essayer avec curses.wrapper (stdin/stdout)
        try:
            curses.wrapper(launcher)
            ncurses_ok = True
        except curses.error:
            ncurses_ok = False
    except (ImportError, curses.error):
        ncurses_ok = False

    if not ncurses_ok:
        # Aucun terminal (tty) disponible : basculer en mode CLI
        logger.warning(
            "Aucun terminal (tty) disponible pour l'interface ncurses. "
            "Basculement en mode --cli."
        )
        run_cli(config)

    try:
        config.save(args.config)
    except OSError:
        pass
    logger.info("Configuration sauvegardee.")


if __name__ == "__main__":
    main()
