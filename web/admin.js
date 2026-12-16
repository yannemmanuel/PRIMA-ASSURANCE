'use strict';

const byId = (id) => document.getElementById(id);
const format = new Intl.NumberFormat('fr');
const percent = new Intl.NumberFormat('fr', { style: 'percent', maximumFractionDigits: 0 });
const metrics = [
  ['immatriculation', 'Immatriculation'],
  ['matricule_conducteur', 'Matricule'],
  ['numero_permis', 'N° de permis'],
  ['carte_grise', 'Référence carte grise'],
  ['scan', 'Carte grise jointe'],
  ['vignette', 'Vignette jointe'],
  ['recepisse', 'Récépissé joint', 'provisoires'],
];
const viewTitles = new Map([
  ['suivi', 'Suivi de la collecte'],
  ['parc', 'Parc automobile'],
  ['justificatifs', 'Justificatifs'],
]);
let directions = [];
let currentView = '';
let sessionRevision = 0;
let parcQuery = '';
let parcOffset = 0;
let parcPageSize = 25;
let parcRequest = 0;
let editedVehicle = null;
byId('direction-metric').append(new Option('Toutes les informations', 'all'),
  ...metrics.map(([key, label]) => new Option(label, key)));
byId('direction-metric').value = 'scan';

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, options = {}) {
  const response = await fetch(`/api/admin/${path}`, {
    ...options,
    headers: { 'X-Prima-Request': '1', ...options.headers },
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || 'La requête a échoué.');
    error.status = response.status;
    throw error;
  }
  return data;
}

function message(id, value) {
  const node = byId(id);
  node.textContent = value;
  node.hidden = !value;
}

function showLogin(value = '') {
  sessionRevision++;
  currentView = '';
  parcRequest++;
  byId('parc-results').replaceChildren();
  byId('parc-search').reset();
  byId('parc-editor').reset();
  if (byId('parc-dialog').open) byId('parc-dialog').close();
  editedVehicle = null;
  parcQuery = '';
  parcOffset = 0;
  byId('dashboard').hidden = true;
  byId('login-panel').hidden = false;
  directions = [];
  byId('directions').replaceChildren();
  byId('summary').replaceChildren();
  byId('field-progress').replaceChildren();
  byId('document-progress').replaceChildren();
  byId('direction-search').value = '';
  message('login-message', value);
}

