# Collecte assurance PRIMA

Application autonome de collecte des cartes grises, vignettes et récépissés provisoires. Elle utilise Python 3.10 ou plus récent et stocke les saisies et les justificatifs dans `donnees/prima.sqlite3`.

## Démarrage

Si la base contient déjà le parc, démarrer avec `python app.py servir`, puis ouvrir [la collecte PRIMA](http://127.0.0.1:8016). Le serveur utilise le port 8016 par défaut. Pour choisir un autre port, utiliser `python app.py servir --port 8017`.

### Charger un export PRIMA

Le chargement direct de l’export Excel requiert `openpyxl`. Fournir le chemin du classeur comme argument de `charger-parc`.

```powershell
python -m pip install openpyxl
python app.py charger-parc "C:\Users\DELL\Downloads\PRIMA_EXPORT_20261216_083523.xlsx"
```

Le chargement prend toutes les autos et motos de la feuille du parc, quel que soit leur statut. Il reprend la colonne `Structure/CI` comme libellé du groupe et place les lignes vides dans **Sans structure / CI**. La colonne `Immat. provisoire` renseigne le numéro provisoire et ouvre la collecte du récépissé sur la ligne du véhicule. L’identifiant de collecte est dérivé du numéro de châssis, ou de l’immatriculation définitive puis provisoire si le numéro de châssis est absent. Réutiliser le même export conserve les saisies et justificatifs existants. Si un nouveau fichier corrige l’un de ces identifiants source, vérifier le rapprochement des véhicules avant de le charger.

### Charger un CSV du parc

Préparer un CSV avec un identifiant stable et unique par véhicule et une colonne `Structure/CI`. Les colonnes `immatriculation`, `immatriculation_provisoire` et `carte_grise` sont facultatives au chargement initial.

```csv
id;Structure/CI;vehicule;immatriculation;carte_grise
V-001;CI Abidjan;Véhicule 1;;
V-002;CI Bouaké;Véhicule 2;;
```

```powershell
python app.py charger-parc parc.csv
python app.py servir
```

Ouvrir [la collecte PRIMA](http://127.0.0.1:8016). Un nouveau chargement avec les mêmes identifiants actualise la valeur Structure/CI et le libellé selon le fichier source, sous réserve des corrections faites par l’administrateur. Les informations collectées sont conservées. Les anciens CSV à deux colonnes sont acceptés, avec leurs valeurs réunies dans Structure/CI.

## Collecte

- Rechercher un code ou un libellé du champ Structure/CI. Les groupes déjà cochés restent sélectionnés quand la recherche change.
- Dans la sélection, filtrer les véhicules par modèle, numéro d’immatriculation ou identifiant, par type d’immatriculation, ou par information ou justificatif manquant. L’export CSV reprend les véhicules affichés après filtrage.
- Renseigner la référence de carte grise et compléter le matricule ou le numéro de permis lorsque le fichier de référence ne les fournit pas. Les immatriculations, les affectations et les identifiants conducteur repris de l’export sont en lecture seule dans la grille et lors de l’import CSV. Si le numéro définitif manque, le champ affiche le numéro provisoire dans un encadré coloré.
- Dans **Justificatifs**, joindre séparément la carte grise et la vignette, puis le récépissé si une immatriculation provisoire figure sur la ligne. Les PDF, JPG et PNG de 10 Mo maximum sont nommés à partir de l’immatriculation et du type de document. Les suffixes sont `_CG`, `_VIG` et `_REC`. Le récépissé prend le numéro provisoire en priorité. Si le véhicule n’a aucun numéro d’immatriculation, le nom reprend son identifiant PRIMA.
- Exporter la sélection pour travailler dans Excel ou un autre tableur. Importer les colonnes `id`, `immatriculation`, `immatriculation_provisoire`, `carte_grise`, `matricule_conducteur` et `numero_permis` comme du texte pour conserver les zéros initiaux. Garder `id`, `version` et les valeurs de référence intactes. Modifier les champs de saisie puis réimporter en CSV. Une cellule vide efface la valeur du champ lorsqu’il est modifiable. Les justificatifs se gèrent dans la ligne du véhicule.
- Réimporter avec les valeurs Structure/CI concernées sélectionnées. Une erreur annule le lot complet. En cas de conflit de version, réexporter les véhicules concernés et reporter les modifications sur ce nouveau CSV.

Le serveur écoute par défaut sur la machine qui l’héberge. Pour une collecte multi-utilisateur, héberger une seule instance et réserver son accès au réseau privé de l’équipe ou à un accès HTTPS interne. Toute personne pouvant atteindre le service peut lire et modifier les données, y compris les justificatifs. La base SQLite contient les données de collecte et doit être conservée avec les sauvegardes du projet.

## Administration

Ouvrir [Administration PRIMA](http://127.0.0.1:8016/admin). Dans **Suivi**, consulter l’avancement par direction et par champ. Les directions proviennent de `Direction (principal)` dans l’export PRIMA. Les véhicules dont la direction est vide figurent dans **Sans direction**. Dans **Justificatifs**, télécharger le ZIP du parc, avec son `index-justificatifs.csv`.

Dans **Parc**, rechercher le véhicule puis choisir **Modifier** pour corriger son libellé, son affectation, ses immatriculations ou ses identifiants conducteur. Les corrections faites dans l’administration sont conservées lors d’un rechargement de l’export. Après une correction, actualiser la collecte pour voir les données de référence à jour.

Pour initialiser ou remplacer le mot de passe de `admin.prima`, lancer `python app.py configurer-admin` et le saisir à l’invite. Le remplacement révoque les sessions administrateur en cours. Derrière un proxy HTTPS, utiliser `python app.py servir --admin-https` pour activer l’attribut `Secure` du cookie d’administration.
