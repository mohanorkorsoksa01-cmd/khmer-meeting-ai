/* Khmer Smart Meeting AI & Telegram Bot - Modern Multi-Device PWA */

const STATE = {
  liveType: 'meeting',
  upType: 'meeting',
  selectedFile: null,
  settings: {},
  speakerRoles: [
    'អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ',
    'វាគ្មិន',
    'គ្រូបង្គោល',
    'សិក្ខាកាម',
    'អ្នកចូលរួមប្រជុំ',
    'លេខាធិការ / អ្នកកត់ត្រា',
  ],
  meetings: [],
  activeFolder: 'ALL',
  currentMeeting: null,
  activeDetailTab: 'brief',
  loadedFrames: { brief: false, summary: false, full: false },
  pollTimer: null,

  // Live Unlimited Zero-Loss Recorder State (with Pause/Resume + WakeLock)
  isRecording: false,
  isPaused: false,
  pauseStartMs: 0,
  totalPausedMs: 0,
  wakeLock: null,
  captureOnline: false,
  liveMeetingId: null,
  mediaStream: null,
  extraStreams: [],
  mediaRecorder: null,
  audioCtx: null,
  analyser: null,
  animFrame: null,
  recStartMs: 0,
  timerInterval: null,
  chunkInterval: null,
  chunkIndex: 0,
  pendingUploads: [],
  offlineChunkQueue: [],
  stoppingLive: false,
  speechRec: null,
  speechRecActive: false,
  lastSpeechResultMs: 0,
  liveSegments: [],
  livePulseInterval: null,
  lastChunkFlushMs: 0,
  studioAudioCtx: null,
};

function getActiveElapsedSec() {
  if (!STATE.recStartMs) return 0;
  const pausedNow = STATE.isPaused && STATE.pauseStartMs ? (Date.now() - STATE.pauseStartMs) : 0;
  return Math.max(0, (Date.now() - STATE.recStartMs - STATE.totalPausedMs - pausedNow) / 1000);
}

async function acquireWakeLock() {
  try {
    if ('wakeLock' in navigator && !STATE.wakeLock) {
      STATE.wakeLock = await navigator.wakeLock.request('screen');
      STATE.wakeLock.addEventListener('release', () => { STATE.wakeLock = null; });
    }
  } catch (e) {}
}

function releaseWakeLock() {
  try {
    if (STATE.wakeLock) {
      STATE.wakeLock.release().catch(() => {});
      STATE.wakeLock = null;
    }
  } catch (e) {}
}

const TYPE_LABELS = {
  meeting: '📋 កិច្ចប្រជុំ',
  workshop: '🎤 សិក្ខាសាលា',
  training: '🎓 វគ្គបណ្តុះបណ្តាល',
};

function showToast(msg, duration = 3800) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.style.display = 'block';
  clearTimeout(t._timer);
  t._timer = setTimeout(() => { t.style.display = 'none'; }, duration);
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatHMS(totalSeconds) {
  const s = Math.max(0, Math.floor(totalSeconds));
  const h = String(Math.floor(s / 3600)).padStart(2, '0');
  const m = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
  const sec = String(s % 60).padStart(2, '0');
  return `${h}:${m}:${sec}`;
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !url.startsWith('/api/auth/')) {
    showLockScreen();
    throw new Error(data.detail || '🔒 សូមបញ្ចូលពាក្យសម្ងាត់ជាមុនសិន!');
  }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

// ---------- Security Auth Lock Screen ----------

function showLockScreen() {
  const ov = document.getElementById('authLockOverlay');
  if (ov) {
    ov.style.display = 'flex';
    const inp = document.getElementById('loginPasswordInput');
    if (inp) { inp.value = ''; setTimeout(() => inp.focus(), 50); }
  }
}

function hideLockScreen() {
  const ov = document.getElementById('authLockOverlay');
  if (ov) ov.style.display = 'none';
}

function toggleLoginEye() {
  const inp = document.getElementById('loginPasswordInput');
  if (inp) inp.type = inp.type === 'password' ? 'text' : 'password';
}

function applyUrlBridgeParams() {
  try {
    const params = new URLSearchParams(window.location.search || '');
    const view = params.get('view');
    const chatId = (params.get('chat_id') || '').trim();
    const preTitle = (params.get('title') || '').trim();
    if (chatId) STATE.telegramReturnChatId = chatId;
    if (preTitle) {
      const upTitleEl = document.getElementById('upTitle');
      if (upTitleEl && !upTitleEl.value.trim()) upTitleEl.value = preTitle;
    }
    if (view === 'upload') {
      switchView('upload');
      if (chatId) {
        showToast('📨 សូមជ្រើសរើសឯកសារសម្លេងធំ (>20MB) ដើម្បី Upload — រួចរាល់ប្រព័ន្ធនឹងផ្ញើ Word & PDF ចូល Telegram វិញស្វ័យប្រវត្តិ!', 6000);
      }
    }
  } catch (e) {}
}

async function checkAuthAndBoot() {
  try {
    const st = await api('/api/auth/status');
    if (st.authenticated) {
      hideLockScreen();
      loadSettings();
      applyUrlBridgeParams();
    } else {
      showLockScreen();
    }
  } catch (e) {
    showLockScreen();
  }
}

async function submitLogin() {
  const inp = document.getElementById('loginPasswordInput');
  const errEl = document.getElementById('loginErrorMsg');
  const btn = document.getElementById('btnUnlockApp');
  const pw = (inp.value || '').trim();
  errEl.textContent = '';
  if (!pw) {
    errEl.textContent = '⚠️ សូមបញ្ចូលពាក្យសម្ងាត់!';
    return;
  }
  btn.disabled = true;
  try {
    await api('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: pw }),
    });
    hideLockScreen();
    showToast('🔓 ដោះសោដោយជោគជ័យ! សូមស្វាគមន៍បង!');
    loadSettings();
    applyUrlBridgeParams();
  } catch (e) {
    errEl.textContent = e.message || '❌ ពាក្យសម្ងាត់មិនត្រឹមត្រូវទេ!';
    inp.select();
  } finally {
    btn.disabled = false;
  }
}

async function logoutApp() {
  try {
    await api('/api/auth/logout', { method: 'POST' });
  } catch (e) {}
  showLockScreen();
  showToast('🔒 បានចាក់សោកម្មវិធីរួចរាល់!');
}

async function changeAppPassword() {
  const cur = document.getElementById('pwCurrent').value.trim();
  const nw = document.getElementById('pwNew').value.trim();
  if (!cur || !nw) {
    showToast('⚠️ សូមបញ្ចូលពាក្យសម្ងាត់ចាស់ និងថ្មី!');
    return;
  }
  try {
    await api('/api/auth/change-password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: cur, new_password: nw }),
    });
    document.getElementById('pwCurrent').value = '';
    document.getElementById('pwNew').value = '';
    showToast('✅ បានប្តូរពាក្យសម្ងាត់ថ្មី និងចាក់សោឧបករណ៍ផ្សេងទាំងអស់រួចរាល់!');
  } catch (e) {
    showToast('❌ ' + e.message, 5000);
  }
}

// ---------- Navigation (Desktop + Mobile Sync) ----------

function switchView(name) {
  if (name !== 'detail' && STATE.pollTimer) {
    clearInterval(STATE.pollTimer);
    STATE.pollTimer = null;
  }
  document.querySelectorAll('.view').forEach((v) => v.classList.remove('active'));
  const target = document.getElementById(`view-${name}`);
  if (target) target.classList.add('active');

  document.querySelectorAll('.nav-btn, .mob-tab').forEach((b) => {
    b.classList.toggle('active', b.dataset.view === name);
  });

  window.scrollTo({ top: 0, behavior: 'smooth' });

  if (name === 'library') loadMeetings();
  if (name === 'studio') loadAudioStudio();
  if (name === 'glossary') loadGlossary();
  if (name === 'chat') loadGlobalChat();
  if (name === 'settings') loadSettings();
  if (name === 'devices') loadTunnelStatus();
}

function selectType(prefix, type) {
  if (prefix === 'live') {
    STATE.liveType = type;
    document.querySelectorAll('#liveTypePills .studio-pill').forEach((el) => {
      el.classList.toggle('selected', el.dataset.type === type);
    });
  } else {
    STATE.upType = type;
    document.querySelectorAll('#upTypeCards .type-card').forEach((el) => {
      el.classList.toggle('selected', el.dataset.type === type);
    });
  }
}

// ---------- Health, Settings & Multi-Device Tunnel ----------

async function loadHealth() {
  try {
    const h = await api('/api/health');
    if (h.speaker_roles) STATE.speakerRoles = h.speaker_roles;

    const stAi = document.getElementById('stAi');
    if (h.asr) STATE.asrInfo = h.asr;
    if (h.asr && stAi) {
      stAi.className = h.asr.tier === 'pro' ? 'pill pill-ok' : 'pill pill-warn';
      stAi.textContent = h.asr.tier === 'pro' ? h.asr.label_km.replace('Pro: ', '') : (h.asr.tier === 'offline' ? 'Krama Offline' : 'Basic Free');
      renderAsrBanner('liveAsrBanner', h.asr);
      renderAsrBanner('uploadAsrBanner', h.asr);
    } else if (stAi) {
      stAi.className = h.ai_key_configured ? 'pill pill-ok' : 'pill pill-warn';
      stAi.textContent = h.ai_key_configured ? (h.ai_provider === 'gemini' ? 'Gemini' : 'OpenAI') : 'Basic Free';
    }

    const stTg = document.getElementById('stTg');
    const tgDetail = document.getElementById('tgStatusDetail');
    const tgLinkBtn = document.getElementById('tgBotLinkBtn');
    if (h.telegram && h.telegram.running) {
      stTg.className = 'pill pill-ok';
      stTg.textContent = h.telegram.bot_username || 'ដំណើរការ';
      if (tgDetail) tgDetail.textContent = `✅ Bot កំពុងដំណើរការ (${h.telegram.bot_username})`;
      if (tgLinkBtn && h.telegram.bot_link) {
        tgLinkBtn.href = h.telegram.bot_link;
        tgLinkBtn.textContent = `💬 បើក ${h.telegram.bot_username}`;
        tgLinkBtn.style.display = 'inline-flex';
      }
    } else {
      stTg.className = 'pill pill-warn';
      stTg.textContent = 'មិនទាន់ភ្ជាប់';
      if (tgDetail) tgDetail.textContent = `⚠️ Bot មិនទាន់ដំណើរការ`;
      if (tgLinkBtn) tgLinkBtn.style.display = 'none';
    }

    updateTunnelUI(h.tunnel);
  } catch (e) {
    console.error(e);
  }
}

function updateTunnelUI(t) {
  if (!t) return;
  const stTun = document.getElementById('stTunnel');
  if (stTun) {
    if (t.running && t.public_url) {
      stTun.className = 'pill pill-ok';
      stTun.textContent = 'HTTPS រួចរាល់';
    } else {
      stTun.className = 'pill pill-warn';
      stTun.textContent = 'Wi-Fi / ក្នុងម៉ាស៊ីន';
    }
  }
  const pubInput = document.getElementById('devPublicUrl');
  const locInput = document.getElementById('devLocalUrl');
  const lanInput = document.getElementById('devLanUrl');
  const qrWrap = document.getElementById('devQrWrap');
  if (locInput) locInput.value = t.local_url || 'http://127.0.0.1:8000';
  if (lanInput) lanInput.value = t.lan_url || '';
  if (pubInput) pubInput.value = t.public_url || '';
  if (qrWrap) {
    const targetUrl = t.public_url || t.lan_url || t.local_url;
    if (targetUrl) {
      const qrSrc = `https://api.qrserver.com/v1/create-qr-code/?size=200x200&data=${encodeURIComponent(targetUrl)}`;
      qrWrap.innerHTML = `
        <img src="${qrSrc}" alt="QR Code" style="width:185px;height:185px;border-radius:10px;border:4px solid #fff;box-shadow:0 4px 12px rgba(0,0,0,0.1);" />
        <div style="font-size:12px;color:var(--navy);font-weight:bold;margin-top:8px;">
          ${t.public_url ? '📱 ស្កេន QR Code នេះដើម្បីបើកលើទូរសព្ទគ្រប់ទីកន្លែង!' : '📱 ស្កេន QR លើ Wi-Fi ដូចគ្នា (ឬចុចប៊ូតុង HTTPS ខាងលើ)'}
        </div>`;
    }
  }
}

async function loadTunnelStatus() {
  try {
    const res = await api('/api/tunnel/status');
    updateTunnelUI(res.tunnel);
  } catch (e) {}
}

