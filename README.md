# VPN Switcher OpenCode / DeepSeek / VPN Gate

Systeme qui surveille les **tokens DeepSeek gratuits utilises par OpenCode**
et bascule automatiquement sur une autre IP (via un relais VPN Gate) lorsque
les tokens sont epuises.

## Langage

Python 3 (stdlib uniquement : `curses`, `urllib`, `csv`, `subprocess`, `threading`…).

## Principe de détection (optimisé)

Au lieu de spammer l'API DeepSeek (ce qui consommerait des tokens), le
système utilise une **détection passive** :

1. Il scanne les fichiers de logs d'OpenCode pour détecter les erreurs
   DeepSeek : `402`, `insufficient balance`, `quota exceeded`,
   `tokens exhausted`, `rate limit`, `429`, `401`, etc.
2. Si aucun log n'est trouvé, une vérification API légère optionnelle
   peut être activée (espacée dans le temps, sans génération de tokens).

Dès que l'épuisement est détecté :
- Déconnexion OpenVPN actuelle
- Téléchargement de la configuration `.ovpn` du prochain meilleur relais VPN Gate
- Lancement d'OpenVPN et vérification du changement d'IP publique

## Prérequis

- Python 3.10+
- `openvpn` installé :
  ```bash
  sudo apt update && sudo apt install -y openvpn
  ```
- Accès réseau à `vpngate.net`
- Les logs d'OpenCode doivent être accessibles (par défaut :
  `~/.local/share/opencode/logs`, `~/.opencode/logs`)

## Utilisation

### Avec interface ncurses (recommandé)

```bash
cd /home/misa/Documents/Projet/vpnRun
python3 main.py
```

Touches :
- `c` ou Entrée : connecter le serveur VPN sélectionné
- `d` : déconnecter le VPN
- `r` : rafraîchir la liste VPN Gate
- `t` : tester immédiatement les tokens DeepSeek
- `i` : afficher l'IP publique courante
- `a` : activer/désactiver l'auto-switch
- `f` : filtrer les serveurs par pays (ex: `JP,SG,US`)
- Flèches haut/bas : naviguer dans la liste
- `q` ou Ctrl+C : quitter

### Sans interface (mode boucle, ex. cron/systemd)

```bash
python3 main.py --cli
```

## Fichiers

- `config.py` / `config.json` : configuration (intervalle, pays, auto-switch, répertoires logs OpenCode…)
- `vpngate.py` : client VPN Gate avec cache TTL et sélection intelligente
- `deepseek_monitor.py` : détection des tokens DeepSeek épuisés (logs OpenCode + API légère)
- `openvpn_mgr.py` : gestion OpenVPN optimisée (connexion, vérification IP, rotation)
- `tui.py` : interface ncurses optimisée (redraw minimal, redimensionnement)
- `main.py` : point d'entrée

## Avertissement

VPN Gate est un service public académique (Université de Tsukuba).
Respectez ses conditions d'utilisation. Ce script est à usage éducatif.
