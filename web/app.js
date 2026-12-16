'use strict';

const byId = (id) => document.getElementById(id);
const selected = new Set();
const drafts = new Map();
const fields = {
  carte_grise: 'Référence carte grise',
  matricule_conducteur: 'Matricule conducteur',
  numero_permis: 'N° de permis',
};
const number = new Intl.NumberFormat('fr');
const filterIds = ['vehicle-search', 'registration-filter', 'details-filter', 'document-filter'];
const registrationFilters = {
  definitive: (row) => Boolean(row.immatriculation),
  provisional: (row) => !row.immatriculation && Boolean(row.immatriculation_provisoire),
  missing: (row) => !row.immatriculation && !row.immatriculation_provisoire,
};
const detailsFilters = {
  card: (row) => !row.carte_grise,
  driver: (row) => !row.matricule_conducteur || !row.numero_permis,
};
const documentFilters = {
  card: (row) => !row.piece_jointe,
  sticker: (row) => !row.vignette_jointe,
  receipt: (row) => Boolean(row.immatriculation_provisoire) && !row.recepisse_joint,
  attached: (row) => row.piece_jointe || row.vignette_jointe || row.recepisse_joint,
};
let vehicles = [];
let visibleVehicles = [];
let busy = false;
let loaded = false;
let matchingGroups = [];

function searchable(value) {
  return value.normalize('NFD').replace(/\p{M}/gu, '').toLocaleLowerCase('fr');
}

function matchesVehicleFilters() {
  const search = searchable(byId('vehicle-search').value.trim());
  const terms = search.split(/\s+/).filter(Boolean);
  const compact = (value) => value.replace(/[^a-z0-9]/g, '');
  const plateSearch = compact(search);
  const registration = registrationFilters[byId('registration-filter').value];
  const details = detailsFilters[byId('details-filter').value];
  const document = documentFilters[byId('document-filter').value];
  return (row) => {
    if (registration && !registration(row)) return false;
    if (details && !details(row)) return false;
    if (document && !document(row)) return false;
    if (!terms.length) return true;
    const plates = [row.immatriculation, row.immatriculation_provisoire].map(searchable);
    const text = searchable(`${row.vehicule} ${row.id} ${plates.join(' ')}`);
    return terms.every((term) => text.includes(term)) ||
      (plateSearch && plates.some((plate) => compact(plate).includes(plateSearch)));
  };
}

function hasVehicleFilters() {
  return filterIds.some((id) => byId(id).value.trim() !== '');
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function notice(message, error = false) {
  const node = byId('notice');
  node.textContent = message;
  node.classList.toggle('error', error);
  node.hidden = !message;
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { 'X-Prima-Request': '1', ...options.headers },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || `La requête a échoué (${response.status}).`);
  }
  return response;
}

function setBusy(value) {
  busy = value;
  byId('refresh').disabled = value;
  byId('export').disabled = value || !visibleVehicles.length;
  byId('import').disabled = value || !selected.size;
  byId('select-all').disabled = value || !matchingGroups.length;
  byId('select-none').disabled = value || !selected.size;
  byId('clear-filters').disabled = value || !hasVehicleFilters();
  for (const id of filterIds) byId(id).disabled = value;
  for (const input of document.querySelectorAll('#choices input, #rows input, #rows button')) {
    input.disabled = value || input.dataset.clean === 'true';
  }
}

async function run(action) {
  if (busy) return;
  setBusy(true);
  notice('');
  try {
    await action();
  } catch (error) {
    notice(error.message, true);
  } finally {
    setBusy(false);
  }
}

function filterInput(label) {
  const container = element('label', '', 'choice');
  const input = element('input');
  input.type = 'checkbox';
  input.dataset.group = label;
  input.addEventListener('change', () => {
    if (input.checked) selected.add(label);
    else selected.delete(label);
    renderTable();
  });
  container.append(input, element('span', label));
  return container;
}