async function startPublicTunnel() {
  showToast('🌐 កំពុងបង្កើត Link HTTPS សុវត្ថិភាពសម្រាប់ទូរសព្ទ និង Telegram...');
  try {
    const res = await api('/api/tunnel/start', { method: 'POST' });
    updateTunnelUI(res.tunnel);
    if (res.tunnel && res.tunnel.public_url) {
      showToast('✅ Link HTTPS រួចរាល់! បងអាចស្កេន QR ឬបើកលើទូរសព្ទបានភ្លាម!');
    } else {
      showToast('⚠️ មិនអាចបង្កើត Tunnel បានទេ៖ ' + ((res.tunnel && res.tunnel.last_error) || ''));
    }
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

function copyField(id) {
  const el = document.getElementById(id);
  if (!el || !el.value) return;
  navigator.clipboard.writeText(el.value).then(() => showToast('📋 បានចម្លង Link រួចរាល់!'));
}

async function loadSettings() {
  try {
    const data = await api('/api/settings');
    const s = data.settings || {};
    STATE.settings = s;

    document.getElementById('setProvider').value = s.ai_provider || 'gemini';
    document.getElementById('setGeminiKey').value = s.gemini_api_key || '';
    document.getElementById('setGeminiModel').value = ['gemini-3.5-flash', 'gemini-3.8-flash', 'gemini-3.5-flash-lite'].includes(s.gemini_model) ? s.gemini_model : 'gemini-3.5-flash';
    document.getElementById('setOpenaiKey').value = s.openai_api_key || '';
    document.getElementById('setOpenaiModel').value = s.openai_model || 'gpt-4o';
    if (document.getElementById('setElevenLabsKey')) document.getElementById('setElevenLabsKey').value = s.elevenlabs_api_key || '';
    if (document.getElementById('setSonioxKey')) document.getElementById('setSonioxKey').value = s.soniox_api_key || '';
    if (document.getElementById('setCustomKeyterms')) document.getElementById('setCustomKeyterms').value = s.custom_keyterms || '';
    if (document.getElementById('setAutoTgReport')) document.getElementById('setAutoTgReport').checked = (s.auto_send_telegram_report || '1') !== '0';
    document.getElementById('setTgToken').value = s.telegram_bot_token || '';
    document.getElementById('setTgChat').value = s.telegram_default_chat_id || '';
    document.getElementById('setTgApiId').value = s.telegram_api_id || '';
    document.getElementById('setTgApiHash').value = s.telegram_api_hash || '';
    document.getElementById('setMinistry').value = s.default_ministry || '';
    document.getElementById('setDept').value = s.default_department || '';
    document.getElementById('setLoc').value = s.default_location || '';
    document.getElementById('setPrepTitle').value = s.default_preparer_title || '';
    document.getElementById('setPrepName').value = s.default_preparer_name || '';
    document.getElementById('setAppTitle').value = s.default_approver_title || '';
    document.getElementById('setAppName').value = s.default_approver_name || '';
    document.getElementById('setLiveSec').value = s.live_chunk_seconds || '180';

    if (!document.getElementById('liveMinistry').value) document.getElementById('liveMinistry').value = s.default_ministry || '';
    if (!document.getElementById('liveDept').value) document.getElementById('liveDept').value = s.default_department || '';
    if (!document.getElementById('liveLocation').value) document.getElementById('liveLocation').value = s.default_location || '';
    if (!document.getElementById('upMinistry').value) document.getElementById('upMinistry').value = s.default_ministry || '';
    if (!document.getElementById('upDept').value) document.getElementById('upDept').value = s.default_department || '';
    if (!document.getElementById('upLocation').value) document.getElementById('upLocation').value = s.default_location || '';

    loadHealth();
  } catch (e) {
    showToast('មិនអាចទាញការកំណត់បានទេ៖ ' + e.message);
  }
}

async function saveSettings() {
  const payload = {
    ai_provider: document.getElementById('setProvider').value,
    gemini_api_key: document.getElementById('setGeminiKey').value.trim(),
    gemini_model: document.getElementById('setGeminiModel').value,
    openai_api_key: document.getElementById('setOpenaiKey').value.trim(),
    openai_model: document.getElementById('setOpenaiModel').value,
    elevenlabs_api_key: (document.getElementById('setElevenLabsKey') || {}).value ? document.getElementById('setElevenLabsKey').value.trim() : '',
    soniox_api_key: (document.getElementById('setSonioxKey') || {}).value ? document.getElementById('setSonioxKey').value.trim() : '',
    custom_keyterms: (document.getElementById('setCustomKeyterms') || {}).value ? document.getElementById('setCustomKeyterms').value.trim() : '',
    auto_send_telegram_report: document.getElementById('setAutoTgReport') && !document.getElementById('setAutoTgReport').checked ? '0' : '1',
    telegram_bot_token: document.getElementById('setTgToken').value.trim(),
    telegram_default_chat_id: document.getElementById('setTgChat').value.trim(),
    telegram_api_id: document.getElementById('setTgApiId').value.trim(),
    telegram_api_hash: document.getElementById('setTgApiHash').value.trim(),
    default_ministry: document.getElementById('setMinistry').value.trim(),
    default_department: document.getElementById('setDept').value.trim(),
    default_location: document.getElementById('setLoc').value.trim(),
    default_preparer_title: document.getElementById('setPrepTitle').value.trim(),
    default_preparer_name: document.getElementById('setPrepName').value.trim(),
    default_approver_title: document.getElementById('setAppTitle').value.trim(),
    default_approver_name: document.getElementById('setAppName').value.trim(),
    live_chunk_seconds: document.getElementById('setLiveSec').value || '180',
  };
  try {
    await api('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    showToast('✅ បានរក្សាទុកការកំណត់ និងភ្ជាប់ប្រព័ន្ធរួចរាល់!');
    await loadSettings();
  } catch (e) {
    showToast('❌ កំហុស៖ ' + e.message);
  }
}

async function restartTelegramBot() {
  try {
    const res = await api('/api/telegram/restart', { method: 'POST' });
    loadHealth();
    if (res.telegram && res.telegram.running) {
      showToast(`✅ Telegram Bot (${res.telegram.bot_username}) កំពុងដំណើរការហើយ!`);
    } else {
      showToast(`⚠️ មិនអាចភ្ជាប់ Bot៖ ${(res.telegram && res.telegram.last_error) || ''}`);
    }
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

async function autoDetectTelegramChat() {
  try {
    const res = await api('/api/telegram/chats');
    const chats = res.chats || [];
    const wrap = document.getElementById('tgDetectedChats');
    if (!chats.length) {
      wrap.innerHTML =
        '<div style="font-size:12px;color:var(--warning);">⚠️ សូមបើក Bot លើ Telegram ហើយចុច <strong>Start</strong> រួចចុចប៊ូតុងនេះម្តងទៀត។</div>';
      return;
    }
    const first = chats[chats.length - 1];
    document.getElementById('setTgChat').value = first.chat_id;
    wrap.innerHTML = chats
      .map(
        (c) =>
          `<button class="btn btn-outline btn-sm" style="margin:3px 4px 0 0;" onclick="document.getElementById('setTgChat').value='${escapeHtml(c.chat_id)}'; saveSettings();">✅ ${escapeHtml(c.title)} (${escapeHtml(c.chat_id)})</button>`
      )
      .join('');
    await saveSettings();
    showToast(`✅ រកឃើញ Chat ID (${first.title}) ដោយស្វ័យប្រវត្តិ!`);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

async function testTelegramBot() {
  const chatId = document.getElementById('setTgChat').value.trim();
  try {
    await api('/api/telegram/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_id: chatId || null }),
    });
    showToast('✅ បានផ្ញើសារសាកល្បងចូល Telegram ជោគជ័យ!');
  } catch (e) {
    showToast('❌ ' + e.message, 5000);
  }
}

// ---------- LIVE 25-HOUR ZERO-LOSS STUDIO RECORDER (NO SPEAKER PICKER CLUTTER!) ----------

function buildStudioEnhancedStream(rawStreams) {
  // Broadcast Zero-Clipping Studio Meeting Room Audio Chain:
  // Highpass (80Hz cuts AC hum) -> Gentle Presence (+2dB @ 2800Hz clarifies Khmer consonants) ->
  // Gentle Compressor (lifts distant speakers cleanly) -> Brickwall Safety Limiter (-3dB, ZERO clipping!)
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  const dest = ctx.createMediaStreamDestination();

  const highpass = ctx.createBiquadFilter();
  highpass.type = 'highpass';
  highpass.frequency.value = 80;

  const presence = ctx.createBiquadFilter();
  presence.type = 'peaking';
  presence.frequency.value = 2800;
  presence.Q.value = 1.0;
  presence.gain.value = 2.0;

  const comp = ctx.createDynamicsCompressor();
  comp.threshold.value = -22;
  comp.knee.value = 24;
  comp.ratio.value = 3;
  comp.attack.value = 0.005;
  comp.release.value = 0.2;

  const limiter = ctx.createDynamicsCompressor();
  limiter.threshold.value = -3;
  limiter.knee.value = 0;
  limiter.ratio.value = 20;
  limiter.attack.value = 0.001;
  limiter.release.value = 0.06;

  highpass.connect(presence);
  presence.connect(comp);
  comp.connect(limiter);
  limiter.connect(dest);

  rawStreams.forEach((st) => {
    if (st && st.getAudioTracks().length > 0) {
      ctx.createMediaStreamSource(st).connect(highpass);
    }
  });
  STATE.studioAudioCtx = ctx;
  return dest.stream;
}

async function startLiveRecording() {
  if (STATE.isRecording) return;

  const audioSrcSel = document.getElementById('liveAudioSource');
  const captureOnline = audioSrcSel && audioSrcSel.value === 'online';
  STATE.extraStreams = [];

  try {
    const micStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
        sampleRate: 48000,
      },
    });
    STATE.extraStreams.push(micStream);

    if (captureOnline && navigator.mediaDevices.getDisplayMedia) {
      try {
        showToast('💻 សូមជ្រើសរើសផ្ទាំង Zoom / Google Meet / Teams ហើយធីក "Share tab/system audio"!');
        const sysStream = await navigator.mediaDevices.getDisplayMedia({ audio: true, video: true });
        sysStream.getVideoTracks().forEach((vt) => vt.stop());
        STATE.extraStreams.push(sysStream);
      } catch (sysErr) {
        showToast('⚠️ មិនអាចចាប់សម្លេងប្រព័ន្ធបាន — បន្តថតតាមមីក្រូហ្វូនជំនួសវិញ!', 4000);
      }
    }
    STATE.mediaStream = buildStudioEnhancedStream(STATE.extraStreams);
  } catch (err) {
    showToast('❌ មិនអាចបើកមីក្រូហ្វូនបានទេ! សូមអនុញ្ញាត (Allow) មីក្រូហ្វូន ឬប្រើ Link HTTPS លើទូរសព្ទ។', 5000);
    return;
  }

  const title =
    document.getElementById('liveTitle').value.trim() ||
    `${TYPE_LABELS[STATE.liveType]} (${new Date().toLocaleDateString('km-KH')})`;

  try {
    const res = await api('/api/meetings/live/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title,
        meeting_type: STATE.liveType,
        ministry: document.getElementById('liveMinistry').value.trim(),
        department: document.getElementById('liveDept').value.trim(),
        doc_number: document.getElementById('liveDocNum').value.trim(),
        location: document.getElementById('liveLocation').value.trim(),
        chairperson: document.getElementById('liveChair').value.trim(),
        participants_summary: document.getElementById('liveParticipants').value.trim(),
        manual_notes: document.getElementById('liveManualNotes').value.trim(),
      }),
    });

    STATE.liveMeetingId = res.meeting.id;
    STATE.isRecording = true;
    STATE.isPaused = false;
    STATE.pauseStartMs = 0;
    STATE.totalPausedMs = 0;
    STATE.captureOnline = captureOnline;
    STATE.stoppingLive = false;
    STATE.chunkIndex = 0;
    STATE.pendingUploads = [];
    STATE.offlineChunkQueue = [];
    STATE.fullSessionBlobs = [];
    STATE.liveSegments = [];
    const dlAudBtn = document.getElementById('btnDownloadLiveAudio');
    if (dlAudBtn) dlAudBtn.style.display = 'none';
    STATE.speechRecActive = false;
    STATE.lastSpeechResultMs = 0;
    STATE.recStartMs = Date.now();
    STATE.lastChunkFlushMs = Date.now();
    try { localStorage.removeItem('kh_meeting_live_backup'); } catch (e) {}
    const recBanner = document.getElementById('liveRecoveryBanner');
    if (recBanner) recBanner.style.display = 'none';

    const badge = document.getElementById('recBadge');
    badge.classList.remove('rec-pulse-paused');
    badge.style.display = 'inline-flex';
    const badgeTxt = document.getElementById('recBadgeText');
    if (badgeTxt) badgeTxt.textContent = 'កំពុងថតសម្លេងផ្ទាល់ (មិនកំណត់ម៉ោង ∞ • Auto-Save)';
    const sigPill = document.getElementById('micSignalPill');
    if (sigPill) sigPill.style.display = 'inline-flex';

    document.getElementById('btnStartRec').style.display = 'none';
    document.getElementById('btnPauseRec').style.display = 'inline-flex';
    document.getElementById('btnResumeRec').style.display = 'none';
    document.getElementById('btnPinMoment').style.display = 'inline-flex';
    document.getElementById('btnFlushChunk').style.display = 'inline-flex';
    document.getElementById('btnStopRec').style.display = 'inline-flex';
    document.getElementById('liveInterimBox').textContent = '🎙️ កំពុងថតសម្លេង... រក្សាទុកសម្លេងដើមស្វ័យប្រវត្តិទាំងក្នុងឧបករណ៍ + Server + Telegram Cloud!';
    document.getElementById('liveTranscriptFeed').innerHTML =
      '<div style="color:var(--muted);font-size:13px;text-align:center;padding:24px;">🎙️ កំពុងស្តាប់សម្លេង... អត្ថបទខ្មែរ-អង់គ្លេសនឹងលោតឡើងដោយស្វ័យប្រវត្តិ (បងអាចផ្អាកពេលសម្រាក ឬចម្លងបានភ្លាមៗដោយមិនបាត់អក្សរឡើយ!)</div>';
    updateLiveSegCount();

    acquireWakeLock();
    startWaveformVisualizer(STATE.mediaStream);
    beginNextRecorderCycle();
    if (STATE.asrInfo && STATE.asrInfo.tier === 'pro') {
      startProRealtimeStream(STATE.liveMeetingId, STATE.mediaStream);
    } else {
      startBrowserSpeechRecognition();
    }

    STATE.timerInterval = setInterval(() => {
      if (!STATE.isRecording || STATE.isPaused) return;
      document.getElementById('recTimer').textContent = formatHMS(getActiveElapsedSec());
    }, 500);

    // Unified Smart Live Chunk Scheduler (ZERO colliding timers, ZERO 5s mid-word stubs!):
    // - If Browser SpeechRecognition is unavailable/silent (Edge, iPhone Safari, Telegram): clean 20s AI slices
    //   for high-context Khmer accuracy & sustainable Free-Tier quota!
    // - If Browser SpeechRecognition IS actively typing live words: instant 0.3s captions + 90s full-fidelity AI slices!
    STATE.livePulseInterval = setInterval(() => {
      if (!STATE.isRecording || STATE.isPaused || STATE.stoppingLive) return;
      const now = Date.now();
      const secsSinceFlush = (now - (STATE.lastChunkFlushMs || STATE.recStartMs)) / 1000;
      const secsSinceSpeech = STATE.lastSpeechResultMs ? (now - STATE.lastSpeechResultMs) / 1000 : 999;
      const browserTyping = STATE.speechRecActive && secsSinceSpeech < 20;
      // Save every 20s reliably (instant <0.3s non-blocking server save -> ZERO dropped minutes!)
      const targetSec = browserTyping ? 30 : 20;
      if (secsSinceFlush >= targetSec) {
        flushCurrentLiveChunk(!browserTyping);
        retryOfflineChunks();
      }
      pollLiveServerTranscript();
    }, 4000);
    STATE.chunkInterval = null;

    showToast('🎙️ ចាប់ផ្តើមថត Studio Mic Boost + អក្សរលោតផ្ទាល់ជោគជ័យ (អាចផ្អាកពេលសម្រាកបាន ∞)!');
  } catch (e) {
    showToast('❌ កំហុសចាប់ផ្តើមថត៖ ' + e.message);
    cleanupStream();
  }
}

function startBrowserSpeechRecognition() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    STATE.speechRecActive = false;
    const box = document.getElementById('liveInterimBox');
    if (box) box.textContent = '🤖 កំពុងប្រើប្រព័ន្ធ AI Live Captions ស្វ័យប្រវត្តិ (អក្សរខ្មែរ-អង់គ្លេសនឹងលោតរៀងរាល់ ១២ វិនាទី)...';
    return;
  }

  try {
    const rec = new SR();
    const langSel = document.getElementById('liveSpeechLang');
    rec.lang = (langSel && langSel.value) || 'km-KH';
    rec.continuous = true;
    rec.interimResults = true;

    rec.onstart = () => {
      STATE.speechRecActive = true;
    };

    rec.onresult = (event) => {
      STATE.speechRecActive = true;
      STATE.lastSpeechResultMs = Date.now();
      let interim = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const transcript = (event.results[i][0].transcript || '').trim();
        if (!transcript) continue;
        if (event.results[i].isFinal) {
          if (STATE.isPaused) continue;
          const elapsed = getActiveElapsedSec();
          const ts = formatHMS(elapsed);
          const autoTr = document.getElementById('chkAutoTranslate').checked;

          const segObj = {
            start: ts,
            end: ts,
            speaker_name: 'សម្លេងកិច្ចប្រជុំ',
            speaker_role: 'Live Captions',
            text: transcript,
            original_text: '',
            _fromBrowser: true,
            _sec: elapsed,
          };
          STATE.liveSegments.push(segObj);
          persistLiveBackup();
          renderLiveFeed(STATE.liveSegments);

          if (STATE.liveMeetingId) {
            const p = api(`/api/meetings/${STATE.liveMeetingId}/live/text`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                start: ts,
                end: ts,
                speaker_key: 'Speaker 1',
                role: 'អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ',
                text: transcript,
                language: rec.lang.startsWith('km') ? 'km' : 'en',
                auto_translate: autoTr,
                duration_seconds: elapsed,
              }),
            })
              .then((res) => {
                if (res && res.translated && res.khmer_text) {
                  segObj.text = res.khmer_text;
                  segObj.original_text = res.original_text;
                  persistLiveBackup();
                  renderLiveFeed(STATE.liveSegments);
                }
              })
              .catch(() => {});
            STATE.pendingUploads.push(p);
            p.finally(() => {
              const idx = STATE.pendingUploads.indexOf(p);
              if (idx >= 0) STATE.pendingUploads.splice(idx, 1);
            });
          }
        } else {
          interim += transcript + ' ';
        }
      }
      const box = document.getElementById('liveInterimBox');
      if (box) box.textContent = interim ? `🗣️ ${interim}` : '🎙️ កំពុងស្តាប់សម្លេងខ្មែរ & អង់គ្លេស...';
    };

    rec.onend = () => {
      if (STATE.isRecording && !STATE.isPaused && !STATE.stoppingLive) {
        try {
          const langSel2 = document.getElementById('liveSpeechLang');
          rec.lang = (langSel2 && langSel2.value) || 'km-KH';
          rec.start();
        } catch (e) {
          STATE.speechRecActive = false;
        }
      }
    };
    rec.onerror = (ev) => {
      // If browser blocks SpeechRecognition (Edge/iOS/network), Server AI Live Pulse takes over automatically!
      if (ev && (ev.error === 'network' || ev.error === 'not-allowed' || ev.error === 'service-not-allowed' || ev.error === 'language-not-supported')) {
        STATE.speechRecActive = false;
        const box = document.getElementById('liveInterimBox');
        if (box) box.textContent = '🤖 កំពុងប្រើប្រព័ន្ធ AI Live Stream ស្វ័យប្រវត្តិ (អក្សរខ្មែរ-អង់គ្លេសនឹងលោតរៀងរាល់ ១២ វិនាទី)...';
      }
    };
    rec.start();
    STATE.speechRec = rec;
  } catch (e) {
    STATE.speechRecActive = false;
  }
}

