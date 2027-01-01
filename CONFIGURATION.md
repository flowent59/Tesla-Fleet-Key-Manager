# Configuration de zéro à une intégration Tesla Fleet fonctionnelle

Ce guide suit le parcours **Home Assistant Tesla Fleet**. Le gestionnaire publie
la clé publique dérivée de la clé privée de Home Assistant. Il ne remplace ni
l'intégration, ni l'authentification Tesla, ni la signature des commandes.
Les libellés et l'ordre du parcours ont été vérifiés sur la
[documentation Tesla Fleet de Home Assistant](https://www.home-assistant.io/integrations/tesla_fleet/)
et son [config flow](https://github.com/home-assistant/core/blob/dev/homeassistant/components/tesla_fleet/config_flow.py)
le 1er janvier 2027. Les écrans Tesla peuvent évoluer. Un premier parcours complet,
jusqu'à la commande du véhicule, a réussi le 29 décembre 2026 sur un vrai Home
Assistant, avec NPMplus et un sous-domaine dédié.

Dans les exemples, remplacez `tesla-key.example.com` par votre domaine public
et `192.168.1.10` par l'adresse LAN du serveur Home Assistant. Gardez **le même
domaine** dans le Developer Dashboard, l'intégration et le gestionnaire.

## Suivre les étapes dans l'app

**[Ouvrir la page de l'app dans mon Home Assistant](https://my.home-assistant.io/redirect/supervisor_ingress/?addon=6a59c99e_tesla_fleet_key_manager)**, une fois l'app installée
([étape 4](#4-installer-et-lancer-le-gestionnaire)). Son bloc **Mise en service** reprend
les étapes ci-dessous et montre où vous en êtes :

- ce que l'app peut contrôler passe seul à *Fait* ;
- pour le reste, cochez **J'ai fait cette étape**.

Les coches sont conservées après un redémarrage. Si vous changez de domaine, elles
s'effacent ; si la clé change, *Vérification* et *Association* sont à refaire. Si le lien
ne s'ouvre pas, passez par **Paramètres → Apps → Tesla Fleet Key Manager → Interface Web**.

| Étape dans l'app | Dans ce guide |
| --- | --- |
| 1. Domaine public | [Choisir le domaine](#2-choisir-le-domaine) |
| 2. Reverse proxy | [Configurer le reverse proxy](#7-configurer-le-reverse-proxy) |
| 3. Application Tesla Developer | [Créer l'application](#3-créer-lapplication-tesla-developer) |
| 4. Intégration Tesla Fleet | [Commencer l'intégration](#5-commencer-lintégration-tesla-fleet-de-home-assistant) |
| 5. Vérification | [Vérifier la publication](#8-vérifier-la-publication) |
| 6. Finalisation et association du véhicule | [Terminer l'intégration](#9-terminer-lintégration-tesla-fleet), puis [associer la clé](#10-associer-la-clé-au-véhicule) |

## En bref

| # | Où | Action | Ce que vous devez voir ensuite |
| --- | --- | --- | --- |
| 1 | DNS et proxy | Créer un sous-domaine dédié avec un certificat HTTPS ([étape 2](#2-choisir-le-domaine)) | Le nom pointe vers votre adresse publique |
| 2 | Home Assistant | Installer et démarrer l'app ([étape 4](#4-installer-et-lancer-le-gestionnaire)) | `http://HA_IP:8099/health` affiche `ok` |
| 3 | Proxy | Transmettre le seul chemin Tesla vers le port 8099 ([étape 7](#7-configurer-le-reverse-proxy)) | L'URL publique de la clé répond **404** : normal, il n'y a pas encore de clé |
| 4 | Tesla Developer | Créer l'application ([étape 3](#3-créer-lapplication-tesla-developer)) | Un Client ID et un Client Secret |
| 5 | Home Assistant | Ajouter l'intégration Tesla Fleet, valider la région, **puis s'arrêter à l'écran du domaine** ([étape 5](#5-commencer-lintégration-tesla-fleet-de-home-assistant)) | L'app affiche *Clé de Home Assistant* |
| 6 | Navigateur, en 4G/5G | Ouvrir l'URL publique ([étape 8](#8-vérifier-la-publication)) | `-----BEGIN PUBLIC KEY-----` |
| 7 | Home Assistant | Valider le domaine ([étape 9](#9-terminer-lintégration-tesla-fleet)) | L'intégration affiche un lien et un QR code |
| 8 | Téléphone | Associer la clé au véhicule ([étape 10](#10-associer-la-clé-au-véhicule)) | La clé apparaît dans l'écran **Verrous** du véhicule |
| 9 | Home Assistant | Valider l'écran du QR code ([étape 10](#10-associer-la-clé-au-véhicule)) | L'intégration Tesla Fleet et ses entités sont ajoutées |

L'ordre des lignes 2 à 4 est libre. En revanche, ne validez jamais le domaine
(ligne 7) avant d'avoir vu la clé depuis l'extérieur (ligne 6).

L'URL de la clé est toujours
`https://<domaine>/.well-known/appspecific/com.tesla.3p.public-key.pem`. Sa réponse
indique où vous en êtes :

| Réponse | Signification |
| --- | --- |
| `-----BEGIN PUBLIC KEY-----` | Tout est prêt, validez le domaine dans Home Assistant |
| 404 `Public key not generated yet` | Le proxy et l'app fonctionnent, il manque la clé (ligne 5) |
| 404, autre texte | Le proxy ne transmet pas ce chemin (ligne 3) |
| 502 ou 504 | Le proxy ne joint pas l'app : voir [Erreur 502 ou 504](#erreur-502-ou-504) |
| 401, 403 ou page de connexion | Une protection bloque ce chemin : Access List, WAF, CrowdSec, filtre par pays |

## 0. Comprendre le parcours

```text
Tesla Developer Application (origine, OAuth, Client ID / Secret)
                      |
                      v
Home Assistant Tesla Fleet -- crée config/tesla_fleet.key (privée, P-256)
            | lecture seule                 | signe les commandes
            v                               v
Tesla Fleet Key Manager               Véhicule associé
  dérive la clé publique
            |
            v
HTTP :8099 <- reverse proxy HTTPS <- Tesla lit le PEM public
               chemin exact uniquement
```

La **clé privée** `config/tesla_fleet.key` appartient à Home Assistant et
reste secrète. Le gestionnaire y accède en lecture seule pour dériver le
**PEM public**, qui doit être accessible sur Internet à
`https://<domaine>/.well-known/appspecific/com.tesla.3p.public-key.pem`.
Le reverse proxy fournit HTTPS et le certificat ; le port 8099 de l'app
sert seulement le PEM et `/health` en HTTP. Le tableau de bord administratif
est réservé à Ingress. Après publication, Home Assistant effectue
l'enregistrement partenaire auprès de Tesla, puis l'utilisateur associe la
clé virtuelle à chaque véhicule avec l'application Tesla. La
[spécification Tesla](https://developer.tesla.com/docs/fleet-api/virtual-keys/developer-guide)
impose une clé P-256 et ce chemin exact.

### D'où vient la clé ?

Vous n'avez **rien à générer** : Home Assistant crée la clé, l'app la publie.

1. Créez l'application Tesla Developer ([étape 3](#3-créer-lapplication-tesla-developer)).
   Elle donne des identifiants, **pas de clé** : l'archiver ou la recréer ne change rien.
2. Dans Home Assistant, ajoutez l'intégration **Tesla Fleet**, connectez-vous à
   Tesla et validez la région. La clé est créée à ce moment-là
   ([étape 5](#5-commencer-lintégration-tesla-fleet-de-home-assistant)).
3. L'app la détecte et la publie sur le port 8099. Configurez le proxy, puis
   testez l'URL publique (étapes 7 et 8).
4. Revenez dans Home Assistant pour valider le domaine.

Tant que l'étape 2 n'est pas faite, l'URL répond **404** : c'est normal. Un
**502** signifie autre chose, voir [Erreur 502 ou 504](#erreur-502-ou-504).

## 1. Réunir les prérequis

- Home Assistant OS avec la boutique **Apps** (anciennement « add-ons »),
  avec le **Supervisor 2026.07.1 ou plus récent**. L'application est publiée pour
  **amd64** et **aarch64**. Les autres types d'installation HA n'ont pas
  forcément accès à la boutique Apps.
- Compte Tesla dont l'adresse e-mail est vérifiée et accès au
  [Tesla Developer Dashboard](https://developer.tesla.com/request).
- Domaine DNS public, certificat HTTPS valide pour ce nom, accès à un reverse
  proxy ou à Cloudflare Tunnel. Le proxy doit joindre l'IP LAN du serveur
  Home Assistant sur le port **8099**.
- Smartphone avec l'application Tesla et accès autorisé au véhicule pour
  l'association.

L'[intégration Tesla Fleet officielle](https://www.home-assistant.io/integrations/tesla_fleet/)
indique actuellement que la région Chine n'est pas prise en charge.

## 2. Choisir le domaine

Choisissez de préférence un hôte dédié, par exemple
`tesla-key.example.com`. Dans le DNS public, pointez ses enregistrements A
et, si présent, AAAA vers l'entrée de votre proxy ou tunnel. Le certificat doit
couvrir ce nom. Configurez le proxy pour que **seul** le chemin PEM soit
transmis à l'app ; `/`, `/health`, `/api/status` et tous les autres
chemins doivent renvoyer 404 sur cet hôte.

L'`Allowed Origin URL` de l'application Tesla doit inclure l'origine HTTPS
choisie (par exemple `https://tesla-key.example.com/`). Le domaine saisi dans
le flow Home Assistant doit être **le même domaine ou un sous-domaine de cette
origine**, selon la [documentation HA](https://www.home-assistant.io/integrations/tesla_fleet/)
et les [règles d'enregistrement Tesla](https://developer.tesla.com/docs/fleet-api/endpoints/partner-endpoints).
Utiliser exactement le même nom partout évite une ambiguïté d'origine.
Saisissez un nom de domaine nu dans HA et Key Manager, sans `https://`, port
ou chemin.

Vous pouvez réutiliser le nom de domaine déjà exposé de Home Assistant en
ajoutant **seulement** la route PEM à son proxy. Les autres routes doivent alors
continuer vers Home Assistant ; n'y appliquez pas le repli 404 des exemples
pour hôte dédié. Cette variante expose aussi Home Assistant sur ce nom :
consultez les [limites de sécurité](SECURITY.md).

## 3. Créer l'application Tesla Developer

1. Dans [Tesla Developer](https://developer.tesla.com/request), choisissez
   votre compte et créez une application.
2. Renseignez **Application name**, **Description** et **Purpose of Usage**
   (par exemple « Home Assistant »).
3. Cochez les deux **OAuth Grant Types** : **Authorization Code** et
   **Machine-to-Machine**.
4. Dans **Allowed Origin URL(s)**, indiquez
   `https://tesla-key.example.com/` avec votre vrai domaine.
5. Dans **Allowed Redirect URI**, copiez exactement
   `https://my.home-assistant.io/redirect/oauth`, sans espace ni barre oblique
   finale, si *My Home Assistant* est
   actif (cas par défaut). Sinon, utilisez
   `<URL_DE_HOME_ASSISTANT>/auth/external/callback`. Laissez
   **Allowed Returned URL(s)** vide.
6. Pour un véhicule, choisissez **Vehicle Information** (obligatoire),
   **Vehicle Location** et **Vehicle Commands** (recommandés). Pour un produit
   énergie, **Energy Product Information** est obligatoire et
   **Energy Product Settings** recommandé. Accordez dans l'écran OAuth Tesla
   les scopes sélectionnés.
7. La [documentation HA](https://www.home-assistant.io/integrations/tesla_fleet/)
   mentionne un crédit Tesla mensuel de 10 USD pour l'usage personnel et la
   possibilité de renseigner la facturation plus tard. Vérifiez vos conditions
   et votre consommation dans le Developer Dashboard.
8. Dans **View Details → Credentials & APIs**, relevez le **Client ID** et le
   **Client Secret**. Ils seront saisis **dans Home Assistant uniquement**.
   Ne les collez ni dans Key Manager, ni dans un ticket ou une capture.

## 4. Installer et lancer le gestionnaire

1. Dans Home Assistant, ouvrez
   **Paramètres → Apps → Installer une app → ⋮ → Dépôts** (en anglais :
   *Settings → Apps → Install app → ⋮ → Repositories*). Les libellés peuvent
   varier un peu selon la version.
2. Ajoutez le dépôt
   `https://github.com/flowent59/Tesla-Fleet-Key-Manager`, puis actualisez
   la boutique. Ouvrez **Tesla Fleet Key Manager**, cliquez sur **Installer**,
   puis **Démarrer**. La première installation construit actuellement l'image
   localement, ce qui peut prendre quelques minutes.
3. Vérifiez que l'app répond **avant** de configurer le proxy. Depuis un
   ordinateur du réseau local, ouvrez `http://192.168.1.10:8099/health` : une
   réponse doit s'afficher. Sinon, consultez l'onglet **Journal** de l'app ;
   un démarrage réussi s'y termine par `Prêt : l'app répond`.
4. Ouvrez **l'interface Web** (Ingress) en tant qu'administrateur. En source
   automatique, l'absence de clé Home Assistant est normale à ce stade. Ne
   générez pas une paire Standalone pour « corriger » cet état.

   ![Tableau de bord avant la création de la clé](docs/images/etapes-avant-la-cle.png)
5. Saisissez et enregistrez le domaine public choisi à l'étape 2. Si l'option
   `public_domain` est déjà renseignée dans la configuration de l'app,
   elle sert de valeur par défaut ; un domaine enregistré dans l'interface
   prévaut.

## 5. Commencer l'intégration Tesla Fleet de Home Assistant

1. Ouvrez **Paramètres → Appareils et services → Ajouter une intégration →
   Tesla Fleet**, ou utilisez ce
   [lien direct](https://my.home-assistant.io/redirect/config_flow_start?domain=tesla_fleet).
   Si Tesla affiche `redirect_uri is not registered`, voir
   [Erreur redirect_uri](#erreur-redirect_uri).
2. Saisissez le **Client ID** et le **Client Secret** de l'étape 3 dans les
   identifiants d'application HA. Home Assistant **saute cet écran** si des
   identifiants Tesla Fleet sont déjà enregistrés : vérifiez alors que ce sont
   ceux de la bonne application. Connectez-vous à Tesla, choisissez
   **Select All** puis **Allow**, et confirmez le retour vers Home Assistant.
3. Vérifiez la **région** proposée. À la validation de cet écran, le
   [config flow HA](https://github.com/home-assistant/core/blob/dev/homeassistant/components/tesla_fleet/config_flow.py)
   crée ou charge `config/tesla_fleet.key`, puis obtient une authentification
   partenaire.
4. **Avant de valider le domaine dans HA**, revenez dans Key Manager : la clé
   HA doit maintenant être détectable. Effectuez les étapes 6 à 8 pour publier
   et contrôler le PEM. Gardez la fenêtre du flow HA ouverte.
5. Revenez à l'écran **Domain** de HA et saisissez
   `tesla-key.example.com`. HA tente aussitôt l'enregistrement auprès de
   Tesla et compare la clé retournée. Si vous avez déjà validé le domaine et
   reçu une erreur de publication, configurez le proxy puis utilisez le
   formulaire de reprise du flow ; il affiche le PEM et l'URL attendus.

Le flow HA peut afficher le PEM public à copier vers un hébergement classique.
Avec cette app, il est déjà dérivé et servi automatiquement : **n'importez
pas** la clé privée HA dans l'app et ne copiez pas le PEM manuellement.

## 6. Vérifier la source de clé

Dans le tableau de bord, vérifiez que la case **Clé** est verte et affiche *Clé de
Home Assistant* avec son empreinte publique. Le gestionnaire lit
`/homeassistant/tesla_fleet.key` en lecture seule, dérive le PEM en mémoire
et ne copie pas la clé privée dans son dossier. Aucun bouton génération,
rotation, import ou restauration ne doit être nécessaire dans ce parcours.

Si une ancienne paire Standalone existe aussi, comparez les empreintes dans
le panneau de conflit. Si elles sont différentes ou si la paire Standalone
est endommagée, la publication automatique s'arrête : sélectionnez
explicitement **Home Assistant** seulement après avoir confirmé que c'est
bien la clé utilisée par l'intégration HA. Ce choix ne supprime aucune paire.
Le [fonctionnement détaillé des sources](docs/reference.md#overview)
explique la reprise et le retour arrière. Si la clé HA change plus tard, le
tableau de bord demande un acquittement et un nouveau contrôle de la
publication, de l'enregistrement et de l'association.

## 7. Configurer le reverse proxy

L'app ne termine pas TLS. Pour un hôte dédié, publiez un certificat HTTPS
valide et faites suivre **uniquement**
`/.well-known/appspecific/com.tesla.3p.public-key.pem` vers
`http://192.168.1.10:8099`, sans modifier le chemin. Ne transmettez jamais
le port 8100. Sur la route Tesla, retirez authentification, liste d'accès,
challenge WAF/bot, cache et redirection. Une redirection globale HTTP→HTTPS
sur le port 80 reste possible ; le GET HTTPS du PEM doit répondre directement.

Les blocs ci-dessous sont copiés **à l'identique** depuis les
[fichiers proxy testés en CI](tesla_fleet_key_manager/app/proxy_examples/).
Remplacez l'hôte et l'IP dans la copie déployée, pas dans les fichiers du dépôt.

### NPMPlus / Nginx Proxy Manager et Nginx

Dans NPMPlus/NPM :

1. Créez un **Proxy Host** réservé à ce domaine : schéma `http`, l'IP de Home
   Assistant, port `8099`, sans Access List.
2. Activez un certificat valide pour le domaine.
3. Dans l'option *Details* de l'emplacement `/`, mettez `return 404;`.
4. Dans *Advanced*, collez **seulement** le bloc `location = ... { ... }`
   ci-dessous, avec l'IP de Home Assistant. Ne collez pas le `location /` :
   NPMPlus en génère déjà un.

Si votre version ne permet pas ce 404 par défaut, utilisez Nginx classique ou
un autre proxy testé.

Avec Nginx classique, créez un `server` pour le domaine, son certificat TLS
et placez le **bloc complet** dans ce `server`. Validez avec
`nginx -t` puis rechargez Nginx. Testez le PEM et `/` depuis Internet.

```nginx
server {
    listen 443 ssl;
    server_name tesla-key.example.com;
    ssl_certificate /etc/letsencrypt/live/tesla-key.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tesla-key.example.com/privkey.pem;
    # Coller ici le bloc testé ci-dessous.
}
```

Adaptez les chemins du certificat à votre installation. Le certificat et la
clé de TLS du proxy sont distincts de la paire virtuelle Tesla.

```nginx
# Tesla Fleet public key: forward this exact path only, nothing else.
# Nginx: paste inside the dedicated `server { ... }` for tesla-key.example.com.
# NPM/NPMPlus: use only the exact location in Advanced; see DOCS.md for root 404.
# Replace 192.168.1.10 with the IP address of your Home Assistant host.
location = /.well-known/appspecific/com.tesla.3p.public-key.pem {
    proxy_pass http://192.168.1.10:8099;
    proxy_set_header Host $host;
    proxy_redirect off;
    # Tesla must get the key directly: no login, no IP filtering here.
    auth_basic off;
    allow all;
}

# Plain Nginx: deny every other path on this dedicated hostname.
location / { return 404; }
```

### Caddy

Dans le Caddyfile, utilisez ce site dédié puis rechargez Caddy. `handle`
conserve le chemin ; `handle_path` l'enlèverait.
Validez avec `caddy validate --config Caddyfile`.

```caddy
# Tesla Fleet public key: exact path, prefix kept (use `handle`, never `handle_path`).
# Replace 192.168.1.10 with the IP address of your Home Assistant host.
tesla-key.example.com {
	handle /.well-known/appspecific/com.tesla.3p.public-key.pem {
		reverse_proxy 192.168.1.10:8099
	}
	handle {
		# Dedicated hostname: no Home Assistant or dashboard fallback.
		respond 404
	}
}
```

### Traefik

Activez le **file provider**, ajoutez la configuration dynamique ci-dessous
et fournissez un certificat pour l'entryPoint `websecure` (ajoutez votre
`certResolver` sous `tls` si vous utilisez ACME). N'ajoutez pas de route
globale pour ce domaine ; contrôlez que les autres chemins retournent 404.
N'appliquez pas de middleware d'authentification ou de redirection au PEM.

```yaml
# Tesla Fleet public key: Traefik dynamic configuration (file provider).
# Replace tesla-key.example.com and 192.168.1.10 (HA host IP).
# Do not add a catch-all router for this dedicated hostname.
http:
  routers:
    tesla-fleet-key:
      rule: "Host(`tesla-key.example.com`) && Path(`/.well-known/appspecific/com.tesla.3p.public-key.pem`)"
      entryPoints:
        - websecure
      service: tesla-fleet-key
      priority: 1000
      # Add `certResolver: <your resolver>` under tls to use Let's Encrypt.
      tls: {}
  services:
    tesla-fleet-key:
      loadBalancer:
        servers:
          - url: "http://192.168.1.10:8099"
```

### Cloudflare Tunnel

Dans le `config.yml` de `cloudflared`, gardez l'ordre des trois règles
ci-dessous. Le *Public Hostname* et le certificat de bordure doivent couvrir
le domaine. Avec l'interface Zero Trust, utilisez la même expression régulière
de chemin et un service 404 par défaut. Excluez ce chemin de Cloudflare Access,
des challenges WAF/Bot Fight/Under Attack et du cache ; Tesla doit voir le PEM
sans interaction. Testez avec `cloudflared tunnel ingress validate` et
`cloudflared tunnel ingress rule <URL_PEM>`.

```yaml
# Tesla Fleet public key: Cloudflare Tunnel (cloudflared config.yml ingress rules).
# Replace tesla-key.example.com and 192.168.1.10 (HA host IP).
ingress:
  - hostname: tesla-key.example.com
    path: ^/\.well-known/appspecific/com\.tesla\.3p\.public-key\.pem$
    service: http://192.168.1.10:8099
  - hostname: tesla-key.example.com
    service: http_status:404
  - service: http_status:404
```

Dans tous les cas, effectuez les commandes de l'étape 8. Les
[notes proxy détaillées](docs/reference.md#reverse-proxy)
couvrent aussi le domaine partagé et le split DNS.

## 8. Vérifier la publication

1. Dans Key Manager, cliquez sur **Contrôler maintenant** après avoir sauvegardé le
   domaine. Vérifiez que la clé locale P-256, la résolution DNS, le certificat,
   la réponse HTTP et l'empreinte concordent. Un changement de clé ou de
   domaine rend le résultat précédent périmé.
2. Depuis un **réseau extérieur** (par exemple un ordinateur via partage de
   connexion mobile), exécutez :

   ```bash
   curl -sS -D - -o public.pem https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
   curl -sS -o /dev/null -w '%{http_code}\n' https://tesla-key.example.com/
   ```

   La première réponse doit être **200**, sans redirection, avec
   `Content-Type: application/x-pem-file` (un type PEM compatible peut être
   accepté par le diagnostic), un certificat valide et un corps commençant
   par `-----BEGIN PUBLIC KEY-----`. La deuxième commande doit afficher
   **404** sur un hôte dédié. Le diagnostic du tableau de bord compare la
   clé publique téléchargée à la clé dérivée localement et affiche son
   empreinte.
   Le diagnostic avertit aussi si le proxy transmet tout le port 8099.
3. Vérifiez aussi les réponses pour `/health` et `/api/status` sur l'hôte
   public : **404**. N'exposez pas le tableau de bord.

Une fois la clé publiée, le tableau de bord ressemble à ceci :

![Tableau de bord quand la clé est publiée](docs/images/etapes-cle-publiee.png)

Un test lancé **depuis HA** peut suivre un chemin différent de celui de Tesla. Une
entrée AAAA IPv6 non routée ou un tunnel mal configuré peuvent expliquer un écart.
Le test du tableau de bord seul ne prouve pas que Tesla voit le PEM.

### Domaine qui pointe vers le proxy en local

Beaucoup d'installations ont un DNS local (Pi-hole, AdGuard, box, contrôleur de
domaine) qui donne l'IP **privée** du proxy pour ce nom : c'est le *split DNS*. Dans ce
cas, l'app demande l'adresse publique à un DNS public (`1.1.1.1`, puis `8.8.8.8`) et
contrôle cette adresse, comme le ferait Tesla. Elle ne contacte jamais l'adresse privée.

Pour interroger un autre serveur DNS que celui de Home Assistant, saisissez son adresse IP
dans **Avancé → Serveur DNS du contrôle** (par exemple `9.9.9.9`). Le pare-feu doit
laisser sortir le port 53 vers ce serveur. Seul le contrôle est concerné, le DNS de Home
Assistant ne change pas.

| Résultat | Signification | Que faire |
| --- | --- | --- |
| ✓ avec la mention *DNS public* | Votre routeur accepte le NAT loopback : le contrôle est complet | Rien |
| ⚠ *non vérifiable depuis votre réseau* | Le routeur ne permet pas de joindre votre propre IP publique depuis le LAN | Ce n'est **pas une panne**. Contrôlez l'URL en 4G/5G. Activez le NAT loopback si vous voulez une surveillance automatique |
| ✗ *ne pointe pas vers une adresse publique* | Le DNS public ne connaît pas ce nom, ou y met une IP privée | Créez l'enregistrement chez votre fournisseur DNS |

## 9. Terminer l'intégration Tesla Fleet

Validez le domaine dans le flow HA (ou relancez l'étape de registration après
avoir corrigé la publication). Home Assistant utilise ses propres identifiants
partenaire, appelle l'[endpoint register Tesla](https://developer.tesla.com/docs/fleet-api/endpoints/partner-endpoints)
et compare la clé enregistrée à la clé HA. **Aucun partner token ni appel
`curl` d'enregistrement manuel n'est requis dans Key Manager.**

Le tableau de bord ne sait pas si le config flow HA a réussi. Son contrôle
d'enregistrement avec partner token (**Avancé**) est facultatif et ponctuel. Vérifiez
la réussite dans HA. Si HA indique *registration rejected*, contrôlez
l'origine autorisée, le domaine et la région. Pour *public key mismatch*,
comparez l'empreinte HA, l'empreinte publiée et toute ancienne instance sur
le même domaine. Les erreurs 403/404/502 sont détaillées ci-dessous.

## 10. Associer la clé au véhicule

Après la registration, utilisez le QR code ou le lien du flow HA :
`https://www.tesla.com/_ak/tesla-key.example.com` (votre vrai domaine).
Ouvrez-le sur un smartphone avec l'application Tesla et confirmez
l'association pour **chaque véhicule**. Le
[guide Tesla](https://developer.tesla.com/docs/fleet-api/virtual-keys/developer-guide)
permet d'ajouter `?vin=<VIN>` pour cibler un véhicule ; n'inscrivez pas un
vrai VIN dans des captures ou des tickets. Vérifiez la présence de la clé
dans l'écran **Locks / Verrous** du véhicule. Si le navigateur iPhone bloque
le lien, la [documentation HA](https://www.home-assistant.io/integrations/tesla_fleet/)
suggère Safari. La documentation HA signale une exception pour certaines
Model S et Model X fabriquées avant 2021 ; suivez alors son indication.

Validez enfin l'écran du QR code dans Home Assistant : c'est seulement à ce
moment que l'intégration Tesla Fleet est ajoutée.

Une nouvelle clé publique (empreinte différente) peut imposer un nouvel
enregistrement et une nouvelle association. Un simple changement de format
PEM sans changement de clé ne doit pas être traité comme une rotation.

## 11. Vérification finale

- [ ] L'intégration Tesla Fleet apparaît chargée dans Home Assistant et ses
      entités attendues sont disponibles.
- [ ] Le domaine HTTPS public sert le PEM avec HTTP 200 au chemin exact,
      sans authentification ni redirection ; les autres chemins de l'hôte
      dédié répondent 404.
- [ ] Le tableau de bord montre **Home Assistant**, une clé P-256 valide et
      un test public récent avec la bonne empreinte.
- [ ] Le flow HA a terminé l'enregistrement partenaire ; le véhicule montre
      la clé dans **Verrous**.
- [ ] Une commande signée **non destructive**, par exemple **Flash lights**
      sur un véhicule stationné dans un lieu approprié, fonctionne depuis
      Home Assistant si votre véhicule requiert une signature.
- [ ] Aucune clé privée, Client Secret, token ou route administrative n'est
      accessible publiquement. Les sauvegardes HA sont protégées.

## Mode Standalone (avancé)

Réservé à une application Fleet API indépendante ou à un système de signature
qui utilise **exactement la même clé privée** que le gestionnaire. Dans le
tableau de bord, choisissez explicitement **Avancé → Clé → Standalone (avancé)** pour
générer ou importer une paire P-256. Sa clé privée est stockée dans
`/app_configs/<repository>_tesla_fleet_key_manager/keys/private.pem`
(`0600`), séparément de `config/tesla_fleet.key`. Home Assistant Tesla Fleet
ne signe pas automatiquement avec cette paire : ne l'utilisez pas comme
raccourci du parcours normal. Avant un import, comparez l'empreinte de la
paire que votre application utilise déjà.

Le gestionnaire sauvegarde la paire Standalone avant rotation, import de
remplacement ou restauration ; il conserve les cinq dernières sauvegardes.
Conservez une sauvegarde Home Assistant protégée. Restaurer la **même**
empreinte rétablit l'identité précédente ; une nouvelle empreinte peut
nécessiter l'enregistrement partenaire et l'association de chaque véhicule.
Les sauvegardes du gestionnaire ne contiennent **pas** la clé privée HA. Les
[procédures d'import, de réparation et de restauration](docs/reference.md#importing-an-existing-key-pair)
détaillent les validations et les confirmations demandées.

## Sécurité

La clé publique est destinée à être lue par Tesla et n'est pas un secret.
La clé privée HA reste dans sa configuration ; l'app peut la **lire** mais
ne l'écrit pas et ne la sert pas. Le port 8100 ne doit jamais être publié
hors Ingress ; le domaine dédié et son 404 par défaut réduisent les routes
exposées. Protégez les sauvegardes HA, l'accès administrateur, le proxy et le
compte Tesla. Le [modèle de sécurité](SECURITY.md) décrit les limites réelles.

## Au quotidien

Une fois la voiture associée, il n'y a rien à faire. L'app doit rester démarrée :
Tesla relit la clé lors d'un enregistrement ou d'une association.

- **Conseillé :** activez **Démarrage automatique** et **Watchdog** sur la page de l'app.
- **Voyant *Publication* du tableau de bord :** vert, tout va bien. Orange, un contrôle est à
  confirmer ou l'URL n'est pas vérifiable depuis votre réseau. Rouge, la panne est
  confirmée et sa cause est affichée.
- **Si un des deux serveurs de l'app plante,** elle le relance seule, sans couper
  l'autre. Après 3 relances en 10 minutes elle s'arrête en erreur, et le Watchdog
  prend le relais.
- **Après une mise à jour,** vérifiez que l'empreinte affichée n'a pas changé. Si elle
  est identique, il n'y a rien à réenregistrer ni à réassocier.

| Événement | Conséquence | À faire |
| --- | --- | --- |
| Redémarrage de l'app ou de Home Assistant | Aucune, même clé | Rien |
| Changement d'IP publique | L'URL ne répond plus | Mettre à jour le DNS (ou utiliser un DNS dynamique) |
| Changement d'IP de Home Assistant | Erreur 502 | Corriger l'IP dans le proxy ; préférer un bail DHCP réservé |
| Certificat expiré | Tesla refuse l'URL | Réparer le renouvellement automatique du proxy |
| `config/tesla_fleet.key` supprimé ou remplacé | Nouvelle empreinte, commandes refusées | Restaurer le fichier depuis une sauvegarde, ou réenregistrer le domaine et réassocier chaque véhicule |

## Maintenance

- **Sauvegarde/restauration :** sauvegardez HA avant mise à jour ou rotation.
  Une restauration HA doit conserver `tesla_fleet.key` **et** la configuration
  du proxy/domaine. Vérifiez l'empreinte avant de reprendre les commandes.
- **Mise à jour :** suivez les [notes de version](tesla_fleet_key_manager/CHANGELOG.md),
  sauvegardez puis mettez à jour l'app via la boutique. Contrôlez ensuite
  l'état de la clé et le PEM public.
- **Surveillance :** l'app contrôle l'URL publique toutes les
  6 heures (option `monitoring_interval`) et garde l'historique des pannes, des
  changements de clé et du certificat. Elle observe depuis votre réseau et ne
  prouve pas que Tesla peut joindre l'URL. Voir
  [Monitoring](docs/reference.md#monitoring).
- **Notifications :** l'option `mqtt_enabled` crée des entités dans Home Assistant,
  et un blueprint prêt à l'emploi prévient en cas de panne, de certificat bientôt
  expiré ou de nouvelle clé. Voir
  [Home Assistant entities](docs/reference.md#home-assistant-entities-mqtt).
- **Changement de domaine :** modifiez Allowed Origin si nécessaire, le DNS,
  le certificat, le proxy et le domaine dans Key Manager/HA ; refaites la
  registration et l'association suivant les indications du flow Tesla.
- **Changement de clé :** une clé HA différente rend le résultat de diagnostic
  périmé. Vérifiez l'empreinte, la publication, l'enregistrement et la clé dans
  le véhicule avant toute commande.
- **Désinstallation / retour arrière :** exportez une sauvegarde HA protégée
  avant de retirer l'app. Lisez le
  [stockage et la migration](docs/reference.md#key-storage-and-integrity)
  pour identifier les données réellement conservées. L'intégration HA possède
  toujours sa propre clé ; retirer l'app arrête la publication du PEM.
  Pour revenir à une version précédente, restaurez un backup compatible et
  revérifiez l'empreinte avant d'ouvrir le proxy.

## Dépannage

Dans le tableau de bord, la dernière étape de **Mise en service**
propose une aide pour chaque message d'erreur de l'intégration Tesla Fleet, et
**Avancé → Signaler un problème** prépare un rapport anonyme à coller dans une issue.

| Symptôme | Contrôle | Cause probable et correction |
| --- | --- | --- |
| Clé HA absente | Avancez jusqu'à la validation de la région dans le flow HA ; vérifiez `config/tesla_fleet.key` et les logs de l'app | Le flow n'a pas encore créé la clé, ou la lecture est refusée. Redémarrez l'app après correction de l'accès. |
| Conflit de sources | Comparez les deux empreintes et l'état de chaque paire | Une ancienne paire Standalone diffère. Sélectionnez la source qui signe réellement, sans remplacer la clé HA. |
| `redirect_uri is not registered` sur la page Tesla | Suivez [Erreur redirect_uri](#erreur-redirect_uri) | L'adresse de retour n'est pas celle de l'application dont le Client ID est utilisé. |
| ⚠ « non vérifiable depuis votre réseau » | Ouvrez l'URL en 4G/5G | Votre domaine a une adresse locale chez vous : voir [ce cas](#domaine-qui-pointe-vers-le-proxy-en-local). Ce n'est pas une panne. |
| HTTP 404 sur le PEM | Testez `http://HA_IP:8099/.well-known/appspecific/com.tesla.3p.public-key.pem` depuis le LAN et l'URL HTTPS publique | Pas de clé publiable, mauvais chemin ou route proxy absente. Corrigez la source puis le proxy. |
| HTTP 403 / challenge | Inspectez Access List, Cloudflare Access, WAF, Bot Fight et filtres IP | Tesla ne peut pas s'authentifier. Exemptez exactement la route PEM. |
| HTTP 502 / 504 | Suivez [Erreur 502 ou 504](#erreur-502-ou-504) | Le proxy fonctionne, mais l'app ne lui répond pas : app arrêtée, mauvaise IP/port ou pare-feu. |
| Certificat / HTTPS | Testez le nom et la chaîne depuis l'extérieur avec `curl -v` | Certificat expiré, nom absent, chaîne incomplète ou entrée IPv6 incohérente. Corrigez avant registration. |
| Test interne et externe différents | Comparez DNS A/AAAA interne et public, NAT et tunnel | Split DNS ou NAT loopback ; validez depuis un réseau mobile, puis avec Tesla. |
| Public key mismatch | Comparez l'empreinte HA, le PEM servi et le domaine | Ancienne clé en cache/proxy, mauvaise instance ou source Standalone. Publiez la clé HA, désactivez le cache et relancez le flow. |
| Registration rejected | Vérifiez Allowed Origin, domaine HA et région | Origine/domaine incohérent, mauvais compte ou région ; corrigez l'application et recommencez dans HA. |
| Association impossible | Vérifiez la registration, le lien `/_ak/`, le compte Tesla et le véhicule choisi | Lien avec mauvais domaine, application non autorisée ou véhicule non accessible ; retentez depuis l'application Tesla. |
| Commande signée refusée | Vérifiez la clé dans **Verrous** et la même empreinte dans HA/PEM | Clé non associée ou changée. Reprenez registration et association si l'empreinte a changé. |

### Erreur 502 ou 504

Le proxy a bien reçu la requête, mais n'a pas pu joindre l'app. Vérifiez dans
cet ordre :

1. **L'app tourne-t-elle ?** Sa page dans Home Assistant doit la montrer démarrée.
   Si elle est en erreur, lisez son **Journal**. `Segmentation fault` au
   démarrage est un défaut de la version 0.6.0 : installez la dernière version.
2. **Le port répond-il ?** Ouvrez `http://HA_IP:8099/health` depuis le réseau
   local. Sans réponse, vérifiez que le port 8099 est activé dans la
   configuration réseau de l'app.
3. **Le proxy peut-il le joindre ?** Depuis la machine du proxy :

   ```bash
   curl -i http://HA_IP:8099/health
   ```

   Si l'étape 2 fonctionne mais pas celle-ci, un pare-feu ou le réseau bloque.
   Si les deux fonctionnent, corrigez l'IP, le port ou le schéma (`http`, pas
   `https`) dans le proxy.

### Erreur redirect_uri

La page de connexion Tesla affiche `redirect_uri is not registered`. Vérifiez, dans
votre application [Tesla Developer](https://developer.tesla.com/) :

1. **Allowed Redirect URI** contient exactement
   `https://my.home-assistant.io/redirect/oauth` : ni espace, ni `/` final, ni votre
   propre domaine. Si vous avez désactivé *My Home Assistant*, c'est
   `<URL_DE_HOME_ASSISTANT>/auth/external/callback`.
2. L'adresse n'est pas dans le mauvais champ : **Allowed Origin URL** reçoit
   `https://tesla-key.example.com/`, **Allowed Returned URL** reste vide.
3. Le **Client ID** enregistré dans Home Assistant est celui de **cette** application.
   Pour le corriger : **Paramètres → Appareils et services → ⋮ → Identifiants
   d'application**, supprimez l'entrée Tesla Fleet, puis relancez l'intégration.
4. Enregistrez, attendez quelques minutes et recommencez depuis Home Assistant, de
   préférence dans une fenêtre privée.

Lors d'un essai réel, l'erreur a persisté un moment alors que l'adresse affichée était
correcte, puis a disparu. Sa cause exacte n'est pas connue : si tout est juste,
réessayez plus tard avant de recréer l'application.

Pour les états internes, journaux et diagnostics avancés, consultez la
[documentation technique](docs/reference.md#troubleshooting).