function renderAdminView(focus = false) {
  if (byId('dashboard').hidden) return;
  const fragment = window.location.hash.slice(1);
  const view = viewTitles.has(fragment) ? fragment : 'suivi';
  if (view === currentView) return;
  currentView = view;
  const heading = byId('dashboard-title');
  heading.textContent = viewTitles.get(view);
  for (const link of byId('admin-nav').querySelectorAll('a')) {
    if (link.dataset.view === view) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
  for (const panel of document.querySelectorAll('[data-admin-page]')) {
    panel.hidden = panel.dataset.adminPage !== view;
  }
  message('dashboard-message', '');
  if (focus) {
    window.scrollTo(0, 0);
    heading.focus({ preventScroll: true });
  }
  if (view === 'parc') {
    message('parc-notice', '');
    loadParc(parcOffset);
  }
}

function summaryCard(label, value, note, featured = false) {
  const card = element('article', '', 'admin-stat');
  card.classList.toggle('admin-stat-featured', featured);
  card.append(element('span', label), element('strong', format.format(value)));
  if (note) card.append(element('p', note));
  return card;
}

function progressBar(value, limit, label) {
  const progress = element('progress', '');
  progress.max = limit;
  progress.value = value;
  progress.setAttribute('aria-label', label);
  return progress;
}

function formatCount(value, limit) {
  return `${format.format(value)} / ${format.format(limit)}`;
}

function progressButton([key, label, target = 'vehicules'], totals) {
  const button = element('button', '', 'progress-item');
  button.type = 'button';
  button.dataset.metric = key;
  const limit = totals[target];
  const count = totals[key];
  button.append(element('span', label, 'progress-name'), element('span',
    limit ? `${formatCount(count, limit)} · ${percent.format(count / limit)}` : 'Sans objet', 'progress-value'));
  if (limit) {
    const bar = progressBar(count, limit, label);
    bar.setAttribute('aria-hidden', 'true');
    button.append(bar);
  }
  button.addEventListener('click', () => {
    byId('direction-metric').value = key;
    renderDirections();
    byId('direction-title').focus();
  });
  return button;
}

function normalize(value) {
  return value.normalize('NFD').replace(/\p{M}/gu, '').toLocaleLowerCase('fr');
}

function renderDirections() {
  const search = normalize(byId('direction-search').value.trim());
  const matches = directions.filter((row) => normalize(row.direction).includes(search));
  const key = byId('direction-metric').value;
  const metric = metrics.find(([name]) => name === key);
  const target = metric?.[2] || 'vehicules';
  byId('direction-sort-field').hidden = !metric;
  byId('direction-columns').closest('.admin-table').classList.toggle('is-overview', !metric);
  for (const button of document.querySelectorAll('.progress-item')) {
    button.setAttribute('aria-pressed', String(button.dataset.metric === key));
  }
  const order = byId('direction-sort').value;
  if (metric && order === 'remaining') {
    matches.sort((a, b) => (b[target] - b[key]) - (a[target] - a[key]));
  } else if (metric && order === 'progress') {
    const ratio = (row) => row[target] ? row[key] / row[target] : 2;
    matches.sort((a, b) => ratio(a) - ratio(b));
  }
  byId('direction-count').textContent = `${format.format(matches.length)} ${matches.length === 1 ? 'groupe' : 'groupes'}`;
  const labels = metric ? ['Direction', 'Renseigné', 'Restant', 'Progression']
    : ['Direction', 'Parc', ...metrics.map(([, name]) => name)];
  const headings = element('tr', '');
  for (const label of labels) {
    const heading = element('th', label);
    heading.scope = 'col';
    headings.append(heading);
  }
  byId('direction-columns').replaceChildren(headings);
  const rows = matches.map((row) => {
    const line = element('tr', '');
    const name = element('th', row.direction);
    name.scope = 'row';
    line.append(name);
    if (metric && row[target]) {
      const limit = row[target];
      const amount = row[key];
      const progress = element('td', '', 'direction-progress');
      progress.append(progressBar(amount, limit, `Progression · ${row.direction}`),
        element('span', percent.format(amount / limit), 'admin-numeric'));
      line.append(element('td', formatCount(amount, limit), 'admin-numeric'),
        element('td', format.format(limit - amount), 'admin-numeric'), progress);
    } else if (metric) {
      const cell = element('td', 'Sans objet', 'admin-not-applicable');
      cell.colSpan = 3;
      line.append(cell);
    } else {
      line.append(element('td', format.format(row.vehicules), 'admin-numeric'));
      for (const [name, , denominator = 'vehicules'] of metrics) {
        const limit = row[denominator];
        const cell = element('td', limit ? formatCount(row[name], limit) : '—', 'admin-numeric');
        if (limit && row[name] === limit) cell.classList.add('admin-complete');
        if (!limit) cell.setAttribute('aria-label', 'Aucun véhicule concerné');
        line.append(cell);
      }
    }
    return line;
  });
  if (!rows.length) {
    const line = element('tr', '');
    const cell = element('td', 'Aucune direction à afficher.');
    cell.colSpan = labels.length;
    line.append(cell);
    rows.push(line);
  }
  byId('directions').replaceChildren(...rows);
}

async function refresh() {
  const revision = sessionRevision;
  const { totaux, directions: rows } = await api('suivi');
  if (revision !== sessionRevision) return;
  directions = rows;
  const unassigned = rows.find((row) => row.direction === 'Sans direction')?.vehicules || 0;
  const assigned = unassigned ? rows.length - 1 : rows.length;
  byId('summary').replaceChildren(summaryCard('Véhicules dans le parc', totaux.vehicules, '', true),
    summaryCard('Directions renseignées', assigned, unassigned ? `${format.format(unassigned)} véhicules sans direction` : ''),
    summaryCard('Justificatifs déposés', totaux.fichiers, ''));
  byId('field-progress').replaceChildren(...metrics.slice(0, 4).map((metric) => progressButton(metric, totaux)));
  byId('document-progress').replaceChildren(...metrics.slice(4).map((metric) => progressButton(metric, totaux)));
  byId('archive-total').textContent = `${format.format(totaux.fichiers)} ${totaux.fichiers === 1 ? 'fichier disponible' : 'fichiers disponibles'}`;
  byId('archive-cards').textContent = format.format(totaux.scan);
  byId('archive-stickers').textContent = format.format(totaux.vignette);
  byId('archive-receipts').textContent = format.format(totaux.fichiers - totaux.scan - totaux.vignette);
  renderDirections();
  byId('login-panel').hidden = true;
  byId('dashboard').hidden = false;
  renderAdminView();
}

window.addEventListener('hashchange', () => renderAdminView(true));
byId('direction-search').addEventListener('input', renderDirections);
byId('direction-metric').addEventListener('change', renderDirections);
byId('direction-sort').addEventListener('change', renderDirections);

function editVehicle(row) {
  editedVehicle = row;
  for (const input of byId('parc-editor').querySelectorAll('input[name]')) input.value = row[input.name] ?? '';
  byId('parc-vehicle-id').textContent = row.id;
  message('parc-editor-error', '');
  byId('parc-dialog').showModal();
}

async function loadParc(offset = 0) {
  const request = ++parcRequest;
  const previous = byId('parc-prev');
  const next = byId('parc-next');
  previous.disabled = true;
  next.disabled = true;
  const list = byId('parc-results');
  list.setAttribute('aria-busy', 'true');
  try {
    const { vehicules, total, debut, taille } = await api(`parc?${new URLSearchParams({ q: parcQuery, debut: offset })}`);
    if (request !== parcRequest) return;
    parcOffset = debut;
    parcPageSize = taille;
    list.replaceChildren(...vehicules.map((row) => {
      const item = element('li', '', 'parc-result');
      const details = element('div', '');
      const location = [row.structure_ci, row.direction_principale].filter(Boolean).join(' · ');
      const plate = row.immatriculation || row.immatriculation_provisoire;
      details.append(element('strong', row.vehicule), element('p', location, 'muted'));
      const identifiant = element('div', '', 'parc-registration');
      identifiant.append(element('strong', plate || 'Sans immatriculation'), element('p', row.id, 'muted'));
      const button = element('button', 'Modifier');
      button.type = 'button';
      button.setAttribute('aria-label', `Modifier ${row.vehicule} (${plate || row.id})`);
      button.addEventListener('click', () => editVehicle(row));
      item.append(details, identifiant, button);
      return item;
    }));
    byId('parc-count').textContent = total
      ? `${format.format(debut + 1)}–${format.format(debut + vehicules.length)} sur ${format.format(total)} véhicules`
      : 'Aucun véhicule trouvé.';
    previous.disabled = debut === 0;
    next.disabled = debut + vehicules.length >= total;
  } catch (error) {
    if (request !== parcRequest) return;
    if (error.status === 401) showLogin('La session a expiré. Reconnectez-vous.');
    else message('parc-notice', error.message);
  } finally {
    if (request === parcRequest) list.removeAttribute('aria-busy');
  }
}

byId('parc-search').addEventListener('submit', (event) => {
  event.preventDefault();
  parcQuery = byId('parc-query').value.trim();
  message('parc-notice', '');
  loadParc();
});
byId('parc-prev').addEventListener('click', () => loadParc(parcOffset - parcPageSize));
byId('parc-next').addEventListener('click', () => loadParc(parcOffset + parcPageSize));
byId('parc-cancel').addEventListener('click', () => byId('parc-dialog').close());
byId('parc-dialog').addEventListener('close', () => {
  byId('parc-editor').reset();
  editedVehicle = null;
});
byId('parc-dialog').addEventListener('cancel', (event) => {
  if (byId('parc-save').disabled) event.preventDefault();
});
byId('parc-editor').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!editedVehicle) return;
  const form = event.currentTarget;
  const { id, version } = editedVehicle;
  const save = byId('parc-save');
  const cancel = byId('parc-cancel');
  save.disabled = true;
  cancel.disabled = true;
  message('parc-editor-error', '');
  try {
    const payload = { ...Object.fromEntries(new FormData(form)), version };
    await api(`vehicule?${new URLSearchParams({ id })}`, { method: 'PUT',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  } catch (error) {
    if (error.status === 401) showLogin('La session a expiré. Reconnectez-vous.');
    else message('parc-editor-error', error.message);
    return;
  } finally {
    save.disabled = false;
    cancel.disabled = false;
  }
  byId('parc-dialog').close();
  message('parc-notice', 'Données de référence enregistrées.');
  await loadParc(parcOffset);
  try {
    await refresh();
  } catch (error) {
    message('dashboard-message', error.message);
  }
});

