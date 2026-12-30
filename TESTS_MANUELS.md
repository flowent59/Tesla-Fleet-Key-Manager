# Tests manuels avant la première release (0.8.0)

Liste à dérouler sur un Home Assistant **de test**. Elle regroupe les issues
[#40](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/40) à
[#46](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/46), avec leurs
doublons [#21](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/21) et
[#67](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/67), dans
l'ordre fixé par la roadmap
[#39](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/39).

**État au 29 décembre 2026 : un premier parcours réel a réussi avec la 0.6.1**
(Home Assistant à jour, NPMplus, sous-domaine dédié) : app installée et démarrée sous
AppArmor, clé créée par l'intégration Tesla Fleet, publiée, véhicule pilotable depuis
Home Assistant. Il a révélé le plantage AppArmor de la 0.6.0, corrigé depuis. Les cases
ci-dessous n'ont pas été contrôlées une à une et restent donc à cocher.
Côté image, seule la publication d'une image de test (partie 1) a été exécutée, sur une
version antérieure. Les commandes ci-dessous n'ont pas été essayées sur HA OS :
si l'une ne convient pas, corriger ce fichier.

Règles :

- ne cocher qu'après exécution réelle ; un résultat de CI ou de Docker ne compte pas ;
- un écart = une issue séparée, liée à l'issue du test ;
- ne jamais coller de clé privée, Client Secret, jeton, VIN ou domaine personnel
  dans une issue (elles sont publiques). Les empreintes publiques suffisent.

## Préparation

À noter une fois, puis à recopier dans chaque issue :

| Élément | Valeur |
| --- | --- |
| Date | |
| HA OS / Core / Supervisor | |
| Architecture, matériel ou VM | |
| Image de l'app (tag exact) | |
| Reverse proxy et version | |

Il faut un accès **root sur l'hôte HA OS** pour les parties 2 et 3 : console de
la VM puis `login`, ou une app SSH avec le mode protection désactivé (sur
l'instance de test uniquement). Variables utilisées ensuite :

```bash
# Sur l'hôte HA OS
C=$(docker ps --format '{{.Names}}' | grep tesla_fleet_key_manager); echo "$C"
# Depuis un poste du LAN
HA=192.168.1.10
P=/.well-known/appspecific/com.tesla.3p.public-key.pem
```

Empreinte publique d'une clé, au format affiché par le tableau de bord
(la clé privée n'est ni affichée ni copiée) :

```bash
printf %s "$(openssl pkey -in /config/tesla_fleet.key -pubout)" | sha256sum | cut -c1-16 | tr a-f A-F
```

## 1. Image de test GHCR (#40)

Déjà fait le 23 octobre 2026 pour `1.0.0-test.1` (commit `cf69b80`), d'après
l'issue. **À refaire** : la version et les dépendances ont changé depuis.

- [ ] Fusionner les mises à jour de dépendances et la PR 0.8.0, CI verte sur `main`.
- [ ] Actions → *Release images* → *Run workflow* sur `main` : tous les jobs verts, image `0.8.0-test.<run>`.
- [ ] Rendre le package `tesla-fleet-key-manager-test` public, puis vérifier que
      `docker manifest inspect ghcr.io/flowent59/tesla-fleet-key-manager-test:0.8.0-test.<run>`
      liste `linux/amd64` et `linux/arm64` sans être connecté à GHCR.
- [ ] Copier le dossier `tesla_fleet_key_manager` dans le dossier des apps locales du HA de test (`/addons` ou `/local_apps` selon l'outil d'accès), avec
      `image: "ghcr.io/flowent59/tesla-fleet-key-manager-test"` et
      `version: "0.8.0-test.<run>"` dans cette copie, puis installer l'app locale.
      L'image est téléchargée, pas construite sur place.
- [ ] Le tableau de bord affiche `v0.8.0`.
- [ ] L'app est signalée comme expérimentale ; l'onglet Configuration affiche les options en français.
- [ ] Journal du Supervisor : aucun avertissement citant `Tesla Fleet Key Manager` (`ha supervisor logs`).

Ne pas activer `image:` dans le dépôt à ce stade.

## 2. Installation, Ingress, isolation, cycle de vie (#41)

### Clé Home Assistant

- [ ] Démarrer **sans** `tesla_fleet.key` : pas de crash, clé HA indiquée absente, `curl -i http://$HA:8099$P` répond 404.
- [ ] Lancer l'intégration Tesla Fleet jusqu'à la validation de la région ; **ne pas valider le domaine** avant la partie 6. Le fichier `/config/tesla_fleet.key` apparaît.
- [ ] Le tableau de bord détecte la source Home Assistant sans import.
- [ ] L'empreinte affichée est celle de la commande de préparation.
- [ ] Les actions générer, importer, régénérer, réparer et sauvegarder sont indisponibles en mode HA.
- [ ] `docker exec $C ls -lR /config` : pas de `private.pem`.

### Interface

- [ ] Panneau ouvert en local puis à distance : aucune erreur CSP ni requête vers un domaine tiers (console du navigateur).
- [ ] Un utilisateur non administrateur ne voit pas le panneau.
- [ ] FR/EN, thème clair et sombre, mobile, navigation au clavier, lecteur d'écran.

### Isolation

- [ ] Depuis le LAN, `curl -m 5 http://$HA:8100/` : connexion impossible.
- [ ] Depuis une autre app, `curl -i http://<nom d'hôte de l'app>:8100/api/status` : 403.
- [ ] Depuis le LAN sur 8099 : 200 et PEM public sur `$P`, 200 et `ok` sur `/health` (décision de #63 : visible sur le LAN, bloqué par le proxy).
- [ ] Depuis le LAN sur 8099 : 404 sur `/`, `/api/status`, `/.well-known/` et l'ancien chemin `/.well-known/appspecific/com.tesla.public-key.pem`.

### Cycle de vie

- [ ] `docker inspect -f '{{.State.Health.Status}}' $C` : `healthy`, avec et sans clé.
- [ ] Arrêt depuis l'interface : le journal se termine par `Stop requested (SIGTERM)` puis `Stopped`, sans erreur côté Supervisor.
- [ ] Redémarrage de l'app, puis de l'hôte : même source, même empreinte.
- [ ] `docker exec $C pkill -9 -f public_server` : le journal indique `exited unexpectedly … restarted` et l'URL répond de nouveau, sans redémarrage de l'app. Au 4e plantage en 10 minutes, l'app s'arrête ; avec le Watchdog, elle redémarre.

- [ ] Capacités réduites : `docker exec $C grep CapBnd /proc/1/status` affiche `00000000000405fb`. C'est le cas par défaut sur une installation neuve depuis le Supervisor 2026.12 ; sinon, activer les options puis redémarrer l'app :

```bash
ha supervisor options --feature-flag app_drop_net_raw=true --feature-flag app_reduced_capabilities=true
```

### Changement de clé HA (instance de test, avant toute association de véhicule)

- [ ] Sauvegarder `tesla_fleet.key`, la remplacer par une clé P-256 de test : nouvelle empreinte, message « La clé Home Assistant a changé », ancien diagnostic périmé.
- [ ] Le PEM servi sur 8099 correspond à la nouvelle clé ; pas de bascule vers standalone.
- [ ] Remettre la clé d'origine : son empreinte revient.

### Mode standalone

- [ ] Sur une installation sans clé HA, choisir explicitement *Standalone (avancé)* : confirmation demandée, puis génération, import et publication fonctionnent.

## 3. AppArmor (#42)

- [ ] La page de l'app indique AppArmor actif.
- [ ] Le parcours de la partie 2 a fonctionné sans refus inattendu. À contrôler **avant** le test suivant, qui provoque des refus volontaires :

```bash
journalctl _TRANSPORT=audit -g 'apparmor="DENIED"' | grep tesla_fleet
```

Un simple `docker exec $C cat …` s'exécute dans le profil externe, plus large, et
ne prouve rien. Le script suivant passe par `/healthcheck.sh`, qui entre dans le
profil confiné de l'app :

```bash
docker exec -i $C sh -c 'cat > /tmp/aa.sh' <<'EOF'
echo "profil : $(cat /proc/self/attr/current)"
t() { if "$@" >/dev/null 2>&1; then echo "AUTORISE : $*"; else echo "REFUSE   : $*"; fi; }
ecrire() { : >> "$1"; }   # ouvre en ajout, n'écrit rien
t cat /homeassistant/tesla_fleet.key
t cat /homeassistant/configuration.yaml
t cat /homeassistant/secrets.yaml
t ls /homeassistant/.storage
t ecrire /homeassistant/tesla_fleet.key
t ecrire /config/keys/test_aa && rm -f /config/keys/test_aa
exit 0
EOF
docker exec -e BASH_ENV=/tmp/aa.sh $C /healthcheck.sh; docker exec $C rm -f /tmp/aa.sh
```

- [ ] Le profil affiché se termine par `tesla_fleet_key_manager_app (enforce)`.
- [ ] Autorisés : lecture de `tesla_fleet.key`, écriture dans `/config/keys`. Refusés : tout le reste (vérifier que les fichiers testés existent bien sur l'instance).
- [ ] `docker inspect -f '{{range .Mounts}}{{.Destination}} rw={{.RW}}{{println}}{{end}}' $C` : `/homeassistant` en `rw=false`.
- [ ] Healthcheck, arrêt et redémarrage : aucun refus dans le journal.

## 4. Sources de clé et migration (#43)

- [ ] Standalone existant, puis clé HA **différente** : état de conflit, 404 sur 8099, les deux empreintes affichées, aucune clé modifiée.
- [ ] Choisir la source HA, puis revenir à *Automatique* : la publication reprend, puis s'arrête de nouveau. Le choix survit à un redémarrage.
- [ ] Standalone et HA avec la **même** clé (import de la clé HA de test) : pas de conflit.
- [ ] Mise à jour d'une image `0.8.0-test.N` vers `N+1` : empreinte, source et préférences conservées.

Optionnel, proposé comme **non bloquant** : la migration depuis l'ancien code
« 1.0.0 ». Il n'a jamais été publié et son image n'existe pas sur GHCR. La
simulation suffit :

- [ ] Sans clé HA ni standalone, créer `private.pem` et `public.pem` de test dans `/config/tesla_fleet/`, puis démarrer : journal `Keys migrated from…`, même empreinte, dossier d'origine intact.
- [ ] Redémarrer : `Keys already migrated`, rien d'autre ne change.

## 5. Sauvegarde et restauration (#44)

### Mode Home Assistant

- [ ] Sauvegarde partielle de l'app seule : l'archive ne contient pas la clé privée HA.
- [ ] Sauvegarde HA complète puis restauration sur l'instance de test : `tesla_fleet.key` revient, même empreinte.
- [ ] Désinstaller puis réinstaller l'app : la clé HA est retrouvée sans import.

### Mode standalone

- [ ] *Sauvegarder maintenant*, régénérer (empreinte à saisir), restaurer : l'empreinte d'origine revient.
- [ ] Après plus de 5 changements : 5 sauvegardes conservées au maximum.
- [ ] Sauvegarde partielle, désinstallation, restauration : empreinte, domaine, langue et source conservés.
- [ ] Restaurer une sauvegarde standalone alors qu'une clé HA différente existe, en source automatique : conflit affiché, pas de bascule silencieuse.
- [ ] Couper la VM pendant une régénération : au redémarrage, ancienne ou nouvelle paire complète, jamais un mélange.

## 6. Domaine public et reverse proxy (#45)

Suivre l'étape 7 de [CONFIGURATION.md](CONFIGURATION.md), avec un nom d'hôte dédié.
Lancer les commandes depuis un **réseau extérieur** (partage de connexion mobile) :

```bash
D=tesla-key.example.com
curl -sS -D - https://$D$P
for u in / /health /api/status /.well-known/ ${P}x "$P/" /.well-known/appspecific/../../health; do
  printf '%s %s\n' "$(curl -sS --path-as-is -o /dev/null -w '%{http_code}' "https://$D$u")" "$u"
done
```

- [ ] Première commande : 200, sans redirection ni `-k`, `Content-Type: application/x-pem-file`, PEM identique à celui de `http://$HA:8099$P`.
- [ ] Tous les autres chemins : 404 (ou le refus prévu par le proxy).
- [ ] Le nom d'hôte dédié ne donne pas accès à Home Assistant.
- [ ] Mêmes résultats en IPv4 et en IPv6 (`curl -4`, `curl -6`) si un AAAA existe.
- [ ] *Contrôler maintenant* : toutes les étapes sont correctes, même empreinte.
- [ ] Proxy arrêté ou mauvais port : le diagnostic explique l'erreur 502/504. Access List activée : 401/403. Domaine local ou IP : refusé.
- [ ] Split DNS, si utilisé : l'étape DNS mentionne le DNS public ; le contrôle réussit avec NAT loopback, sinon il indique « non vérifiable » sans annoncer de panne.

Seul le proxy réellement utilisé est nécessaire ; les autres sont couverts par des
tests automatiques en conteneur.

### Surveillance

- [ ] Après *Contrôler maintenant*, la carte *État* indique la clé servie correctement, la date du certificat et le prochain contrôle.
- [ ] Redémarrer l'app : l'état et l'historique sont conservés.
- [ ] Arrêter le proxy, *Contrôler maintenant*, puis attendre 10 à 12 minutes : d'abord « un second contrôle le confirmera », puis la panne et sa cause dans l'historique. Redémarrer le proxy : retour à la normale au contrôle suivant (1 h au plus).
- [ ] Le lien « Ouvrir la page de l'app » de CONFIGURATION.md ouvre bien la page ; une étape cochée le reste après un redémarrage de l'app.
- [ ] *Avancé → Serveur DNS du contrôle* à `9.9.9.9`, puis *Contrôler maintenant* : le détail affiche « (DNS 9.9.9.9) ». Champ vidé : retour au mode automatique.
- [ ] Option *Intervalle du contrôle automatique* à `0`, puis redémarrage : la carte indique que les contrôles sont désactivés.

### Entités MQTT

- [ ] App Mosquitto et intégration MQTT présentes, option *Entités Home Assistant (MQTT)* activée, app redémarrée : la carte *État* indique « Publiées via MQTT » sans saisir d'adresse ni de mot de passe.
- [ ] L'appareil *Tesla Fleet Key Manager* apparaît dans Home Assistant avec six entités ; le bouton lance un contrôle.
- [ ] Blueprint importé depuis la documentation, automatisation créée : en arrêtant le proxy, la notification de panne arrive, puis celle du retour à la normale.
- [ ] App arrêtée : entités indisponibles. Option désactivée puis app redémarrée : l'appareil disparaît.

### Aide à l'installation

- [ ] Dashboard ouvert par l'adresse IP locale de Home Assistant : elle est déjà renseignée dans le guide du proxy ; les exemples contiennent le domaine enregistré.
- [ ] L'exemple copié fonctionne tel quel dans le proxy.
- [ ] Rapport : aucune donnée personnelle dans le texte.

## 7. Parcours Tesla complet (#46)

Suivre [CONFIGURATION.md](CONFIGURATION.md) de l'étape 3 à l'étape 11 et noter
chaque écart avec les écrans réels, pour
[#74](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/74).

- [ ] Application Tesla Developer créée ; Client ID et Client Secret saisis **uniquement** dans Home Assistant.
- [ ] Clé HA détectée et publiée, puis domaine validé dans Home Assistant : enregistrement réussi, sans `public key mismatch` ni `registration rejected`.
- [ ] Aucun jeton partenaire demandé par Key Manager dans ce parcours.
- [ ] Facultatif : *Vérifier auprès de Tesla* avec un jeton partenaire confirme l'empreinte ; le jeton n'apparaît pas dans le journal.
- [ ] Le lien et le QR code du tableau de bord visent `https://tesla.com/_ak/<domaine>`, comme ceux de Home Assistant.
- [ ] Clé approuvée dans l'application Tesla et visible dans l'écran *Verrous* du véhicule.
- [ ] Commande signée sans risque, par exemple l'appel de phares, véhicule stationné : réussie, sans erreur de signature dans le journal HA.
- [ ] Redémarrer l'app puis Home Assistant : même empreinte, commande toujours fonctionnelle.

## Ensuite

Quand les parties 1 à 7 sont validées, reprendre [RELEASING.md](RELEASING.md) à
l'étape 3 et l'issue [#23](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/23).
