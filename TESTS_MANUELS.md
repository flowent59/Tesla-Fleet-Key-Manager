# Tests réels avant la première release (0.9.0)

Uniquement ce que la CI ne peut pas prouver : un vrai Home Assistant OS, un vrai
domaine et une vraie voiture. Tout le reste est
[testé automatiquement](#déjà-couvert-par-la-ci).

**Déjà acquis :** le 29 décembre 2026, le parcours complet a réussi en 0.6.1 (NPMplus,
sous-domaine dédié), jusqu'au pilotage de la voiture. Le 1er janvier 2027, les parties 1
à 3 ont été confirmées dans leur ensemble sur la même installation, sans relevé détaillé.
**Il reste les parties 4 et 5.**

Les parties 1 à 4 se font sur l'installation habituelle et ne changent jamais la clé.
Règles :

- ne cocher qu'après un essai réel ; noter les versions de l'app, de Home Assistant OS
  et du proxy dans l'issue ;
- un écart = une issue séparée ;
- ne jamais coller de clé privée, Client Secret, jeton, VIN, adresse IP ou domaine
  personnel dans une issue (elles sont publiques).

Dans les commandes, remplacer `192.168.1.10` par l'adresse de Home Assistant et
`tesla-key.example.com` par le domaine. Sous Windows, écrire `curl.exe` au lieu de
`curl`.

## 1. Installation et isolation (#41)

- [x] L'app est à jour en 0.9.0 ; l'empreinte affichée est la même qu'avant.
- [x] La page s'ouvre en local et à distance ; **Contrôler maintenant** réussit.
- [x] Le lien « Ouvrir la page de l'app » de [CONFIGURATION.md](CONFIGURATION.md) ouvre
      la page ; une étape cochée le reste après un redémarrage de l'app.
- [x] Le journal de l'app est en français et sans erreur.
- [x] Depuis un poste du LAN, la page d'administration est injoignable (connexion refusée
      ou délai dépassé) :

```bash
curl -m 5 http://192.168.1.10:8100/
```

- [x] Depuis un poste du LAN, la clé publique est servie (200), mais pas le reste (404) :

```bash
curl -i http://192.168.1.10:8099/.well-known/appspecific/com.tesla.3p.public-key.pem
curl -i http://192.168.1.10:8099/api/status
```

- [x] La page Informations de l'app n'affiche pas d'alerte de sécurité et AppArmor est
      actif. Si l'hôte est accessible en root, cette commande ne renvoie rien :

```bash
journalctl _TRANSPORT=audit -g 'apparmor="DENIED"' | grep tesla_fleet
```

## 2. Domaine public (#45)

À lancer **depuis l'extérieur**, par exemple en partage de connexion 4G/5G.

- [x] La clé répond 200, sans redirection, avec `Content-Type: application/x-pem-file` :

```bash
curl -i https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
```

- [x] Tout le reste est refusé (404, ou le refus prévu par le proxy), et aucune de ces
      adresses n'ouvre Home Assistant :

```bash
curl -i https://tesla-key.example.com/
curl -i https://tesla-key.example.com/health
curl -i https://tesla-key.example.com/api/status
curl -i https://tesla-key.example.com/.well-known/
curl -i https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pemx
```

Seul le proxy réellement utilisé est à tester.

## 3. Voiture (#46)

- [x] Une commande sans risque réussit, voiture stationnée, par exemple l'appel de phares.
- [x] Elle réussit encore après un redémarrage de l'app, puis de Home Assistant ;
      l'empreinte n'a pas changé.

Noter au passage chaque différence avec [CONFIGURATION.md](CONFIGURATION.md), pour la
relecture finale ([#74](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/74)).

## 4. Sauvegarde et restauration (#44)

Faire d'abord une sauvegarde **complète** de Home Assistant. La clé publique n'est plus
servie pendant la réinstallation : ne pas associer de voiture à ce moment-là.

- [ ] Le dossier de l'app dans `app_configs` (`addon_configs` sur les anciennes versions) ne contient pas de `private.pem` : la clé de
      Home Assistant n'y a pas été copiée. (Il en contient un si une clé *Standalone* a été
      créée.)
- [ ] Sauvegarde partielle de l'app seule, désinstallation, puis restauration de cette
      sauvegarde : domaine et réglages conservés, même empreinte, **Contrôler maintenant**
      réussit.

## 5. Image de test (#40)

Demande une instance de test : l'app locale s'installe à côté de l'app habituelle et
utilise le même port 8099.

- [ ] Actions → *Release images* → *Run workflow* sur `main` : tout est vert, image
      `0.9.0-test.<run>`.
- [ ] Rendre le package `tesla-fleet-key-manager-test` public, puis vérifier, sans être
      connecté à GHCR, que `linux/amd64` et `linux/arm64` sont listés :

```bash
docker manifest inspect ghcr.io/flowent59/tesla-fleet-key-manager-test:0.9.0-test.<run>
```

- [ ] Copier le dossier `tesla_fleet_key_manager` dans les apps locales (`/addons` ou
      `/local_apps`), avec dans son `config.yaml`
      `image: "ghcr.io/flowent59/tesla-fleet-key-manager-test"` et
      `version: "0.9.0-test.<run>"`. L'app s'installe sans compilation, démarre et sa page
      s'ouvre.

Ne pas activer `image:` dans le dépôt à ce stade.

## Facultatif

Ne bloque pas la release.

- [ ] Entités MQTT : avec l'option activée, l'appareil *Tesla Fleet Key Manager* apparaît
      dans Home Assistant et son bouton lance un contrôle.
- [ ] Alerte : proxy arrêté, la panne est annoncée après confirmation (10 à 12 minutes),
      puis le retour à la normale une fois le proxy relancé.
- [ ] Mode *Standalone (avancé)*, sur une instance de test sans clé Home Assistant :
      génération, sauvegarde, régénération et restauration.

## Déjà couvert par la CI

| Sujet | Tests |
| --- | --- |
| AppArmor : l'app démarre confinée ; elle lit la clé Tesla Fleet sans pouvoir la modifier, et ne lit ni les secrets ni le reste de la configuration | `tests/image/smoke.sh` |
| Démarrage, arrêt propre, relance après un plantage, capacités réduites, aucune copie de la clé de Home Assistant | `tests/image/smoke.sh`, `tests/test_run_lifecycle.py` |
| Conflits entre clés, changement de clé, reprise de l'ancien stockage 1.0.0 (jamais publié) | `tests/test_source_migration.py`, `tests/test_home_assistant_key.py`, `tests/test_migration.py` |
| Sauvegarde, régénération et restauration en mode standalone | `tests/test_key_backups.py`, `tests/test_key_integrity.py` |
| Page réservée à Home Assistant, surface du port 8099 | `tests/test_admin_isolation.py`, `tests/test_public_server.py` |
| Exemples Nginx, Caddy, Traefik et Cloudflare Tunnel | `tests/proxy/smoke.py` |
| Langues, clavier, mobile, thèmes | `tests/e2e/`, `tests/test_i18n_a11y.py` |

## Ensuite

Quand les parties 1 à 5 sont validées : relire le guide
([#74](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/74)), puis reprendre
[RELEASING.md](RELEASING.md) à l'étape 3 pour la release
([#23](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/23)).