function showPassword(visible) {
  const password = byId('admin-password');
  const toggle = byId('password-toggle');
  password.type = visible ? 'text' : 'password';
  toggle.textContent = visible ? 'Masquer' : 'Afficher';
  toggle.setAttribute('aria-label', visible ? 'Masquer le mot de passe' : 'Afficher le mot de passe');
}

byId('password-toggle').addEventListener('click', () => showPassword(byId('admin-password').type === 'password'));

byId('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const password = byId('admin-password');
  const submit = byId('login-submit');
  submit.disabled = true;
  message('login-message', '');
  try {
    await api('connexion', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ identifiant: byId('admin-user').value.trim(), mot_de_passe: password.value }) });
    await refresh();
  } catch (error) {
    message('login-message', error.message);
  } finally {
    password.value = '';
    showPassword(false);
    submit.disabled = false;
  }
});

byId('admin-refresh').addEventListener('click', async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  message('dashboard-message', '');
  try {
    await refresh();
    if (currentView === 'parc') await loadParc(parcOffset);
  } catch (error) {
    if (error.status === 401) showLogin('La session a expiré. Reconnectez-vous.');
    else message('dashboard-message', error.message);
  } finally {
    button.disabled = false;
  }
});

byId('logout').addEventListener('click', async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api('deconnexion', { method: 'POST', body: '1' });
    showLogin();
  } catch (error) {
    message('dashboard-message', error.message);
  } finally {
    button.disabled = false;
  }
});

refresh().catch((error) => showLogin(error.status === 401 ? '' : error.message));