function renderChoices() {
  const activeGroups = new Set(vehicles.map((row) => row.structure_ci));
  for (const key of selected) if (!activeGroups.has(key)) selected.delete(key);

  const search = searchable(byId('group-search').value.trim());
  matchingGroups = [...activeGroups].filter((label) => searchable(label).includes(search));
  byId('choices').replaceChildren(...matchingGroups.map(filterInput));
  byId('search-wrap').hidden = !vehicles.length;
  byId('no-match').hidden = !vehicles.length || matchingGroups.length > 0;
  byId('select-all').textContent = search ? 'Sélectionner les résultats' : 'Tout sélectionner';
  syncChoices();
  setBusy(busy);
}

function syncChoices() {
  for (const input of byId('choices').querySelectorAll('input')) {
    input.checked = selected.has(input.dataset.group);
  }
}

function renderTable() {
  const groupVehicles = vehicles.filter((row) => selected.has(row.structure_ci));
  visibleVehicles = groupVehicles.filter(matchesVehicleFilters());
  const count = visibleVehicles.length;
  syncChoices();
  byId('selected-count').hidden = !selected.size;
  byId('selected-count').textContent = `${number.format(selected.size)} ${selected.size === 1 ? 'groupe' : 'groupes'}`;
  byId('fleet-summary').hidden = !vehicles.length;
  byId('fleet-count').textContent = number.format(vehicles.length);
  byId('vehicle-filters').hidden = !groupVehicles.length;
  let countText = '';
  if (groupVehicles.length) {
    countText = count === groupVehicles.length
      ? `${number.format(count)} ${count === 1 ? 'véhicule' : 'véhicules'} dans la sélection`
      : `${number.format(count)} sur ${number.format(groupVehicles.length)} véhicules affichés`;
  }
  byId('vehicle-count').textContent = countText;
  byId('vehicle-list').hidden = !count;
  byId('empty-state').hidden = count > 0;
  if (!loaded) {
    byId('empty-title').textContent = 'Chargement impossible';
    byId('empty').textContent = 'Actualisez la page pour réessayer.';
  } else if (groupVehicles.length) {
    byId('empty-title').textContent = 'Aucun véhicule ne correspond aux filtres';
    byId('empty').textContent = 'Ajustez les critères ou effacez les filtres.';
  } else {
    byId('empty-title').textContent = vehicles.length ? 'Sélectionnez une valeur Structure/CI' : 'Le parc est vide';
    byId('empty').textContent = vehicles.length ? '' : 'Chargez le fichier du parc pour démarrer la collecte.';
  }
  byId('rows').replaceChildren(...visibleVehicles.map(renderRow));
  setBusy(busy);
}

function updateVisibleRow(tr, row) {
  if (matchesVehicleFilters()(row)) tr.replaceWith(renderRow(row));
  else renderTable();
}

function actionButton(label, handler) {
  const button = element('button', label);
  button.type = 'button';
  button.addEventListener('click', handler);
  return button;
}

function registrationCell(row) {
  const cell = element('td', '', 'registration-cell');
  const label = element('span', 'Immatriculation', 'cell-label');
  label.setAttribute('aria-hidden', 'true');
  const provisionalOnly = !row.immatriculation && Boolean(row.immatriculation_provisoire);
  const display = element('div', '', 'registration-value');
  display.classList.toggle('registration-temporary', provisionalOnly);
  const input = element('input');
  input.type = 'text';
  input.readOnly = true;
  input.value = row.immatriculation || row.immatriculation_provisoire || '';
  input.placeholder = 'Non renseignée';
  const type = provisionalOnly ? 'Immatriculation provisoire' : 'Immatriculation';
  input.setAttribute('aria-label', `${type} — ${row.vehicule} (${row.id})`);
  display.append(input);
  if (provisionalOnly) display.append(element('span', 'Provisoire', 'registration-badge'));
  cell.append(label, display);
  if (row.immatriculation && row.immatriculation_provisoire) {
    cell.append(element('p', `Provisoire : ${row.immatriculation_provisoire}`, 'provisional'));
  }
  return cell;
}

