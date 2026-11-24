/*
 * Download Spot -- keeps a copy of every saved item on the user's own device.
 *
 * The studio's server storage can be wiped when Render restarts the app
 * (free plan, no persistent disk), so the first time a project is opened
 * the user must choose where copies of saved items go:
 *
 *   - "folder":    a folder they pick on this device (only offered where the
 *                  browser supports choosing a folder, e.g. Chrome on a computer).
 *                  Copies are written into <folder>/<project name>/.
 *   - "downloads": the device's Downloads folder (works everywhere,
 *                  including phones, tablets and the Android app).
 *
 * After that, every time something is saved -- lyrics/text saves, media
 * uploads, AI Voice and AI Music results -- a copy is put in that spot
 * automatically. The choice is remembered per project on this device and
 * can be changed from the project's Settings tab.
 */
(function () {
  const script = document.currentScript;
  const projectId = script.dataset.projectId;
  const projectName = (script.dataset.projectName || 'Project').replace(/[\\/:*?"<>|]+/g, '-').trim() || 'Project';
  const api = (path) => `/api/projects/${projectId}${path}`;
  const PREF_KEY = `downloadSpot:${projectId}`;
  const canPickFolder = typeof window.showDirectoryPicker === 'function';

  // ---- Remembering the choice (wrapped: storage can be unavailable) ----
  function getChoice() {
    try { return localStorage.getItem(PREF_KEY); } catch (e) { return null; }
  }
  function setChoice(value) {
    try { localStorage.setItem(PREF_KEY, value); } catch (e) { /* still works this visit */ }
    sessionChoice = value;
  }
  let sessionChoice = getChoice();

  // Folder handles can't go in localStorage; IndexedDB keeps them.
  function idb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open('download-spot', 1);
      req.onupgradeneeded = () => req.result.createObjectStore('handles');
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  async function saveHandle(handle) {
    const db = await idb();
    await new Promise((res, rej) => {
      const tx = db.transaction('handles', 'readwrite');
      tx.objectStore('handles').put(handle, projectId);
      tx.oncomplete = res; tx.onerror = () => rej(tx.error);
    });
  }
  async function loadHandle() {
    try {
      const db = await idb();
      return await new Promise((res) => {
        const req = db.transaction('handles').objectStore('handles').get(projectId);
        req.onsuccess = () => res(req.result || null);
        req.onerror = () => res(null);
      });
    } catch (e) { return null; }
  }
  let folderHandle = null;

  // ---- Saving a copy ----
  function announce(message) {
    const box = document.getElementById('download-spot-toast');
    if (!box) return;
    box.textContent = message;
    box.hidden = false;
    clearTimeout(announce.timer);
    announce.timer = setTimeout(() => { box.hidden = true; }, 6000);
  }

  function fileNameFrom(res, fallback) {
    const cd = res.headers.get('Content-Disposition') || '';
    const star = cd.match(/filename\*=UTF-8''([^;]+)/i);
    if (star) return decodeURIComponent(star[1]);
    const plain = cd.match(/filename="?([^";]+)"?/i);
    return plain ? plain[1] : fallback;
  }

  async function copyToSpot(url, fallbackName) {
    const choice = sessionChoice;
    if (!choice) return;
    const res = await originalFetch(url);
    if (!res.ok) { announce('Saved in the studio, but the copy to your device failed.'); return; }
    const blob = await res.blob();
    const name = fileNameFrom(res, fallbackName);

    if (choice === 'folder') {
      try {
        if (!folderHandle) folderHandle = await loadHandle();
        if (!folderHandle) throw new Error('no folder');
        const perm = await folderHandle.queryPermission({ mode: 'readwrite' });
        if (perm !== 'granted') { showReconnect(); throw new Error('needs permission'); }
        const dir = await folderHandle.getDirectoryHandle(projectName, { create: true });
        const fh = await dir.getFileHandle(name, { create: true });
        const w = await fh.createWritable();
        await w.write(blob);
        await w.close();
        announce(`Copy saved to your folder: ${projectName}/${name}`);
        return;
      } catch (e) {
        // Fall through to a normal download so nothing is lost.
      }
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    announce(`Copy saved to your Downloads folder: ${name}`);
  }

  // ---- Watch the studio's own save requests ----
  const originalFetch = window.fetch.bind(window);
  const base = `/api/projects/${projectId}`;
  window.fetch = async function (input, init) {
    const res = await originalFetch(input, init);
    try {
      const url = typeof input === 'string' ? input : input.url;
      const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      const path = new URL(url, window.location.origin).pathname;
      if (res.ok && path.startsWith(base) && (method === 'POST' || method === 'PUT')) {
        const rest = path.slice(base.length);
        let target = null;
        if (method === 'POST' && (rest === '/media' || rest === '/ai/voice' || rest === '/ai/music')) {
          const data = await res.clone().json();
          const asset = data.asset || data;
          if (asset && asset.id) target = [api(`/media/${asset.id}/file`), asset.filename || 'media'];
        } else if ((method === 'POST' && rest === '/text') || (method === 'PUT' && /^\/text\/[^/]+$/.test(rest))) {
          const data = await res.clone().json();
          if (data && data.id) target = [api(`/text/${data.id}/export`), `${data.title || 'text'}.txt`];
        }
        if (target) copyToSpot(target[0], target[1]).catch(() => announce('Saved in the studio, but the copy to your device failed.'));
      }
    } catch (e) { /* never break the studio's own save */ }
    return res;
  };

  // ---- The "choose your download spot" window ----
  function buildUi() {
    const toast = document.createElement('div');
    toast.id = 'download-spot-toast';
    toast.className = 'download-spot-toast';
    toast.setAttribute('role', 'status');
    toast.hidden = true;
    document.body.appendChild(toast);

    const dlg = document.createElement('div');
    dlg.id = 'download-spot-dialog';
    dlg.className = 'download-spot-overlay';
    dlg.hidden = true;
    dlg.innerHTML = `
      <div class="download-spot-box" role="dialog" aria-modal="true" aria-labelledby="download-spot-title">
        <h2 id="download-spot-title">Where should your saved items go?</h2>
        <p>Every time you save something in this project (lyrics, uploads, AI voice or music),
          a copy will be put here on your device automatically. This keeps your work safe even
          if the studio's online storage gets wiped.</p>
        ${canPickFolder ? `
        <button type="button" class="btn" id="download-spot-folder">Choose a Folder on This Device</button>
        <p class="hint">Copies go into a folder named "${projectName.replace(/</g, '&lt;')}" inside the folder you pick.</p>` : ''}
        <button type="button" class="btn" id="download-spot-downloads">My Downloads Folder</button>
        <p class="hint">Copies download to your device's Downloads folder${canPickFolder ? '' : ' (this device can\'t pick other folders from the browser)'}.
          To keep them in Google Drive or Dropbox, upload them from there with that app.</p>
        <p id="download-spot-msg" class="hint" role="status"></p>
        <button type="button" class="btn" id="download-spot-cancel" hidden>Keep My Current Choice</button>
      </div>`;
    document.body.appendChild(dlg);

    document.getElementById('download-spot-downloads').addEventListener('click', () => {
      setChoice('downloads');
      closeDialog();
      updateSettingsLabel();
      announce('Saved items will be copied to your Downloads folder.');
    });
    document.getElementById('download-spot-folder')?.addEventListener('click', async () => {
      try {
        const handle = await window.showDirectoryPicker({ mode: 'readwrite', id: 'music-studio' });
        await saveHandle(handle);
        folderHandle = handle;
        setChoice('folder');
        closeDialog();
        updateSettingsLabel();
        announce(`Saved items will be copied to the folder "${handle.name}".`);
      } catch (e) {
        document.getElementById('download-spot-msg').textContent =
          'No folder was chosen. Pick a folder, or choose My Downloads Folder.';
      }
    });
    document.getElementById('download-spot-cancel').addEventListener('click', closeDialog);
  }

  function openDialog(allowCancel) {
    const dlg = document.getElementById('download-spot-dialog');
    document.getElementById('download-spot-cancel').hidden = !allowCancel;
    document.getElementById('download-spot-msg').textContent = '';
    dlg.hidden = false;
    (dlg.querySelector('.btn') || dlg).focus();
  }
  function closeDialog() {
    document.getElementById('download-spot-dialog').hidden = true;
  }

  function showReconnect() {
    let bar = document.getElementById('download-spot-reconnect');
    if (bar) { bar.hidden = false; return; }
    bar = document.createElement('div');
    bar.id = 'download-spot-reconnect';
    bar.className = 'download-spot-toast';
    bar.innerHTML = '<p>Your save folder needs permission again.</p>'
      + '<button type="button" class="btn" id="download-spot-reconnect-btn">Reconnect My Save Folder</button>';
    document.body.appendChild(bar);
    document.getElementById('download-spot-reconnect-btn').addEventListener('click', async () => {
      try {
        if (!folderHandle) folderHandle = await loadHandle();
        const p = folderHandle && await folderHandle.requestPermission({ mode: 'readwrite' });
        if (p === 'granted') { bar.hidden = true; announce('Save folder reconnected.'); return; }
      } catch (e) { /* fall through */ }
      bar.hidden = true;
      openDialog(false);
    });
  }

  function updateSettingsLabel() {
    const label = document.getElementById('download-spot-current');
    if (!label) return;
    if (sessionChoice === 'folder') {
      label.textContent = `A folder on this device${folderHandle ? ` ("${folderHandle.name}")` : ''}.`;
    } else if (sessionChoice === 'downloads') {
      label.textContent = "This device's Downloads folder.";
    } else {
      label.textContent = 'Not chosen yet.';
    }
  }

  async function start() {
    buildUi();
    document.getElementById('download-spot-change')?.addEventListener('click', () => openDialog(!!sessionChoice));

    if (sessionChoice === 'folder') {
      if (!canPickFolder) {
        sessionChoice = null;  // this browser can't use folders; ask again
      } else {
        folderHandle = await loadHandle();
        if (!folderHandle) {
          sessionChoice = null;
        } else {
          try {
            const perm = await folderHandle.queryPermission({ mode: 'readwrite' });
            if (perm !== 'granted') showReconnect();
          } catch (e) { showReconnect(); }
        }
      }
    }
    updateSettingsLabel();
    if (!sessionChoice) openDialog(false);  // must choose before working in the project
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
