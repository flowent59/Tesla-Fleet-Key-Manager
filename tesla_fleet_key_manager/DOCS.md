# Tesla Fleet Key Manager

Cette app met en ligne la **clé publique** que Tesla demande pour l'intégration
**Tesla Fleet** de Home Assistant. Vous n'avez **aucune clé à générer** : Home Assistant la
crée, l'app la publie.

**[Ouvrir la page de l'app](https://my.home-assistant.io/redirect/supervisor_ingress/?addon=6a59c99e_tesla_fleet_key_manager)**
pour suivre les étapes. Le [guide pas à pas](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/CONFIGURATION.md)
détaille chacune d'elles.

Dans les exemples, remplacez `tesla-key.example.com` par votre domaine et `192.168.1.10`
par l'adresse IP de Home Assistant.

## Ce qu'il vous faut

- Un nom de domaine, idéalement un sous-domaine réservé à Tesla.
- Un reverse proxy avec un certificat HTTPS valide.
- Un compte Tesla et une application créée sur [developer.tesla.com](https://developer.tesla.com/).

## Mise en route

1. **Domaine public** : enregistrez-le dans la page de l'app.
2. **Reverse proxy** : voir [ci-dessous](#reverse-proxy).
3. **Application Tesla Developer** : créez-la avec
   - *Allowed Origin URL* : `https://tesla-key.example.com/`
   - *Allowed Redirect URI* : `https://my.home-assistant.io/redirect/oauth`
4. **Intégration Tesla Fleet** : ajoutez-la dans Home Assistant et saisissez le Client ID
   et le Client Secret **là, pas dans l'app**. La clé est créée quand vous validez la
   région. **Arrêtez-vous à l'écran du domaine.**
5. **Vérification** : depuis un téléphone en 4G/5G, ouvrez l'adresse ci-dessous. Elle doit
   afficher `-----BEGIN PUBLIC KEY-----`.

   ```text
   https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
   ```

6. **Association** : validez le domaine dans Home Assistant, puis ouvrez le lien affiché
   sur le téléphone qui a l'application Tesla. Recommencez pour chaque véhicule, puis
   validez ce dernier écran dans Home Assistant : c'est lui qui ajoute l'intégration.

## Reverse proxy

Règle unique : transmettre **ce seul chemin** vers le port `8099` de Home Assistant, sans
le modifier. Tout le reste doit répondre 404. Sur ce chemin, pas de mot de passe, pas de
redirection, pas de filtre par pays, pas de protection anti-robot.

La page de l'app affiche ces exemples déjà remplis avec votre domaine.

### Nginx Proxy Manager / NPMplus

1. Créez un **proxy host** pour votre sous-domaine : `http`, IP de Home Assistant, port
   `8099`, sans Access List.
2. Activez un certificat.
3. Dans la roue crantée (*Details*) de la location principale, mettez `return 404;`.
4. Dans **Advanced**, collez uniquement le bloc `location = ...` ci-dessous.

### Nginx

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

Désactivez sur ce chemin Cloudflare Access, *Bot Fight Mode* et les règles de *challenge*.

## Onglet Configuration

Les réglages par défaut conviennent à une installation normale.

| Réglage | À quoi il sert | Par défaut |
| --- | --- | --- |
| Domaine public | Votre domaine, sans `https://`. Celui enregistré dans la page de l'app est prioritaire | vide |
| Langue | `auto`, `fr` ou `en`. `auto` suit le navigateur pour la page et écrit le journal en français | `auto` |
| Contrôle automatique | Nombre d'heures entre deux contrôles de l'adresse. `0` = désactivé | `6` |
| Niveau du journal | Quantité de détails. Mettez `debug` pour chercher une panne | `info` |
| Entités Home Assistant (MQTT) | Crée des capteurs et un bouton dans Home Assistant | désactivé |
| Réglages MQTT | Seulement pour un autre broker que l'app Mosquitto | vides |
| Schéma de l'API | Pour les développeurs. Laisser désactivé | désactivé |

Après une modification, **redémarrez l'app**.

Le port `8099` (onglet *Réseau*) est celui que vise votre reverse proxy.

## La page de l'app

- **État** : la clé est-elle publiée, le certificat est-il valide. **Contrôler maintenant**
  relance la vérification.
- **Mise en service** : les six étapes. Cochez celles que l'app ne peut pas vérifier.
- **Avancé** : inutile en temps normal (source de la clé, serveur DNS du contrôle,
  vérification auprès de Tesla, rapport de problème).

## Être prévenu en cas de panne

1. Installez l'app **Mosquitto** et l'intégration **MQTT**.
2. Activez *Entités Home Assistant (MQTT)* et redémarrez l'app.
3. Importez le modèle d'automatisation :

[![Importer le blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fflowent59%2FTesla-Fleet-Key-Manager%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Ftesla_fleet_key_manager%2Fkey_alerts.yaml)

Vous serez averti d'une panne, d'un certificat proche de l'expiration ou d'un changement
de clé. Avant de désinstaller l'app, désactivez l'option et redémarrez-la une fois.

## Le journal

Après un démarrage réussi, vous devez lire :

```text
[info] Prêt : l'app répond (port 8099 pour Tesla, page via Home Assistant)
```

| Message | Ce que ça veut dire |
| --- | --- |
| `Clé : aucune pour l'instant` | Normal tant que l'intégration Tesla Fleet n'a pas créé la clé |
| `l'adresse publique sert bien la clé` | Tout va bien |
| `La clé publique n'est pas servie correctement` | Panne confirmée : ouvrez la page de l'app pour voir la cause |
| `Demande refusée sur le tableau de bord` | Quelqu'un a visé le port 8100 sans passer par Home Assistant |
| `[error]` | Problème à corriger, le message dit lequel |

## Ça ne marche pas

| Ce que vous voyez | Que faire |
| --- | --- |
| *Pas encore de clé* | Avancez dans l'intégration Tesla Fleet jusqu'à la validation de la région |
| L'adresse répond **404** | Sans clé, c'est normal. Sinon, le chemin n'est pas transmis par le proxy |
| Erreur **502** ou **504** | Le proxy ne joint pas l'app : vérifiez qu'elle est démarrée, l'IP, le port `8099` et `http` |
| Erreur **401**, **403** ou page de connexion | Une protection bloque le chemin (Access List, WAF, Cloudflare) |
| *Non vérifiable depuis votre réseau* | Pas forcément une panne : testez l'adresse en 4G/5G |
| `redirect_uri is not registered` | Vérifiez *Allowed Redirect URI* et le Client ID enregistré dans Home Assistant |
| *Conflit : choisissez une source* | Deux clés différentes existent : choisissez celle qui commande la voiture, dans *Avancé* |

## Sécurité

- Seule la clé **publique** sort sur Internet. Elle n'est pas secrète.
- La clé privée reste dans Home Assistant ; l'app la lit sans la copier.
- La page de l'app n'est accessible que par Home Assistant. Ne pointez **jamais** un proxy
  vers le port `8100`.
- Les sauvegardes Home Assistant contiennent des clés privées : protégez-les.

## Aller plus loin

[Guide complet](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/CONFIGURATION.md) ·
[Référence technique, en anglais](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/docs/reference.md) ·
[Sécurité](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/SECURITY.md) ·
[Signaler un problème](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues)

*English: see the [technical reference](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/docs/reference.md).*
