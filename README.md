# pictures-transfer

Vérifier de façon **sûre** qu'une photo existe bien sur une galerie **Piwigo**
auto-hébergée (par exemple sur Raspberry Pi) avant de supprimer son original de
la photothèque **Apple Photos**, pour alléger le stockage iCloud.

## ⚠️ À lire avant toute suppression

- Si iCloud Photos est activé, supprimer une photo de l'app Photos la supprime
  **d'iCloud et de tous vos appareils**. C'est le but (alléger iCloud), mais
  il n'existe pas de suppression « locale seulement ».
- Les photos partent dans **« Récemment supprimés »** : récupérables ~30 jours,
  mais elles **occupent encore du stockage iCloud** tant qu'elles y sont.
- **Faites une sauvegarde indépendante avant toute suppression massive** :
  Piwigo sur un Raspberry Pi n'est pas une sauvegarde redondante.
- Réglez « Réglages → Photos → Optimiser le stockage du Mac » à votre
  convenance : si les originaux ne sont déjà plus sur le Mac, la suppression
  locale libère peu d'espace Mac.

## Comment le script garantit la sécurité

1. Il calcule l'**empreinte MD5** de chaque fichier local exporté.
2. Il interroge l'API Piwigo (`pwg.images.exist`, avec un compte
   **administrateur**) qui confirme, photo par photo, si une photo du serveur a
   exactement la même empreinte : correspondance **octet pour octet**, pas une
   simple comparaison de nom de fichier.
3. Les correspondances par nom de fichier seul (serveur en mode
   `uniqueness_mode=filename`) sont signalées dans le rapport mais **exclues de
   la suppression**, sauf si vous passez `--trust-filename` en connaissance de
   cause.
4. Les photos **absentes de Piwigo** sont explicitement listées comme « à ne
   PAS supprimer ».
5. Le mode par défaut est un **dry-run** : aucun changement sans `--delete`.
6. Avec `--delete`, si plusieurs photos de la photothèque portent le même nom,
   elles sont **ignorées** plutôt que supprimées au hasard.

## Prérequis

- macOS avec l'app Photos (pour la suppression) ; la vérification seule
  fonctionne partout où Python 3 tourne.
- Python 3 (bibliothèque standard uniquement, aucune dépendance à installer).
- Un compte **administrateur** Piwigo (la méthode `pwg.images.exist` est
  réservée aux admins).

## Utilisation

### 1. Exporter les originaux depuis Photos

Dans l'app Photos, sélectionnez les photos concernées puis
**Fichier → Exporter → Exporter les originaux non modifiés** vers un dossier,
par ex. `~/Export-Piwigo`, sans sous-dossier de préférence.

### 2. Vérifier (dry-run, ne supprime rien)

```bash
export PIWIGO_PASSWORD='votre-mot-de-passe'   # ou laissez le script le demander
python3 piwigo_photos_cleaner.py \
  --url https://raspberry/piwigo \
  --folder ~/Export-Piwigo \
  --user admin
```

Le script affiche un résumé (vérifiées par MD5 / par nom seul / absentes) et
écrit un rapport CSV `rapport_piwigo_<date>.csv` : nom, chemin, MD5, statut,
id Piwigo, taille.

### 3. Supprimer après contrôle du rapport

```bash
python3 piwigo_photos_cleaner.py \
  --url https://raspberry/piwigo \
  --folder ~/Export-Piwigo \
  --user admin \
  --delete
```

Le script demande une confirmation (« OUI ») sauf si `--yes` est passé. macOS
demandera d'autoriser le Terminal à contrôler Photos au premier essai.

### Options utiles

| Option | Effet |
| --- | --- |
| `--album "Nom"` | restreint la suppression à cet album de Photos |
| `--ext jpg,png,heic` | limite les extensions traitées |
| `--trust-filename` | permet aussi de supprimer les correspondances par nom seul (déconseillé) |
| `--yes` | saute la confirmation interactive |
| `--report chemin.csv` | chemin personnalisé du rapport |
| `--password` | évite la demande interactive (préférez `PIWIGO_PASSWORD`) |

