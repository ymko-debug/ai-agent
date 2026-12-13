let currentWs = null;
let currentSession = null;
let isWorking = false;

// ── Markdown Config ───────────────────────────────────────────────────────────
if (typeof marked !== 'undefined') {
  const renderer = new marked.Renderer();
  renderer.link = function(opts) {
    const { href, title, text } = opts;
    return `<a href="${href}" title="${title || ''}" target="_blank" rel="noopener noreferrer">${text}</a>`;
  };
  marked.setOptions({ renderer, gfm: true, breaks: true });
}

function renderMessage(text) {
  if (typeof marked !== 'undefined') {
    return marked.parse(text);
  }
  return escHtml(text).replace(/\n/g, '<br>');
}

// ── File chips ────────────────────────────────────────────────────────────────
// Uploaded files render as a distinct card (icon + name + size), never as
// plain typed text.
function fileIcon(name) {
  const ext = (name.split('.').pop() || '').toLowerCase();
  if (ext === 'pdf') return '📕';
  if (['jpg', 'jpeg', 'png', 'gif', 'webp'].includes(ext)) return '🖼️';
  if (['xls', 'xlsx', 'csv'].includes(ext)) return '📊';
  if (['doc', 'docx'].includes(ext)) return '📘';
  return '📄';
}

function formatFileSize(bytes) {
  if (!bytes && bytes !== 0) return '';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

function fileChipHtml(name, sizeBytes) {
  const size = formatFileSize(sizeBytes);
  return `<span class="file-chip">` +
    `<span class="file-chip-icon" aria-hidden="true">${fileIcon(name)}</span>` +
    `<span class="file-chip-meta">` +
      `<span class="file-chip-name">${escHtml(name)}</span>` +
      (size ? `<span class="file-chip-size">${size}</span>` : '') +
    `</span></span>`;
}

// History stores uploads as "...\n\n[Uploaded file: uploads/<name>]".
// Render that marker as a file chip and the rest as normal text.
function renderHistoryMessage(m) {
  const marker = /\[Uploaded file: uploads\/([^\]]+)\]/;
  const match = (m.content || '').match(marker);
  if (!match) {
    return `<div class="message ${m.role}"><div class="bubble">${renderMessage(m.content)}</div></div>`;
  }
  const text = m.content.replace(marker, '').trim();
  const textHtml = text ? `<div class="bubble-text">${renderMessage(text)}</div>` : '';
  return `<div class="message ${m.role}"><div class="bubble bubble--with-file">${fileChipHtml(match[1])}${textHtml}</div></div>`;
}

// ── Session management ────────────────────────────────────────────────────────

function loadSession(sid) {
  if (currentSession === sid && !document.getElementById('messages').innerHTML.trim()) {
      // already there, nothing to do unless page was empty
  }
  currentSession = sid;
  document.getElementById('current-session').value = sid;
  
  // Reset working state UI locally — backend status will re-sync via WS
  setWorking(false);

  // Highlight active session
  document.querySelectorAll('.session-item').forEach(el => el.classList.remove('active'));
  const el = document.getElementById('session-' + sid);
  if (el) el.classList.add('active');

  // Load history
  fetch('/history/' + encodeURIComponent(sid))
    .then(r => r.ok ? r.json() : Promise.reject(r.statusText))
    .then(data => {
      if (currentSession !== sid) return;

      const box = document.getElementById('messages');
      const historyHtml = (data.messages || []).map(renderHistoryMessage).join('');
      
      box.innerHTML = historyHtml + '<div id="ws-container"></div>';
      scrollBottom();
      
      // Connect WebSocket for live updates AFTER DOM is ready
      connectWs(sid);
    })
    .catch(err => {
        console.error("History load error:", err);
        // Ensure we still have a WS container even if history fails
        const box = document.getElementById('messages');
        if (!document.getElementById('ws-container')) {
            box.innerHTML += '<div id="ws-container"></div>';
        }
        connectWs(sid);
    });
}

function connectWs(sid) {
  if (currentWs) {
      if (currentWs._sid === sid && currentWs.readyState === WebSocket.OPEN) return;
      currentWs.onclose = null;
      currentWs.close(); 
      currentWs = null; 
  }
  
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${protocol}//${location.host}/ws/${encodeURIComponent(sid)}`);
  ws._sid = sid;

  ws.onmessage = e => {
    let msg = null;
    try { msg = JSON.parse(e.data); } catch {}
    if (!msg) return;

    if (msg.session_id && msg.session_id !== currentSession) return;

    const wsNode = document.getElementById('ws-container');
    if (!wsNode) return;

    if (msg.type === 'working') {
        setWorking(true);
        wsNode.innerHTML = `<div class="spinner-row"><div class="spinner"></div><span class="spinner-text">Agent is working…</span></div>`;
        scrollBottom();
    } else if (msg.type === 'done') {
        setWorking(false);
        wsNode.innerHTML = ''; 
        loadSession(sid); // Reload to show new assistant bubble
    } else if (msg.type === 'stopping') {
        setWorking(false);
        wsNode.innerHTML = '';
    } else if (msg.type === 'error') {
        setWorking(false);
        wsNode.innerHTML = `<span style="color:red">Error: ${msg.error}</span>`;
    }
  };
  
  ws.onclose = () => {
    if (currentSession === sid) {
        setWorking(false); // Clear lock if backend vanishes
        currentWs = null;
    }
  };
  currentWs = ws;
}