function stopBrowserSpeechRecognition() {
  if (STATE.speechRec) {
    try {
      STATE.speechRec.onend = null;
      STATE.speechRec.stop();
    } catch (e) {}
    STATE.speechRec = null;
  }
  const box = document.getElementById('liveInterimBox');
  if (box) box.textContent = 'ត្រៀមខ្លួនរួចរាល់...';
}

function beginNextRecorderCycle() {
  if (!STATE.mediaStream || !STATE.isRecording || STATE.isPaused) return;
  const preferredTypes = [
    'audio/webm;codecs=opus',
    'audio/webm',
    'audio/mp4',
    'audio/ogg;codecs=opus',
  ];
  let mimeType = '';
  if (typeof MediaRecorder !== 'undefined' && typeof MediaRecorder.isTypeSupported === 'function') {
    mimeType = preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || '';
  }

  const opts = mimeType ? { mimeType, audioBitsPerSecond: 128000 } : { audioBitsPerSecond: 128000 };
  let recorder;
  try {
    recorder = new MediaRecorder(STATE.mediaStream, opts);
  } catch (e) {
    recorder = new MediaRecorder(STATE.mediaStream);
  }
  const actualMime = recorder.mimeType || mimeType || 'audio/webm';
  const parts = [];
  const thisChunkIdx = STATE.chunkIndex++;
  const thisStartSec = getActiveElapsedSec();

  recorder.ondataavailable = (ev) => {
    if (ev.data && ev.data.size > 0) parts.push(ev.data);
  };
  recorder.onstop = () => {
    const blob = new Blob(parts, { type: actualMime });
    const durSec = Math.max(1, getActiveElapsedSec() - thisStartSec);
    if (blob.size > 500) {
      if (!Array.isArray(STATE.fullSessionBlobs)) STATE.fullSessionBlobs = [];
      STATE.fullSessionBlobs.push(blob);
      const dlAudBtn = document.getElementById('btnDownloadLiveAudio');
      if (dlAudBtn) dlAudBtn.style.display = 'inline-flex';
      persistLiveAudioToLocalVault();
    }
    if (blob.size > 500 && STATE.liveMeetingId) {
      const p = uploadLiveChunkBlob(STATE.liveMeetingId, thisChunkIdx, thisStartSec, durSec, blob);
      STATE.pendingUploads.push(p);
      // Auto-prune completed promises so unlimited-hour live recording uses zero growing RAM!
      p.finally(() => {
        const idx = STATE.pendingUploads.indexOf(p);
        if (idx >= 0) STATE.pendingUploads.splice(idx, 1);
      });
    }
  };
  recorder.start();
  STATE.mediaRecorder = recorder;
}

function flushCurrentLiveChunk(isAiPulse = false) {
  if (!STATE.isRecording || STATE.isPaused || !STATE.mediaRecorder) return;
  if (STATE.mediaRecorder.state === 'recording') {
    STATE.lastChunkFlushMs = Date.now();
    STATE.mediaRecorder.stop();
    beginNextRecorderCycle();
    document.getElementById('recChunkStatus').textContent = isAiPulse
      ? `🤖 កំពុងបំលែងសម្លេងផ្ទាល់ផ្នែកទី ${STATE.chunkIndex} ជាអក្សរខ្មែរ-អង់គ្លេស...`
      : `💾 បានរក្សាទុកសម្លេងផ្នែកទី ${STATE.chunkIndex} ដោយសុវត្ថិភាព និងកំពុងវិភាគ AI...`;
  }
}

function pauseLiveRecording() {
  if (!STATE.isRecording || STATE.isPaused || STATE.stoppingLive) return;
  STATE.isPaused = true;
  STATE.pauseStartMs = Date.now();

  // Cleanly stop & save current audio slice up to the break (zero lost words!)
  if (STATE.mediaRecorder && STATE.mediaRecorder.state === 'recording') {
    try { STATE.mediaRecorder.stop(); } catch (e) {}
  }
  stopBrowserSpeechRecognition();
  stopProRealtimeStream();
  if (STATE.animFrame) { cancelAnimationFrame(STATE.animFrame); STATE.animFrame = null; }
  releaseWakeLock();

  const ts = formatHMS(getActiveElapsedSec());
  STATE.liveSegments.push({
    start: ts,
    end: ts,
    speaker_name: '☕ ម៉ោងសម្រាក',
    speaker_role: 'System',
    text: `— បានផ្អាកការថតសម្លេងជាបណ្តោះអាសន្ន (ម៉ោងសម្រាក) នៅនាទី ${ts} —`,
    original_text: '',
    _fromBrowser: false,
    _sec: getActiveElapsedSec(),
  });
  persistLiveBackup();
  renderLiveFeed(STATE.liveSegments);

  const badge = document.getElementById('recBadge');
  if (badge) badge.classList.add('rec-pulse-paused');
  const badgeTxt = document.getElementById('recBadgeText');
  if (badgeTxt) badgeTxt.textContent = 'បានផ្អាកថតបណ្តោះអាសន្ន (ម៉ោងសម្រាក — ចុច «បន្តការថត» ពេលចាប់ផ្តើមវិញ)';
  const sigPill = document.getElementById('micSignalPill');
  if (sigPill) {
    sigPill.className = 'pill pill-warn';
    sigPill.textContent = '⏸️ បានផ្អាកមីក្រូហ្វូន';
  }
  document.getElementById('btnPauseRec').style.display = 'none';
  document.getElementById('btnResumeRec').style.display = 'inline-flex';
  document.getElementById('btnFlushChunk').style.display = 'none';
  document.getElementById('liveInterimBox').textContent = '☕ កំពុងផ្អាកថតបណ្តោះអាសន្ន (ម៉ោងសម្រាក)... សម្លេងមុនសម្រាកត្រូវបានរក្សាទុកសុវត្ថិភាព ១០០% ហើយ!';
  document.getElementById('recChunkStatus').textContent = `⏸️ ផ្អាកនៅនាទី ${ts} • សូមចុច «▶️ បន្តការថតសម្លេង» នៅពេលចូលប្រជុំវិញ!`;
  showToast('⏸️ បានផ្អាកការថតសម្លេងបណ្តោះអាសន្ន (ម៉ោងសម្រាក)!');
}

async function resumeLiveRecording() {
  if (!STATE.isRecording || !STATE.isPaused || STATE.stoppingLive) return;

  // Auto-recover Studio Mic if mobile OS suspended AudioContext or ended mic tracks during a long break/call!
  try {
    const tracksDead = !STATE.mediaStream || STATE.mediaStream.getAudioTracks().every((t) => t.readyState !== 'live');
    if (tracksDead) {
      const micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1, sampleRate: 48000 },
      });
      STATE.extraStreams = [micStream];
      STATE.mediaStream = buildStudioEnhancedStream(STATE.extraStreams);
    } else if (STATE.studioAudioCtx && STATE.studioAudioCtx.state === 'suspended') {
      await STATE.studioAudioCtx.resume();
    }
  } catch (err) {
    showToast('❌ មិនអាចបើកមីក្រូហ្វូនឡើងវិញបានទេ! សូមពិនិត្យការអនុញ្ញាតមីក្រូហ្វូន។', 5000);
    return;
  }

  if (STATE.pauseStartMs) {
    STATE.totalPausedMs += (Date.now() - STATE.pauseStartMs);
    STATE.pauseStartMs = 0;
  }
  STATE.isPaused = false;
  STATE.lastSpeechResultMs = 0;
  STATE.lastChunkFlushMs = Date.now();

  const ts = formatHMS(getActiveElapsedSec());
  STATE.liveSegments.push({
    start: ts,
    end: ts,
    speaker_name: '▶️ បន្តកម្មវិធី',
    speaker_role: 'System',
    text: `— បន្តការថតសម្លេងឡើងវិញនៅនាទី ${ts} —`,
    original_text: '',
    _fromBrowser: false,
    _sec: getActiveElapsedSec(),
  });
  persistLiveBackup();
  renderLiveFeed(STATE.liveSegments);

  const badge = document.getElementById('recBadge');
  if (badge) badge.classList.remove('rec-pulse-paused');
  const badgeTxt = document.getElementById('recBadgeText');
  if (badgeTxt) badgeTxt.textContent = 'កំពុងថតសម្លេងផ្ទាល់ (មិនកំណត់ម៉ោង ∞ • Auto-Save)';
  document.getElementById('btnPauseRec').style.display = 'inline-flex';
  document.getElementById('btnResumeRec').style.display = 'none';
  document.getElementById('btnFlushChunk').style.display = 'inline-flex';
  document.getElementById('liveInterimBox').textContent = '🎙️ បន្តស្តាប់សម្លេងខ្មែរ & អង់គ្លេសឡើងវិញហើយ...';
  document.getElementById('recChunkStatus').textContent = '▶️ កំពុងបន្តថតសម្លេង និងបំលែងអក្សរផ្ទាល់ដោយស្វ័យប្រវត្តិ!';

  acquireWakeLock();
  startWaveformVisualizer(STATE.mediaStream);
  beginNextRecorderCycle();
  if (STATE.asrInfo && STATE.asrInfo.tier === 'pro') {
    startProRealtimeStream(STATE.liveMeetingId, STATE.mediaStream);
  } else {
    startBrowserSpeechRecognition();
  }
  showToast('▶️ បន្តការថតសម្លេងឡើងវិញជោគជ័យ!');
}

function pinLiveKeyMoment() {
  if (!STATE.isRecording) return;
  const ts = formatHMS(getActiveElapsedSec());
  const lastSpoken = STATE.liveSegments.length ? STATE.liveSegments[STATE.liveSegments.length - 1].text : '';
  const defaultHint = lastSpoken && !lastSpoken.startsWith('—') ? lastSpoken.slice(0, 120) : '';
  const note = window.prompt(`⭐ កត់ចំណាំចំណុចសំខាន់ / សេចក្តីសម្រេច នៅនាទី [${ts}] (អាចទុកទំនេរដើម្បីកត់ត្រាស្វ័យប្រវត្តិ)៖`, defaultHint);
  if (note === null) return;
  const cleanNote = (note || defaultHint || 'ចំណុចសំខាន់ដែលប្រធានអង្គប្រជុំបានសង្កត់ធ្ងន់').trim();

  const notesEl = document.getElementById('liveManualNotes');
  if (notesEl) {
    notesEl.value = (notesEl.value ? notesEl.value.trim() + '\n' : '') + `[⭐ ${ts}] ${cleanNote}`;
  }
  STATE.liveSegments.push({
    start: ts,
    end: ts,
    speaker_name: '⭐ ចំណុចសំខាន់',
    speaker_role: 'Pin',
    text: `⭐ ${cleanNote}`,
    original_text: '',
    _fromBrowser: false,
    _sec: getActiveElapsedSec(),
  });
  persistLiveBackup();
  renderLiveFeed(STATE.liveSegments);
  showToast(`⭐ បានកត់ចំណាំចំណុចសំខាន់នៅនាទី ${ts} ចូលរបាយការណ៍ AI ហើយ!`);
}

function checkLiveBackupRecovery() {
  try {
    const raw = localStorage.getItem('kh_meeting_live_backup');
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (Array.isArray(saved) && saved.length > 0 && !STATE.isRecording) {
      const bar = document.getElementById('liveRecoveryBanner');
      const cnt = document.getElementById('liveRecoveryCount');
      if (cnt) cnt.textContent = String(saved.length);
      if (bar) bar.style.display = 'flex';
    }
  } catch (e) {}
}

function restoreLiveBackup() {
  try {
    const raw = localStorage.getItem('kh_meeting_live_backup');
    const saved = raw ? JSON.parse(raw) : [];
    if (Array.isArray(saved) && saved.length) {
      STATE.liveSegments = saved;
      renderLiveFeed(STATE.liveSegments);
      const bar = document.getElementById('liveRecoveryBanner');
      if (bar) bar.style.display = 'none';
      showToast(`🔄 បានបង្ហាញអត្ថបទដែលបានរក្សាទុកទាំង ${saved.length} ឃ្លាឡើងវិញ — បងអាចចុច Copy បានភ្លាមៗ!`);
    }
  } catch (e) {}
}

function dismissLiveBackup() {
  try { localStorage.removeItem('kh_meeting_live_backup'); } catch (e) {}
  const bar = document.getElementById('liveRecoveryBanner');
  if (bar) bar.style.display = 'none';
}

async function uploadLiveChunkBlob(meetingId, chunkIndex, startSec, durationSec, blob) {
  const ext = (blob.type || '').includes('mp4') ? 'm4a' : ((blob.type || '').includes('ogg') ? 'ogg' : 'webm');
  const browserHasText = STATE.liveSegments.some((it) => it._fromBrowser && (it.text || '').trim().length > 4);
  const fd = new FormData();
  fd.append('chunk_index', String(chunkIndex));
  fd.append('start_sec', String(startSec));
  fd.append('duration_sec', String(durationSec));
  fd.append('has_browser_text', browserHasText ? '1' : '0');
  fd.append('file', blob, `live_${chunkIndex}.${ext}`);

  try {
    const res = await api(`/api/meetings/${meetingId}/live/chunk`, { method: 'POST', body: fd });
    document.getElementById('recChunkStatus').textContent =
      `✅ បានរក្សាទុក & បំលែងផ្នែកទី ${chunkIndex + 1} រួចរាល់!`;
    // Merge newly transcribed acoustic segments cleanly — NEVER erase richer browser captions if server clip was shorter!
    if (res.segments && res.segments.length) {
      const winStart = Math.max(0, startSec - 1.5);
      const winEnd = startSec + durationSec + 2.5;
      const existingBrowser = STATE.liveSegments.filter(
        (item) => item._fromBrowser && typeof item._sec === 'number' && item._sec >= winStart && item._sec <= winEnd
      );
      const browserChars = existingBrowser.reduce((acc, it) => acc + (it.text || '').length, 0);
      const serverChars = res.segments.reduce((acc, it) => acc + (it.text || '').length, 0);

      if (browserChars === 0 || serverChars >= browserChars * 0.6) {
        STATE.liveSegments = STATE.liveSegments.filter(
          (item) => !(item._fromBrowser && typeof item._sec === 'number' && item._sec >= winStart && item._sec <= winEnd)
        );
        res.segments.forEach((sg, idx) => {
          STATE.liveSegments.push({
            start: sg.start || formatHMS(startSec),
            end: sg.end || formatHMS(startSec + durationSec),
            speaker_name: sg.speaker || 'សម្លេងកិច្ចប្រជុំ',
            speaker_role: sg.role || 'Acoustic Lock',
            text: sg.text || '',
            original_text: sg.original_text || '',
            _fromBrowser: false,
            _sec: startSec + idx * 0.1,
          });
        });
        STATE.liveSegments.sort((a, b) => (a._sec || 0) - (b._sec || 0));
        persistLiveBackup();
        renderLiveFeed(STATE.liveSegments);
        const box = document.getElementById('liveInterimBox');
        if (box) box.textContent = `🗣️ ${res.segments[res.segments.length - 1].text || ''}`;
      }
    } else if (res.meeting && res.meeting.transcript && res.meeting.transcript.length > STATE.liveSegments.length) {
      STATE.liveSegments = res.meeting.transcript;
      persistLiveBackup();
      renderLiveFeed(STATE.liveSegments);
    }
  } catch (e) {
    STATE.offlineChunkQueue.push({ meetingId, chunkIndex, startSec, durationSec, blob });
    document.getElementById('recChunkStatus').textContent =
      `🛡️ រក្សាទុកបណ្តោះអាសន្នក្នុងម៉ាស៊ីន (${STATE.offlineChunkQueue.length} ផ្នែក) — នឹងបញ្ជូនស្វ័យប្រវត្តិពេលមាន Internet!`;
  }
}

