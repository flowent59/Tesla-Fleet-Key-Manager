"""Readable log for the app's *Log* tab.

The messages are written in English in the code. They are shown in French unless
the ``language`` option is ``en``. ``tests/test_journal.py`` fails when a message
has no French text. Exception traces and server internals stay in English.
"""
from __future__ import annotations

import copy
import logging
import os

LEVELS = {"DEBUG": "debug", "INFO": "info", "WARNING": "warn", "ERROR": "error",
          "CRITICAL": "error"}

# English message (or word passed to a message) -> French.
FRENCH = {
    # Start and stop
    "Key: %s": "Clé : %s",
    "read from Home Assistant": "celle de Home Assistant",
    "standalone key of the app": "clé propre à l'app",
    "none yet (Home Assistant creates it with the Tesla Fleet integration)":
        "aucune pour l'instant (l'intégration Tesla Fleet de Home Assistant la crée)",
    "needs attention, open the app's page (%s)":
        "à vérifier, ouvrez la page de l'app (%s)",
    "Public domain: %s": "Domaine public : %s",
    "not set yet (save it in the app's page)":
        "pas encore renseigné (enregistrez-le dans la page de l'app)",
    "Dashboard stopped": "Page de l'app arrêtée",
    # Checks of the public address
    "Check of %s: %s (%s)": "Contrôle de %s : %s (%s)",
    "the public address serves the key": "l'adresse publique sert bien la clé",
    "cannot be checked from your network": "non vérifiable depuis votre réseau",
    "the local key is not ready": "la clé locale n'est pas prête",
    "FAILED": "ÉCHEC",
    "all steps ok": "toutes les étapes sont bonnes",
    "<invalid domain>": "<domaine non valide>",
    "Automatic monitoring is off": "Contrôle automatique désactivé",
    "Monitoring check failed (%s)": "Le contrôle automatique a échoué (%s)",
    "The published key changed: %s": "La clé publiée a changé : %s",
    "The public key is served correctly again":
        "La clé publique est de nouveau servie correctement",
    "The public key is not served correctly (%s, 2 checks in a row)":
        "La clé publique n'est pas servie correctement (%s, 2 contrôles de suite)",
    "The HTTPS certificate expires on %s": "Le certificat HTTPS expire le %s",
    "The chosen DNS server did not answer (%s)": "Le serveur DNS choisi n'a pas répondu (%s)",
    "Public DNS lookup failed (%s)": "La recherche sur le DNS public a échoué (%s)",
    "%s does not answer on one of its addresses, trying another":
        "%s ne répond pas sur l'une de ses adresses, essai d'une autre",
    "Public URL check for %s stopped: %s": "Contrôle de %s interrompu : %s",
    "Public URL check for %s timed out": "Contrôle de %s : délai dépassé",
    "Public URL check for %s failed: %s": "Contrôle de %s en échec : %s",
    "Tesla registration check for %s (%s): %s": "Vérification auprès de Tesla pour %s (%s) : %s",
    "Tesla registration check (%s): %s": "Vérification auprès de Tesla (%s) : %s",
    # Security
    "Rejected dashboard request from %s: only Home Assistant Ingress is allowed":
        "Demande refusée sur le tableau de bord, venant de %s : "
        "seul Home Assistant y a accès",
    "Unexpected error %s on %s %r": "Erreur inattendue %s sur %s %r",
    # Keys
    "Generating new EC prime256v1 key pair": "Création d'une nouvelle paire de clés",
    "Key pair generated successfully (fingerprint %s)": "Clés créées (empreinte %s)",
    "Key already exists (fingerprint %s), skipping generation":
        "Une clé existe déjà (empreinte %s), rien n'est créé",
    "Imported key is the key already in use (fingerprint %s)":
        "La clé importée est déjà celle utilisée (empreinte %s)",
    "Existing key pair imported (fingerprint %s)": "Paire de clés importée (empreinte %s)",
    "Public key rebuilt from the private key (fingerprint %s)":
        "Clé publique reconstruite à partir de la clé privée (empreinte %s)",
    "Key source changed from %s to %s (HA fingerprint %s, standalone fingerprint %s)":
        "Source de la clé changée de %s à %s (empreinte HA %s, empreinte de l'app %s)",
    "Home Assistant public key fingerprint changed":
        "La clé de Home Assistant a changé (nouvelle empreinte)",
    "Completed a key update that was interrupted after its commit point":
        "Un changement de clé interrompu a été terminé",
    "Discarded a key update that was interrupted before its commit point":
        "Un changement de clé interrompu a été annulé",
    "Key backup %s created (%s)": "Sauvegarde de clé %s créée (%s)",
    "Old key backup %s removed (keeping %d)": "Ancienne sauvegarde %s supprimée (%d conservées)",
    "Key backup %s restored (fingerprint %s)": "Sauvegarde %s restaurée (empreinte %s)",
    "Key backup failed (%s): the key was not changed":
        "La sauvegarde de la clé a échoué (%s) : la clé n'a pas été modifiée",
    "Removed an incomplete key backup left by an interruption":
        "Une sauvegarde de clé incomplète a été supprimée",
    "Key store is not healthy: state=%s problem=%s":
        "Les fichiers de clé ont un problème : état=%s, cause=%s",
    "Private key permissions were %o, reset to %o":
        "Droits de la clé privée corrigés (%o remplacés par %o)",
    "Private key permissions are %o and cannot be reset (%s)":
        "Les droits de la clé privée (%o) ne peuvent pas être corrigés (%s)",
    "Could not chmod %s": "Impossible de protéger le dossier %s",
    # Files
    "Cannot read %s (%s)": "Lecture de %s impossible (%s)",
    "Cannot save %s (%s)": "Enregistrement de %s impossible (%s)",
    "Cannot read %s (%s): starting afresh": "Lecture de %s impossible (%s) : on repart de zéro",
    "Ignoring an unreadable %s": "Fichier %s illisible, ignoré",
    "Ignoring an invalid saved domain in %s": "Domaine enregistré non valide dans %s, ignoré",
    "Ignoring an invalid saved DNS server in %s":
        "Serveur DNS enregistré non valide dans %s, ignoré",
    "Cannot read %s (%s): using defaults":
        "Lecture de %s impossible (%s) : réglages par défaut utilisés",
    "Cannot load translations %s (%s)": "Traductions %s illisibles (%s)",
    # Migration from 1.0.0
    "Keys already migrated (fingerprint %s); the legacy copy in %s is no "
    "longer used and can be deleted once you are satisfied":
        "Clés déjà reprises (empreinte %s) ; l'ancienne copie dans %s ne sert plus "
        "et peut être supprimée",
    "Legacy keys in %s (fingerprint %s) differ from the current keys "
    "(state %s, fingerprint %s): nothing was changed":
        "Les anciennes clés dans %s (empreinte %s) diffèrent des clés actuelles "
        "(état %s, empreinte %s) : rien n'a été modifié",
    "Keys migrated from %s to %s (state %s, fingerprint %s). The legacy folder "
    "was left untouched as a rollback copy.":
        "Clés reprises de %s vers %s (état %s, empreinte %s). "
        "L'ancien dossier est conservé tel quel.",
    "Key migration failed: %s. The add-on stops to avoid running without your "
    "keys; the legacy files in %s are untouched.":
        "Reprise des anciennes clés impossible : %s. L'app s'arrête pour ne pas "
        "tourner sans vos clés ; les fichiers de %s sont intacts.",
    "Key store check: %s": "Vérification des fichiers de clé : %s",
    "no_legacy": "aucune ancienne clé à reprendre",
    "already_migrated": "anciennes clés déjà reprises",
    "migrated": "anciennes clés reprises",
    "conflict": "anciennes clés différentes, rien n'est modifié",
    # MQTT
    "Supervisor MQTT service not available (%s)": "Service MQTT du Supervisor absent (%s)",
    "MQTT session ended (%s)": "Session MQTT terminée (%s)",
    "MQTT: connected, Home Assistant entities are published":
        "MQTT : connecté, les entités sont créées dans Home Assistant",
    "MQTT: %s, retrying every %d s": "MQTT : %s, nouvel essai toutes les %d s",
    "no broker (install the Mosquitto app or set mqtt_host)":
        "aucun broker (installez l'app Mosquitto ou renseignez mqtt_host)",
    "the broker refused the user name or password":
        "le broker refuse l'utilisateur ou le mot de passe",
    "the broker cannot be reached": "le broker est injoignable",
    "MQTT: Home Assistant entities removed (mqtt_enabled is off)":
        "MQTT : entités retirées de Home Assistant (option désactivée)",
}


def french() -> bool:
    return os.environ.get("LANGUAGE", "auto").strip().lower() != "en"


def text(message: str) -> str:
    return FRENCH.get(message, message) if french() else message


class Readable(logging.Filter):
    """Translate what one handler writes, and add the short level name of run.sh.

    A copy of the record is changed: other handlers keep the original.
    """

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        record = copy.copy(record)
        record.level = LEVELS.get(record.levelname, record.levelname.lower())
        if french():
            if isinstance(record.msg, str):
                record.msg = FRENCH.get(record.msg, record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(
                    FRENCH.get(arg, arg) if isinstance(arg, str) else arg
                    for arg in record.args)
        return record


def setup(level: int) -> None:
    """Configure the root logger, once per process."""
    logging.basicConfig(level=level, format="[%(level)s] %(message)s")
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, Readable) for f in handler.filters):
            handler.addFilter(Readable())
