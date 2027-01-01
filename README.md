# Tesla Fleet Key Manager

**Une app Home Assistant qui met en ligne la clé publique demandée par Tesla.**

*English speakers: see [In English](#in-english) at the bottom of this page.*

## À quoi ça sert ?

L'intégration officielle [Tesla Fleet](https://www.home-assistant.io/integrations/tesla_fleet/)
permet de voir et de commander votre Tesla depuis Home Assistant (charge, climatisation,
verrouillage…).

Pour l'accepter, Tesla exige une chose : votre **clé publique** doit être lisible sur
Internet, à une adresse précise de **votre** nom de domaine. Home Assistant crée la clé,
mais ne la met pas en ligne. **C'est le travail de cette app.**

```text
 Home Assistant            Cette app               Reverse proxy           Tesla
 crée la clé     ──►   publie la partie    ──►     ajoute le HTTPS   ──►   vient la lire
 et la garde           publique (port 8099)        (un seul chemin)
```

## Pourquoi l'utiliser ?

- **Rien à générer ni à copier** : l'app lit la clé de Home Assistant et la publie.
- **Votre clé privée reste chez vous** : elle n'est jamais copiée ni envoyée.
- **Vous savez où vous en êtes** : la page de l'app liste les étapes et contrôle l'adresse.
- **Vous êtes prévenu** si la clé n'est plus accessible ou si le certificat expire bientôt
  (option MQTT).

## Ce qu'il vous faut

| Élément | Précision |
| --- | --- |
| Home Assistant OS | Supervisor 2026.07.1 ou plus récent, machine `amd64` ou `aarch64` |
| Un nom de domaine | Idéalement un sous-domaine dédié, par exemple `tesla-key.example.com` |
| Un reverse proxy avec HTTPS | Nginx Proxy Manager, NPMplus, Nginx, Caddy, Traefik ou Cloudflare Tunnel |
| Un compte Tesla | Avec une application créée sur [developer.tesla.com](https://developer.tesla.com/) |

## Installation

1. Ajoutez ce dépôt à Home Assistant avec ce bouton :

   [![Ajouter le dépôt à mon Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fflowent59%2FTesla-Fleet-Key-Manager)

   Ou à la main : **Paramètres → Apps → Installer une app → ⋮ → Dépôts**, puis ajoutez
   `https://github.com/flowent59/Tesla-Fleet-Key-Manager`.
2. Ouvrez **Tesla Fleet Key Manager**, puis **Installer** (quelques minutes la première
   fois) et **Démarrer**.
3. Ouvrez **l'interface Web**. « Pas encore de clé » est normal à ce stade.

## Configuration en 6 étapes

1. **Domaine** : enregistrez votre nom de domaine dans la page de l'app.
2. **Reverse proxy** : envoyez le chemin Tesla de ce domaine vers le port `8099` de
   Home Assistant.
3. **Application Tesla** : créez-la sur developer.tesla.com.
4. **Intégration** : ajoutez **Tesla Fleet** dans Home Assistant. La clé est créée à ce
   moment-là. **Arrêtez-vous à l'écran qui demande le domaine.**
5. **Vérification** : depuis un téléphone en 4G/5G, ouvrez l'adresse ci-dessous. Elle
   doit afficher `-----BEGIN PUBLIC KEY-----`.

   ```text
   https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
   ```

6. **Association** : validez le domaine dans Home Assistant, puis ouvrez sur votre
   téléphone le lien affiché pour ajouter la clé à la voiture. Validez enfin ce dernier
   écran dans Home Assistant.

Chaque étape est détaillée, avec ce que vous devez voir, dans le
**[guide pas à pas](CONFIGURATION.md)**. L'app est déjà installée ?
[Ouvrez sa page dans mon Home Assistant](https://my.home-assistant.io/redirect/supervisor_ingress/?addon=6a59c99e_tesla_fleet_key_manager).

Le **Client ID** et le **Client Secret** Tesla se saisissent dans Home Assistant,
**jamais dans cette app**.

## Est-ce sûr ?

- Seul **un fichier** est exposé sur Internet : la clé publique. Elle n'est pas secrète et
  ne permet pas de commander la voiture.
- La page d'administration n'est accessible que depuis Home Assistant.
- L'app n'a qu'un accès en lecture à la clé de Home Assistant.

Détails et limites : [modèle de sécurité](SECURITY.md).

## État du projet

Le projet est **expérimental**. Le parcours complet, jusqu'à la commande du véhicule, a
réussi sur une installation réelle le 29 décembre 2026 (NPMplus, sous-domaine dédié), et
l'installation, le domaine public et la voiture ont été revérifiés le 1er janvier 2027.
Les vérifications restantes sont listées dans
[TESTS_MANUELS.md](TESTS_MANUELS.md).

## Pour aller plus loin

- [Guide pas à pas et dépannage](CONFIGURATION.md)
- [Documentation de l'app](tesla_fleet_key_manager/DOCS.md) (celle affichée dans Home Assistant)
- [Référence technique](docs/reference.md) (en anglais)
- [Sécurité](SECURITY.md) · [Contribuer](CONTRIBUTING.md) · [Publication](RELEASING.md)
- [Signaler un problème](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues)
- [Licence MIT](LICENSE)

## In English

This Home Assistant app publishes the public key that Tesla requires for the official
**Tesla Fleet** integration. Home Assistant creates and keeps the key pair; the app serves
the public part on port `8099`, and your HTTPS reverse proxy exposes that single path.
The app's page is available in English and French. See the
[technical reference](docs/reference.md) for setup, proxy examples and troubleshooting.