function persistLiveBackup() {
  try {
    localStorage.setItem('kh_meeting_live_backup', JSON.stringify(STATE.liveSegments.slice(-500)));
  } catch (e) {}
}

function updateLiveSegCount() {
  const el = document.getElementById('liveSegCount');
  if (el) el.textContent = `${STATE.liveSegments.length} ឃ្លា`;
}

function copyLiveTranscript() {
  if (!STATE.liveSegments.length) {
    showToast('⚠️ មិនទាន់មានអត្ថបទលោតនៅឡើយទេ!');
    return;
  }
  const text = STATE.liveSegments
    .map((s) => `[${s.start}] ${s.text}${s.original_text ? ` (${s.original_text})` : ''}`)
    .join('\n');
  navigator.clipboard.writeText(text).then(
    () => showToast(`📋 បានចម្លងអត្ថបទផ្ទាល់ទាំង ${STATE.liveSegments.length} ឃ្លារួចរាល់!`),
    () => {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      showToast(`📋 បានចម្លងអត្ថបទផ្ទាល់ទាំង ${STATE.liveSegments.length} ឃ្លារួចរាល់!`);
    }
  );
}

function downloadLiveTranscriptTxt() {
  if (!STATE.liveSegments.length) {
    showToast('⚠️ មិនទាន់មានអត្ថបទលោតនៅឡើយទេ!');
    return;
  }
  const text = '\uFEFF' + STATE.liveSegments
    .map((s) => `[${s.start}] ${s.speaker_name || ''}៖ ${s.text}${s.original_text ? ` (${s.original_text})` : ''}`)
    .join('\n');
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `Live_Transcript_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-')}.txt`;
  a.click();
  URL.revokeObjectURL(a.href);
  showToast('💾 បានទាញយកអត្ថបទផ្ទាល់ (.txt) រួចរាល់!');
}

async function retryOfflineChunks() {
  if (!STATE.offlineChunkQueue.length || !navigator.onLine) return;
  const pending = [...STATE.offlineChunkQueue];
  STATE.offlineChunkQueue = [];
  for (const item of pending) {
    await uploadLiveChunkBlob(item.meetingId, item.chunkIndex, item.startSec, item.durationSec, item.blob);
  }
}

function renderLiveFeed(segments) {
  const feed = document.getElementById('liveTranscriptFeed');
  updateLiveSegCount();
  if (!segments || !segments.length) return;
  const visible = segments.length > 200 ? segments.slice(-200) : segments;
  feed.innerHTML = visible
    .map(
      (s) => `
    <div class="tr-card" style="user-select:text;-webkit-user-select:text;">
      <div class="tr-head">
        <span class="tr-time">${escapeHtml(s.start)}</span>
        <span class="tr-speaker">${escapeHtml(s.speaker_name || 'សម្លេងកិច្ចប្រជុំ')}</span>
        ${s.original_text ? '<span class="pill pill-light-indigo">បកប្រែអង់គ្លេស→ខ្មែរ</span>' : ''}
      </div>
      <div>${escapeHtml(s.text)}</div>
      ${s.original_text ? `<div class="tr-orig">ដើម៖ ${escapeHtml(s.original_text)}</div>` : ''}
    </div>`
    )
    .join('');
  feed.scrollTop = feed.scrollHeight;
}

function downloadLiveSessionAudio() {
  const blobs = STATE.fullSessionBlobs || [];
  if (!blobs.length) {
    showToast('⚠️ មិនទាន់មានសម្លេងថតនៅឡើយទេ!');
    return;
  }
  const mime = blobs[0].type || 'audio/webm';
  const ext = mime.includes('mp4') ? 'm4a' : (mime.includes('ogg') ? 'ogg' : 'webm');
  const fullBlob = new Blob(blobs, { type: mime });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(fullBlob);
  a.download = `Meeting_Recording_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-')}.${ext}`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  showToast(`💾 បានទាញយកសម្លេងដើមពេញលេញ (${(fullBlob.size / (1024 * 1024)).toFixed(2)} MB) រួចរាល់!`);
}

async function pollLiveServerTranscript() {
  if (!STATE.isRecording || !STATE.liveMeetingId || STATE._pollingLive) return;
  STATE._pollingLive = true;
  try {
    const res = await api(`/api/meetings/${STATE.liveMeetingId}/live/poll`);
    if (res && Array.isArray(res.transcript) && res.transcript.length > 0) {
      const serverChars = res.transcript.reduce((acc, s) => acc + ((s && s.text) ? s.text.length : 0), 0);
      const localChars = STATE.liveSegments.reduce((acc, s) => acc + ((s && s.text) ? s.text.length : 0), 0);
      if (serverChars > localChars) {
        const serverSegs = res.transcript.map((sg, idx) => ({
          start: sg.start || '00:00:00',
          end: sg.end || sg.start || '00:00:00',
          speaker_name: sg.speaker || sg.speaker_name || 'សម្លេងកិច្ចប្រជុំ',
          speaker_role: sg.role || sg.speaker_role || 'AI',
          text: sg.text || '',
          original_text: sg.original_text || '',
          _fromBrowser: false,
          _sec: idx,
        }));
        STATE.liveSegments = serverSegs;
        persistLiveBackup();
        renderLiveFeed(STATE.liveSegments);
        const box = document.getElementById('liveInterimBox');
        const last = serverSegs[serverSegs.length - 1];
        if (box && last && last.text) box.textContent = `🗣️ ${last.text}`;
      }
    }
  } catch (e) {}
  STATE._pollingLive = false;
}

async function stopLiveRecording() {
  if (!STATE.isRecording) return;
  STATE.stoppingLive = true;
  STATE.isRecording = false;
  STATE.isPaused = false;
  STATE.pauseStartMs = 0;
  clearInterval(STATE.timerInterval);
  clearInterval(STATE.chunkInterval);
  clearInterval(STATE.livePulseInterval);
  stopBrowserSpeechRecognition();
  stopProRealtimeStream();
  releaseWakeLock();

  // CRITICAL: Wait for final MediaRecorder.onstop BEFORE stopping microphone tracks so final audio is NEVER lost!
  if (STATE.mediaRecorder && STATE.mediaRecorder.state === 'recording') {
    await new Promise((resolve) => {
      const rec = STATE.mediaRecorder;
      const origOnStop = rec.onstop;
      let done = false;
      const finish = () => { if (!done) { done = true; resolve(); } };
      rec.onstop = (ev) => {
        try { if (typeof origOnStop === 'function') origOnStop.call(rec, ev); } finally { finish(); }
      };
      try { rec.stop(); } catch (e) { finish(); }
      setTimeout(finish, 3000);
    });
  }
  cleanupStream();

  const badge = document.getElementById('recBadge');
  badge.style.display = 'none';
  badge.classList.remove('rec-pulse-paused');
  const sigPill = document.getElementById('micSignalPill');
  if (sigPill) sigPill.style.display = 'none';
  document.getElementById('btnStartRec').style.display = 'inline-flex';
  document.getElementById('btnPauseRec').style.display = 'none';
  document.getElementById('btnResumeRec').style.display = 'none';
  document.getElementById('btnPinMoment').style.display = 'none';
  document.getElementById('btnFlushChunk').style.display = 'none';
  document.getElementById('btnStopRec').style.display = 'none';
  document.getElementById('recChunkStatus').textContent = '💾 កំពុងរក្សាទុកសម្លេងដើមទាំងអស់ & បង្កើតរបាយការណ៍ផ្លូវការទាំង ៣ កម្រិត...';

  // Ensure EVERY pending/offline audio chunk finishes uploading before finalizing (ZERO missing minutes!)
  await Promise.allSettled([...STATE.pendingUploads]);
  for (let attempt = 0; attempt < 5 && STATE.offlineChunkQueue.length > 0; attempt++) {
    const st = document.getElementById('recChunkStatus');
    if (st) st.textContent = `💾 កំពុងបញ្ជូនសម្លេងដែលនៅសល់ (${STATE.offlineChunkQueue.length} ផ្នែក)...`;
    await retryOfflineChunks();
    await Promise.allSettled([...STATE.pendingUploads]);
    if (STATE.offlineChunkQueue.length > 0) await new Promise((r) => setTimeout(r, 1500));
  }

  const mid = STATE.liveMeetingId;
  try {
    const fd = new FormData();
    fd.append('manual_notes', document.getElementById('liveManualNotes').value.trim());
    await api(`/api/meetings/${mid}/live/finalize`, { method: 'POST', body: fd });
    showToast('✅ បានរក្សាទុកសម្លេងដើមពេញលេញ & កំពុងរៀបចំរបាយការណ៍!');
    openMeetingDetail(mid);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

function cleanupStream() {
  if (STATE.animFrame) cancelAnimationFrame(STATE.animFrame);
  if (STATE.audioCtx) { STATE.audioCtx.close().catch(() => {}); STATE.audioCtx = null; }
  if (STATE.studioAudioCtx) { STATE.studioAudioCtx.close().catch(() => {}); STATE.studioAudioCtx = null; }
  if (STATE._mixCtx) { STATE._mixCtx.close().catch(() => {}); STATE._mixCtx = null; }
  if (STATE.mediaStream) { STATE.mediaStream.getTracks().forEach((t) => t.stop()); STATE.mediaStream = null; }
  if (STATE.extraStreams && STATE.extraStreams.length) {
    STATE.extraStreams.forEach((s) => s.getTracks().forEach((t) => t.stop()));
    STATE.extraStreams = [];
  }
}

function startWaveformVisualizer(stream) {
  if (STATE.animFrame) cancelAnimationFrame(STATE.animFrame);
  if (STATE.audioCtx) { STATE.audioCtx.close().catch(() => {}); STATE.audioCtx = null; }
  const canvas = document.getElementById('waveformCanvas');
  const ctx = canvas.getContext('2d');
  const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  const source = audioCtx.createMediaStreamSource(stream);
  const analyser = audioCtx.createAnalyser();
  analyser.fftSize = 128;
  source.connect(analyser);
  STATE.audioCtx = audioCtx;
  STATE.analyser = analyser;

  const data = new Uint8Array(analyser.frequencyBinCount);
  let lastMeterMs = 0;
  function draw() {
    if (!STATE.isRecording || STATE.isPaused) return;
    STATE.animFrame = requestAnimationFrame(draw);
    analyser.getByteFrequencyData(data);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const barW = canvas.width / data.length;
    let sum = 0;
    for (let i = 0; i < data.length; i++) {
      sum += data[i];
      const h = (data[i] / 255) * (canvas.height - 10);
      ctx.fillStyle = i % 2 === 0 ? '#f6d57a' : '#818cf8';
      ctx.fillRect(i * barW + 1, canvas.height - h - 4, Math.max(2, barW - 2), h);
    }
    const now = Date.now();
    if (now - lastMeterMs > 700) {
      lastMeterMs = now;
      const avg = sum / data.length;
      const pill = document.getElementById('micSignalPill');
      if (pill && !STATE.isPaused) {
        if (avg >= 18) {
          pill.className = 'pill pill-ok';
          pill.textContent = '🟢 សញ្ញាមីក្រូហ្វូនល្អ';
        } else if (avg >= 5) {
          pill.className = 'pill pill-warn';
          pill.textContent = '🟡 សម្លេងស្រាល — អាចខិតមីក្រូជិតបន្តិច';
        } else {
          pill.className = 'pill pill-light-blue';
          pill.textContent = '🔵 កំពុងរង់ចាំសម្លេង...';
        }
      }
    }
  }
  draw();
}

// ---------- FILE UPLOAD (25 HOURS) ----------

function handleFilePicked(file) {
  if (!file) return;
  STATE.selectedFile = file;
  const mb = (file.size / (1024 * 1024)).toFixed(2);
  document.getElementById('selectedFileName').textContent = `🎵 ${file.name} (${mb} MB)`;
  if (!document.getElementById('upTitle').value.trim()) {
    document.getElementById('upTitle').value = file.name.replace(/\.[^/.]+$/, '');
  }
}

function initDropzone() {
  const dz = document.getElementById('dropzone');
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('dragover'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
  dz.addEventListener('drop', (e) => {
    e.preventDefault();
    dz.classList.remove('dragover');
    if (e.dataTransfer.files && e.dataTransfer.files[0]) handleFilePicked(e.dataTransfer.files[0]);
  });
}

async function uploadAndProcessAudio() {
  if (!STATE.selectedFile) {
    showToast('⚠️ សូមជ្រើសរើសឯកសារសម្លេង ឬវីដេអូជាមុនសិន!');
    return;
  }
  const btn = document.getElementById('btnUploadStart');
  const box = document.getElementById('uploadProgressBox');
  const msgEl = document.getElementById('upStatusMsg');
  const pctEl = document.getElementById('upStatusPct');
  const barEl = document.getElementById('upProgressBar');

  btn.disabled = true;
  box.style.display = 'block';
  msgEl.textContent = 'កំពុងផ្ទុកឯកសារឡើងប្រព័ន្ធ...';
  pctEl.textContent = '0%';
  barEl.style.width = '2%';

  const fd = new FormData();
  fd.append('file', STATE.selectedFile);
  fd.append('title', document.getElementById('upTitle').value.trim());
  fd.append('meeting_type', STATE.upType);
  fd.append('ministry', document.getElementById('upMinistry').value.trim());
  fd.append('department', document.getElementById('upDept').value.trim());
  fd.append('chairperson', document.getElementById('upChair').value.trim());
  fd.append('location', document.getElementById('upLocation').value.trim());
  fd.append('manual_notes', document.getElementById('upNotes').value.trim());
  if (STATE.telegramReturnChatId) {
    fd.append('telegram_chat_id', STATE.telegramReturnChatId);
  }

  try {
    const res = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/meetings/upload', true);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
          const pct = Math.min(99, Math.round((ev.loaded / ev.total) * 100));
          const mbDone = (ev.loaded / (1024 * 1024)).toFixed(1);
          const mbAll = (ev.total / (1024 * 1024)).toFixed(1);
          msgEl.textContent = `កំពុងផ្ទុកឯកសារឡើងប្រព័ន្ធ (${mbDone} / ${mbAll} MB)...`;
          pctEl.textContent = `${pct}%`;
          barEl.style.width = `${Math.max(4, pct)}%`;
        }
      };
      xhr.onload = () => {
        try {
          const data = JSON.parse(xhr.responseText || '{}');
          if (xhr.status >= 200 && xhr.status < 300) resolve(data);
          else reject(new Error(data.detail || `HTTP ${xhr.status}`));
        } catch (err) {
          reject(new Error(`HTTP ${xhr.status}`));
        }
      };
      xhr.onerror = () => reject(new Error('បាត់ការភ្ជាប់អ៊ីនធឺណិតពេលផ្ទុកឯកសារ'));
      xhr.send(fd);
    });

    showToast('🚀 បានផ្ទុកឯកសាររួចរាល់! កំពុងវិភាគសម្លេង បកប្រែខ្មែរ និងបង្កើតរបាយការណ៍ ៣ កម្រិត...');
    STATE.selectedFile = null;
    document.getElementById('selectedFileName').textContent = '';
    box.style.display = 'none';
    openMeetingDetail(res.meeting.id);
  } catch (e) {
    showToast('❌ ' + e.message, 5500);
  } finally {
    btn.disabled = false;
  }
}