function documentControls(row, tr, label, path, status) {
  const item = element('div', '', 'document-item');
  const name = element('span', label, 'document-name');
  const files = element('div', '', 'files');
  const fileInput = element('input');
  fileInput.type = 'file';
  fileInput.accept = '.pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png';
  fileInput.hidden = true;
  const filePath = `/api/${path}?${new URLSearchParams({ id: row.id })}`;
  const saveFile = async (method, body) => {
    const oldVersion = row.version;
    const response = await request(`${filePath}&version=${oldVersion}`, { method, body });
    Object.assign(row, await response.json());
    const draft = drafts.get(row.id);
    if (draft?.version === oldVersion) draft.version = row.version;
    updateVisibleRow(tr, row);
    notice(method === 'PUT' ? `${row.noms_justificatifs?.[path] ?? label} enregistré.` : `${label} · fichier retiré.`);
  };
  fileInput.addEventListener('change', () => {
    const file = fileInput.files[0];
    fileInput.value = '';
    if (file) run(() => saveFile('PUT', file));
  });
  const upload = actionButton(row[status] ? 'Remplacer' : 'Joindre', () => fileInput.click());
  upload.setAttribute('aria-label', `${upload.textContent} · ${label} · ${row.vehicule} (${row.id})`);
  files.append(upload, fileInput);
  if (row[status]) {
    const filename = row.noms_justificatifs?.[path];
    const download = element('a', filename || 'Télécharger', 'document-link');
    download.href = filePath;
    if (filename) download.download = filename;
    download.setAttribute('aria-label', `Télécharger ${filename ?? label} · ${row.vehicule} (${row.id})`);
    const remove = actionButton('Retirer', () => {
      if (window.confirm(`Retirer le fichier « ${label} » pour ${row.vehicule} ?`)) run(() => saveFile('DELETE', '1'));
    });
    remove.setAttribute('aria-label', `Retirer · ${label} · ${row.vehicule} (${row.id})`);
    files.append(download, remove);
  }
  item.append(name, files);
  return item;
}

