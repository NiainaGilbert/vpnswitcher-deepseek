#!/usr/bin/env bash
#
# install.sh - Installe vpnRun en tant que commande systeme "vpnrun"
# Fonctionne sur toute distribution Linux (Debian/Ubuntu, Fedora, Arch, etc.)
#
# Usage :
#   sudo ./install.sh          # installation systeme (tous les utilisateurs)
#   ./install.sh --user        # installation uniquement pour l'utilisateur courant
#
# Prerequis : python3 (>=3.10) et openvpn pour changer realmente d'IP.
set -euo pipefail

INSTALL_MODE="system"
if [ "${1:-}" = "--user" ]; then
    INSTALL_MODE="user"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="vpnrun"

echo "==> Installation de vpnRun ($INSTALL_MODE) ..."

# --- Verifier python3 ---
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERREUR : python3 est introuvable. Installez-le d'abord."
    exit 1
fi

PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
echo "    Python $PY_VER detecte"

# --- Verifier openvpn (optionnel mais necessaire pour la rotation IP) ---
if ! command -v openvpn >/dev/null 2>&1; then
    echo "ATTENTION : 'openvpn' n'est pas installe. La rotation IP ne fonctionnera pas."
    echo "    Installez-le selon votre distrib :"
    echo "      Debian/Ubuntu : sudo apt install -y openvpn"
    echo "      Fedora        : sudo dnf install -y openvpn"
    echo "      Arch          : sudo pacman -S openvpn"
fi

# --- Repertoire cible ---
if [ "$INSTALL_MODE" = "system" ]; then
    TARGET_DIR="/opt/$APP_NAME"
    BIN_DIR="/usr/local/bin"
    echo "    Repertoire cible : $TARGET_DIR (systeme)"
else
    TARGET_DIR="$HOME/.local/lib/$APP_NAME"
    BIN_DIR="$HOME/.local/bin"
    echo "    Repertoire cible : $TARGET_DIR (utilisateur)"
    mkdir -p "$BIN_DIR"
fi

# --- Copier les fichiers ---
mkdir -p "$TARGET_DIR"
cp -a "$SCRIPT_DIR"/. "$TARGET_DIR"/
chmod +x "$TARGET_DIR/main.py"

# --- Creer la commande vpnrun ---
ln -sf "$TARGET_DIR/main.py" "$BIN_DIR/$APP_NAME"
echo "    Commande creee : $BIN_DIR/$APP_NAME"

# --- Indiquer le PATH pour l'install utilisateur ---
if [ "$INSTALL_MODE" = "user" ]; then
    if ! echo "$PATH" | grep -q "$HOME/.local/bin"; then
        echo ""
        echo "NOTE : $HOME/.local/bin n'est pas dans votre PATH."
        echo "       Ajoutez ceci a votre ~/.bashrc ou ~/.zshrc :"
        echo "       export PATH=\"\$HOME/.local/bin:\$PATH\""
    fi
fi

echo ""
echo "==> Installation terminee."
echo "    Utilisation : vpnrun          (interface ncurses)"
echo "                  vpnrun --cli    (boucle sans interface, cron/systemd)"
echo "    Config utilisateur : ~/.config/vpnrun/config.json"