async function createDemoReport(meetingType) {
  try {
    const res = await api('/api/meetings/demo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ meeting_type: meetingType }),
    });
    showToast('✨ បានបង្កើតគំរូរបាយការណ៍ ៣ កម្រិតរួចរាល់!');
    openMeetingDetail(res.meeting.id);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

// ---------- LIBRARY & 3-TIER DETAIL WORKSPACE ----------

let _libraryPollTimer = null;

async function loadMeetings(silent = false) {
  try {
    const data = await api('/api/meetings');
    STATE.meetings = data.meetings || [];
    renderMeetingsList();
    const hasProcessing = STATE.meetings.some((m) => m.status === 'processing');
    if (hasProcessing && !_libraryPollTimer) {
      _libraryPollTimer = setInterval(() => {
        const libView = document.getElementById('view-library');
        if (libView && libView.classList.contains('active')) {
          loadMeetings(true);
        }
      }, 5000);
    } else if (!hasProcessing && _libraryPollTimer) {
      clearInterval(_libraryPollTimer);
      _libraryPollTimer = null;
    }
  } catch (e) {
    if (!silent) showToast('❌ ' + e.message);
  }
}

function selectFolderFilter(folder) {
  STATE.activeFolder = folder;
  document.querySelectorAll('#folderFilterBar .folder-chip').forEach((btn) => {
    const active = btn.dataset.folder === folder;
    btn.className = active ? 'btn btn-primary btn-sm folder-chip' : 'btn btn-outline btn-sm folder-chip';
  });
  renderMeetingsList();
}

function renderMeetingsList() {
  const q = (document.getElementById('searchLibrary').value || '').trim().toLowerCase();
  const list = STATE.meetings.filter((m) => {
    const matchText = !q || m.title.toLowerCase().includes(q);
    const matchFolder = STATE.activeFolder === 'ALL' || (m.folder || 'ទូទៅ') === STATE.activeFolder;
    return matchText && matchFolder;
  });
  const wrap = document.getElementById('meetingsListContainer');

  if (!list.length) {
    wrap.innerHTML = `<div class="card" style="text-align:center;padding:40px;color:var(--muted);">
      <div style="font-size:38px;margin-bottom:8px;">📂</div>
      មិនទាន់មានរបាយការណ៍នៅឡើយទេ។ សូមចាប់ផ្តើមថតសម្លេង បញ្ចូលសម្លេង ឬចុច «សាកល្បងគំរូរបាយការណ៍»!
    </div>`;
    return;
  }

  wrap.innerHTML = list
    .map((m) => {
      const badge =
        m.status === 'completed'
          ? '<span class="pill pill-light-ok">✅ រួចរាល់</span>'
          : m.status === 'error'
          ? '<span class="pill pill-light-err">❌ មានបញ្ហា</span>'
          : `<span class="pill pill-light-warn">⏳ ${m.progress}%</span>`;

      const subNote =
        m.status === 'processing' && m.progress_message
          ? `<div style="font-size:11.5px;color:#b45309;margin-top:3px;">🔄 ${escapeHtml(m.progress_message)}</div>`
          : '';

      return `
      <div class="meeting-item" onclick="openMeetingDetail('${m.id}')">
        <div>
          <div style="font-weight:bold;color:var(--navy);font-size:14.5px;">${escapeHtml(m.title)}</div>
          <div style="font-size:12px;color:var(--muted);margin-top:3px;">
            ${TYPE_LABELS[m.meeting_type] || '📋 កិច្ចប្រជុំ'} • 📁 ${escapeHtml(m.folder || 'ទូទៅ')} • 📅 ${escapeHtml(m.date_str)} ${escapeHtml(m.time_str)} • ⏱️ ${formatHMS(m.duration_seconds)}
          </div>
          ${subNote}
        </div>
        <div style="display:flex;align-items:center;gap:8px;">
          ${badge}
          <button class="btn btn-outline btn-sm" onclick="event.stopPropagation(); deleteMeetingItem('${m.id}')">🗑️</button>
        </div>
      </div>`;
    })
    .join('');
}

async function deleteMeetingItem(id) {
  if (!confirm('តើបងពិតជាចង់លុបរបាយការណ៍នេះមែនទេ?')) return;
  try {
    await api(`/api/meetings/${id}`, { method: 'DELETE' });
    showToast('🗑️ បានលុបរបាយការណ៍រួចរាល់!');
    loadMeetings();
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

async function openMeetingDetail(id) {
  if (STATE.pollTimer) {
    clearInterval(STATE.pollTimer);
    STATE.pollTimer = null;
  }
  switchView('detail');
  await refreshMeetingDetail(id);

  if (STATE.currentMeeting && STATE.currentMeeting.status === 'processing') {
    let pollingBusy = false;
    STATE.pollTimer = setInterval(async () => {
      if (pollingBusy) return;
      pollingBusy = true;
      try {
        // Ultra-lightweight 250-byte status check: ZERO iframe reloads, ZERO audio downloads!
        const res = await api(`/api/meetings/${id}/status`);
        const st = res.status;
        if (!st || !STATE.currentMeeting || STATE.currentMeeting.id !== id) {
          clearInterval(STATE.pollTimer);
          STATE.pollTimer = null;
          return;
        }
        STATE.currentMeeting.status = st.status;
        STATE.currentMeeting.progress = st.progress;
        STATE.currentMeeting.progress_message = st.progress_message;
        STATE.currentMeeting.duration_seconds = st.duration_seconds;

        const banner = document.getElementById('detProcessingBanner');
        if (st.status === 'processing' || st.status === 'error') {
          banner.style.display = 'block';
          document.getElementById('detProcMsg').textContent = st.progress_message || st.error_message || 'កំពុងដំណើរការ...';
          document.getElementById('detProcPct').textContent = `${st.progress}%`;
          document.getElementById('detProcBar').style.width = `${Math.max(5, st.progress)}%`;
          document.getElementById('detMeta').textContent =
            `${TYPE_LABELS[STATE.currentMeeting.meeting_type] || ''} • 📅 ${STATE.currentMeeting.date_str} ${STATE.currentMeeting.time_str} • 📍 ${STATE.currentMeeting.location} • ⏱️ ${formatHMS(st.duration_seconds)}`;
        }

        if (st.status !== 'processing') {
          clearInterval(STATE.pollTimer);
          STATE.pollTimer = null;
          await refreshMeetingDetail(id);
          if (st.status === 'completed') {
            showToast('✅ រួចរាល់ ១០០%! របាយការណ៍ទាំង ៣ កម្រិតត្រៀមរួចរាល់ហើយ!');
          }
        }
      } catch (e) {
        // Keep polling gently on transient hiccups
      } finally {
        pollingBusy = false;
      }
    }, 2000);
  }
}

async function refreshMeetingDetail(id) {
  try {
    const data = await api(`/api/meetings/${id}`);
    const m = data.meeting;
    STATE.currentMeeting = m;

    document.getElementById('detTitle').textContent = m.title;
    document.getElementById('detMeta').textContent =
      `${TYPE_LABELS[m.meeting_type] || ''} • 📅 ${m.date_str} ${m.time_str} • 📍 ${m.location} • ⏱️ ${formatHMS(m.duration_seconds)}`;

    const banner = document.getElementById('detProcessingBanner');
    if (m.status === 'processing' || m.status === 'error') {
      banner.style.display = 'block';
      document.getElementById('detProcMsg').textContent = m.progress_message || m.error_message || 'កំពុងដំណើរការ...';
      document.getElementById('detProcPct').textContent = `${m.progress}%`;
      document.getElementById('detProcBar').style.width = `${Math.max(5, m.progress)}%`;
    } else {
      banner.style.display = 'none';
    }

    refreshPreviewFrames();
    renderAudioPlayer(m);
    renderFidelityCitations(m);
    renderSpeakersEditor();
    renderTranscriptList();
    renderActionItems();
    if (STATE.activeDetailTab === 'mindmap') renderMindMap();
    fillEditForm(m);
    loadMeetingChat(m.id);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

function switchDetailTab(tabName) {
  STATE.activeDetailTab = tabName;
  document.querySelectorAll('#detailTabs .tab-btn').forEach((b) => {
    b.classList.toggle('active', b.dataset.tab === tabName);
  });
  document.querySelectorAll('#view-detail .tab-panel').forEach((p) => {
    p.classList.toggle('active', p.id === `tab-${tabName}`);
  });
  if ((tabName === 'brief' || tabName === 'summary' || tabName === 'full') && !STATE.loadedFrames[tabName]) {
    loadPreviewFrame(tabName);
  }
  if (tabName === 'mindmap') renderMindMap();
}

function loadPreviewFrame(mode) {
  const m = STATE.currentMeeting;
  if (!m) return;
  const inc = document.getElementById('chkIncludeTranscript').checked ? '1' : '0';
  const ts = Date.now();
  if (mode === 'brief') {
    document.getElementById('frameBrief').src = `/api/meetings/${m.id}/preview?mode=brief&t=${ts}`;
    STATE.loadedFrames.brief = true;
  } else if (mode === 'summary') {
    document.getElementById('frameSummary').src = `/api/meetings/${m.id}/preview?mode=summary&t=${ts}`;
    STATE.loadedFrames.summary = true;
  } else if (mode === 'full') {
    document.getElementById('frameFull').src = `/api/meetings/${m.id}/preview?mode=full&include_transcript=${inc}&t=${ts}`;
    STATE.loadedFrames.full = true;
  }
}

function refreshPreviewFrames() {
  const m = STATE.currentMeeting;
  if (!m) return;
  // Lazy-load: only load the currently active A4 tab instead of 3 heavy iframes simultaneously!
  STATE.loadedFrames = { brief: false, summary: false, full: false };
  const active = STATE.activeDetailTab;
  if (active === 'brief' || active === 'summary' || active === 'full') {
    loadPreviewFrame(active);
  } else {
    loadPreviewFrame('brief');
  }
}

function printPreview(mode) {
  if (!STATE.loadedFrames[mode]) loadPreviewFrame(mode);
  const idMap = { brief: 'frameBrief', summary: 'frameSummary', full: 'frameFull' };
  const frame = document.getElementById(idMap[mode] || 'frameFull');
  if (frame && frame.contentWindow) {
    frame.contentWindow.focus();
    frame.contentWindow.print();
  }
}

function exportFile(fmt, mode) {
  const m = STATE.currentMeeting;
  if (!m) return;
  const inc = document.getElementById('chkIncludeTranscript').checked ? 'true' : 'false';
  window.open(`/api/meetings/${m.id}/export/${fmt}?mode=${mode}&include_transcript=${inc}`, '_blank');
  showToast(`📥 កំពុងទាញយកឯកសារ ${fmt.toUpperCase()} ផ្លូវការ...`);
}

function exportFullWithTranscript(fmt) {
  const m = STATE.currentMeeting;
  if (!m) return;
  window.open(`/api/meetings/${m.id}/export/${fmt}?mode=full&include_transcript=true`, '_blank');
  showToast(`📥 កំពុងទាញយកសេចក្តីព្រាងពេញលេញ + កំណត់ត្រាសម្លេងគ្រប់ម៉ាត់ (${fmt.toUpperCase()})...`);
}

function exportSimple(fmt) {
  const m = STATE.currentMeeting;
  if (!m) return;
  window.open(`/api/meetings/${m.id}/export/${fmt}`, '_blank');
  showToast(`📥 កំពុងទាញយកឯកសារ .${fmt.toUpperCase()}...`);
}

function copyReportText(mode) {
  const m = STATE.currentMeeting;
  if (!m) return;
  const txt = mode === 'brief' ? (m.brief_report || m.summary_report) : mode === 'summary' ? m.summary_report : m.full_report;
  navigator.clipboard.writeText(txt || '').then(() => showToast('📋 បានចម្លងខ្លឹមសាររបាយការណ៍រួចរាល់!'));
}

function renderAudioPlayer(m) {
  const box = document.getElementById('audioPlayerBox');
  const player = document.getElementById('meetingAudioPlayer');
  if (!box || !player) return;
  if (m && (m.audio_path || (m.source && m.source !== 'demo'))) {
    box.style.display = 'block';
    if (player.dataset.meetingId !== m.id) {
      player.dataset.meetingId = m.id;
      player.src = `/api/meetings/${m.id}/audio`;
    }
  } else {
    box.style.display = 'none';
    player.dataset.meetingId = '';
    player.removeAttribute('src');
  }
}

async function sendCurrentToTelegram() {
  const m = STATE.currentMeeting;
  if (!m) return;
  const defaultChat = STATE.settings.telegram_default_chat_id || '';
  const chatId = prompt('Telegram Chat ID / Group ID (ទុកទំនេរដើម្បីផ្ញើទៅ Chat ID លំនាំដើម)៖', defaultChat);
  if (chatId === null) return;

  showToast('✈️ កំពុងផ្ញើរបាយការណ៍ + Word + PDF ទៅ Telegram...');
  try {
    const res = await api(`/api/meetings/${m.id}/send-telegram`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chat_id: chatId.trim() || null,
        mode: 'full',
        include_transcript: document.getElementById('chkIncludeTranscript').checked,
      }),
    });
    showToast(`✅ បានផ្ញើរបាយការណ៍ទៅ Telegram (${res.chat_id}) ដោយជោគជ័យ!`);
  } catch (e) {
    showToast('❌ ' + e.message, 5500);
  }
}

async function regenerateCurrentReport() {
  const m = STATE.currentMeeting;
  if (!m) return;
  try {
    await api(`/api/meetings/${m.id}/regenerate`, { method: 'POST' });
    showToast('♻️ កំពុងសំយោគរបាយការណ៍ទាំង ៣ កម្រិតឡើងវិញ...');
    openMeetingDetail(m.id);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

// ---------- Speakers & Transcript ----------

function renderSpeakersEditor() {
  const m = STATE.currentMeeting;
  const wrap = document.getElementById('speakersEditorList');
  if (!m || !m.speakers || !m.speakers.length) {
    wrap.innerHTML = '<div style="font-size:12.5px;color:var(--muted);">មិនទាន់មានបញ្ជីអ្នកនិយាយទេ។</div>';
    return;
  }
  wrap.innerHTML = m.speakers
    .map((sp) => {
      const roleOpts = STATE.speakerRoles
        .map((r) => `<option value="${escapeHtml(r)}" ${r === sp.role ? 'selected' : ''}>${escapeHtml(r)}</option>`)
        .join('');
      return `
      <div style="padding:11px;border:1px solid var(--border);border-radius:11px;margin-bottom:10px;background:var(--surface-soft);">
        <div style="font-size:11.5px;color:var(--muted);margin-bottom:4px;">លេខសម្គាល់៖ ${escapeHtml(sp.speaker_key)}</div>
        <input id="spName_${sp.id}" class="input" value="${escapeHtml(sp.display_name)}" style="margin-bottom:6px;" />
        <select id="spRole_${sp.id}" class="select" style="margin-bottom:8px;">${roleOpts}</select>
        <button class="btn btn-primary btn-sm" onclick="saveSpeaker(${sp.id})">💾 រក្សាទុកតួនាទី</button>
      </div>`;
    })
    .join('');
}

async function saveSpeaker(spId) {
  const display_name = document.getElementById(`spName_${spId}`).value.trim();
  const role = document.getElementById(`spRole_${spId}`).value;
  try {
    await api(`/api/speakers/${spId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ display_name, role }),
    });
    showToast('✅ បានកំណត់ឈ្មោះ និងតួនាទីអ្នកនិយាយក្នុងរបាយការណ៍រួចរាល់!');
    await refreshMeetingDetail(STATE.currentMeeting.id);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

async function addManualSpeaker() {
  const m = STATE.currentMeeting;
  if (!m) return;
  const display_name = document.getElementById('newSpName').value.trim();
  const role = document.getElementById('newSpRole').value;
  if (!display_name) {
    showToast('⚠️ សូមបញ្ចូលឈ្មោះ ឬគោរមងារជាមុនសិន!');
    return;
  }
  try {
    await api(`/api/meetings/${m.id}/speakers`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ display_name, role }),
    });
    document.getElementById('newSpName').value = '';
    showToast('✅ បានបន្ថែមអ្នកនិយាយចូលរបាយការណ៍ទាំង ៣ កម្រិតរួចរាល់!');
    await refreshMeetingDetail(m.id);
  } catch (e) {
    showToast('❌ ' + e.message);
  }
}

function parseTsToSeconds(ts) {
  const parts = String(ts || '').match(/\d+/g);
  if (!parts) return 0;
  if (parts.length === 3) return parseInt(parts[0], 10) * 3600 + parseInt(parts[1], 10) * 60 + parseInt(parts[2], 10);
  if (parts.length === 2) return parseInt(parts[0], 10) * 60 + parseInt(parts[1], 10);
  return parseInt(parts[0], 10) || 0;
}

function seekAudioTo(ts) {
  const sec = parseTsToSeconds(ts);
  switchDetailTab('transcript');
  const player = document.getElementById('meetingAudioPlayer');
  if (!player || !player.src) {
    showToast('⚠️ មិនមានឯកសារសម្លេងដើមសម្រាប់ស្តាប់ផ្ទៀងផ្ទាត់ទេ');
    return;
  }
  const jumpAndPlay = () => {
    try {
      player.currentTime = Math.max(0, sec);
      player.play().catch(() => {});
      showToast(`🎧 កំពុងចាក់សម្លេងដើមនៅម៉ោង ${ts}`);
    } catch (e) {}
  };
  if (player.readyState >= 1) {
    jumpAndPlay();
  } else {
    player.addEventListener('loadedmetadata', jumpAndPlay, { once: true });
    player.load();
  }
}

function renderFidelityCitations(m) {
  const card = document.getElementById('detFidelityCard');
  const titleEl = document.getElementById('detFidelityTitle');
  const statsEl = document.getElementById('detFidelityStats');
  const chipsEl = document.getElementById('detCitationChips');
  if (!card) return;
  const rd = (m && m.report_data) || {};
  const discs = rd.discussions || [];
  const segCount = (m && m.transcript && m.transcript.length) || 0;
  if (!m || m.status !== 'completed' || !segCount) {
    card.style.display = 'none';
    return;
  }
  card.style.display = 'block';
  const fm = rd.fidelity_metrics || {};
  titleEl.textContent = fm.note || 'បានផ្ទៀងផ្ទាត់ ២ តង់ធៀបផ្ទាល់ជាមួយសម្លេងដើម (Audio Grounding)';
  statsEl.textContent = `🎧 ${segCount} ឃ្លាសម្លេងពិត • ចុចម៉ោងដើម្បីស្តាប់ផ្ទៀងផ្ទាត់`;

  const cited = discs.filter((d) => d && d.source_time).slice(0, 8);
  if (cited.length) {
    chipsEl.innerHTML = cited
      .map(
        (d) =>
          `<button class="btn btn-outline btn-sm" style="background:#fff;font-size:11.5px;padding:4px 9px;" onclick="seekAudioTo('${escapeHtml(d.source_time)}')">▶ ${escapeHtml(d.source_time)} • ${escapeHtml((d.topic || '').slice(0, 28))}</button>`
      )
      .join('');
  } else if (m.transcript && m.transcript.length) {
    const step = Math.max(1, Math.floor(m.transcript.length / 6));
    const samples = [];
    for (let i = 0; i < m.transcript.length && samples.length < 6; i += step) {
      samples.push(m.transcript[i]);
    }
    chipsEl.innerHTML = samples
      .map(
        (s) =>
          `<button class="btn btn-outline btn-sm" style="background:#fff;font-size:11.5px;padding:4px 9px;" onclick="seekAudioTo('${escapeHtml(s.start)}')">▶ ${escapeHtml(s.start)} • ${escapeHtml((s.text || '').slice(0, 24))}...</button>`
      )
      .join('');
  }
}

function renderTranscriptList() {
  const m = STATE.currentMeeting;
  const wrap = document.getElementById('detailTranscriptList');
  if (!m || !m.transcript || !m.transcript.length) {
    wrap.innerHTML = '<div style="color:var(--muted);font-size:13px;">មិនទាន់មានអត្ថបទសម្លេងនៅឡើយទេ។</div>';
    return;
  }
  const q = (document.getElementById('searchTranscript').value || '').trim().toLowerCase();
  const filtered = m.transcript.filter(
    (s) => !q || s.text.toLowerCase().includes(q) || s.speaker_name.toLowerCase().includes(q)
  );
  wrap.innerHTML = filtered
    .map(
      (s, idx) => {
        const cid = Number.isInteger(s.chunk_id) ? s.chunk_id : -1;
        const sidx = Number.isInteger(s.seg_idx) ? s.seg_idx : idx;
        const cardKey = `${cid}_${sidx}`;
        const canEdit = cid >= 0;
        return `
    <div class="tr-card" id="trCard_${cardKey}">
      <div class="tr-head" style="justify-content:space-between;flex-wrap:wrap;gap:6px;">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <button class="tr-time" style="border:none;cursor:pointer;" title="ចុចស្តាប់សម្លេងដើមនៅម៉ោងនេះ" onclick="seekAudioTo('${escapeHtml(s.start)}')">▶ ${escapeHtml(s.start)}</button>
          <span class="tr-speaker">${escapeHtml(s.speaker_name)}</span>
          <span class="pill pill-light-blue">${escapeHtml(s.speaker_role)}</span>
        </div>
        ${canEdit ? `<button class="btn btn-outline btn-sm" style="padding:2px 8px;font-size:11px;" onclick="openInlineTranscriptEdit(${cid}, ${sidx}, '${cardKey}')">✏️ កែ</button>` : ''}
      </div>
      <div id="trText_${cardKey}">${escapeHtml(s.text)}</div>
      <div id="trEditBox_${cardKey}" style="display:none;margin-top:8px;"></div>
      ${s.original_text ? `<div class="tr-orig">ដើម៖ ${escapeHtml(s.original_text)}</div>` : ''}
    </div>`;
      }
    )
    .join('');
}

function openInlineTranscriptEdit(chunkId, segIdx, cardKey) {
  const txtEl = document.getElementById(`trText_${cardKey}`);
  const box = document.getElementById(`trEditBox_${cardKey}`);
  if (!txtEl || !box) return;
  const curText = txtEl.textContent || '';
  txtEl.style.display = 'none';
  box.style.display = 'block';
  box.innerHTML = `
    <textarea id="trEditTa_${cardKey}" class="textarea" rows="3" style="font-size:13.5px;margin-bottom:6px;">${escapeHtml(curText)}</textarea>
    <div style="display:flex;gap:6px;flex-wrap:wrap;">
      <button class="btn btn-primary btn-sm" onclick="saveInlineTranscriptEdit(${chunkId}, ${segIdx}, '${cardKey}')">💾 រក្សាទុក</button>
      <button class="btn btn-outline btn-sm" onclick="cancelInlineTranscriptEdit('${cardKey}')">បោះបង់</button>
    </div>`;
}

function cancelInlineTranscriptEdit(cardKey) {
  const txtEl = document.getElementById(`trText_${cardKey}`);
  const box = document.getElementById(`trEditBox_${cardKey}`);
  if (txtEl) txtEl.style.display = 'block';
  if (box) { box.style.display = 'none'; box.innerHTML = ''; }
}

async function saveInlineTranscriptEdit(chunkId, segIdx, cardKey) {
  const m = STATE.currentMeeting;
  const ta = document.getElementById(`trEditTa_${cardKey}`);
  if (!m || !ta) return;
  const newText = ta.value.trim();
  if (!newText) return showToast('⚠️ សូមវាយអត្ថបទមុនរក្សាទុក!');
  try {
    const res = await api(`/api/meetings/${m.id}/transcript`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chunk_id: chunkId, seg_idx: segIdx, text: newText }),
    });
    if (res.meeting) STATE.currentMeeting = res.meeting;
    renderTranscriptList();
    showToast('✅ បានកែអត្ថបទរួចរាល់! ចុច «បង្កើតរបាយការណ៍ឡើងវិញ» ដើម្បីអាប់ដេត Word/PDF!');
  } catch (e) {
    showToast('❌ ' + e.message, 5000);
  }
}

function startProRealtimeStream(meetingId, stream) {
  stopProRealtimeStream();
  if (!meetingId || !stream) return;
  try {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/live/${meetingId}`);
    STATE.rtWs = ws;
    ws.binaryType = 'arraybuffer';

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.mode === 'browser' && !msg.ready) {
          stopProRealtimeStream();
          startBrowserSpeechRecognition();
          return;
        }
        const box = document.getElementById('liveInterimBox');
        if (msg.type === 'interim' && msg.text) {
          if (box) box.textContent = `⚡ ${msg.text}`;
        } else if (msg.type === 'final' && msg.text) {
          STATE.liveSegments.push({
            start: msg.start || formatHMS(getActiveElapsedSec()),
            end: msg.start || formatHMS(getActiveElapsedSec()),
            speaker_name: msg.speaker || 'វាគ្មិន',
            speaker_role: 'Pro Realtime',
            text: msg.text,
            original_text: '',
            _fromBrowser: true,
            _sec: getActiveElapsedSec(),
          });
          persistLiveBackup();
          renderLiveFeed(STATE.liveSegments);
          if (box) box.textContent = `🗣️ ${msg.text}`;
        }
      } catch (e) {}
    };

    ws.onopen = () => {
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        const ctx = new AudioCtx();
        const src = ctx.createMediaStreamSource(stream);
        const proc = ctx.createScriptProcessor(4096, 1, 1);
        const targetRate = 16000;
        const ratio = ctx.sampleRate / targetRate;
        proc.onaudioprocess = (ev) => {
          if (!STATE.rtWs || STATE.rtWs.readyState !== WebSocket.OPEN || STATE.isPaused || !STATE.isRecording) return;
          const inp = ev.inputBuffer.getChannelData(0);
          const outLen = Math.floor(inp.length / ratio);
          const pcm = new Int16Array(outLen);
          for (let i = 0; i < outLen; i++) {
            const s = Math.max(-1, Math.min(1, inp[Math.floor(i * ratio)] || 0));
            pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
          }
          try { STATE.rtWs.send(pcm.buffer); } catch (e) {}
        };
        src.connect(proc);
        proc.connect(ctx.destination);
        STATE.rtAudioCtx = ctx;
        STATE.rtProcessor = proc;
      } catch (e) {}
    };

    ws.onerror = () => {
      stopProRealtimeStream();
      if (STATE.isRecording && !STATE.isPaused) startBrowserSpeechRecognition();
    };
  } catch (e) {
    startBrowserSpeechRecognition();
  }
}