function renderRow(row) {
  const tr = element('tr');
  const vehicle = element('td', '', 'vehicle-name');
  vehicle.append(element('strong', row.vehicule), element('div', row.id, 'muted'));
  const organization = element('td', '', 'vehicle-group');
  organization.textContent = row.structure_ci;

  const save = actionButton('Enregistrer', () => run(async () => {
    const draft = drafts.get(row.id);
    const response = await request(`/api/vehicule?${new URLSearchParams({ id: row.id })}`, {
      method: 'PUT', body: JSON.stringify(draft), headers: { 'Content-Type': 'application/json' },
    });
    Object.assign(row, await response.json());
    drafts.delete(row.id);
    updateVisibleRow(tr, row);
    notice(`Saisie enregistrée pour ${row.vehicule}.`);
  }));
  save.className = 'save';
  const reset = actionButton('Annuler', () => {
    drafts.delete(row.id);
    tr.replaceWith(renderRow(row));
  });
  const controls = element('td', '', 'row-controls');
  const buttons = element('div', '', 'actions');
  buttons.append(save, reset);
  controls.append(buttons);

  const updateButtons = () => {
    const draft = drafts.get(row.id);
    const stale = draft && draft.version !== row.version;
    save.dataset.clean = String(!draft || Boolean(stale));
    save.disabled = busy || save.dataset.clean === 'true';
    reset.hidden = !draft;
    reset.title = stale ? 'Annuler le brouillon pour repartir de la version actualisée' : '';
    if (stale && !controls.querySelector('p')) {
      controls.append(element('p', 'Version modifiée. Annulez le brouillon puis reprenez la saisie.', 'muted'));
    }
  };

  const renderField = (name, alwaysLabel = false) => {
    const field = element('div', '', 'entry-field');
    const input = element('input');
    const locked = Boolean(row[`${name}_verrouille`]);
    input.type = 'text';
    input.readOnly = locked;
    input.value = locked ? row[name] : drafts.get(row.id)?.[name] ?? row[name] ?? '';
    input.maxLength = 200;
    const label = fields[name];
    input.setAttribute('aria-label', `${label} — ${row.vehicule} (${row.id})`);
    if (locked) input.title = 'Donnée de référence modifiable dans l’administration.';
    else input.addEventListener('input', () => {
      const entries = Object.keys(fields).filter((key) => !row[`${key}_verrouille`]).map((key) => [key, row[key] ?? '']);
      const draft = drafts.get(row.id) || { version: row.version, ...Object.fromEntries(entries) };
      draft[name] = input.value;
      if (draft.version === row.version && entries.every(([key, value]) => draft[key] === value)) drafts.delete(row.id);
      else drafts.set(row.id, draft);
      updateButtons();
    });
    const visibleLabel = element('span', label, alwaysLabel ? 'entry-label' : 'cell-label');
    visibleLabel.setAttribute('aria-hidden', 'true');
    field.append(visibleLabel, input);
    return field;
  };
  const registration = registrationCell(row);
  const registrationCard = element('td');
  registrationCard.append(renderField('carte_grise'));
  const driver = element('td', '', 'driver-cell');
  driver.append(renderField('matricule_conducteur', true), renderField('numero_permis', true));

  const fileCell = element('td', '', 'file-cell');
  fileCell.append(documentControls(row, tr, 'Carte grise', 'carte-grise', 'piece_jointe'),
    documentControls(row, tr, 'Vignette', 'vignette', 'vignette_jointe'));
  if (row.immatriculation_provisoire || row.recepisse_joint) {
    fileCell.append(documentControls(row, tr, 'Récépissé provisoire', 'recepisse-provisoire', 'recepisse_joint'));
  }
  tr.append(vehicle, organization, registration, registrationCard, driver, fileCell, controls);
  updateButtons();
  return tr;
}

async function refresh() {
  const response = await request('/api/vehicules');
  vehicles = await response.json();
  loaded = true;
  renderChoices();
  renderTable();
}

const scope = () => JSON.stringify([...selected]);

byId('refresh').addEventListener('click', () => run(refresh));
byId('group-search').addEventListener('input', renderChoices);
for (const id of filterIds) byId(id).addEventListener(id === 'vehicle-search' ? 'input' : 'change', renderTable);
byId('clear-filters').addEventListener('click', () => {
  for (const id of filterIds) byId(id).value = '';
  renderTable();
  byId('vehicle-search').focus();
});
byId('select-all').addEventListener('click', () => {
  for (const key of matchingGroups) selected.add(key);
  renderTable();
});
byId('select-none').addEventListener('click', () => {
  selected.clear();
  renderTable();
});
byId('export').addEventListener('click', () => run(async () => {
  const body = JSON.stringify({ groupes: [...selected], vehicules: visibleVehicles.map((row) => row.id) });
  const response = await request('/api/export', { method: 'POST', body });
  const url = URL.createObjectURL(await response.blob());
  const link = element('a');
  link.href = url;
  link.download = 'prima-vehicules.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}));
byId('import').addEventListener('click', () => byId('import-file').click());
byId('import-file').addEventListener('change', () => {
  const input = byId('import-file');
  const file = input.files[0];
  input.value = '';
  if (file) run(async () => {
    const body = new Blob([scope(), '\n', file]);
    const response = await request('/api/import', { method: 'POST', body });
    const { updated } = await response.json();
    try {
      await refresh();
    } catch (error) {
      throw new Error(`Import enregistré (${updated} véhicule(s)). Actualisation échouée. ${error.message}`);
    }
    notice(`${updated} véhicule(s) mis à jour.`);
  });
});

window.addEventListener('beforeunload', (event) => {
  if (drafts.size) event.preventDefault();
});
run(async () => {
  try {
    await refresh();
  } catch (error) {
    renderTable();
    throw error;
  }
});