// Called by WS fragment script tag when agent finishes
window.__agentDone = function(sid) {
  if (currentSession !== sid) return;
  setWorking(false);
  // Reload fresh history to show the saved assistant message
  loadSession(sid);
};

// ── Upload State Machine ──────────────────────────────────────────────────────
const uploadState = {
    file: null,

    set(file) {
        this.file = file;
        document.dispatchEvent(new CustomEvent('upload:staged', { detail: { file } }));
    },

    clear() {
        this.file = null;
        document.dispatchEvent(new CustomEvent('upload:cleared'));
    }
};

// ── State Listeners ───────────────────────────────────────────────────────────
document.addEventListener('upload:staged', ({ detail: { file } }) => {
    const badge = document.querySelector('[data-role="file-badge"]');
    document.querySelector('[data-role="file-badge-icon"]').textContent = fileIcon(file.name);
    document.querySelector('[data-role="file-badge-name"]').textContent = file.name;
    document.querySelector('[data-role="file-badge-size"]').textContent = formatFileSize(file.size);
    badge.hidden = false;
});

document.addEventListener('upload:cleared', () => {
    const badge = document.querySelector('[data-role="file-badge"]');
    const name = document.querySelector('[data-role="file-badge-name"]');
    const fileInput = document.querySelector('[data-role="file-input"]');
    name.textContent = '';
    document.querySelector('[data-role="file-badge-size"]').textContent = '';
    badge.hidden = true;
    fileInput.value = '';
});

// ── File Input Binding ────────────────────────────────────────────────────────
document.querySelector('[data-role="file-input"]')
    .addEventListener('change', (e) => {
        if (e.target.files[0]) uploadState.set(e.target.files[0]);
    });

// ── Error Display ─────────────────────────────────────────────────────────────
function showErrorInChat(message) {
    // Reuse however your UI currently displays agent errors
    // e.g. append a red bubble to the chat window
    const chat = document.querySelector('[data-role="chat-messages"]') 
                 || document.getElementById('messages');
    if (!chat) return;
    const err = document.createElement('div');
    err.className = 'message error';
    err.textContent = `⚠️ ${message}`;
    chat.appendChild(err);
    chat.scrollTop = chat.scrollHeight;
}

// ── Send Function ─────────────────────────────────────────────────────────────
async function sendMessage(e) {
    if (e) e.preventDefault();
    if (isWorking) return;

    const input = document.querySelector('[data-role="chat-input"]');
    const prompt = input.value.trim();
    const currentSessionId = document.getElementById('current-session').value;

    if (!prompt && !uploadState.file) return;

    // Show user bubble immediately — file as a chip, text below it
    const msgs = document.getElementById('messages');
    const bubbleDiv = document.createElement('div');
    bubbleDiv.className = 'message user';
    if (uploadState.file) {
        const textHtml = prompt ? `<div class="bubble-text">${renderMessage(prompt)}</div>` : '';
        bubbleDiv.innerHTML =
          `<div class="bubble bubble--with-file">${fileChipHtml(uploadState.file.name, uploadState.file.size)}${textHtml}</div>`;
    } else {
        bubbleDiv.innerHTML = `<div class="bubble">${renderMessage(prompt)}</div>`;
    }
    const wsTarget = document.getElementById('ws-container');
    msgs.insertBefore(bubbleDiv, wsTarget);
    scrollBottom();

    setWorking(true);

    // Disable send during processing
    const sendBtn = document.querySelector('[data-role="send-btn"]');
    sendBtn.disabled = true;

    // Ensure WS is connected
    if (!currentWs || currentWs.readyState !== WebSocket.OPEN) {
        connectWs(currentSessionId);
    }

    try {
        if (uploadState.file) {
            const formData = new FormData();
            formData.append("file", uploadState.file);
            formData.append("session_id", currentSessionId);
            formData.append("prompt", prompt); // empty = server picks smart default

            const res = await fetch("/upload", { method: "POST", body: formData });
            if (!res.ok) {
                const err = await res.json().catch(() => ({}));
                throw new Error(err.error || `Server error ${res.status}`);
            }
            uploadState.clear();

        } else {
            const res = await fetch(`/chat/${currentSessionId}`, {
                method: "POST",
                body: new URLSearchParams({ prompt })
            });
            if (!res.ok) {
                const err = await res.json().catch(() => ({}));
                throw new Error(err.error || `Server error ${res.status}`);
            }
        }

        input.value = '';
        input.style.height = 'auto'; // Reset height

    } catch (err) {
        showErrorInChat(`Failed to send: ${err.message}`);
        setWorking(false);
    } finally {
        sendBtn.disabled = isWorking;
    }
}