function stopProRealtimeStream() {
  if (STATE.rtProcessor) { try { STATE.rtProcessor.disconnect(); } catch (e) {} STATE.rtProcessor = null; }
  if (STATE.rtAudioCtx) { try { STATE.rtAudioCtx.close(); } catch (e) {} STATE.rtAudioCtx = null; }
  if (STATE.rtWs) {
    try {
      if (STATE.rtWs.readyState === WebSocket.OPEN) STATE.rtWs.send('STOP');
      STATE.rtWs.close();
    } catch (e) {}
    STATE.rtWs = null;
  }
}

// ---------- Action Items, MindMap, Edit, Chat, Glossary ----------

function renderActionItems() {
  const m = STATE.currentMeeting;
  const body = document.getElementById('detailActionsBody');
  const items = (m && m.action_items) || [];
  if (!items.length) {
    body.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:20px;">មិនមានតារាងភារកិច្ចទេ។</td></tr>';
    return;
  }
  body.innerHTML = items
    .map(
      (a) => `
    <tr>
      <td><input type="checkbox" ${a.status === 'done' ? 'checked' : ''} onchange="toggleAction(${a.id}, this.checked)" /></td>
      <td style="${a.status === 'done' ? 'text-decoration:line-through;color:var(--muted);' : 'font-weight:bold;'}">${escapeHtml(a.task)}</td>
      <td>${escapeHtml(a.owner || '—')}</td>
      <td>${escapeHtml(a.deadline || '—')}</td>
      <td><span class="pill pill-light-warn">${escapeHtml(a.priority || 'មធ្យម')}</span></td>
    </tr>`
    )
    .join('');
}

async function toggleAction(id, checked) {
  try {
    await api(`/api/action-items/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: checked ? 'done' : 'pending' }),
    });
    await refreshMeetingDetail(STATE.currentMeeting.id);
  } catch (e) { showToast('❌ ' + e.message); }
}

async function renderMindMap() {
  const m = STATE.currentMeeting;
  const wrap = document.getElementById('mindmapContainer');
  if (!wrap) return;
  if (!m || !m.mindmap_mermaid) {
    wrap.innerHTML = '<div style="color:var(--muted);">មិនទាន់មានផែនទីគំនិតទេ។</div>';
    return;
  }
  if (typeof mermaid !== 'undefined') {
    try {
      const { svg } = await mermaid.render('mm_' + Date.now(), m.mindmap_mermaid);
      wrap.innerHTML = svg;
    } catch (err) {
      wrap.innerHTML = `<pre style="text-align:left;font-size:12px;">${escapeHtml(m.mindmap_mermaid)}</pre>`;
    }
  }
}

function fillEditForm(m) {
  document.getElementById('edTitle').value = m.title || '';
  document.getElementById('edType').value = m.meeting_type || 'meeting';
  document.getElementById('edFolder').value = m.folder || 'ទូទៅ';
  document.getElementById('edMinistry').value = m.ministry || '';
  document.getElementById('edDept').value = m.department || '';
  document.getElementById('edDocNum').value = m.doc_number || '';
  document.getElementById('edDate').value = m.date_str || '';
  document.getElementById('edTime').value = m.time_str || '';
  document.getElementById('edLocation').value = m.location || '';
  document.getElementById('edChair').value = m.chairperson || '';
  document.getElementById('edPart').value = m.participants_summary || '';
  document.getElementById('edNotes').value = m.manual_notes || '';

  const rd = m.report_data || {};
  document.getElementById('edBriefBullets').value = (rd.brief_bullets || []).join('\n');
  document.getElementById('edExecSummary').value = rd.executive_summary || '';
  document.getElementById('edDecisions').value = (rd.decisions || []).join('\n');
  document.getElementById('edRecs').value = (rd.recommendations || []).join('\n');
  document.getElementById('edClosing').value = rd.closing_remarks || '';
}

async function saveMeetingMetadata() {
  const m = STATE.currentMeeting;
  if (!m) return;
  try {
    await api(`/api/meetings/${m.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: document.getElementById('edTitle').value.trim(),
        meeting_type: document.getElementById('edType').value,
        folder: document.getElementById('edFolder').value,
        ministry: document.getElementById('edMinistry').value.trim(),
        department: document.getElementById('edDept').value.trim(),
        doc_number: document.getElementById('edDocNum').value.trim(),
        date_str: document.getElementById('edDate').value.trim(),
        time_str: document.getElementById('edTime').value.trim(),
        location: document.getElementById('edLocation').value.trim(),
        chairperson: document.getElementById('edChair').value.trim(),
        participants_summary: document.getElementById('edPart').value.trim(),
        manual_notes: document.getElementById('edNotes').value.trim(),
      }),
    });
    showToast('✅ បានរក្សាទុកព័ត៌មានក្បាលរបាយការណ៍រួចរាល់!');
    await refreshMeetingDetail(m.id);
  } catch (e) { showToast('❌ ' + e.message); }
}

async function saveReportContentDirect() {
  const m = STATE.currentMeeting;
  if (!m) return;
  const splitLines = (id) => (document.getElementById(id).value || '').split('\n').map((x) => x.trim()).filter(Boolean);
  try {
    await api(`/api/meetings/${m.id}/report-content`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        brief_bullets: splitLines('edBriefBullets'),
        executive_summary: document.getElementById('edExecSummary').value.trim(),
        decisions: splitLines('edDecisions'),
        recommendations: splitLines('edRecs'),
        closing_remarks: document.getElementById('edClosing').value.trim(),
      }),
    });
    showToast('✅ បានរក្សាទុកខ្លឹមសាររបាយការណ៍ទាំង ៣ កម្រិតរួចរាល់!');
    await refreshMeetingDetail(m.id);
  } catch (e) { showToast('❌ ' + e.message); }
}

function linkifyChatTimestamps(rawText) {
  const safe = escapeHtml(rawText);
  return safe.replace(/\[(\d{1,2}:\d{2}(?::\d{2})?)\]/g, (match, ts) =>
    `<button class="btn btn-outline btn-sm" style="padding:1px 6px;font-size:11px;margin:0 2px;vertical-align:middle;" onclick="seekAudioTo('${ts}')">▶ ${ts}</button>`
  );
}

