'use strict';
const $ = id => document.getElementById(id);
let session, current, category = 'visible', selected = new Set(), working = false, downloadUrl;
let mode = 'clean';

function setMode(next) {
  mode = next;
  ['clean', 'revise'].forEach(value => {
    $(`${value}Mode`).classList.toggle('active', value === mode);
    $(`${value}Mode`).setAttribute('aria-pressed', String(value === mode));
    $(`${value}Nav`).classList.toggle('nav-current', value === mode);
  });
  $('cleanupControls').hidden = mode !== 'clean';
  $('revisionPanel').hidden = mode !== 'revise';
  if (current && mode === 'revise') revisionUI.open();
  if (current) selectionSummary();
}

function message(kind, text) {
  $('error').hidden = true;
  $('success').hidden = true;
  if (text) { $(kind).textContent = text; $(kind).hidden = false; }
}
function steps(index) {
  [1, 2, 3].forEach(n => { $(`step${n}`).className = n === index ? 'active' : n < index ? 'done' : ''; });
}
function busy(value, title = 'Inspecting your document', detail = 'Looking for visible marks and document properties, locally.') {
  working = value;
  $('busyTitle').textContent = title;
  $('busyDetail').textContent = detail;
  $('busyPanel').hidden = !value;
  $('uploadPanel').hidden = value || Boolean(current);
  $('reviewPanel').hidden = value || !current;
  $('chooseButton').disabled = value || !session;
  if (current) selectionSummary();
}
async function request(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { 'X-Watermark-Token': session?.token || '', ...options.headers } });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const failure = new Error(error.error || 'The local app could not complete this request. Please try again.');
    failure.status = response.status;
    throw failure;
  }
  return response;
}
async function forget() {
  revisionUI.reset();
  if (current) {
    const id = current.id;
    current = null;
    await request('/api/forget', { method: 'POST', body: JSON.stringify({ id }) }).catch(() => {});
  }
}
async function inspect(file) {
  if (!file || working) return;
  message();
  if (!/\.(docx|doc)$/i.test(file.name)) return message('error', 'Please choose a Word .docx or .doc file.');
  if (!file.size || file.size > 32 * 1024 * 1024) return message('error', 'Choose a non-empty document smaller than 32 MB.');
  const legacy = /\.doc$/i.test(file.name);
  if (legacy && !session.word_available) return message('error', 'Microsoft Word is needed to convert .doc files locally. Save this file as .docx in Word or LibreOffice, then try again.');
  busy(true, legacy ? 'Converting your Word document' : 'Inspecting your document', legacy ? 'Microsoft Word is making a temporary .docx copy on this computer. This can take a minute.' : undefined);
  try {
    await forget();
    const response = await request('/api/inspect?name=' + encodeURIComponent(file.name), { method: 'POST', body: file });
    current = await response.json();
    selected = new Set(current.candidates.filter(c => c.selected).map(c => c.id));
    category = 'visible';
    $('showOrdinary').checked = false;
    $('fileName').textContent = current.name;
    $('fileDetails').textContent = `${(current.size / 1024).toLocaleString(undefined, { maximumFractionDigits: 0 })} KB · Inspected locally · Original preserved`;
    $('conversionNote').hidden = !current.converted;
    steps(2);
    render();
    if (mode === 'revise') revisionUI.open();
  } catch (error) {
    current = null;
    steps(1);
    message('error', error.message);
  } finally {
    busy(false);
    $('fileInput').value = '';
  }
}
function shownItems() {
  return current.candidates.filter(c => c.category === category && (!c.ordinary || $('showOrdinary').checked));
}
function selectionSummary() {
  if (mode === 'revise') { revisionUI.summary(); return; }
  const n = selected.size;
  $('selectedCount').textContent = `${n} item${n === 1 ? '' : 's'} selected`;
  $('saveButton').textContent = n ? 'Save cleaned copy ↓' : 'Save unchanged copy ↓';
  $('saveButton').disabled = working;
  const shown = shownItems();
  $('toggleSelection').textContent = shown.length && shown.every(c => selected.has(c.id)) ? 'Deselect shown' : 'Select shown';
  $('toggleSelection').disabled = !shown.length;
}
function render() {
  for (const cat of ['visible', 'metadata']) {
    $(`${cat}Count`).textContent = current.candidates.filter(c => c.category === cat && (!c.ordinary || $('showOrdinary').checked)).length;
    $(`${cat}Tab`).classList.toggle('active', category === cat);
    $(`${cat}Tab`).setAttribute('aria-selected', String(category === cat));
    $(`${cat}Tab`).tabIndex = category === cat ? 0 : -1;
  }
  $('itemsPanel').setAttribute('aria-labelledby', category + 'Tab');
  $('ordinaryControl').hidden = category !== 'visible';
  $('metadataHint').hidden = category !== 'metadata';
  $('reviewNote').textContent = category === 'visible'
    ? 'Unlabelled images may be logos or ordinary artwork. Select only the objects you want removed.'
    : 'Titles, descriptive properties and custom fields are optional. Comments and tracked changes are kept. Word may add metadata again when you save.';
  const container = $('items');
  container.replaceChildren();
  const items = shownItems();
  if (!items.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    const title = document.createElement('strong');
    title.textContent = category === 'visible' ? 'No suggested visible marks found' : 'No removable properties found';
    const description = document.createElement('p');
    description.textContent = category === 'visible' ? 'You can include ordinary images to review other objects, or check the Metadata tab.' : 'There are no matching document properties in this file.';
    empty.append(title, description);
    container.append(empty);
  }
  for (const item of items) {
    const row = document.createElement('label');
    row.className = 'item-row';
    const check = document.createElement('input');
    check.type = 'checkbox';
    check.checked = selected.has(item.id);
    check.setAttribute('aria-label', `Remove ${item.title}: ${item.detail}`);
    check.addEventListener('change', () => {
      check.checked ? selected.add(item.id) : selected.delete(item.id);
      message();
      steps(2);
      selectionSummary();
    });
    const body = document.createElement('div');
    body.className = 'item-body';
    const heading = document.createElement('div');
    heading.className = 'item-heading';
    const title = document.createElement('span');
    title.className = 'item-title';
    title.textContent = item.title;
    const location = document.createElement('span');
    location.className = 'item-location';
    location.textContent = item.location;
    const detail = document.createElement('p');
    detail.className = 'item-detail';
    detail.textContent = item.detail;
    heading.append(title, location);
    body.append(heading, detail);
    row.append(check, body);
    if (item.has_image) {
      const img = document.createElement('img');
      img.className = 'item-image';
      img.alt = 'Preview of ' + item.title.toLowerCase();
      img.src = `/api/image/${current.id}/${item.id}`;
      img.loading = 'lazy';
      row.append(img);
    }
    container.append(row);
  }
  selectionSummary();
}
async function save() {
  if (!current || working) return;
  if (mode === 'revise') return revisionUI.save();
  message();
  $('saveButton').disabled = true;
  $('saveButton').textContent = 'Preparing your copy…';
  working = true;
  try {
    const response = await request('/api/clean', { method: 'POST', body: JSON.stringify({ id: current.id, selected: [...selected] }) });
    const blob = await response.blob();
    if (downloadUrl) URL.revokeObjectURL(downloadUrl);
    downloadUrl = URL.createObjectURL(blob);
    const filename = current.name.replace(/\.(docx|doc)$/i, '') + '.cleaned.docx';
    const link = document.createElement('a');
    link.href = downloadUrl;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    steps(3);
    message('success', `Your copy is ready: ${filename}. ${selected.size} item${selected.size === 1 ? '' : 's'} removed. Your browser will save the download.`);
  } catch (error) { message('error', error.message); }
  finally { working = false; $('saveButton').disabled = false; selectionSummary(); }
}
$('chooseButton').addEventListener('click', () => $('fileInput').click());
$('replaceButton').addEventListener('click', async () => {
  if (working) return;
  await forget();
  selected.clear();
  message();
  steps(1);
  busy(false);
  $('chooseButton').focus();
});
$('fileInput').addEventListener('change', event => inspect(event.target.files[0]));
let dragDepth = 0;
$('dropzone').addEventListener('dragenter', event => { event.preventDefault(); dragDepth++; $('dropzone').classList.add('dragging'); });
$('dropzone').addEventListener('dragover', event => { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; });
$('dropzone').addEventListener('dragleave', () => { if (--dragDepth <= 0) $('dropzone').classList.remove('dragging'); });
$('dropzone').addEventListener('drop', event => {
  event.preventDefault(); dragDepth = 0; $('dropzone').classList.remove('dragging');
  if (event.dataTransfer.files.length > 1) return message('error', 'Please choose one document at a time.');
  if (!session) return;
  inspect(event.dataTransfer.files[0]);
});
window.addEventListener('dragover', event => event.preventDefault());
window.addEventListener('drop', event => event.preventDefault());
for (const cat of ['visible', 'metadata']) {
  $(`${cat}Tab`).addEventListener('click', () => { category = cat; render(); });
  $(`${cat}Tab`).addEventListener('keydown', event => {
    if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      category = event.key === 'Home' ? 'visible' : event.key === 'End' ? 'metadata' : category === 'visible' ? 'metadata' : 'visible';
      render(); $(`${category}Tab`).focus();
    }
  });
}
$('showOrdinary').addEventListener('change', render);
$('toggleSelection').addEventListener('click', () => {
  const items = shownItems(), all = items.every(c => selected.has(c.id));
  items.forEach(c => all ? selected.delete(c.id) : selected.add(c.id));
  message(); steps(2); render();
});
$('saveButton').addEventListener('click', save);
['clean', 'revise'].forEach(value => {
  $(`${value}Mode`).addEventListener('click', () => setMode(value));
  $(`${value}Nav`).addEventListener('click', () => setMode(value));
});
$('chooseButton').disabled = true;
fetch('/api/session').then(response => {
  if (!response.ok) throw new Error('Could not connect to the local app.');
  return response.json();
}).then(value => {
  session = value;
  $('chooseButton').disabled = false;
  if (!session.word_available) $('legacyNote').textContent = 'Microsoft Word was not found on this computer. For older .doc files, save a .docx copy in Word or LibreOffice first. Password-protected, signed and macro-enabled files are not supported.';
}).catch(() => message('error', 'The local app is not connected. Open Start Watermark.cmd, then refresh this page.'));
