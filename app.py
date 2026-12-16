import argparse
import csv
import getpass
import hashlib
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_STORED, ZipFile

import administration


ROOT = Path(__file__).resolve().parent
DRIVER_FIELDS = ('matricule_conducteur', 'numero_permis')
EDITABLE = ('carte_grise', *DRIVER_FIELDS)
STRUCTURE_CI = 'structure_ci'
ROSTER = ('id', STRUCTURE_CI, 'vehicule')
PROVISIONAL = 'immatriculation_provisoire'
PLATE_FIELDS = ('immatriculation', PROVISIONAL)
DIRECTION = 'direction_principale'
REFERENCE_FIELDS = ('vehicule', STRUCTURE_CI, DIRECTION, *PLATE_FIELDS)
ADMIN_FIELDS = (*REFERENCE_FIELDS, *DRIVER_FIELDS)
DRIVER_LOCKS = {name: f'{name}_verrouille' for name in DRIVER_FIELDS}
ADMIN_PAGE_SIZE = 25
COLUMNS = (*ROSTER, 'immatriculation', PROVISIONAL, 'carte_grise', *DRIVER_FIELDS, 'version')
MAX_CSV = 5 * 1024 * 1024
MAX_SCAN = 10 * 1024 * 1024
MAX_XLSX = 25 * 1024 * 1024
FORMATS = {'application/pdf': 'pdf', 'image/jpeg': 'jpg', 'image/png': 'png'}
DOCUMENTS = {
    'carte-grise': ('scan', 'scan_type', 'piece_jointe', 'CG'),
    'vignette': ('vignette', 'vignette_type', 'vignette_jointe', 'VIG'),
    'recepisse-provisoire': ('recepisse', 'recepisse_type', 'recepisse_joint', 'REC'),
}
VEHICLE_SELECT = '''SELECT id, structure_ci, vehicule, immatriculation, immatriculation_provisoire,
    carte_grise, COALESCE(matricule_conducteur, '') AS matricule_conducteur,
    COALESCE(numero_permis, '') AS numero_permis, COALESCE(direction_principale, '') AS direction_principale,
    matricule_conducteur_verrouille, numero_permis_verrouille, version, scan_type, vignette_type, recepisse_type
    FROM vehicules'''


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE IF NOT EXISTS vehicules (
            id TEXT PRIMARY KEY, structure_ci TEXT NOT NULL,
            vehicule TEXT NOT NULL, immatriculation TEXT NOT NULL DEFAULT '',
            carte_grise TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 1,
            scan BLOB, scan_type TEXT
        )''')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(vehicules)')}
        if 'structure' in columns:
            db.execute('ALTER TABLE vehicules RENAME COLUMN structure TO structure_ci')
        if 'ci' in columns:
            db.execute("""UPDATE vehicules SET structure_ci=CASE WHEN trim(structure_ci)='' THEN trim(ci)
                ELSE trim(structure_ci) || ' / ' || trim(ci) END, version=version+1 WHERE trim(ci)!=''""")
            db.execute('ALTER TABLE vehicules DROP COLUMN ci')
        additions = {PROVISIONAL: "TEXT NOT NULL DEFAULT ''", 'vignette': 'BLOB',
                     'vignette_type': 'TEXT', 'recepisse': 'BLOB', 'recepisse_type': 'TEXT',
                     'matricule_conducteur': 'TEXT', 'numero_permis': 'TEXT', DIRECTION: 'TEXT',
                     'referentiel_corrige': 'INTEGER NOT NULL DEFAULT 0',
                     **{lock: 'INTEGER NOT NULL DEFAULT 0' for lock in DRIVER_LOCKS.values()}}
        for name, definition in additions.items():
            if name not in columns:
                db.execute(f'ALTER TABLE vehicules ADD COLUMN {name} {definition}')
        administration.initialize(db)


def field(value, name, required=False):
    if not isinstance(value, str):
        raise Problem(f'Champ invalide : {name}.')
    value = value.strip()
    maximum = 403 if name == STRUCTURE_CI else 200
    if (required and not value) or len(value) > maximum or any(ord(char) < 32 for char in value):
        raise Problem(f'Champ invalide : {name} ({maximum} caractères maximum).')
    return value


def csv_safe(value):
    if isinstance(value, str) and value.startswith(('=', '+', '-', '@', "'")):
        return "'" + value
    return value


def structure_ci_legacy(structure, ci):
    return ' / '.join(value for value in (field(structure, 'structure'), field(ci, 'ci')) if value)


def normalize_structure_ci(data):
    if STRUCTURE_CI not in data and ('structure' in data or 'ci' in data):
        return {**data, STRUCTURE_CI: structure_ci_legacy(data.get('structure', ''), data.get('ci', ''))}
    return data


def csv_rows(raw, required, exported=False):
    try:
        try:
            content = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            content = raw.decode('cp1252')
        # Excel exports with a semicolon on French installations.
        delimiter = ';' if ';' in content.split('\n', 1)[0] else ','
        reader = csv.DictReader(io.StringIO(content, newline=''), delimiter=delimiter, strict=True)
        headers = [name.strip().lower() for name in (reader.fieldnames or [])]
        headers = [STRUCTURE_CI if name.replace(' ', '') == 'structure/ci' else name for name in headers]
        if len(set(headers)) != len(headers) or not set(required).issubset(headers):
            raise Problem('Colonnes requises : ' + ', '.join(required) + '.')
        reader.fieldnames = headers
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise Problem(f'Ligne {reader.line_num} : nombre de colonnes incorrect.')
            if not any(value.strip() for value in row.values()):
                continue
            if exported:
                row = {name: value[1:] if value.startswith(("''", "'=", "'+", "'-", "'@"))
                       else value for name, value in row.items()}
            yield reader.line_num, row
    except (UnicodeError, csv.Error) as error:
        raise Problem('Fichier CSV illisible.') from error


def load_roster(db, raw):
    return save_roster(db, csv_rows(raw, ('id', 'vehicule')))


def save_roster(db, rows):
    seen = set()
    for line, row in rows:
        try:
            row = normalize_structure_ci(row)
            values = {name: field(row.get(name, ''), name, required=True) for name in ROSTER}
            if values['id'] in seen:
                raise Problem('Identifiant en double.')
            seen.add(values['id'])
            values.update({name: field(row.get(name, ''), name) for name in ('immatriculation', 'carte_grise')})
            values.update({name: field(row[name], name) if name in row else None
                           for name in (PROVISIONAL, *DRIVER_FIELDS, DIRECTION)})
            db.execute('''INSERT INTO vehicules (id, structure_ci, vehicule, immatriculation,
                    carte_grise, immatriculation_provisoire, matricule_conducteur, numero_permis, direction_principale,
                    matricule_conducteur_verrouille, numero_permis_verrouille)
                VALUES (:id, :structure_ci, :vehicule, :immatriculation, :carte_grise,
                    COALESCE(:immatriculation_provisoire, ''), :matricule_conducteur, :numero_permis, :direction_principale,
                    COALESCE(:matricule_conducteur, '') != '', COALESCE(:numero_permis, '') != '')
                ON CONFLICT(id) DO UPDATE SET
                    structure_ci=CASE WHEN referentiel_corrige=0 THEN excluded.structure_ci ELSE vehicules.structure_ci END,
                    vehicule=CASE WHEN referentiel_corrige=0 THEN excluded.vehicule ELSE vehicules.vehicule END,
                    immatriculation_provisoire=CASE WHEN referentiel_corrige=0 AND :immatriculation_provisoire IS NOT NULL
                        THEN :immatriculation_provisoire ELSE vehicules.immatriculation_provisoire END,
                    direction_principale=CASE WHEN referentiel_corrige=0 AND :direction_principale IS NOT NULL
                        THEN :direction_principale ELSE vehicules.direction_principale END,
                    matricule_conducteur=COALESCE(vehicules.matricule_conducteur, :matricule_conducteur),
                    numero_permis=COALESCE(vehicules.numero_permis, :numero_permis),
                    matricule_conducteur_verrouille=vehicules.matricule_conducteur_verrouille OR excluded.matricule_conducteur_verrouille,
                    numero_permis_verrouille=vehicules.numero_permis_verrouille OR excluded.numero_permis_verrouille,
                    version=vehicules.version+1
                WHERE (referentiel_corrige=0 AND (vehicules.structure_ci != excluded.structure_ci
                    OR vehicules.vehicule != excluded.vehicule
                    OR vehicules.immatriculation_provisoire != COALESCE(:immatriculation_provisoire, vehicules.immatriculation_provisoire)
                    OR vehicules.direction_principale IS NOT COALESCE(:direction_principale, vehicules.direction_principale)))
                    OR (vehicules.matricule_conducteur IS NULL AND :matricule_conducteur IS NOT NULL)
                    OR (vehicules.numero_permis IS NULL AND :numero_permis IS NOT NULL)
                    OR (vehicules.matricule_conducteur_verrouille=0 AND excluded.matricule_conducteur_verrouille=1)
                    OR (vehicules.numero_permis_verrouille=0 AND excluded.numero_permis_verrouille=1)''', values)
        except Problem as error:
            raise Problem(f'Ligne {line} : {error}', error.status) from error
    if not seen:
        raise Problem('Le fichier ne contient aucun véhicule.')
    return len(seen)


def prima_rows(path):
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as error:
        raise Problem("Installez openpyxl pour lire l’export Excel de PRIMA.") from error
    from zipfile import BadZipFile

    if path.stat().st_size > MAX_XLSX:
        raise Problem('Le classeur du parc dépasse 25 Mo.')
    required = ('Type', 'Marque', 'Modele', 'Version', 'Immatriculation',
                'Immat. provisoire', 'N° Chassis', 'Structure/CI')
    driver_columns = dict(zip((*DRIVER_FIELDS, DIRECTION), ('Matricule (principal)', 'Permis (principal)', 'Direction (principal)')))
    try:
        workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    except (BadZipFile, InvalidFileException, KeyError, ValueError) as error:
        raise Problem('Le classeur PRIMA est illisible.') from error
    with closing(workbook):
        candidates = []
        for sheet in workbook.worksheets:
            rows = sheet.iter_rows()
            headers = [str(cell.value or '').strip() for cell in next(rows, ())]
            if all(headers.count(name) == 1 for name in required):
                if any(headers.count(name) > 1 for name in driver_columns.values()):
                    raise Problem('Le classeur contient des colonnes conducteur en double.')
                columns = (*required, *(name for name in driver_columns.values() if name in headers))
                candidates.append((rows, {name: headers.index(name) for name in columns}))
        if len(candidates) != 1:
            raise Problem('Le classeur doit contenir une seule feuille avec les colonnes du parc PRIMA.')
        rows, positions = candidates[0]
        for line, row in enumerate(rows, 2):
            cells = {name: row[index] for name, index in positions.items() if index < len(row)}
            if not any(cell.value is not None for cell in cells.values()):
                continue
            if any(cell.data_type in ('f', 'e') for cell in cells.values()):
                raise Problem(f'Ligne {line} : une cellule du parc contient une formule ou une erreur.')
            values = {name: ' '.join(str(cell.value).split()) if cell.value is not None else ''
                      for name, cell in cells.items()}
            plate = values.get('Immatriculation', '')
            provisional = values.get('Immat. provisoire', '')
            chassis = values.get('N° Chassis', '')
            if not any((chassis, plate, provisional)):
                raise Problem(f'Ligne {line} : identifiant de véhicule introuvable.')
            if chassis:
                identity = f'chassis:{chassis}'
            elif plate:
                identity = f'immatriculation:{plate}'
            else:
                identity = f'provisoire:{provisional}'
            vehicle_id = 'P-' + hashlib.sha256(identity.upper().encode()).hexdigest()[:20]
            label = ' '.join(values.get(name, '') for name in ('Type', 'Marque', 'Modele', 'Version')).strip()
            if not label:
                raise Problem(f'Ligne {line} : libellé du véhicule introuvable.')
            yield line, {'id': vehicle_id, STRUCTURE_CI: values.get('Structure/CI') or 'Sans structure / CI',
                         'vehicule': label, 'immatriculation': plate, PROVISIONAL: provisional,
                         **{key: values[column] for key, column in driver_columns.items()
                            if column in values and (values[column] or key == DIRECTION)}}


def document_filename(row, document, mime):
    candidates = (row['immatriculation'], row[PROVISIONAL])
    if document == 'recepisse-provisoire':
        candidates = candidates[::-1]
    safe = (re.sub(r'[^A-Z0-9]', '', value.upper()) for value in (*candidates, row['id']))
    plate = next((value[:80] for value in safe if value), '')
    if not plate:
        plate = 'PRIMA' + hashlib.sha256(row['id'].encode()).hexdigest()[:12].upper()
    return f'{plate}_{DOCUMENTS[document][3]}.{FORMATS[mime]}'


def vehicle_payload(row, admin=False):
    vehicle = dict(row)
    if not admin:
        vehicle.pop(DIRECTION)
    filenames = {}
    for document, (_, content_type, flag, _) in DOCUMENTS.items():
        mime = vehicle.pop(content_type)
        vehicle[flag] = mime in FORMATS
        if vehicle[flag]:
            filenames[document] = document_filename(row, document, mime)
    return {**vehicle, 'noms_justificatifs': filenames}


def vehicles(db, admin=False):
    return [vehicle_payload(row, admin=admin) for row in db.execute(
        VEHICLE_SELECT + ' ORDER BY structure_ci COLLATE NOCASE, vehicule COLLATE NOCASE')]


def selection(db, groups):
    try:
        entries = json.loads(groups) if isinstance(groups, str) else groups
        if not isinstance(entries, list):
            raise ValueError
        keys = set()
        for entry in entries:
            if isinstance(entry, str):
                keys.add(field(entry, STRUCTURE_CI, required=True))
            elif isinstance(entry, list) and len(entry) == 2:
                keys.add(structure_ci_legacy(*entry))
            else:
                raise ValueError
    except (TypeError, ValueError) as error:
        raise Problem('Sélection Structure/CI invalide.') from error
    if not keys:
        raise Problem('Sélectionnez au moins une Structure/CI.')
    return [row for row in vehicles(db) if row[STRUCTURE_CI] in keys]


def export_selection(db, raw):
    scope = json.loads(raw)
    if not isinstance(scope, dict):
        return selection(db, scope)
    entries = scope.get('vehicules')
    if not isinstance(entries, list):
        raise Problem('Liste de véhicules invalide.')
    ids = {field(entry, 'id', required=True) for entry in entries}
    return [row for row in selection(db, scope.get('groupes')) if row['id'] in ids]


def version_number(value):
    if type(value) is int and 0 < value < 2**63 - 1:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,18}', value) and int(value) > 0:
        return int(value)
    raise Problem('Version invalide. Exportez à nouveau la liste.')


def update_vehicle(db, vehicle_id, version, values):
    result = db.execute('''UPDATE vehicules SET carte_grise=?,
        matricule_conducteur=COALESCE(?, matricule_conducteur), numero_permis=COALESCE(?, numero_permis),
        version=version+1 WHERE id=? AND version=?''',
        (*(values.get(name) for name in EDITABLE), vehicle_id, version))
    if result.rowcount != 1:
        raise Problem('Ce véhicule a changé. Actualisez la liste avant de réessayer.', 409)


def validate_reference(data, existing):
    data = normalize_structure_ci(data)
    locked = (*REFERENCE_FIELDS, *(name for name, flag in DRIVER_LOCKS.items() if existing[flag]))
    for name in locked:
        if name in data and field(data[name], name) != (existing.get(name) or ''):
            label = 'Structure/CI' if name == STRUCTURE_CI else name.replace('_', ' ')
            raise Problem(f'Champ réservé à l’administration : {label}.')


def import_updates(db, raw, groups):
    allowed = {row['id']: row for row in selection(db, groups)}
    seen = set()
    updated = 0
    for line, row in csv_rows(raw, ('id', 'carte_grise', 'version'), exported=True):
        try:
            vehicle_id = field(row['id'], 'id', required=True)
            if vehicle_id in seen:
                raise Problem('Identifiant en double.')
            seen.add(vehicle_id)
            existing = allowed.get(vehicle_id)
            if existing is None:
                raise Problem('Ce véhicule ne figure pas dans la sélection.')
            validate_reference(row, existing)
            values = {name: field(row[name], name) for name in EDITABLE if name in row}
            version = version_number(row['version'])
            changes = {name: value for name, value in values.items() if existing[name] != value}
            if changes:
                update_vehicle(db, vehicle_id, version, {'carte_grise': values['carte_grise'], **changes})
                updated += 1
        except Problem as error:
            raise Problem(f'Ligne {line} : {error}', error.status) from error
    if not seen:
        raise Problem('Le CSV ne contient aucune ligne de mise à jour.')
    return updated


def search_admin_vehicles(db, query, offset):
    def searchable(value):
        return ''.join(char for char in unicodedata.normalize('NFD', value.casefold())
                       if not unicodedata.combining(char))

    terms = searchable(query).split()
    columns = ('id', 'vehicule', STRUCTURE_CI, DIRECTION, *PLATE_FIELDS)
    matches = []
    for row in vehicles(db, admin=True):
        description = searchable(' '.join(row[name] for name in columns))
        if all(term in description for term in terms):
            matches.append(row)
    start = min(offset, max(0, len(matches) - 1) // ADMIN_PAGE_SIZE * ADMIN_PAGE_SIZE)
    return {'vehicules': matches[start:start + ADMIN_PAGE_SIZE], 'total': len(matches),
            'debut': start, 'taille': ADMIN_PAGE_SIZE}


def update_admin_vehicle(db, vehicle_id, version, data):
    current = db.execute(VEHICLE_SELECT + ' WHERE id=?', (vehicle_id,)).fetchone()
    if current is None or current['version'] != version:
        raise Problem('Ce véhicule a changé. Actualisez la liste avant de réessayer.', 409)
    data = normalize_structure_ci(data)
    values = {name: field(data.get(name, current[name]), name, required=name in ('vehicule', STRUCTURE_CI))
              for name in ADMIN_FIELDS}
    if all(values[name] == current[name] for name in ADMIN_FIELDS):
        return vehicle_payload(current, admin=True)
    metadata_changed = any(values[name] != current[name] for name in REFERENCE_FIELDS)
    locks = [bool(current[flag] or values[name] != current[name]) for name, flag in DRIVER_LOCKS.items()]
    db.execute('''UPDATE vehicules SET vehicule=?, structure_ci=?, direction_principale=?, immatriculation=?,
        immatriculation_provisoire=?, matricule_conducteur=COALESCE(?, matricule_conducteur),
        numero_permis=COALESCE(?, numero_permis),
        matricule_conducteur_verrouille=?, numero_permis_verrouille=?, referentiel_corrige=referentiel_corrige OR ?,
        version=version+1 WHERE id=?''',
        (*(values[name] for name in REFERENCE_FIELDS),
         *(values[name] if values[name] != current[name] else None for name in DRIVER_FIELDS),
         *locks, metadata_changed, vehicle_id))
    return vehicle_payload(db.execute(VEHICLE_SELECT + ' WHERE id=?', (vehicle_id,)).fetchone(), admin=True)

def scan_type(raw):
    if raw.startswith(b'%PDF-'):
        return 'application/pdf'
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if raw.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    raise Problem('Formats acceptés : PDF, JPG et PNG.')


def suivi_saisies(db):
    groups = [dict(row) for row in db.execute('''SELECT direction_principale AS direction,
        count(*) AS vehicules,
        sum(immatriculation != '') AS immatriculation,
        sum(immatriculation_provisoire != '') AS provisoires,
        sum(coalesce(matricule_conducteur, '') != '') AS matricule_conducteur,
        sum(coalesce(numero_permis, '') != '') AS numero_permis,
        sum(carte_grise != '') AS carte_grise,
        sum(scan IS NOT NULL) AS scan,
        sum(vignette IS NOT NULL) AS vignette,
        sum(immatriculation_provisoire != '' AND recepisse IS NOT NULL) AS recepisse,
        sum((scan IS NOT NULL) + (vignette IS NOT NULL) + (recepisse IS NOT NULL)) AS fichiers
        FROM vehicules GROUP BY direction_principale ORDER BY direction_principale COLLATE NOCASE''')]
    metrics = ('vehicules', 'immatriculation', 'provisoires', 'matricule_conducteur',
               'numero_permis', 'carte_grise', 'scan', 'vignette', 'recepisse', 'fichiers')
    totals = {name: sum(row[name] for row in groups) for name in metrics}
    missing = [row for row in groups if not row['direction']]
    directions = [row for row in groups if row['direction']]
    if missing:
        directions.append({'direction': 'Sans direction', **{name: sum(row[name] for row in missing) for name in metrics}})
    return {'totaux': totals, 'directions': directions}


def write_document_archive(db, output):
    manifest = io.StringIO(newline='')
    writer = csv.writer(manifest, delimiter=';')
    writer.writerow(('id', 'direction', 'Structure/CI', 'vehicule', 'immatriculation',
                     PROVISIONAL, 'type_fichier', 'fichier'))
    rows = db.execute('''SELECT id, direction_principale, structure_ci, vehicule, immatriculation,
        immatriculation_provisoire, scan, scan_type, vignette, vignette_type, recepisse, recepisse_type
        FROM vehicules WHERE scan IS NOT NULL OR vignette IS NOT NULL OR recepisse IS NOT NULL ORDER BY id''')
    with ZipFile(output, 'w', compression=ZIP_STORED) as archive:
        for row in rows:
            folder = hashlib.sha256(row['id'].encode()).hexdigest()[:24]
            for kind, (content, content_type, _, _) in DOCUMENTS.items():
                if row[content] is None:
                    continue
                filename = document_filename(row, kind, row[content_type])
                member = f'vehicules/{folder}/{filename}'
                archive.writestr(member, row[content])
                writer.writerow(map(csv_safe, (row['id'], row[DIRECTION] or 'Sans direction',
                    row[STRUCTURE_CI], row['vehicule'], row['immatriculation'], row[PROVISIONAL], kind, member)))
        archive.writestr('index-justificatifs.csv', manifest.getvalue().encode('utf-8-sig'))


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code='-', size='-'):
        # Keep vehicle identifiers and filters out of access logs.
        self.log_message('%s %s', self.command, code)

    def send_headers(self, mime, size, filename=None, cookie=None):
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(size))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()

    def send_data(self, raw, mime, filename=None, cookie=None):
        self.send_headers(mime, len(raw), filename, cookie)
        self.wfile.write(raw)

    def send_json(self, data, cookie=None):
        self.send_data(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', cookie=cookie)

    def body(self, limit, mime=None):
        if self.headers.get('X-Prima-Request') != '1':
            raise Problem('Requête de modification refusée.', 403)
        if mime and self.headers.get_content_type() != mime:
            raise Problem('Type de requête invalide.', 415)
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError as error:
            raise Problem('Taille de requête invalide.') from error
        if size < 1 or size > limit:
            raise Problem('Fichier vide ou taille maximale dépassée.', 413)
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise Problem('Requête incomplète.')
        return raw

    def dispatch(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        version = query.get('version', [None])[0]
        static = {'/': ('index.html', 'text/html'), '/admin': ('admin.html', 'text/html'),
                  '/app.js': ('app.js', 'text/javascript'), '/admin.js': ('admin.js', 'text/javascript'),
                  '/styles.css': ('styles.css', 'text/css'), '/parc-automobile.webp': ('parc-automobile.webp', 'image/webp')}
        if self.command == 'GET' and url.path in static:
            name, mime = static[url.path]
            if mime.startswith('text/'):
                mime += '; charset=utf-8'
            self.send_data((ROOT / 'web' / name).read_bytes(), mime)
            return

        with closing(connect(self.server.db_path)) as db:
            if url.path.startswith('/api/admin/'):
                return self.handle_admin(db, url.path, query)
            if self.command == 'GET' and url.path == '/api/vehicules':
                return self.send_json(vehicles(db))
            if self.command == 'POST' and url.path in ('/api/export', '/api/import'):
                raw = self.body(MAX_CSV + 256 * 1024 + 1)
                if url.path.endswith('export'):
                    output = io.StringIO(newline='')
                    writer = csv.writer(output, delimiter=';')
                    writer.writerow('Structure/CI' if name == STRUCTURE_CI else name for name in COLUMNS)
                    writer.writerows([csv_safe(row[name]) for name in COLUMNS] for row in export_selection(db, raw))
                    return self.send_data(output.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', 'prima-vehicules.csv')
                scope, separator, csv_data = raw.partition(b'\n')
                if not separator or not csv_data or len(csv_data) > MAX_CSV:
                    raise Problem('Fichier vide ou taille maximale de 5 Mo dépassée.')
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    updated = import_updates(db, csv_data, scope.decode())
                return self.send_json({'updated': updated})

            document = url.path.removeprefix('/api/') if url.path.startswith('/api/') else ''
            if document in DOCUMENTS:
                vehicle_id = field(query.get('id', [''])[0], 'id', required=True)
                return self.handle_document(db, vehicle_id, document, version)
            if url.path == '/api/vehicule' and self.command == 'PUT':
                vehicle_id = field(query.get('id', [''])[0], 'id', required=True)
                data = json.loads(self.body(4096, 'application/json'))
                if not isinstance(data, dict):
                    raise Problem('Données véhicule invalides.')
                values = {'carte_grise': field(data.get('carte_grise'), 'carte_grise')}
                values.update({name: field(data[name], name) for name in DRIVER_FIELDS if name in data})
                current_version = version_number(data.get('version'))
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    current = db.execute(VEHICLE_SELECT + ' WHERE id=?', (vehicle_id,)).fetchone()
                    if current is None or current['version'] != current_version:
                        raise Problem('Ce véhicule a changé. Actualisez la liste avant de réessayer.', 409)
                    validate_reference(data, dict(current))
                    values = {name: value for name, value in values.items()
                              if name == 'carte_grise' or value != current[name]}
                    update_vehicle(db, vehicle_id, current_version, values)
                    row = db.execute(VEHICLE_SELECT + ' WHERE id=?', (vehicle_id,)).fetchone()
                return self.send_json(vehicle_payload(row))
            raise Problem('Ressource introuvable.', 404)

    def handle_admin(self, db, path, query):
        secure = self.server.admin_https
        digest = administration.session_hash(self.headers.get('Cookie', ''))
        if self.command == 'POST' and path == '/api/admin/connexion':
            data = json.loads(self.body(4096, 'application/json'))
            if not isinstance(data, dict) or not all(isinstance(data.get(name), str)
                    and len(data[name]) <= 256 for name in ('identifiant', 'mot_de_passe')):
                raise Problem('Identifiants invalides.')
            with db:
                db.execute('BEGIN IMMEDIATE')
                token, status = administration.sign_in(db, self.client_address[0], data['identifiant'], data['mot_de_passe'])
                if token and digest:
                    db.execute('DELETE FROM admin_sessions WHERE token_hash=?', (digest,))
            if token:
                return self.send_json({'connecte': True}, cookie=administration.session_cookie(token, secure))
            messages = {401: 'Identifiant ou mot de passe incorrect.', 429: 'Trop de tentatives. Réessayez plus tard.',
                        503: 'Le compte administrateur doit être configuré.'}
            raise Problem(messages[status], status)

        if self.command == 'POST' and path == '/api/admin/deconnexion':
            self.body(1)
            with db:
                db.execute('DELETE FROM admin_sessions WHERE token_hash=?', (digest,))
            return self.send_json({'connecte': False}, cookie=administration.session_cookie(None, secure))

        if not administration.signed_in(db, digest):
            raise Problem('Connexion administrateur requise.', 401)
        if self.command == 'GET' and path == '/api/admin/suivi':
            return self.send_json(suivi_saisies(db))
        if self.command == 'GET' and path == '/api/admin/parc':
            search = field(query.get('q', [''])[0], 'recherche')
            offset = query.get('debut', ['0'])[0]
            if not re.fullmatch(r'[0-9]{1,8}', offset):
                raise Problem('Position de recherche invalide.')
            return self.send_json(search_admin_vehicles(db, search, int(offset)))
        if self.command == 'PUT' and path == '/api/admin/vehicule':
            vehicle_id = field(query.get('id', [''])[0], 'id', required=True)
            data = json.loads(self.body(16384, 'application/json'))
            if not isinstance(data, dict):
                raise Problem('Données véhicule invalides.')
            version = version_number(data.get('version'))
            with db:
                db.execute('BEGIN IMMEDIATE')
                updated = update_admin_vehicle(db, vehicle_id, version, data)
            return self.send_json(updated)
        if self.command == 'GET' and path == '/api/admin/justificatifs.zip':
            with tempfile.TemporaryFile() as archive:
                write_document_archive(db, archive)
                size = archive.tell()
                archive.seek(0)
                self.send_headers('application/zip', size, 'PRIMA-justificatifs.zip')
                shutil.copyfileobj(archive, self.wfile, length=1024 * 1024)
            return
        raise Problem('Ressource introuvable.', 404)

    def handle_document(self, db, vehicle_id, document, version):
        content, content_type, _, _ = DOCUMENTS[document]
        if self.command == 'GET':
            row = db.execute(f'''SELECT id, immatriculation, immatriculation_provisoire, {content}, {content_type}
                FROM vehicules WHERE id=?''', (vehicle_id,)).fetchone()
            if row is None or row[content] is None:
                raise Problem('Pièce jointe introuvable.', 404)
            mime = row[content_type]
            return self.send_data(row[content], mime, document_filename(row, document, mime))
        if self.command not in ('PUT', 'DELETE'):
            raise Problem('Ressource introuvable.', 404)
        raw = self.body(MAX_SCAN if self.command == 'PUT' else 1)
        scan, mime = (raw, scan_type(raw)) if self.command == 'PUT' else (None, None)
        current_version = version_number(version)
        with db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT version, immatriculation_provisoire, recepisse IS NOT NULL AS recepisse_joint
                FROM vehicules WHERE id=?''', (vehicle_id,)).fetchone()
            if row is None or row['version'] != current_version:
                raise Problem('Ce véhicule a changé. Actualisez la liste avant de réessayer.', 409)
            if document == 'recepisse-provisoire' and not (row[PROVISIONAL] or row['recepisse_joint']):
                raise Problem('Ce véhicule n’a pas d’immatriculation provisoire.')
            db.execute(f'UPDATE vehicules SET {content}=?, {content_type}=?, version=version+1 WHERE id=?',
                       (scan, mime, vehicle_id))
            updated = db.execute(VEHICLE_SELECT + ' WHERE id=?', (vehicle_id,)).fetchone()
        return self.send_json(vehicle_payload(updated))

    def handle_request(self):
        try:
            self.dispatch()
        except (Problem, UnicodeError, json.JSONDecodeError) as error:
            status = error.status if isinstance(error, Problem) else 400
            self.send_error(status, str(error) if isinstance(error, Problem) else 'Requête invalide.')
        except sqlite3.OperationalError as error:
            self.log_error('SQLite: %s', error)
            self.send_error(503, 'Base momentanément indisponible. Réessayez.')

    def send_error(self, code, message=None, explain=None):
        raw = json.dumps({'error': message or 'Requête refusée.'}, ensure_ascii=True).encode()
        self.send_response(code, self.responses.get(code, ('Error',))[0])
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PUT = do_DELETE = handle_request