function renderChatMessages(boxId, messages) {
  const box = document.getElementById(boxId);
  if (!box) return;
  if (!messages || !messages.length) {
    box.innerHTML = '<div style="color:var(--muted);text-align:center;margin:auto;font-size:13px;">🤖 សូមសួរសំណួរអ្វីក៏បានអំពីខ្លឹមសារកិច្ចប្រជុំ!</div>';
    return;
  }
  box.innerHTML = messages
    .map((m) => `<div class="chat-msg ${m.role}">${boxId === 'meetingChatBox' ? linkifyChatTimestamps(m.content) : escapeHtml(m.content)}</div>`)
    .join('');
  box.scrollTop = box.scrollHeight;
}

async function loadMeetingChat(meetingId) {
  try {
    const data = await api(`/api/chat?meeting_id=${encodeURIComponent(meetingId)}`);
    renderChatMessages('meetingChatBox', data.messages);
  } catch (e) {}
}

async function sendMeetingChat() {
  const m = STATE.currentMeeting;
  const input = document.getElementById('meetingChatInput');
  const q = input.value.trim();
  if (!m || !q) return;
  input.value = '';
  const box = document.getElementById('meetingChatBox');
  box.innerHTML += `<div class="chat-msg user">${escapeHtml(q)}</div><div class="chat-msg assistant">🤖 កំពុងវិភាគ...</div>`;
  try {
    const res = await api('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q, meeting_id: m.id }),
    });
    renderChatMessages('meetingChatBox', res.messages);
  } catch (e) { showToast('❌ ' + e.message); }
}

async function loadGlobalChat() {
  try {
    const data = await api('/api/chat');
    renderChatMessages('globalChatBox', data.messages);
  } catch (e) {}
}

async function sendGlobalChat() {
  const input = document.getElementById('globalChatInput');
  const q = input.value.trim();
  if (!q) return;
  input.value = '';
  const box = document.getElementById('globalChatBox');
  box.innerHTML += `<div class="chat-msg user">${escapeHtml(q)}</div><div class="chat-msg assistant">🤖 កំពុងស្វែងរក...</div>`;
  try {
    const res = await api('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q, meeting_id: null }),
    });
    renderChatMessages('globalChatBox', res.messages);
  } catch (e) { showToast('❌ ' + e.message); }
}

async function loadGlossary() {
  const body = document.getElementById('glossaryBody');
  if (!body) return;
  try {
    const data = await api('/api/glossary');
    const items = data.glossary || [];
    if (!items.length) {
      body.innerHTML = '<tr><td colspan="4" style="text-align:center;color:var(--muted);padding:18px;">មិនទាន់មានពាក្យក្នុងវចនានុក្រមនៅឡើយទេ។</td></tr>';
      return;
    }
    body.innerHTML = items
      .map(
        (g) => `
      <tr>
        <td style="font-weight:bold;color:var(--navy);">${escapeHtml(g.term)}</td>
        <td><span class="pill pill-light-blue">${escapeHtml(g.category)}</span></td>
        <td>${escapeHtml(g.notes || '—')}</td>
        <td><button class="btn btn-outline btn-sm" onclick="deleteGlossaryItem(${g.id})">🗑️</button></td>
      </tr>`
      )
      .join('');
  } catch (e) { showToast('❌ ' + e.message); }
}

async function addGlossaryItem() {
  const term = document.getElementById('glTerm').value.trim();
  if (!term) { showToast('⚠️ សូមបញ្ចូលពាក្យ ឬឈ្មោះ!'); return; }
  try {
    await api('/api/glossary', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        term,
        category: document.getElementById('glCategory').value,
        notes: document.getElementById('glNotes').value.trim(),
      }),
    });
    document.getElementById('glTerm').value = '';
    document.getElementById('glNotes').value = '';
    showToast('✅ បានបន្ថែមចូលវចនានុក្រម AI រួចរាល់!');
    loadGlossary();
  } catch (e) { showToast('❌ ' + e.message); }
}

async function deleteGlossaryItem(id) {
  try { await api(`/api/glossary/${id}`, { method: 'DELETE' }); loadGlossary(); } catch (e) {}
}

// ---------- Init ----------

document.addEventListener('DOMContentLoaded', () => {
  if (typeof lucide !== 'undefined') {
    lucide.createIcons();
  }
  if (window.Telegram && window.Telegram.WebApp) {
    try { window.Telegram.WebApp.expand(); } catch (e) {}
  }
  if (typeof mermaid !== 'undefined') {
    mermaid.initialize({ startOnLoad: false, theme: 'default', fontFamily: 'Khmer OS Siemreap' });
  }
  const langSel = document.getElementById('liveSpeechLang');
  if (langSel) {
    langSel.addEventListener('change', () => {
      if (STATE.isRecording && STATE.speechRec) {
        try { STATE.speechRec.stop(); } catch (e) {}
      }
    });
  }
  window.addEventListener('online', () => {
    showToast('🌐 Internet ភ្ជាប់មកវិញហើយ — កំពុងបញ្ជូនទិន្នន័យដែលរក្សាទុក...');
    retryOfflineChunks();
  });
  window.addEventListener('beforeunload', (ev) => {
    if (STATE.isRecording && !STATE.stoppingLive) {
      ev.preventDefault();
      ev.returnValue = 'កំពុងថតសម្លេងផ្ទាល់! សូមចុច «បញ្ចប់ & បង្កើតរបាយការណ៍» ជាមុនសិន។';
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && STATE.isRecording && !STATE.isPaused) {
      acquireWakeLock();
    }
  });
  checkLiveBackupRecovery();
  initDropzone();
  initStudioCanvasEvents();
  checkAuthAndBoot();
});

// ==============================================================================
// PRO AUDIO RECORDINGS VAULT & NON-DESTRUCTIVE WAVEFORM EDITOR STUDIO
// ==============================================================================

const STUDIO = {
  recordings: [],
  activeId: null,
  duration: 0,
  peaks: [],
  selStart: 0,
  selEnd: 0,
  dragging: false,
  dragOriginSec: 0,
  playSelectionOnly: false,
  hasBackup: false,
};

function openAudioStudioForCurrent() {
  if (!STATE.currentMeeting) {
    switchView('studio');
    return;
  }
  const mid = STATE.currentMeeting.id;
  switchView('studio');
  setTimeout(() => selectStudioRecording(mid), 150);
}

async function loadAudioStudio() {
  renderLocalAudioVault();
  const listEl = document.getElementById('studioVaultList');
  if (listEl) listEl.innerHTML = '<div style="padding:20px;color:var(--muted);text-align:center;">⏳ កំពុងផ្ទុកឃ្លាំងសម្លេង...</div>';
  try {
    const data = await api('/api/recordings');
    STUDIO.recordings = data.recordings || [];
    renderStudioVaultList();
    if (STUDIO.activeId && STUDIO.recordings.some((r) => r.id === STUDIO.activeId)) {
      // keep active open
    } else if (STUDIO.recordings.length > 0 && !STUDIO.activeId) {
      selectStudioRecording(STUDIO.recordings[0].id);
    }
  } catch (e) {
    if (listEl) listEl.innerHTML = `<div style="padding:16px;color:var(--danger);">❌ ${escapeHtml(e.message)}</div>`;
  }
}

function renderStudioVaultList() {
  const wrap = document.getElementById('studioVaultList');
  if (!wrap) return;
  const q = (document.getElementById('studioSearchInput')?.value || '').trim().toLowerCase();
  const list = STUDIO.recordings.filter((r) => !q || (r.title || '').toLowerCase().includes(q));
  if (!list.length) {
    wrap.innerHTML = `<div style="text-align:center;padding:30px;color:var(--muted);">
      🎵 មិនទាន់មានឯកសារសម្លេងក្នុងឃ្លាំងទេ — រាល់ការថតសម្លេងផ្ទាល់ បញ្ចូលសម្លេង ឬ Telegram នឹងត្រូវរក្សាទុកទីនេះដោយស្វ័យប្រវត្តិ!
    </div>`;
    return;
  }
  const srcMap = {
    live: '🔴 ថតផ្ទាល់',
    upload: '📁 បញ្ចូលឯកសារ',
    telegram: '🤖 Telegram Bot',
    studio: '🎛️ Audio Studio',
  };
  wrap.innerHTML = list
    .map((r) => {
      const isAct = r.id === STUDIO.activeId;
      const borderStyle = isAct ? 'border:2px solid #2563eb;background:#eff6ff;' : '';
      const bkBadge = r.has_original_backup ? '<span class="pill pill-light-ok" style="font-size:11px;">↩️ មាន Backup ដើម</span>' : '';
      return `
      <div class="meeting-item" style="${borderStyle}" onclick="selectStudioRecording('${r.id}')">
        <div>
          <div style="font-weight:700;color:var(--navy);font-size:14px;">🎵 ${escapeHtml(r.title)}</div>
          <div style="font-size:12px;color:var(--muted);margin-top:3px;">
            ${srcMap[r.source] || '🎵 សម្លេង'} • 📅 ${escapeHtml(r.date_str)} ${escapeHtml(r.time_str)} • ⏱️ ${formatHMS(r.duration_seconds)} • 💾 ${r.file_size_mb} MB
          </div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
          ${bkBadge}
          <a class="btn btn-outline btn-sm" href="/api/meetings/${r.id}/audio" download="${escapeHtml(r.title || 'recording')}.mp3" onclick="event.stopPropagation();">⬇️ ទាញយក</a>
          <button class="btn btn-primary btn-sm" onclick="event.stopPropagation();selectStudioRecording('${r.id}')">🎛️ បើកកាត់ត</button>
          <button class="btn btn-outline btn-sm" onclick="event.stopPropagation();openMeetingDetail('${r.id}')">📄 របាយការណ៍</button>
        </div>
      </div>`;
    })
    .join('');
}

function parseMMSS(str) {
  const parts = String(str || '').trim().split(':').map((n) => parseFloat(n));
  if (parts.some((n) => Number.isNaN(n))) return 0;
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  return parts[0] || 0;
}

function formatStudioTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
}

async function selectStudioRecording(meetingId) {
  const card = document.getElementById('studioEditorCard');
  const stEl = document.getElementById('studioEditStatus');
  if (!card) return;
  card.style.display = 'block';
  STUDIO.activeId = meetingId;
  renderStudioVaultList();
  if (stEl) stEl.textContent = '⏳ កំពុងគូររលកសម្លេង Waveform...';

  try {
    const data = await api(`/api/meetings/${meetingId}/waveform?bars=240`);
    STUDIO.duration = data.duration || 0;
    STUDIO.peaks = data.peaks || [];
    STUDIO.selStart = 0;
    STUDIO.selEnd = STUDIO.duration;
    STUDIO.hasBackup = Boolean(data.has_original_backup);
    STUDIO.playSelectionOnly = false;

    document.getElementById('studioCurTitle').textContent = data.title || 'សម្លេងកិច្ចប្រជុំ';
    document.getElementById('studioCurMeta').textContent = `⏱️ រយៈពេល៖ ${formatHMS(STUDIO.duration)} • 💾 ទំហំ៖ ${data.file_size_mb} MB • ${STUDIO.hasBackup ? '✅ មានសម្លេងដើមបម្រុងទុក (អាច Undo បាន)' : '🟢 សម្លេងដើម ១០០%'}`;
    document.getElementById('studioTotalTime').textContent = formatHMS(STUDIO.duration);
    document.getElementById('studioCurTime').textContent = '00:00:00';
    const btnRestore = document.getElementById('btnStudioRestore');
    if (btnRestore) btnRestore.style.display = STUDIO.hasBackup ? 'inline-flex' : 'none';

    const player = document.getElementById('studioAudioPlayer');
    if (player) {
      player.pause();
      player.src = data.audio_url;
      player.load();
      player.playbackRate = parseFloat(document.getElementById('studioSpeed')?.value || '1');
      player.ontimeupdate = () => {
        const cur = player.currentTime || 0;
        document.getElementById('studioCurTime').textContent = formatHMS(cur);
        if (STUDIO.playSelectionOnly && cur >= STUDIO.selEnd) {
          player.pause();
          STUDIO.playSelectionOnly = false;
          document.getElementById('btnStudioPlay').textContent = '▶️ ចាក់សម្លេង';
        }
        drawStudioWaveform();
      };
      player.onended = () => {
        STUDIO.playSelectionOnly = false;
        document.getElementById('btnStudioPlay').textContent = '▶️ ចាក់សម្លេង';
      };
    }
    document.getElementById('btnStudioPlay').textContent = '▶️ ចាក់សម្លេង';
    studioUpdateSelectionLabels();
    drawStudioWaveform();
    if (stEl) stEl.textContent = '';
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    if (stEl) stEl.textContent = '❌ ' + e.message;
    showToast('❌ ' + e.message);
  }
}

function studioUpdateSelectionLabels() {
  const s = Math.max(0, Math.min(STUDIO.selStart, STUDIO.duration));
  const e = Math.max(s, Math.min(STUDIO.selEnd, STUDIO.duration));
  STUDIO.selStart = s;
  STUDIO.selEnd = e;
  const inEl = document.getElementById('studioInInput');
  const outEl = document.getElementById('studioOutInput');
  const lbl = document.getElementById('studioSelLabel');
  if (inEl) inEl.value = formatStudioTime(s);
  if (outEl) outEl.value = formatStudioTime(e);
  if (lbl) lbl.textContent = `${formatHMS(s)} → ${formatHMS(e)} (${formatHMS(Math.max(0, e - s))})`;
}

function studioSyncFromInputs() {
  const s = parseMMSS(document.getElementById('studioInInput')?.value);
  const e = parseMMSS(document.getElementById('studioOutInput')?.value);
  STUDIO.selStart = Math.max(0, Math.min(s, STUDIO.duration));
  STUDIO.selEnd = Math.max(STUDIO.selStart, Math.min(e, STUDIO.duration));
  studioUpdateSelectionLabels();
  drawStudioWaveform();
}

