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
      const historyHtml = (data.messages || []).map(m =>
        `<div class="message ${m.role}"><div class="bubble">${renderMessage(m.content)}</div></div>`
      ).join('');
      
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
    const name = document.querySelector('[data-role="file-badge-name"]');
    name.textContent = file.name;
    badge.hidden = false;
});

document.addEventListener('upload:cleared', () => {
    const badge = document.querySelector('[data-role="file-badge"]');
    const name = document.querySelector('[data-role="file-badge-name"]');
    const fileInput = document.querySelector('[data-role="file-input"]');
    name.textContent = '';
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

    // Show user bubble immediately
    const msgs = document.getElementById('messages');
    let display = prompt;
    if (uploadState.file) {
        display = `📎 \`${uploadState.file.name}\`\n\n${prompt}`;
    }
    const bubbleDiv = document.createElement('div');
    bubbleDiv.className = 'message user';
    bubbleDiv.innerHTML = `<div class="bubble">${renderMessage(display)}</div>`;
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
  fetch(`/stop/${sid}`, { method: 'POST' });
  document.getElementById('stop-btn').textContent = '⏹ Stopping…';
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

function toggleUpload() {
  document.getElementById('upload-popup').classList.toggle('hidden');
}

// ── Misc ──────────────────────────────────────────────────────────────────────

function closeBrowser() {
  fetch('/stop/' + document.getElementById('current-session').value, { method: 'POST' });
  fetch('/browser/close', { method: 'POST' }).catch(() => {});
}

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

  // Close upload popup when clicking outside
  document.addEventListener('click', e => {
    const popup = document.getElementById('upload-popup');
    const wrap  = document.querySelector('.attach-wrap');
    if (popup && !popup.classList.contains('hidden') && !wrap.contains(e.target)) {
      popup.classList.add('hidden');
    }
  });
});