// ── Stop ──────────────────────────────────────────────────────────────────────

function stopAgent() {
  const sid = document.getElementById('current-session').value;
  fetch(`/stop/${sid}`, { method: 'POST' }).catch(() => {});
  // Unlock the UI immediately; the backend stops at its next checkpoint.
  setWorking(false);
  const wsNode = document.getElementById('ws-container');
  if (wsNode) wsNode.innerHTML = '';
}

// ── New chat ──────────────────────────────────────────────────────────────────

function newChat() {
  const now = new Date();
  const pad = n => String(n).padStart(2,'0');
  const sid = `session_${now.getFullYear()}${pad(now.getMonth()+1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  document.getElementById('messages').innerHTML = '<div id="ws-container"></div>';
  document.getElementById('chat-title').textContent = 'Ask me anything';
  document.getElementById('current-session').value = sid;
  currentSession = sid;
  setWorking(false);
  connectWs(sid);

  // Add to sidebar
  const list = document.getElementById('session-list');
  const div  = document.createElement('div');
  div.className = 'session-item active';
  div.id = 'session-' + sid;
  div.onclick = () => loadSession(sid);
  div.innerHTML = `<span class="session-label">New chat</span>
    <button class="btn-icon" onclick="event.stopPropagation();deleteSession('${sid}',this.parentElement)">🗑</button>`;
  document.querySelectorAll('.session-item').forEach(e => e.classList.remove('active'));
  list.prepend(div);
}

// Old File upload removed


// ── Misc ──────────────────────────────────────────────────────────────────────

function setWorking(v) {
  isWorking = v;
  document.getElementById('stop-row').classList.toggle('hidden', !v);
  document.getElementById('send-btn').disabled = v;
  document.getElementById('msg-input').placeholder = v ? 'Agent is working…' : 'Message…';
  if (v) document.getElementById('stop-btn').textContent = '⏹ Stop';
}

function scrollBottom() {
  requestAnimationFrame(() => {
    const el = document.getElementById('messages');
    el.scrollTop = el.scrollHeight;
  });
}

function escHtml(t) {
  return t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function deleteSession(sid, el) {
  if (!confirm('Delete this chat?')) return;
  fetch('/sessions/' + sid, { method: 'DELETE' }).then(() => el.remove());
}

// Keyboard: Enter sends, Shift+Enter = newline (not applicable for input, kept for reference)
document.addEventListener('DOMContentLoaded', () => {
  const inp = document.getElementById('msg-input');

  // existing Enter-to-send handler
  inp.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      document.getElementById('chat-form').dispatchEvent(new Event('submit'));
    }
  });

  // NEW: auto-grow textarea as user types
  inp.addEventListener('input', function () {
    this.style.height = 'auto';
    this.style.height = Math.min(this.scrollHeight, 200) + 'px';
  });

  document.getElementById('stop-btn').addEventListener('click', stopAgent);

});

// ── Voice input (Chrome speech recognition, Ukrainian) ──────────────────────
(function initVoiceInput() {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const micBtn = document.getElementById('mic-btn');
  const input = document.getElementById('msg-input');
  if (!Recognition || !micBtn || !input) return;
  micBtn.hidden = false;
  let recognition = null;
  let listening = false;
  let baseText = '';

  micBtn.addEventListener('click', () => {
    if (listening) { recognition.stop(); return; }
    recognition = new Recognition();
    recognition.lang = 'uk-UA';
    recognition.interimResults = true;
    recognition.continuous = true;
    baseText = input.value ? input.value.replace(/\s+$/, '') + ' ' : '';
    recognition.onresult = (event) => {
      let finalText = '';
      let interimText = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const result = event.results[i];
        if (result.isFinal) finalText += result[0].transcript;
        else interimText += result[0].transcript;
      }
      if (finalText) baseText += finalText;
      input.value = baseText + interimText;
      input.dispatchEvent(new Event('input'));
    };
    recognition.onend = () => {
      listening = false;
      micBtn.classList.remove('recording');
      input.focus();
    };
    recognition.onerror = () => {
      listening = false;
      micBtn.classList.remove('recording');
    };
    recognition.start();
    listening = true;
    micBtn.classList.add('recording');
  });
})();