function drawStudioWaveform() {
  const canvas = document.getElementById('studioWaveCanvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  // Dark studio background + subtle grid
  ctx.fillStyle = '#0f172a';
  ctx.fillRect(0, 0, w, h);
  ctx.strokeStyle = 'rgba(148,163,184,0.12)';
  ctx.beginPath();
  ctx.moveTo(0, h / 2);
  ctx.lineTo(w, h / 2);
  ctx.stroke();

  const dur = STUDIO.duration || 1;
  const sx = (STUDIO.selStart / dur) * w;
  const ex = (STUDIO.selEnd / dur) * w;

  // Shaded selected region
  ctx.fillStyle = 'rgba(34, 197, 94, 0.22)';
  ctx.fillRect(sx, 0, Math.max(2, ex - sx), h);

  // Waveform bars
  const peaks = STUDIO.peaks || [];
  if (peaks.length) {
    const barW = w / peaks.length;
    for (let i = 0; i < peaks.length; i++) {
      const x = i * barW;
      const amp = Math.max(0.04, peaks[i]) * (h * 0.84);
      const y = (h - amp) / 2;
      const inSel = x >= sx && x <= ex;
      ctx.fillStyle = inSel ? '#38bdf8' : '#475569';
      ctx.fillRect(x, y, Math.max(1.5, barW - 1.2), amp);
    }
  }

  // Selection IN/OUT boundary markers
  ctx.fillStyle = '#22c55e';
  ctx.fillRect(sx, 0, 2.5, h);
  ctx.fillStyle = '#f59e0b';
  ctx.fillRect(Math.max(0, ex - 2.5), 0, 2.5, h);

  // Moving red playhead
  const player = document.getElementById('studioAudioPlayer');
  if (player && dur > 0) {
    const px = ((player.currentTime || 0) / dur) * w;
    ctx.fillStyle = '#ef4444';
    ctx.fillRect(px - 1, 0, 2.5, h);
  }
}

function initStudioCanvasEvents() {
  const canvas = document.getElementById('studioWaveCanvas');
  if (!canvas) return;
  const xToSec = (clientX) => {
    const rect = canvas.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
    return frac * (STUDIO.duration || 0);
  };
  canvas.addEventListener('pointerdown', (ev) => {
    if (!STUDIO.duration) return;
    canvas.setPointerCapture(ev.pointerId);
    const sec = xToSec(ev.clientX);
    STUDIO.dragging = true;
    STUDIO.dragOriginSec = sec;
    const player = document.getElementById('studioAudioPlayer');
    if (player) player.currentTime = sec;
    drawStudioWaveform();
  });
  canvas.addEventListener('pointermove', (ev) => {
    if (!STUDIO.dragging || !STUDIO.duration) return;
    const sec = xToSec(ev.clientX);
    if (Math.abs(sec - STUDIO.dragOriginSec) > 0.3) {
      STUDIO.selStart = Math.min(STUDIO.dragOriginSec, sec);
      STUDIO.selEnd = Math.max(STUDIO.dragOriginSec, sec);
      studioUpdateSelectionLabels();
      drawStudioWaveform();
    }
  });
  canvas.addEventListener('pointerup', () => {
    STUDIO.dragging = false;
  });
}

function studioTogglePlay() {
  const player = document.getElementById('studioAudioPlayer');
  const btn = document.getElementById('btnStudioPlay');
  if (!player || !STUDIO.activeId) return;
  STUDIO.playSelectionOnly = false;
  if (player.paused) {
    player.play().catch(() => {});
    if (btn) btn.textContent = '⏸️ ផ្អាកសម្លេង';
  } else {
    player.pause();
    if (btn) btn.textContent = '▶️ ចាក់សម្លេង';
  }
}

function studioPlaySelection() {
  const player = document.getElementById('studioAudioPlayer');
  const btn = document.getElementById('btnStudioPlay');
  if (!player || !STUDIO.activeId) return;
  player.currentTime = STUDIO.selStart;
  STUDIO.playSelectionOnly = true;
  player.play().catch(() => {});
  if (btn) btn.textContent = '⏸️ ផ្អាកសម្លេង';
}

function studioSeekDelta(deltaSec) {
  const player = document.getElementById('studioAudioPlayer');
  if (!player) return;
  player.currentTime = Math.max(0, Math.min(STUDIO.duration, (player.currentTime || 0) + deltaSec));
  drawStudioWaveform();
}

function studioSetSpeed() {
  const player = document.getElementById('studioAudioPlayer');
  const spd = parseFloat(document.getElementById('studioSpeed')?.value || '1');
  if (player) player.playbackRate = spd;
}

function studioMarkIn() {
  const player = document.getElementById('studioAudioPlayer');
  STUDIO.selStart = player ? (player.currentTime || 0) : 0;
  if (STUDIO.selEnd <= STUDIO.selStart) STUDIO.selEnd = STUDIO.duration;
  studioUpdateSelectionLabels();
  drawStudioWaveform();
}

function studioMarkOut() {
  const player = document.getElementById('studioAudioPlayer');
  const cur = player ? (player.currentTime || 0) : STUDIO.duration;
  STUDIO.selEnd = Math.max(STUDIO.selStart + 0.5, cur);
  studioUpdateSelectionLabels();
  drawStudioWaveform();
}

function studioSelectAll() {
  STUDIO.selStart = 0;
  STUDIO.selEnd = STUDIO.duration;
  studioUpdateSelectionLabels();
  drawStudioWaveform();
}

async function studioRunEdit(action) {
  if (!STUDIO.activeId) return;
  const stEl = document.getElementById('studioEditStatus');
  const player = document.getElementById('studioAudioPlayer');
  const playhead = player ? (player.currentTime || 0) : STUDIO.selStart;
  const gainDb = parseFloat(document.getElementById('studioGainRange')?.value || '0');

  if (action === 'cut_region' && !confirm(`តើបងពិតជាចង់កាត់លុបផ្នែក ${formatHMS(STUDIO.selStart)} → ${formatHMS(STUDIO.selEnd)} មែនទេ?\n(សម្លេងដើមត្រូវបានរក្សាទុក Backup អាចត្រឡប់វិញបាន ១០០%)`)) {
    return;
  }
  if (action === 'split' && (playhead < 1 || playhead > STUDIO.duration - 1)) {
    showToast('⚠️ សូមចុចលើរលកសម្លេងកណ្តាលទីតាំងដែលចង់បំបែកជាមុនសិន!');
    return;
  }

  if (player) player.pause();
  if (stEl) stEl.textContent = '⏳ កំពុងកាត់តសម្លេងកម្រិត Studio (FFmpeg)...';
  try {
    const res = await api(`/api/meetings/${STUDIO.activeId}/audio/edit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action,
        start_sec: STUDIO.selStart,
        end_sec: STUDIO.selEnd,
        split_sec: playhead,
        gain_db: gainDb,
        denoise: true,
        far_field: true,
      }),
    });
    showToast('✅ កាត់តសម្លេងបានជោគជ័យ ១០០%!');
    await loadAudioStudio();
    await selectStudioRecording(STUDIO.activeId);
    if (action === 'split' && res.part2_meeting) {
      showToast(`✅ បានបំបែកបង្កើត «${res.part2_meeting.title}» ក្នុងឃ្លាំងសម្លេង!`);
    }
  } catch (e) {
    if (stEl) stEl.textContent = '❌ ' + e.message;
    showToast('❌ ' + e.message, 5000);
  }
}

async function studioAppendAudio(inputEl) {
  const file = inputEl?.files?.[0];
  if (!file || !STUDIO.activeId) return;
  const stEl = document.getElementById('studioEditStatus');
  if (stEl) stEl.textContent = `⏳ កំពុងបញ្ចូលភ្ជាប់សម្លេង «${file.name}»...`;
  try {
    const fd = new FormData();
    fd.append('file', file);
    await api(`/api/meetings/${STUDIO.activeId}/audio/append`, { method: 'POST', body: fd });
    showToast('✅ បានបញ្ចូលភ្ជាប់សម្លេងជោគជ័យ ១០០%!');
    await loadAudioStudio();
    await selectStudioRecording(STUDIO.activeId);
  } catch (e) {
    if (stEl) stEl.textContent = '❌ ' + e.message;
    showToast('❌ ' + e.message, 5000);
  } finally {
    inputEl.value = '';
  }
}

async function studioRetranscribeAndReport() {
  if (!STUDIO.activeId) return;
  if (!confirm('តើបងចង់បម្លែងសម្លេងដែលបានកាត់តនេះ → បង្កើតរបាយការណ៍ ៣ កម្រិតឡើងវិញ (Dual-ASR + Zero-Fabrication) មែនទេ?')) return;
  try {
    await api(`/api/meetings/${STUDIO.activeId}/audio/retranscribe`, { method: 'POST' });
    showToast('🚀 កំពុងស្តាប់សម្លេងកាត់តថ្មី និងរៀបចំរបាយការណ៍ ៣ កម្រិត...');
    openMeetingDetail(STUDIO.activeId);
  } catch (e) {
    showToast('❌ ' + e.message, 5000);
  }
}

function openCurrentStudioReport() {
  if (STUDIO.activeId) openMeetingDetail(STUDIO.activeId);
}

function downloadStudioAudio() {
  if (!STUDIO.activeId) return;
  window.open(`/api/meetings/${STUDIO.activeId}/audio`, '_blank');
}

async function sendStudioAudioToTelegram() {
  if (!STUDIO.activeId) return;
  const stEl = document.getElementById('studioEditStatus');
  if (stEl) stEl.textContent = '⏳ កំពុងផ្ញើសម្លេងទៅ Telegram Bot...';
  try {
    await api(`/api/meetings/${STUDIO.activeId}/audio/send-telegram`, { method: 'POST' });
    if (stEl) stEl.textContent = '✅ បានផ្ញើសម្លេងទៅ Telegram Bot រួចរាល់!';
    showToast('✅ បានផ្ញើសម្លេងទៅ Telegram Bot រួចរាល់!');
  } catch (e) {
    if (stEl) stEl.textContent = '❌ ' + e.message;
    showToast('❌ ' + e.message, 5000);
  }
}

// ==============================================================================
// HONEST ACTIVE SPEECH ENGINE BANNER + PERSISTENT INDEXEDDB AUDIO SAFE VAULT
// ==============================================================================

function renderAsrBanner(elId, asr) {
  const el = document.getElementById(elId);
  if (!el || !asr) return;
  el.style.display = 'block';
  if (asr.tier === 'pro') {
    el.style.background = '#f0fdf4';
    el.style.borderColor = '#86efac';
    el.style.color = '#14532d';
    el.innerHTML = `<strong>🟢 ម៉ាស៊ីនស្តាប់សម្លេងសកម្ម៖ ${escapeHtml(asr.label_km)}</strong> — បើក Far-Field Boost + កាត់សម្លេងរំខាន + បម្រុងទុកសម្លេងដើមស្វ័យប្រវត្តិចូល Telegram Cloud &amp; ឧបករណ៍!`;
  } else if (asr.tier === 'offline') {
    el.style.background = '#fffbeb';
    el.style.borderColor = '#fcd34d';
    el.style.color = '#78350f';
    el.innerHTML = `<strong>🟡 ម៉ាស៊ីនស្តាប់សម្លេងសកម្ម៖ ${escapeHtml(asr.label_km)}</strong><div style="margin-top:3px;font-size:12px;">${escapeHtml(asr.warning_km)}</div>`;
  } else {
    el.style.background = '#fef2f2';
    el.style.borderColor = '#fca5a5';
    el.style.color = '#991b1b';
    el.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
      <div><strong>🔴 ម៉ាស៊ីនស្តាប់សម្លេងសកម្ម៖ ${escapeHtml(asr.label_km)}</strong><div style="margin-top:2px;font-size:12px;">${escapeHtml(asr.warning_km)}</div></div>
      <button class="btn btn-primary btn-sm" onclick="switchView('settings')">⚙️ ដាក់ ElevenLabs / Soniox Key</button>
    </div>`;
  }
}

const LOCAL_AUDIO_DB = 'khmer_meeting_audio_vault_v1';
const LOCAL_AUDIO_STORE = 'recordings';

function _openLocalAudioDB() {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') return reject(new Error('No IndexedDB'));
    const req = indexedDB.open(LOCAL_AUDIO_DB, 1);
    req.onupgradeneeded = (ev) => {
      const db = ev.target.result;
      if (!db.objectStoreNames.contains(LOCAL_AUDIO_STORE)) {
        db.createObjectStore(LOCAL_AUDIO_STORE, { keyPath: 'id' });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function persistLiveAudioToLocalVault() {
  try {
    const blobs = STATE.fullSessionBlobs || [];
    if (!blobs.length || !STATE.liveMeetingId) return;
    const mime = blobs[0].type || 'audio/webm';
    const fullBlob = new Blob(blobs, { type: mime });
    const title = (document.getElementById('liveTitle')?.value || '').trim() || `សម្លេងថតផ្ទាល់ (${new Date().toLocaleString('km-KH')})`;
    const db = await _openLocalAudioDB();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(LOCAL_AUDIO_STORE, 'readwrite');
      tx.objectStore(LOCAL_AUDIO_STORE).put({
        id: STATE.liveMeetingId,
        title,
        createdAt: new Date().toISOString(),
        durationSec: getActiveElapsedSec(),
        sizeBytes: fullBlob.size,
        mimeType: mime,
        blob: fullBlob,
      });
      tx.oncomplete = resolve;
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  } catch (e) {}
}

async function renderLocalAudioVault() {
  const wrap = document.getElementById('localAudioVaultList');
  if (!wrap) return;
  try {
    const db = await _openLocalAudioDB();
    const items = await new Promise((resolve, reject) => {
      const tx = db.transaction(LOCAL_AUDIO_STORE, 'readonly');
      const req = tx.objectStore(LOCAL_AUDIO_STORE).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
    db.close();
    items.sort((a, b) => String(b.createdAt || '').localeCompare(String(a.createdAt || '')));
    if (!items.length) {
      wrap.innerHTML = '<div style="padding:14px;text-align:center;color:var(--muted);">💾 មិនទាន់មានសម្លេងថតទុកក្នុងឧបករណ៍នេះនៅឡើយទេ — រាល់ការថតសម្លេងផ្ទាល់នឹងត្រូវរក្សាទុកអចិន្ត្រៃយ៍នៅទីនេះដោយស្វ័យប្រវត្តិ!</div>';
      return;
    }
    wrap.innerHTML = items.map((it) => {
      const mb = ((it.sizeBytes || (it.blob && it.blob.size) || 0) / (1024 * 1024)).toFixed(2);
      const dt = (it.createdAt || '').slice(0, 16).replace('T', ' ');
      return `<div class="meeting-item" style="cursor:default;">
        <div>
          <div style="font-weight:700;color:var(--navy);font-size:13.5px;">💾 ${escapeHtml(it.title || 'សម្លេងថតផ្ទាល់')}</div>
          <div style="font-size:12px;color:var(--muted);margin-top:2px;">📅 ${escapeHtml(dt)} • ⏱️ ${formatHMS(it.durationSec || 0)} • ទំហំ ${mb} MB</div>
          <div id="localPlayer_${escapeHtml(it.id)}" style="margin-top:6px;"></div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="btn btn-primary btn-sm" onclick="playLocalVaultItem('${escapeHtml(it.id)}')">▶️ ស្តាប់</button>
          <button class="btn btn-gold btn-sm" onclick="downloadLocalVaultItem('${escapeHtml(it.id)}')">⬇️ ទាញយក</button>
          <button class="btn btn-outline btn-sm" onclick="deleteLocalVaultItem('${escapeHtml(it.id)}')">🗑️</button>
        </div>
      </div>`;
    }).join('');
  } catch (e) {
    wrap.innerHTML = '<div style="padding:10px;color:var(--muted);">Browser នេះមិនគាំទ្រ IndexedDB — សូមប្រើប៊ូតុង «ទាញយកសម្លេងដើម» ឬមើលក្នុង Telegram Bot!</div>';
  }
}

async function _getLocalVaultItem(id) {
  const db = await _openLocalAudioDB();
  const item = await new Promise((resolve, reject) => {
    const tx = db.transaction(LOCAL_AUDIO_STORE, 'readonly');
    const req = tx.objectStore(LOCAL_AUDIO_STORE).get(id);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  db.close();
  return item;
}

async function playLocalVaultItem(id) {
  try {
    const it = await _getLocalVaultItem(id);
    if (!it || !it.blob) return showToast('⚠️ រកមិនឃើញឯកសារសម្លេង!');
    const box = document.getElementById(`localPlayer_${id}`);
    if (!box) return;
    const url = URL.createObjectURL(it.blob);
    box.innerHTML = `<audio controls autoplay src="${url}" style="width:100%;max-width:420px;height:36px;"></audio>`;
  } catch (e) { showToast('❌ ' + e.message); }
}

async function downloadLocalVaultItem(id) {
  try {
    const it = await _getLocalVaultItem(id);
    if (!it || !it.blob) return showToast('⚠️ រកមិនឃើញឯកសារសម្លេង!');
    const ext = (it.mimeType || '').includes('mp4') ? 'm4a' : ((it.mimeType || '').includes('ogg') ? 'ogg' : 'webm');
    const url = URL.createObjectURL(it.blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(it.title || 'Recording').replace(/[\\/:*?"<>|]+/g, '_')}.${ext}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    showToast('⬇️ កំពុងទាញយកសម្លេងដើម...');
  } catch (e) { showToast('❌ ' + e.message); }
}

async function deleteLocalVaultItem(id) {
  if (!confirm('តើបងចង់លុបសម្លេង Backup នេះចេញពីឧបករណ៍នេះមែនទេ?')) return;
  try {
    const db = await _openLocalAudioDB();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(LOCAL_AUDIO_STORE, 'readwrite');
      tx.objectStore(LOCAL_AUDIO_STORE).delete(id);
      tx.oncomplete = resolve;
      tx.onerror = () => reject(tx.error);
    });
    db.close();
    renderLocalAudioVault();
    showToast('🗑️ បានលុបរួចរាល់!');
  } catch (e) { showToast('❌ ' + e.message); }
}
