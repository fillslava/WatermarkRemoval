'use strict';
const revisionUI = (() => {
  let documentId, paragraphData = [], picked = new Set(), engines;
  let taskId, running = false, timer, results = [], accepted = new Map();
  let activeToken = 0;

  function reset() {
    activeToken++;
    clearTimeout(timer);
    documentId = null; taskId = null; running = false; results = [];
    paragraphData = []; picked.clear(); accepted.clear();
    $('revisionCards').replaceChildren();
    $('revisionSettings').hidden = true;
    $('revisionSettings').disabled = false;
    $('revisionResults').hidden = true;
    $('revisionProgress').hidden = true;
    $('revisionLoading').hidden = false;
    $('revisionLoading').textContent = 'Reading editable paragraphs…';
    $('allowCloud').checked = false;
    $('alsoClean').checked = false;
    $('styleSample').value = '';
    $('protectedTerms').value = '';
    $('revisionInstructions').value = '';
  }
  async function open() {
    if (!current || documentId === current.id) return;
    documentId = current.id;
    const id = documentId, token = ++activeToken;
    try {
      const data = await (await request('/api/paragraphs/' + id)).json();
      if (token !== activeToken) return;
      paragraphData = data.paragraphs;
      picked = new Set(paragraphData.filter(p => p.selected).map(p => p.id));
      renderPicker();
      $('revisionLoading').hidden = true;
      $('revisionSettings').hidden = false;
      await refreshEngines();
    } catch (error) {
      if (token === activeToken) { $('revisionLoading').textContent = error.message; documentId = null; }
    }
  }
  async function refreshEngines() {
    $('refreshProviders').disabled = true;
    $('providerStatus').textContent = 'Checking installed engines…';
    try {
      engines = await (await request('/api/providers')).json();
      providerChanged(false);
    } catch (error) { $('providerStatus').textContent = error.message; }
    finally { $('refreshProviders').disabled = false; }
  }
  function providerChanged(clear = true) {
    const provider = $('provider').value, cloud = provider !== 'ollama_local';
    if (clear) { $('modelName').value = ''; $('allowCloud').checked = false; }
    $('cloudNotice').hidden = !cloud;
    $('localNotice').hidden = cloud;
    $('cloudRouteRow').hidden = provider !== 'ollama_cloud';
    const labels = {codex: ['Uses your Codex sign-in', 'OpenAI'], claude: ['Uses your Claude CLI sign-in', 'the provider configured for Claude CLI'], ollama_cloud: ['Uses Ollama Cloud', 'Ollama Cloud']};
    if (cloud) {
      $('cloudDestination').textContent = labels[provider][0];
      $('cloudDescription').textContent = `Selected paragraphs, instructions, protected phrases and your writing sample will be sent to ${labels[provider][1]}. The Word file and its metadata stay in this app. Provider usage limits and data policies apply.`;
    }
    $('modelName').placeholder = provider.startsWith('ollama') ? 'Choose or enter a text-generation model' : "Use the CLI's default model";
    $('modelOptions').replaceChildren();
    const models = provider === 'ollama_local' ? engines?.local_models : provider === 'ollama_cloud' ? engines?.cloud_models : [];
    (models || []).forEach(model => { const option = document.createElement('option'); option.value = model; $('modelOptions').append(option); });
    if (models?.length && !$('modelName').value) $('modelName').value = models[0];
    if (provider === 'ollama_local') $('providerStatus').textContent = engines?.local_models.length ? `${engines.local_models.length} local writing model(s) available.` : engines?.ollama_note || 'Refresh to check Ollama.';
    else if (provider === 'ollama_cloud') $('providerStatus').textContent = $('cloudRoute').value === 'direct'
      ? (engines?.direct_cloud_key ? 'OLLAMA_API_KEY is available to the local server.' : 'Set OLLAMA_API_KEY in the server environment, then restart the app.')
      : 'Uses Ollama on this computer to reach its cloud. Sign in with ollama signin and add a cloud model in Ollama.';
    else $('providerStatus').textContent = engines?.[provider] ? 'CLI found. Uses your existing sign-in; no account keys are stored in this app.' : 'CLI was not found. Install the native CLI and sign in, then restart the app.';
    canGenerate();
  }
  function renderPicker() {
    const container = $('paragraphList'); container.replaceChildren();
    const eligible = paragraphData.filter(p => p.editable).length;
    $('paragraphSummary').textContent = `Choose paragraphs · ${eligible} editable, ${paragraphData.length - eligible} preserved`;
    for (const p of paragraphData) {
      const row = document.createElement('label'); row.className = 'paragraph-choice';
      const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.checked = picked.has(p.id); checkbox.disabled = !p.editable;
      checkbox.setAttribute('aria-label', `Revise ${p.id}: ${p.text.slice(0, 100)}`);
      checkbox.addEventListener('change', () => { checkbox.checked ? picked.add(p.id) : picked.delete(p.id); canGenerate(); });
      const text = document.createElement('span'); const label = document.createElement('strong');
      label.textContent = `${p.id} · ${p.location}${p.style ? ' · ' + p.style : ''}`;
      const excerpt = document.createElement('span'); excerpt.textContent = p.text;
      text.append(label, excerpt);
      if (p.reason) { const reason = document.createElement('em'); reason.textContent = p.reason; text.append(reason); }
      row.append(checkbox, text); container.append(row);
    }
    if (!paragraphData.length) container.textContent = 'This document contains no editable body paragraphs.';
    canGenerate();
  }
  function canGenerate() {
    const count = paragraphData.filter(p => picked.has(p.id)).reduce((sum, p) => sum + p.text.length, 0);
    $('paragraphTotals').textContent = `${picked.size} selected · ${count.toLocaleString()} / 30,000 characters`;
    const provider = $('provider').value;
    const ready = picked.size > 0 && picked.size <= 100 && count <= 30000 && !running && !taskId;
    $('generateRevision').disabled = !ready || (provider !== 'ollama_local' && !$('allowCloud').checked) || (provider.startsWith('ollama') && !$('modelName').value.trim());
    $('generateRevision').textContent = provider === 'codex' ? 'Generate with Codex' : provider === 'claude' ? 'Generate with Claude' : provider === 'ollama_cloud' ? 'Generate with Ollama Cloud' : 'Generate locally with Ollama';
  }
  function summary() {
    if (!current) return;
    if (mode !== 'revise') { selectionSummary(); return; }
    $('selectedCount').textContent = `${accepted.size} paragraph${accepted.size === 1 ? '' : 's'} accepted`;
    $('saveButton').textContent = 'Save revised copy ↓';
    $('saveButton').disabled = !accepted.size || running || working;
    $('alsoCleanLabel').textContent = `Also apply ${selected.size} selected watermark / metadata removals (review in Clean document)`;
  }
  async function generate() {
    if (running || !current) return;
    message();
    const token = activeToken, id = current.id;
    running = true; $('revisionSettings').disabled = true;
    $('revisionProgress').hidden = false; $('cancelRevision').disabled = true;
    $('revisionProgressText').textContent = 'Starting the chosen engine…'; summary();
    try {
      const payload = {id, provider: $('provider').value, model: $('modelName').value.trim(), route: $('cloudRoute').value,
        allow_cloud: $('allowCloud').checked, paragraphs: [...picked], instructions: $('revisionInstructions').value,
        sample: $('styleSample').value, terms: $('protectedTerms').value.split('\n').map(t => t.trim()).filter(Boolean)};
      const data = await (await request('/api/revise', {method:'POST', body:JSON.stringify(payload)})).json();
      if (token !== activeToken) return;
      taskId = data.revision_id; $('cancelRevision').disabled = false;
      poll(token, id);
    } catch (error) {
      if (token !== activeToken) return;
      if ([400, 403, 404].includes(error.status)) {
        running = false; taskId = null;
        $('revisionProgress').hidden = true; $('revisionSettings').disabled = false;
        message('error', error.message); canGenerate(); summary(); return;
      }
      running = false; $('revisionSettings').disabled = false; $('revisionProgress').hidden = true;
      message('error', error.message); canGenerate(); summary();
    }
  }
  async function poll(token, id) {
    if (token !== activeToken) return;
    try {
      const status = await (await request(`/api/revision-status/${id}/${taskId}`)).json();
      if (token !== activeToken) return;
      $('revisionProgressText').textContent = `${status.completed} of ${status.total} paragraphs processed. You can cancel while the engine is working.`;
      if (status.status === 'running') { timer = setTimeout(() => poll(token, id), 1000); return; }
      running = false; $('revisionProgress').hidden = true; $('revisionSettings').disabled = false;
      if (status.status === 'done') {
        results = status.results; accepted.clear();
        $('revisionSettings').hidden = true; $('revisionResults').hidden = false;
        const changed = results.filter(r => r.changed).length;
        $('revisionResultSummary').textContent = `${changed} suggested change${changed === 1 ? '' : 's'} · ${results.length - changed} paragraph(s) unchanged · nothing applied yet`;
        renderResults(); steps(2);
      } else { taskId = null; message('error', status.error); }
      canGenerate(); summary();
    } catch (error) {
      if (token !== activeToken) return;
      // Keep cancellation available after a transient connection problem.
      $('revisionProgressText').textContent = `${error.message} Retrying status…`;
      timer = setTimeout(() => poll(token, id), 2500);
    }
  }
  function renderDiff(container, diff) {
    container.replaceChildren();
    for (const part of diff) {
      if (part.kind === 'equal') container.append(document.createTextNode(part.before));
      else {
        if (part.before) { const del = document.createElement('del'); del.textContent = part.before; container.append(del); }
        if (part.after) { const ins = document.createElement('ins'); ins.textContent = part.after; container.append(ins); }
      }
    }
  }
  function renderResults() {
    $('revisionCards').replaceChildren();
    for (const r of results) {
      const card = document.createElement('article'); card.className = 'revision-card';
      const title = document.createElement('div'); title.className = 'revision-card-title';
      const heading = document.createElement('strong'); heading.textContent = r.id;
      const state = document.createElement('span'); state.textContent = r.changed ? 'Awaiting your review' : 'No model changes'; title.append(heading, state);
      const columns = document.createElement('div'); columns.className = 'revision-columns';
      const original = document.createElement('div'); const beforeLabel = document.createElement('h3'); beforeLabel.textContent = 'Original';
      const before = document.createElement('p'); before.textContent = r.original; original.append(beforeLabel, before);
      const proposed = document.createElement('div'); const afterLabel = document.createElement('label'); afterLabel.textContent = 'Suggestion · editable';
      const editor = document.createElement('textarea'); editor.value = r.proposed; editor.maxLength = 12000;
      editor.rows = Math.max(4, Math.min(14, Math.ceil(r.proposed.length / 55)));
      editor.setAttribute('aria-label', `Suggested revision for ${r.id}`); afterLabel.append(editor); proposed.append(afterLabel);
      columns.append(original, proposed);
      const issues = document.createElement('p'); issues.className = 'revision-issues'; issues.textContent = r.issues.join(' '); issues.hidden = !r.issues.length;
      const diffDetails = document.createElement('details'); diffDetails.className = 'word-diff';
      const diffLabel = document.createElement('summary'); diffLabel.textContent = 'Show word changes';
      const diffBody = document.createElement('div'); renderDiff(diffBody, r.diff); diffDetails.append(diffLabel, diffBody);
      const actions = document.createElement('div'); actions.className = 'revision-actions';
      const accept = document.createElement('button'); accept.type = 'button'; accept.className = 'button primary'; accept.textContent = 'Check & accept';
      accept.setAttribute('aria-label', `Check and accept ${r.id}`);
      const reject = document.createElement('button'); reject.type = 'button'; reject.className = 'button subtle'; reject.textContent = 'Keep original';
      reject.setAttribute('aria-label', `Keep original ${r.id}`);
      editor.addEventListener('input', () => {
        accepted.delete(r.id); card.classList.remove('accepted'); state.textContent = 'Edited · check before accepting';
        accept.disabled = false; accept.textContent = 'Check & accept'; diffDetails.hidden = true; issues.hidden = true; summary(); steps(2);
      });
      reject.addEventListener('click', () => {
        accepted.delete(r.id); card.classList.remove('accepted'); state.textContent = 'Keeping original';
        accept.disabled = false; accept.textContent = 'Check & accept'; summary(); steps(2);
      });
      accept.addEventListener('click', async () => {
        const value = editor.value, token = activeToken;
        accept.disabled = true;
        try {
          const review = await (await request('/api/review-paragraph', {method:'POST', body:JSON.stringify({id:current.id, revision_id:taskId, paragraph_id:r.id, text:value})})).json();
          if (token !== activeToken || editor.value !== value) return;
          renderDiff(diffBody, review.diff); diffDetails.hidden = false;
          issues.textContent = review.issues.join(' '); issues.hidden = !review.issues.length;
          if (review.issues.length) { state.textContent = 'Protected content needs restoring'; accept.disabled = false; return; }
          if (value === r.original) { accepted.delete(r.id); state.textContent = 'Keeping original'; accept.disabled = false; summary(); return; }
          accepted.set(r.id, value); card.classList.add('accepted'); state.textContent = 'Accepted'; accept.textContent = 'Accepted'; summary(); steps(2);
        } catch (error) { if (token === activeToken) { issues.textContent = error.message; issues.hidden = false; accept.disabled = false; } }
      });
      actions.append(accept, reject); card.append(title, columns, issues, diffDetails, actions); $('revisionCards').append(card);
    }
  }
  async function saveRevision() {
    if (!accepted.size || running || working || !current) return;
    working = true; summary(); message();
    try {
      const response = await request('/api/export-revision', {method:'POST', body:JSON.stringify({id:current.id, revision_id:taskId,
        reviewed:true, edits:Object.fromEntries(accepted), selected:$('alsoClean').checked ? [...selected] : []})});
      const blob = await response.blob();
      if (downloadUrl) URL.revokeObjectURL(downloadUrl);
      downloadUrl = URL.createObjectURL(blob);
      const filename = current.name.replace(/\.(docx|doc)$/i, '') + '.revised.docx';
      const link = document.createElement('a'); link.href = downloadUrl; link.download = filename;
      document.body.append(link); link.click(); link.remove();
      message('success', `Your revised copy is ready: ${filename}. ${accepted.size} accepted paragraph(s) applied. Your browser will save the download.`);
      steps(3);
    } catch (error) { message('error', error.message); }
    finally { working = false; if (mode === 'revise') summary(); else selectionSummary(); }
  }
  $('provider').addEventListener('change', () => providerChanged());
  $('cloudRoute').addEventListener('change', () => providerChanged());
  $('modelName').addEventListener('input', canGenerate);
  $('allowCloud').addEventListener('change', canGenerate);
  $('refreshProviders').addEventListener('click', refreshEngines);
  $('selectParagraphs').addEventListener('click', () => {
    const all = paragraphData.filter(p => p.editable);
    if (all.every(p => picked.has(p.id))) picked.clear(); else picked = new Set(all.map(p => p.id));
    $('selectParagraphs').textContent = picked.size ? 'Deselect all' : 'Select eligible'; renderPicker();
  });
  $('generateRevision').addEventListener('click', generate);
  $('cancelRevision').addEventListener('click', async () => {
    if (!taskId || !current) return;
    $('cancelRevision').disabled = true;
    try { await request('/api/cancel-revision', {method:'POST', body:JSON.stringify({id:current.id, revision_id:taskId})}); }
    catch (error) { message('error', error.message); $('cancelRevision').disabled = false; }
  });
  $('newRevision').addEventListener('click', () => {
    taskId = null; results = []; accepted.clear(); $('revisionCards').replaceChildren();
    $('revisionResults').hidden = true; $('revisionSettings').hidden = false; message(); canGenerate(); summary(); steps(2);
  });
  $('alsoClean').addEventListener('change', summary);
  return {open, reset, summary, save:saveRevision};
})();