## Depuis l'iPhone : Raccourci iOS

Le script ci-dessus exige un Mac. Sur iPhone, l'option « suppression après
envoi » de l'app Piwigo existe, mais si sa sélection ne te convient pas, tu
peux construire un **Raccourci** (app Shortcuts) qui fait un cycle précis :
tu choisis exactement les photos, il les envoie à Piwigo, et il ne supprime
**que** celles dont le serveur a confirmé l'enregistrement.

### Préparation

- L'**identifiant numérique de l'album** de destination : ouvre l'album sur le
  site Piwigo, l'id est dans l'URL (`index.php?/category/12` → `12`).
- Un compte **administrateur** Piwigo (`pwg.images.addSimple` est réservé aux
  admins).

### Construction du raccourci (noms des actions en français / anglais)

1. `Sélectionner des photos` / *Select Photos* — active « Sélectionner
   plusieurs ».
2. `Répéter avec chaque` / *Repeat with Each* sur les photos.
3. Avant la boucle, une action `Obtenir le contenu de l'URL` / *Get Contents of
   URL* de connexion :
   - URL : `https://raspberry/piwigo/ws.php?format=json`
   - Méthode : `POST`, Corps : `Formulaire`
   - `method` = `pwg.session.login`, `username` et `password` Piwigo
   - connecte le raccourci via un cookie de session ; mets le mot de passe
     dans le raccourci ou demande-le avec `Demander une saisie`.
4. Dans la boucle, `Obtenir le contenu de l'URL` d'envoi :
   - même URL, méthode `POST`, Corps : `Formulaire`
   - `method` = `pwg.images.addSimple`
   - `category` = l'id d'album préparé plus haut
   - un champ de type **Fichier** nommé `image` = l'élément répété
     (n'ajoute aucune action de conversion/redimensionnement : le fichier
     original est envoyé tel quel)
5. Toujours dans la boucle :
   - `Obtenir la valeur du dictionnaire` sur le résultat, clé `stat`
   - `Si` `stat` `est` `ok` → `Ajouter l'élément répété à` la variable
     `À supprimer`
   - `Sinon` → `Afficher une notification` avec le nom de la photo : elle
     n'est **pas** supprimée, tu la reverras au prochain passage.
6. Après la boucle : `Compter` les éléments de `À supprimer`, puis
   `Supprimer les photos` / *Delete Photos* sur cette variable. iOS demande
   une confirmation avant la suppression ; les photos partent dans
   « Supprimés récemment » (~30 jours).

### Points d'attention

- **Le cookie de session n'existe que pendant l'exécution du raccourci** :
  l'appel de connexion (étape 3) et la boucle doivent rester dans le même
  raccourci.
- **Teste d'abord avec 2-3 photos** et vérifie côté Piwigo (fichier complet,
  ouvrable, bonnes dimensions) avant d'envoyer un gros lot.
- Les contraintes iCloud sont les mêmes que sur Mac : la suppression retire la
  photo d'iCloud et de tous tes appareils, et « Supprimés récemment » compte
  toujours dans le stockage iCloud.
- Les versions récentes de Piwigo (2025) proposent des **clés d'API** dans le
  profil utilisateur : si tu en crées une, ajoute l'en-tête `X-PIWIGO-API` à
  chaque appel et tu peux supprimer l'étape de connexion.

## Résolution de problèmes

- `Erreur Piwigo 403` sur `pwg.images.exist` : le compte utilisé n'est pas
  administrateur.
- Toutes les photos « par nom seul » : votre Piwigo est en
  `uniqueness_mode=filename` ; passez-le en `md5sum`
  (`$conf['uniqueness_mode'] = 'md5sum';` dans `local/config/config.inc.php`)
  pour des vérifications par empreinte, ou recalculez les checksums dans
  l'admin Piwigo (Outils → maintenir la base).
- Photos introuvables dans la photothèque à l'étape `--delete` : le nom exporté
  diffère du nom original (par ex. export avec suffixe) ; comparez le rapport
  avec les noms dans Photos.