def main():
    parser = argparse.ArgumentParser(description='Collecte assurance PRIMA')
    parser.add_argument('--db', type=Path, default=ROOT / 'donnees' / 'prima.sqlite3')
    commands = parser.add_subparsers(dest='command', required=True)
    serve = commands.add_parser('servir')
    serve.add_argument('--hote', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=8016)
    serve.add_argument('--admin-https', action='store_true', help='Cookie administrateur Secure derrière un proxy HTTPS')
    roster = commands.add_parser('charger-parc')
    roster.add_argument('fichier', type=Path)
    configure = commands.add_parser('configurer-admin')
    configure.add_argument('--entree-standard', action='store_true')
    args = parser.parse_args()
    try:
        initialize(args.db)
        if args.command == 'configurer-admin':
            password = sys.stdin.readline().rstrip('\r\n') if args.entree_standard else getpass.getpass('Mot de passe administrateur : ')
            with closing(connect(args.db)) as db, db:
                administration.configure(db, password)
            print(f'Compte {administration.USERNAME} configuré.')
            return
        if args.command == 'charger-parc':
            with closing(connect(args.db)) as db, db:
                if args.fichier.suffix.lower() == '.xlsx':
                    with closing(prima_rows(args.fichier)) as rows:
                        count = save_roster(db, rows)
                else:
                    with args.fichier.open('rb') as file:
                        raw = file.read(MAX_CSV + 1)
                    if len(raw) > MAX_CSV:
                        raise Problem('Le fichier CSV du parc dépasse 5 Mo.')
                    count = load_roster(db, raw)
            print(f'Parc chargé : {count} véhicule(s).')
            return
        with ThreadingHTTPServer((args.hote, args.port), Handler) as server:
            server.db_path = args.db
            server.admin_https = args.admin_https
            print(f'Collecte PRIMA : http://{args.hote}:{server.server_port}', flush=True)
            server.serve_forever()
    except (Problem, OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'{error}\n')
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
