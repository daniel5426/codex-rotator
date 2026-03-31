# Codex Rotator

Outil de rotation automatique de comptes pour l'application **Codex Desktop** d'OpenAI.

Quand un compte atteint sa limite hebdomadaire d'utilisation, le script détecte l'erreur automatiquement, bascule vers le compte suivant disponible et redémarre l'application — sans intervention manuelle.

---

## Comment ça marche

Codex stocke les tokens d'authentification dans un fichier `~/.codex/auth.json`. Ce script sauvegarde ce fichier pour chaque compte, surveille les logs de Codex en arrière-plan, et quand une limite est détectée, remplace le fichier `auth.json` par celui du prochain compte disponible puis redémarre l'app.

---

## Installation

```bash
git clone https://github.com/daniel5426/codex-rotator
cd codex-rotator
bash install.sh
```

Cela installe la commande `codex-rotator` globalement et crée le LaunchAgent pour le démarrage automatique.

---

## Mise en place des comptes

Pour chaque compte que tu veux utiliser, il faut le sauvegarder une fois :

**1.** Connecte-toi à ton premier compte dans l'app Codex normalement.

**2.** Sauvegarde-le :
```bash
codex-rotator save compte1
```

**3.** Dans l'app Codex, déconnecte-toi (Settings → Sign Out), puis connecte-toi avec ton deuxième compte.

**4.** Sauvegarde-le :
```bash
codex-rotator save compte2
```

**5.** Répète pour chaque compte supplémentaire.

> Il faut au minimum 2 comptes pour que la rotation fonctionne.

---

## Lancer le daemon (surveillance automatique)

**Option A — Manuellement dans le terminal :**
```bash
codex-rotator daemon
```

**Option B — Démarrage automatique à chaque login (recommandé) :**
```bash
launchctl load ~/Library/LaunchAgents/com.codex-rotator.daemon.plist
```

Pour l'arrêter :
```bash
launchctl unload ~/Library/LaunchAgents/com.codex-rotator.daemon.plist
```

---

## Commandes disponibles

| Commande | Description |
|----------|-------------|
| `codex-rotator save <nom>` | Sauvegarde le compte actuellement connecté |
| `codex-rotator list` | Affiche tous les comptes et leur statut |
| `codex-rotator status` | Affiche le compte actuellement actif |
| `codex-rotator switch <nom>` | Bascule manuellement vers un compte |
| `codex-rotator next` | Bascule vers le prochain compte disponible |
| `codex-rotator reset <nom>` | Marque un compte comme disponible |
| `codex-rotator reset --all` | Marque tous les comptes comme disponibles |
| `codex-rotator daemon` | Lance la surveillance automatique |

---

## Exemple de sortie

```
Name                 Status          Active   Cooldown Remaining
--------------------------------------------------------------------
compte1              exhausted       *        5j 13h 22m
compte2              available
compte3              available
```

---

## Ce qui se passe quand la limite est atteinte

1. Le daemon détecte l'erreur dans les logs de Codex
2. Le compte actuel est marqué comme épuisé avec la date de réinitialisation exacte
3. Le fichier `auth.json` est remplacé par celui du prochain compte disponible
4. L'app Codex est redémarrée automatiquement
5. Une notification macOS t'informe du changement

---

## Logs

Les logs du daemon sont disponibles dans :
```
~/.codex-rotator/daemon.log
```
