#!/usr/bin/env python3
"""Vérifie que des photos locales existent bien sur une galerie Piwigo (par
empreinte MD5) avant de supprimer leur original de la photothèque Apple Photos.

Workflow :
  1. Depuis l'app Photos (macOS) : sélectionner les photos puis
     « Fichier > Exporter > Exporter les originaux non modifiés » vers un dossier.
  2. Dry-run :  python3 piwigo_photos_cleaner.py --url https://raspberry/piwigo --folder ~/Export
  3. Contrôler le rapport CSV, puis supprimer :
     python3 piwigo_photos_cleaner.py --url https://raspberry/piwigo --folder ~/Export --delete

La comparaison se fait via la méthode API Piwigo « pwg.images.exist », qui
nécessite un compte administrateur. Une photo n'est considérée comme
vérifiable que si son MD5 correspond octet pour octet à une photo du serveur ;
les correspondances par nom de fichier seul sont signalées mais exclues de la
suppression, sauf si --trust-filename est passé.
"""

import argparse
import csv
import datetime
import getpass
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

API_BATCH_SIZE = 500
READ_CHUNK = 1 << 20
DEFAULT_EXTENSIONS = [".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".mov", ".mp4", ".m4v"]

STATUS_FOUND = "TROUVE_MD5"
STATUS_FILENAME = "TROUVE_NOM_SEUL"
STATUS_MISSING = "ABSENT_PIWIGO"
STATUS_ERROR = "ERREUR"

DELETABLE_STATUSES = {STATUS_FOUND}


class PiwigoError(RuntimeError):
    pass


class PiwigoClient:
    def __init__(self, base_url):
        self.ws_url = base_url.rstrip("/") + "/ws.php"
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def _call(self, params):
        data = urllib.parse.urlencode(params).encode("utf-8")
        request = urllib.request.Request(self.ws_url, data=data)
        try:
            with self.opener.open(request, timeout=120) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise PiwigoError(f"Le serveur a répondu HTTP {exc.code} à {self.ws_url}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise PiwigoError(f"Impossible de joindre {self.ws_url} : {exc}") from exc
        except ValueError as exc:
            raise PiwigoError(f"Réponse non JSON de {self.ws_url}") from exc
        if payload.get("stat") != "ok":
            raise PiwigoError(f"Erreur Piwigo {payload.get('err')} : {payload.get('message', 'inconnue')}")
        return payload.get("result")

    def login(self, username, password):
        self._call(
            {
                "format": "json",
                "method": "pwg.session.login",
                "username": username,
                "password": password,
            }
        )

    def logout(self):
        try:
            self._call({"format": "json", "method": "pwg.session.logout"})
        except PiwigoError:
            pass

    def exist(self, md5_list=None, filename_list=None):
        params = {"format": "json", "method": "pwg.images.exist"}
        if md5_list:
            params["md5sum_list"] = ",".join(md5_list)
        if filename_list:
            params["filename_list"] = ",".join(filename_list)
        result = self._call(params)
        if not isinstance(result, dict):
            raise PiwigoError("Réponse inattendue de pwg.images.exist")
        return result


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Vérifie la présence de photos sur Piwigo (MD5) et supprime "
        "optionnellement les originaux de la photothèque Apple Photos."
    )
    parser.add_argument("--url", required=True, help="URL de la galerie Piwigo, ex. https://raspberry/piwigo")
    parser.add_argument("--folder", required=True, help="dossier des originaux exportés depuis Photos")
    parser.add_argument("--user", default="admin", help="utilisateur Piwigo, administrateur requis (défaut: admin)")
    parser.add_argument(
        "--password",
        help="mot de passe Piwigo (sinon variable d'environnement PIWIGO_PASSWORD, sinon demande interactive)",
    )
    parser.add_argument(
        "--ext",
        help="extensions à traiter, séparées par des virgules (défaut: %s)" % ", ".join(DEFAULT_EXTENSIONS),
    )
    parser.add_argument("--album", help="restreindre la suppression dans Photos à cet album")
    parser.add_argument("--delete", action="store_true", help="supprimer réellement (défaut: dry-run, aucun changement)")
    parser.add_argument("--yes", action="store_true", help="ne pas demander de confirmation avant --delete")
    parser.add_argument(
        "--trust-filename",
        action="store_true",
        help="considérer comme supprimables les correspondances par nom de fichier seul (moins sûr)",
    )
    parser.add_argument("--report", help="chemin du rapport CSV (défaut: rapport_piwigo_<date>.csv)")
    return parser.parse_args(argv)


def collect_files(folder, extensions):
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        raise SystemExit(f"Le dossier {folder} n'existe pas.")
    wanted = {ext.lower() for ext in extensions}
    files = [
        path
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.suffix.lower() in wanted and path.name != ".DS_Store"
    ]
    if not files:
        raise SystemExit(f"Aucun fichier avec les extensions {sorted(wanted)} dans {folder}.")
    return files


def md5_of(path):
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(READ_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def batched(items, size):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def check_against_piwigo(client, records):
    for batch in batched(records, API_BATCH_SIZE):
        result = client.exist(md5_list=[record["md5"] for record in batch])
        if result:
            for record in batch:
                piwigo_id = result.get(record["md5"])
                if piwigo_id:
                    record["status"] = STATUS_FOUND
                    record["piwigo_id"] = piwigo_id
            continue
        filenames = [record["filename"] for record in batch]
        result = client.exist(filename_list=filenames)
        for record in batch:
            piwigo_id = result.get(record["filename"])
            if piwigo_id:
                record["status"] = STATUS_FILENAME
                record["piwigo_id"] = piwigo_id
    return records


def human_size(count_bytes):
    size = float(count_bytes)
    for unit in ["o", "Ko", "Mo", "Go", "To"]:
        if size < 1024 or unit == "To":
            return f"{size:.1f} {unit}"
        size /= 1024


def write_report(path, records):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["filename", "path", "md5", "status", "piwigo_id", "size_bytes"])
        writer.writeheader()
        for record in records:
            writer.writerow(record)


def build_delete_script(filenames, album=None):
    escaped = ", ".join('"%s"' % f.replace("\\", "\\\\").replace('"', '\\"') for f in filenames)
    scope = 'of album "%s"' % album.replace("\\", "\\\\").replace('"', '\\"') if album else ""
    return """
tell application "Photos"
    set output to ""
    repeat with fname in {%s}
        set fname to fname as text
        set matches to (every media item %s whose filename is fname)
        set matchCount to count of matches
        if matchCount is 1 then
            delete item 1 of matches
            set output to output & "DELETED\\t" & fname & linefeed
        else if matchCount is greater than 1 then
            set output to output & "AMBIGUOUS\\t" & fname & linefeed
        else
            set output to output & "NOT_IN_PHOTOS\\t" & fname & linefeed
        end if
    end repeat
    return output
end tell
""" % (escaped, scope)


def delete_in_photos(filenames, album=None):
    script = build_delete_script(filenames, album)
    process = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if process.returncode != 0:
        raise RuntimeError(f"osascript a échoué : {process.stderr.strip()}")
    results = {"DELETED": [], "AMBIGUOUS": [], "NOT_IN_PHOTOS": []}
    for line in process.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[0] in results:
            results[parts[0]].append(parts[1])
    return results


def print_summary(records):
    counts = {}
    total = 0
    for record in records:
        counts[record["status"]] = counts.get(record["status"], 0) + 1
        if record["status"] in DELETABLE_STATUSES:
            total += record["size_bytes"]
    for status in [STATUS_FOUND, STATUS_FILENAME, STATUS_MISSING, STATUS_ERROR]:
        if status in counts:
            label = {
                STATUS_FOUND: "vérifiées par MD5 (supprimables)",
                STATUS_FILENAME: "reconnues par nom de fichier seul (non supprimées)",
                STATUS_MISSING: "absentes de Piwigo (à ne PAS supprimer)",
                STATUS_ERROR: "en erreur",
            }[status]
            print(f"  {counts[status]:5d}  {label}")
    if total:
        print(f"  Volume vérifié par MD5 : {human_size(total)}")


def main(argv=None):
    args = parse_args(argv)
    if args.delete and sys.platform != "darwin":
        raise SystemExit("--delete n'est possible que sur macOS (l'app Photos est requise).")

    password = args.password or os.environ.get("PIWIGO_PASSWORD") or getpass.getpass(
        f"Mot de passe Piwigo pour {args.user} : "
    )
    extensions = [ext.strip().lower() for ext in args.ext.split(",")] if args.ext else DEFAULT_EXTENSIONS

    files = collect_files(args.folder, extensions)
    print(f"{len(files)} fichier(s) à vérifier dans {args.folder}")

    records = []
    for path in files:
        records.append(
            {
                "filename": path.name,
                "path": str(path),
                "md5": md5_of(path),
                "status": STATUS_MISSING,
                "piwigo_id": "",
                "size_bytes": path.stat().st_size,
            }
        )

    client = PiwigoClient(args.url)
    try:
        client.login(args.user, password)
    except PiwigoError as exc:
        raise SystemExit(f"Échec de connexion à Piwigo : {exc}")

    try:
        check_against_piwigo(client, records)
    finally:
        client.logout()

    report_path = args.report or f"rapport_piwigo_{datetime.date.today().isoformat()}.csv"
    write_report(report_path, records)
    print_summary(records)
    print(f"Rapport détaillé : {report_path}")

    deletable_statuses = DELETABLE_STATUSES | ({STATUS_FILENAME} if args.trust_filename else set())
    deletable = [r for r in records if r["status"] in deletable_statuses]
    if not args.delete:
        print("\nDry-run : rien n'a été supprimé. Relancez avec --delete après contrôle du rapport.")
        return

    if not deletable:
        print("\nRien à supprimer (aucune photo vérifiée par MD5).")
        return

    print(
        f"\nATTENTION : la suppression dans l'app Photos retire la photo d'iCloud et de tous vos appareils. "
        f"Les photos restent dans « Récemment supprimés » (~30 jours) et y occupent encore du stockage iCloud."
    )
    if not args.yes:
        answer = input(f"Taper OUI pour supprimer {len(deletable)} élément(s) de la photothèque : ")
        if answer.strip() != "OUI":
            print("Annulé, rien n'a été supprimé.")
            return

    results = delete_in_photos([r["filename"] for r in deletable], album=args.album)
    print(f"  Supprimées (→ Récemment supprimés) : {len(results['DELETED'])}")
    if results["AMBIGUOUS"]:
        print(f"  Ignorées (plusieurs photos portent le même nom) : {len(results['AMBIGUOUS'])}")
        for name in results["AMBIGUOUS"]:
            print(f"    - {name}")
    if results["NOT_IN_PHOTOS"]:
        print(f"  Introuvables dans la photothèque : {len(results['NOT_IN_PHOTOS'])}")
        for name in results["NOT_IN_PHOTOS"]:
            print(f"    - {name}")


if __name__ == "__main__":
    main()
