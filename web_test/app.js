/**
 * vāk — Web Test Client
 *
 * Connects to the FastAPI backend via WebSocket.
 * Captures mic audio, sends it to the backend, plays back TTS audio.
 * Also supports text input for testing without a mic.
 */

// ── Config ──
// Use window.VAK_API_URL if explicitly injected. Otherwise, if running on localhost,
// connect directly to the EC2 backend. If running in production on CloudFront,
const API_URL = window.VAK_API_URL || (window.location.origin && window.location.origin.startsWith('http')
    ? window.location.origin
    : 'http://localhost:8000');
const WS_URL = API_URL.replace(/^http/, 'ws');

// Firebase ID token for the signed-in user ('' for local guest / signed out)
async function getAuthToken() {
    if (currentAuthUser && typeof currentAuthUser.getIdToken === 'function') {
        try { return await currentAuthUser.getIdToken(); } catch (e) { console.warn('getIdToken failed', e); }
    }
    return '';
}

// Attach the ID token to every backend call; the server takes the user id from it
const _nativeFetch = window.fetch.bind(window);
window.fetch = async (input, init = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    if (url.startsWith(API_URL)) {
        const token = await getAuthToken();
        if (token) {
            const headers = new Headers(init.headers || (typeof input === 'string' ? undefined : input.headers));
            if (!headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`);
            init = { ...init, headers };
        }
    }
    return _nativeFetch(input, init);
};

// ── Firebase Configuration & Auth Gateway ──
const IS_PRODUCTION_BUILD = false; // Gated at build time; set to true in production bundle
const isLocalHost = Boolean(
    !IS_PRODUCTION_BUILD && (
        window.location.hostname === 'localhost' ||
        window.location.hostname === '127.0.0.1' ||
        window.location.hostname.endsWith('.local') ||
        window.location.protocol === 'file:'
    )
);

let firebaseConfig = null;
let firebaseAuth = null;
let currentAuthUser = null;
let authMode = 'signin'; // 'signin' | 'signup'
let pendingPostAuthAction = null;
let firebaseInitialized = false;

function handleAuthStateChange(user) {
    if (user) {
        // Remove local guest flag when signed in via Firebase
        localStorage.removeItem('vak_local_guest');
        currentAuthUser = user;
        updateAuthUI(user);
        refreshGoogleStatus();
        if (pendingPostAuthAction) {
            const action = pendingPostAuthAction;
            pendingPostAuthAction = null;
            action();
        }
    } else {
        if (isLocalHost && localStorage.getItem('vak_local_guest') === 'true') {
            // Restore active local guest session
            currentAuthUser = {
                uid: 'guest_local_' + (localStorage.getItem('vak_session_id') || 'dev').substring(0, 8),
                email: 'guest@localhost',
                displayName: 'Local Guest',
                isAnonymous: true
            };
            updateAuthUI(currentAuthUser);
        } else {
            currentAuthUser = null;
            updateAuthUI(null);
        }
        refreshGoogleStatus();
    }
}

// Dynamically fetch Firebase client config from backend at runtime (no API keys in git)
async function initFirebaseAuth() {
    if (firebaseInitialized && firebaseAuth) return;
    try {
        const res = await fetch(`${API_URL}/sessions/auth-config`);
        if (res.ok) {
            const config = await res.json();
            if (config && config.apiKey && typeof firebase !== 'undefined' && firebase.initializeApp) {
                firebaseConfig = config;
                if (!firebase.apps || !firebase.apps.length) {
                    firebase.initializeApp(firebaseConfig);
                }
                firebaseAuth = firebase.auth();
                firebaseAuth.onAuthStateChanged(handleAuthStateChange);
                firebaseInitialized = true;
                return;
            }
        }
    } catch (err) {
        console.warn('Firebase Auth runtime configuration fetch failed:', err);
    }

    if (isLocalHost && localStorage.getItem('vak_local_guest') === 'true') {
        currentAuthUser = {
            uid: 'guest_local_' + (localStorage.getItem('vak_session_id') || 'dev').substring(0, 8),
            email: 'guest@localhost',
            displayName: 'Local Guest',
            isAnonymous: true
        };
        updateAuthUI(currentAuthUser);
    }
}

// Automatically trigger runtime auth config retrieval on load
initFirebaseAuth();

function isUserAuthenticated() {
    return Boolean(currentAuthUser);
}

function requireAuth(actionCallback) {
    if (isUserAuthenticated()) {
        return true;
    }
    pendingPostAuthAction = actionCallback || null;
    openAuthModal();
    return false;
}

function updateAuthUI(user) {
    const signinBtn = document.getElementById('header-signin-btn');
    const userBadge = document.getElementById('header-user-badge');
    const avatarInitial = document.getElementById('user-avatar-initial');
    const displayName = document.getElementById('user-display-name');
    const authBadge = document.getElementById('user-auth-badge');

    if (user) {
        if (signinBtn) signinBtn.classList.add('hidden');
        if (userBadge) {
            userBadge.classList.remove('hidden');
            userBadge.classList.add('flex');
        }
        const name = user.displayName || (user.email ? user.email.split('@')[0] : 'Operator');
        if (displayName) displayName.textContent = name;
        if (avatarInitial) avatarInitial.textContent = name.charAt(0).toUpperCase();
        if (authBadge) {
            authBadge.textContent = user.isAnonymous ? '// LOCAL GUEST' : '// AUTHENTICATED';
            authBadge.className = user.isAnonymous
                ? 'font-label-mono-xs text-[8px] text-yellow-400 uppercase font-mono leading-none'
                : 'font-label-mono-xs text-[8px] text-status-green uppercase font-mono leading-none';
        }
    } else {
        if (signinBtn) signinBtn.classList.remove('hidden');
        if (userBadge) {
            userBadge.classList.remove('flex');
            userBadge.classList.add('hidden');
        }
    }
}

function openAuthModal() {
    clearAuthError();
    const modal = document.getElementById('auth-modal');
    if (!modal) return;

    // Show/hide Local Guest Mode container based on environment
    const localGuestBox = document.getElementById('auth-local-guest-container');
    if (localGuestBox) {
        if (!IS_PRODUCTION_BUILD && isLocalHost) {
            localGuestBox.classList.remove('hidden');
        } else {
            localGuestBox.classList.add('hidden');
        }
    }

    modal.classList.add('active');
}

function closeAuthModal() {
    const modal = document.getElementById('auth-modal');
    if (modal) modal.classList.remove('active');
    clearAuthError();
}

function showAuthError(msg) {
    const banner = document.getElementById('auth-error-banner');
    const text = document.getElementById('auth-error-text');
    if (banner && text) {
        text.textContent = msg;
        banner.classList.remove('hidden');
    }
}

function clearAuthError() {
    const banner = document.getElementById('auth-error-banner');
    if (banner) banner.classList.add('hidden');
}

function toggleAuthMode() {
    clearAuthError();
    const title = document.getElementById('auth-modal-title');
    const subtitle = document.getElementById('auth-modal-subtitle');
    const submitBtn = document.getElementById('auth-submit-btn');
    const toggleBtn = document.getElementById('auth-toggle-mode-btn');

    if (authMode === 'signin') {
        authMode = 'signup';
        if (title) title.textContent = 'REGISTER OPERATOR';
        if (subtitle) subtitle.textContent = 'Create your operator credentials to unlock Vāk.';
        if (submitBtn) submitBtn.textContent = 'CREATE ACCOUNT';
        if (toggleBtn) toggleBtn.innerHTML = 'Already have credentials? <span class="underline text-electric-blue">Sign In</span>';
    } else {
        authMode = 'signin';
        if (title) title.textContent = 'SIGN IN TO VĀK';
        if (subtitle) subtitle.textContent = 'High-agency terminal requires verified operator ID.';
        if (submitBtn) submitBtn.textContent = 'AUTHENTICATE';
        if (toggleBtn) toggleBtn.innerHTML = 'Need an operator account? <span class="underline text-electric-blue">Register</span>';
    }
}

async function signInWithGoogle() {
    clearAuthError();
    if (!firebaseAuth) {
        await initFirebaseAuth();
    }
    if (!firebaseAuth) {
        if (isLocalHost) {
            showAuthError('Firebase SDK not loaded. Use the Local Guest Mode bypass below.');
        } else {
            showAuthError('Firebase Auth unavailable. Please check your network connection.');
        }
        return;
    }
    try {
        const provider = new firebase.auth.GoogleAuthProvider();
        provider.setCustomParameters({ prompt: 'select_account' });
        const result = await firebaseAuth.signInWithPopup(provider);
        localStorage.removeItem('vak_local_guest');
        currentAuthUser = result.user;
        updateAuthUI(currentAuthUser);
        closeAuthModal();
        if (pendingPostAuthAction) {
            const action = pendingPostAuthAction;
            pendingPostAuthAction = null;
            action();
        }
    } catch (err) {
        console.error('Google Sign-In Error:', err);
        let msg = err.message || 'Failed to authenticate with Google.';
        if (err.code === 'auth/configuration-not-found' || (err.message && err.message.includes('configuration-not-found'))) {
            msg = 'Firebase Auth or the Google Provider is not enabled in Firebase Console for project-vak. Please enable Google under Authentication > Sign-in method.';
        } else if (err.code === 'auth/operation-not-allowed') {
            msg = 'Google sign-in is disabled in Firebase Console. Go to Authentication > Sign-in method and enable Google.';
        } else if (err.code === 'auth/popup-closed-by-user') {
            msg = 'Sign-in popup was closed before completing.';
        } else if (err.code === 'auth/unauthorized-domain') {
            msg = 'Domain not authorized in Firebase Console (Settings -> Authorized Domains). Add ' + window.location.hostname;
        }
        showAuthError(msg);
    }
}

async function handleEmailAuth(e) {
    if (e) e.preventDefault();
    clearAuthError();
    const emailInput = document.getElementById('auth-email-input');
    const passwordInput = document.getElementById('auth-password-input');
    const email = emailInput ? emailInput.value.trim() : '';
    const password = passwordInput ? passwordInput.value : '';

    if (!email || !password) {
        showAuthError('Please enter both email and password.');
        return;
    }

    if (!firebaseAuth) {
        await initFirebaseAuth();
    }
    if (!firebaseAuth) {
        if (isLocalHost) {
            showAuthError('Firebase SDK not loaded. Use the Local Guest Mode bypass below.');
        } else {
            showAuthError('Firebase Auth unavailable. Please check your network connection.');
        }
        return;
    }

    try {
        let result;
        if (authMode === 'signup') {
            result = await firebaseAuth.createUserWithEmailAndPassword(email, password);
        } else {
            result = await firebaseAuth.signInWithEmailAndPassword(email, password);
        }
        localStorage.removeItem('vak_local_guest');
        currentAuthUser = result.user;
        updateAuthUI(currentAuthUser);
        closeAuthModal();
        if (pendingPostAuthAction) {
            const action = pendingPostAuthAction;
            pendingPostAuthAction = null;
            action();
        }
    } catch (err) {
        console.error('Email Auth Error:', err);
        let msg = err.message || 'Authentication failed.';
        if (err.code === 'auth/configuration-not-found' || (err.message && err.message.includes('configuration-not-found'))) {
            msg = 'Firebase Auth or the Email/Password Provider is not enabled in Firebase Console for project-vak. Please enable Email/Password under Authentication > Sign-in method.';
        } else if (err.code === 'auth/operation-not-allowed') {
            msg = 'Email/Password sign-in is disabled in Firebase Console. Go to Authentication > Sign-in method and enable Email/Password.';
        } else if (err.code === 'auth/user-not-found' || err.code === 'auth/wrong-password' || err.code === 'auth/invalid-credential') {
            msg = 'Invalid email or password. If you do not have an account, click "Register".';
        } else if (err.code === 'auth/email-already-in-use') {
            msg = 'This email is already registered. Please sign in instead.';
        } else if (err.code === 'auth/weak-password') {
            msg = 'Passphrase must be at least 6 characters.';
        }
        showAuthError(msg);
    }
}

// DEV_ONLY_START
function continueAsLocalGuest() {
    if (IS_PRODUCTION_BUILD || !isLocalHost) {
        showAuthError("Local Guest Mode is disabled in production.");
        return;
    }
    localStorage.setItem('vak_local_guest', 'true');
    const sessionId = localStorage.getItem('vak_session_id') || ('guest_' + Math.random().toString(36).substring(2, 9));
    currentAuthUser = {
        uid: 'guest_local_' + sessionId.substring(0, 8),
        email: 'guest@localhost',
        displayName: 'Local Guest',
        isAnonymous: true
    };
    updateAuthUI(currentAuthUser);
    closeAuthModal();
    if (pendingPostAuthAction) {
        const action = pendingPostAuthAction;
        pendingPostAuthAction = null;
        action();
    }
}
// DEV_ONLY_END

async function signOutUser() {
    localStorage.removeItem('vak_local_guest');
    if (firebaseAuth) {
        try {
            await firebaseAuth.signOut();
        } catch (e) {
            console.warn('Sign out error:', e);
        }
    }
    currentAuthUser = null;
    updateAuthUI(null);
    const chatView = document.getElementById('view-chat');
    if (chatView && chatView.classList.contains('active')) {
        switchView('home');
    }
}

function enterTerminal() {
    if (!requireAuth(() => switchView('chat'))) {
        return;
    }
    switchView('chat');
}

window.openAuthModal = openAuthModal;
window.closeAuthModal = closeAuthModal;
window.toggleAuthMode = toggleAuthMode;
window.signInWithGoogle = signInWithGoogle;
window.handleEmailAuth = handleEmailAuth;
window.continueAsLocalGuest = continueAsLocalGuest;
window.signOutUser = signOutUser;
window.enterTerminal = enterTerminal;
window.requireAuth = requireAuth;
window.isUserAuthenticated = isUserAuthenticated;

// ── State ──
let ws = null;
let mediaRecorder = null;
let audioChunks = [];
let isRecording = false;
let audioContext = null;
let audioQueue = [];
let isPlaying = false;
let activeAudioSource = null;
let currentState = 'idle'; // idle, listening, thinking, speaking
let currentAssistantBubble = null;

function stopAssistantSpeaking() {
    audioQueue = [];
    if (activeAudioSource) {
        try {
            activeAudioSource.stop();
        } catch (e) {
            // Already stopped or not started
        }
        activeAudioSource = null;
    }
    isPlaying = false;
}

// Kanye West Music Player State
let kanyePlaying = false;
const kanyeAudio = document.getElementById('kanye-music');
const kanyePlayBtn = document.getElementById('kanye-play-btn');
const kanyeVisualizer = document.getElementById('kanye-visualizer');

// ── DOM Bindings ──
const orb1 = document.getElementById('orb-pulse-1');
const orb2 = document.getElementById('orb-pulse-2');
const liveMicBtn = document.getElementById('live-mic-btn');
const micIcon = document.getElementById('mic-icon');
const micLabel = document.getElementById('mic-label');
const voiceStateText = document.getElementById('voice-state-text');

const wsDot = document.getElementById('voice-ws-dot');
const wsStatus = document.getElementById('voice-ws-status');
const activeEnginesHud = document.getElementById('active-engines-hud');
const transcriptArea = document.getElementById('voice-transcript-area');
const insightsSnippet = document.getElementById('insights-snippet');
const insightsContent = document.getElementById('insights-content');

const textInput = document.getElementById('voice-text-input');
const textSend = document.getElementById('voice-text-send-btn');

// Metrics elements
const metricStt = document.getElementById('metric-stt');
const metricLlm = document.getElementById('metric-llm');
const metricTts = document.getElementById('metric-tts');



let currentSessionId = localStorage.getItem('vak_session_id') || ('web_' + Math.random().toString(36).substring(2, 15));
localStorage.setItem('vak_session_id', currentSessionId);

let currentActionPlan = null;
let activeTab = 'dialogue'; // 'dialogue' | 'action'

function escapeHtml(str) {
    if (!str) return '';
    return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function escapeQuote(str) {
    if (!str) return '';
    return str.replace(/'/g, "\\'").replace(/"/g, '&quot;');
}

function directToAgentForTask(taskText) {
    switchTab('dialogue');
    const prompt = `Let's work on this task: "${taskText}". What do you need from me to spec this out and execute it?`;
    if (textInput) {
        textInput.value = prompt;
        textInput.focus();
    }
    sendText(prompt);
}
window.directToAgentForTask = directToAgentForTask;
window.escapeHtml = escapeHtml;
window.escapeQuote = escapeQuote;

// ── SPA View Switcher ──
function switchView(viewId) {
    if (viewId === 'chat' && !isUserAuthenticated()) {
        pendingPostAuthAction = () => switchView('chat');
        openAuthModal();
        return;
    }

    // 1. Deactivate all views
    document.querySelectorAll('.view-content').forEach(viewEl => {
        viewEl.classList.remove('active');
    });

    // 2. Activate requested view
    const targetView = document.getElementById(`view-${viewId}`);
    if (targetView) {
        targetView.classList.add('active');
    } else {
        console.warn(`Target view '#view-${viewId}' not found.`);
    }

    // 3. Reset all nav buttons and highlight active
    document.querySelectorAll('header nav button').forEach(navBtn => {
        navBtn.className = 'text-white/60 font-medium font-label-mono-sm text-label-mono-sm uppercase hover:text-white transition-all duration-300 cursor-pointer';
    });
    const targetNav = document.getElementById(`nav-${viewId}`);
    if (targetNav) {
        targetNav.className = 'text-electric-blue font-bold border-b-2 border-electric-blue pb-1 font-label-mono-sm text-label-mono-sm uppercase transition-all duration-300 cursor-pointer';
    }

    // 4. View-specific data triggers
    if (viewId === 'home') {
        fetchAndRenderCommitments();
    } else if (viewId === 'intelligence') {
        loadIntelligenceData();
    } else if (viewId === 'chat') {
        pauseKanyeMusic();
        if (!ws || ws.readyState !== WebSocket.OPEN) {
            connectWS();
        } else {
            fetchSessions();
        }
    }
}

// ── Data Sovereignty (DPDP Act 2023) ──
async function exportUserData() {
    const statusBox = document.getElementById('privacy-action-status');
    const uid = currentAuthUser ? currentAuthUser.uid : (localStorage.getItem('vak_session_id') || 'anonymous');
    try {
        if (statusBox) {
            statusBox.className = 'mt-4 p-3 font-mono text-xs border border-electric-blue/40 text-electric-blue bg-electric-blue/5 block';
            statusBox.textContent = '// EXPORTING USER COMMITMENT ARCHIVES...';
        }
        const resp = await fetch(`${API_URL}/user/export?uid=${encodeURIComponent(uid)}`);
        if (!resp.ok) throw new Error(`Export failed: ${resp.statusText}`);
        const data = await resp.json();
        
        // Trigger browser download of JSON file
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `vak_export_${uid}_${new Date().toISOString().split('T')[0]}.json`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);

        if (statusBox) {
            statusBox.className = 'mt-4 p-3 font-mono text-xs border border-status-green/40 text-status-green bg-status-green/5 block';
            statusBox.textContent = '[SUCCESS] Data export package generated and downloaded.';
        }
    } catch (e) {
        console.error('Export error:', e);
        if (statusBox) {
            statusBox.className = 'mt-4 p-3 font-mono text-xs border border-red-500/40 text-red-400 bg-red-500/5 block';
            statusBox.textContent = `[FAILED] Export failed: ${e.message}`;
        }
    }
}

async function deleteUserData() {
    const confirmed = confirm("Are you sure you want to permanently delete all your Vāk transcripts, commitments, and session data? This cannot be undone.");
    if (!confirmed) return;

    const statusBox = document.getElementById('privacy-action-status');
    const uid = currentAuthUser ? currentAuthUser.uid : (localStorage.getItem('vak_session_id') || 'anonymous');
    try {
        if (statusBox) {
            statusBox.className = 'mt-4 p-3 font-mono text-xs border border-amber-500/40 text-amber-400 bg-amber-500/5 block';
            statusBox.textContent = '// PURGING USER DATA FROM STORAGE...';
        }
        const resp = await fetch(`${API_URL}/user/data?uid=${encodeURIComponent(uid)}`, {
            method: 'DELETE'
        });
        if (!resp.ok) throw new Error(`Deletion failed: ${resp.statusText}`);
        
        // Clear local storage and state
        localStorage.removeItem('vak_session_id');
        localStorage.removeItem('vak_local_guest');
        if (firebaseAuth && firebaseAuth.currentUser) {
            await firebaseAuth.signOut();
        }
        currentAuthUser = null;
        updateAuthUI(null);

        if (statusBox) {
            statusBox.className = 'mt-4 p-3 font-mono text-xs border border-status-green/40 text-status-green bg-status-green/5 block';
            statusBox.textContent = '[SUCCESS] All user records, commitments, and transcripts permanently deleted.';
        }
        setTimeout(() => {
            switchView('home');
        }, 1500);
    } catch (e) {
        console.error('Delete error:', e);
        if (statusBox) {
            statusBox.className = 'mt-4 p-3 font-mono text-xs border border-red-500/40 text-red-400 bg-red-500/5 block';
            statusBox.textContent = `[FAILED] Deletion failed: ${e.message}`;
        }
    }
}
window.exportUserData = exportUserData;
window.deleteUserData = deleteUserData;

// ── Kanye West Instrumental Pill ──
kanyeAudio.volume = 0.15; // Set backing track low to avoid overpowering voice agent

function toggleKanyeMusic() {
    if (kanyePlaying) {
        pauseKanyeMusic();
    } else {
        playKanyeMusic();
    }
}

function playKanyeMusic() {
    // Prevent background music playing on Chat terminal view
    const activeView = document.querySelector('.view-content.active');
    if (activeView && activeView.id === 'view-chat') {
        return;
    }

    kanyeAudio.play().then(() => {
        kanyePlaying = true;
        const playSvg = document.getElementById('svg-play');
        const pauseSvg = document.getElementById('svg-pause');
        if (playSvg) playSvg.classList.add('hidden');
        if (pauseSvg) pauseSvg.classList.remove('hidden');
        animateVisualizer(true);
    }).catch(err => {
        console.warn('Playback blocked or failed:', err);
    });
}

function pauseKanyeMusic() {
    kanyeAudio.pause();
    kanyePlaying = false;
    const playSvg = document.getElementById('svg-play');
    const pauseSvg = document.getElementById('svg-pause');
    if (playSvg) playSvg.classList.remove('hidden');
    if (pauseSvg) pauseSvg.classList.add('hidden');
    animateVisualizer(false);
}

function animateVisualizer(active) {
    const bars = kanyeVisualizer.querySelectorAll('div');
    bars.forEach((bar, index) => {
        if (active) {
            bar.classList.add('visualizer-bar-active');
            bar.style.animationDelay = `${index * 0.1}s`;
        } else {
            bar.classList.remove('visualizer-bar-active');
        }
    });
}

kanyePlayBtn.addEventListener('click', toggleKanyeMusic);

// ── HUD Dynamic Clock ──
function updateClock() {
    const now = new Date();
    // Time format: "02:15 PM"
    const timeStr = now.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: true });
    // Date format: "THURSDAY, 6/11/2026"
    const weekday = now.toLocaleDateString('en-US', { weekday: 'long' }).toUpperCase();
    const dateStr = `${weekday}, ${now.getMonth() + 1}/${now.getDate()}/${now.getFullYear()}`;

    const hudTime = document.getElementById('current-time-hud');
    const footerTime = document.getElementById('footer-time');
    const footerDate = document.getElementById('footer-date');

    if (hudTime) hudTime.textContent = timeStr;
    if (footerTime) footerTime.textContent = timeStr;
    if (footerDate) footerDate.textContent = dateStr;
}
setInterval(updateClock, 1000);
updateClock();

async function connectWS() {
    // Retrieve or generate a persistent session ID
    let sessionId = localStorage.getItem('vak_session_id');
    if (!sessionId) {
        sessionId = 'web_' + Math.random().toString(36).substring(2, 15);
        localStorage.setItem('vak_session_id', sessionId);
    }
    currentSessionId = sessionId;

    const uidParam = currentAuthUser ? encodeURIComponent(currentAuthUser.uid) : 'anonymous';
    const token = await getAuthToken();
    if (!token && !isLocalHost) {
        // The server only accepts signed-in sockets; try again once auth settles
        setTimeout(connectWS, 3000);
        return;
    }
    const tokenParam = token ? `&token=${encodeURIComponent(token)}` : '';
    ws = new WebSocket(`${WS_URL}/ws/voice?session_id=${sessionId}&uid=${uidParam}${tokenParam}`);

    ws.onopen = () => {
        if (wsDot) wsDot.className = 'w-2.5 h-2.5 rounded-full bg-status-green pulse-ring relative';
        if (wsStatus) wsStatus.textContent = `connected (session: ${sessionId.substring(0, 8)})`;
        setState('idle');
        fetchHealth();
        fetchSessions();

        if (pendingSendText) {
            const queued = pendingSendText;
            pendingSendText = null;
            setState('thinking');
            ws.send(JSON.stringify({
                type: 'text',
                text: queued
            }));
        }
    };

    ws.onmessage = (event) => {
        const msg = JSON.parse(event.data);

        if (msg.type === 'session_init') {
            loadVault();
            // Load user insights
            renderInsights(msg.insights);
            if (msg.action_plan) {
                saveDeliverable(msg.action_plan);
                renderActionPlan(msg.action_plan);
            }

            // Clean up and load transcripts
            transcriptArea.innerHTML = '';
            if (msg.history && msg.history.length > 0) {
                msg.history.forEach(item => {
                    if (item.role !== 'system') {
                        addTranscriptBubble(item.role, item.content);
                    }
                });
                const viewReportBtn = document.getElementById('view-report-btn');
                if (viewReportBtn) viewReportBtn.classList.remove('hidden');
            } else {
                transcriptArea.innerHTML = '<div class="text-white/40 font-label-mono-xs uppercase tracking-widest text-center mt-8 select-none">// START SESSION TO ENGAGE DIALOGUE</div>';
                const viewReportBtn = document.getElementById('view-report-btn');
                if (viewReportBtn) viewReportBtn.classList.add('hidden');
            }
        }
        else if (msg.type === 'transcript') {
            // Append incoming transcripts in real-time
            if (msg.role === 'user') {
                // Deduplicate if already added locally
                const existingBubbles = transcriptArea.querySelectorAll('.bg-electric-blue\\/10');
                let found = false;
                existingBubbles.forEach(b => {
                    if (b.textContent.trim() === msg.text.trim()) found = true;
                });
                if (!found) {
                    currentAssistantBubble = null;
                    addTranscriptBubble('user', msg.text);
                }
            } else if (msg.role === 'assistant') {
                appendAssistantSentence(msg.text);
            }
        }
        else if (msg.type === 'insights') {
            // Background update received from insights analyzer
            renderInsights(msg.data);
            flashInsightsSnippet();
        }
        else if (msg.type === 'audio') {
            // Decode base64 audio and queue for playback
            const audioBytes = base64ToArrayBuffer(msg.data);
            audioQueue.push(audioBytes);
            if (!isPlaying) {
                setState('speaking');
                playNextChunk();
            }
        }
        else if (msg.type === 'metrics') {
            // Update HUD Timings
            if (metricStt) metricStt.textContent = msg.stt_ms > 0 ? `${msg.stt_ms.toFixed(0)} ms` : '0 ms';
            if (metricLlm) metricLlm.textContent = `${msg.llm_ms.toFixed(0)} ms`;
            if (metricTts) metricTts.textContent = `${msg.tts_ms.toFixed(0)} ms`;
        }
        else if (msg.type === 'action_plan') {
            saveDeliverable(msg.data);
            renderActionPlan(msg.data);
            if (typeof loadCommitments === 'function') loadCommitments();
        }
        else if (msg.type === 'done') {
            // Stream complete
            if (!isPlaying && audioQueue.length === 0) {
                setState('idle');
                currentAssistantBubble = null;
            }
            const viewReportBtn = document.getElementById('view-report-btn');
            if (viewReportBtn) viewReportBtn.classList.remove('hidden');
            fetchSessions(); // Dynamic refresh after exchange is complete and saved
            if (typeof loadCommitments === 'function') loadCommitments();
        }
    };

    ws.onclose = () => {
        if (wsDot) wsDot.className = 'w-2.5 h-2.5 rounded-full bg-red-500 pulse-ring relative';
        if (wsStatus) wsStatus.textContent = 'disconnected';
        setState('idle');
        // Auto-reconnect after 2s
        setTimeout(connectWS, 2000);
    };

    ws.onerror = (err) => {
        console.error('WebSocket error:', err);
    };
}

// ── Audio Playback ──
async function playNextChunk() {
    if (audioQueue.length === 0) {
        isPlaying = false;
        setState('idle');
        return;
    }

    isPlaying = true;

    if (!audioContext) {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (audioContext.state === 'suspended') {
        try {
            await audioContext.resume();
        } catch (e) {
            console.warn('AudioContext resume failed:', e);
        }
    }

    const chunk = audioQueue.shift();

    try {
        const audioBuffer = await audioContext.decodeAudioData(chunk.slice(0));
        const source = audioContext.createBufferSource();
        activeAudioSource = source;
        source.buffer = audioBuffer;
        source.connect(audioContext.destination);
        source.onended = () => {
            if (activeAudioSource === source) {
                activeAudioSource = null;
            }
            playNextChunk();
        };
        source.start();
    } catch (e) {
        console.error('Audio decode error:', e);
        playNextChunk(); // Skip bad chunk
    }
}

// ── Mic Recording (Push-to-Talk & Tap-to-Talk) ──
let micStream = null;

async function startRecording() {
    if (!requireAuth(() => startRecording())) {
        return;
    }

    // Automatically suspend background Kanye music on voice interaction
    pauseKanyeMusic();
    stopAssistantSpeaking();

    if (!audioContext) {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (audioContext.state === 'suspended') {
        try {
            await audioContext.resume();
        } catch (e) {
            console.warn('AudioContext resume failed:', e);
        }
    }

    try {
        // 1. Request microphone with resilient constraint fallback
        let stream = null;
        try {
            stream = await navigator.mediaDevices.getUserMedia({
                audio: {
                    echoCancellation: true,
                    noiseSuppression: true,
                    autoGainControl: true,
                }
            });
        } catch (err) {
            console.warn('Standard getUserMedia constraints failed, trying basic audio: true', err);
            stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        }
        micStream = stream;

        // 2. Cross-browser MIME type selection (Safari uses audio/mp4, Chrome uses audio/webm)
        let selectedMime = '';
        const preferredTypes = [
            'audio/webm;codecs=opus',
            'audio/webm',
            'audio/mp4',
            'audio/aac',
            'audio/ogg'
        ];

        if (typeof MediaRecorder !== 'undefined' && typeof MediaRecorder.isTypeSupported === 'function') {
            for (const t of preferredTypes) {
                if (MediaRecorder.isTypeSupported(t)) {
                    selectedMime = t;
                    break;
                }
            }
        }

        const recorderOptions = selectedMime ? { mimeType: selectedMime } : {};
        mediaRecorder = new MediaRecorder(stream, recorderOptions);
        const actualMime = mediaRecorder.mimeType || selectedMime || 'audio/webm';

        audioChunks = [];

        mediaRecorder.ondataavailable = (e) => {
            if (e.data && e.data.size > 0) audioChunks.push(e.data);
        };

        mediaRecorder.onstop = async () => {
            const blob = new Blob(audioChunks, { type: actualMime });

            try {
                // Convert recorded audio to 16kHz WAV mono
                const wavBlob = await convertToWav(blob);
                const arrayBuffer = await wavBlob.arrayBuffer();
                const base64 = arrayBufferToBase64(arrayBuffer);

                // Send to backend
                if (ws && ws.readyState === WebSocket.OPEN) {
                    setState('thinking');
                    ws.send(JSON.stringify({
                        type: 'audio',
                        data: base64
                    }));
                } else {
                    setState('idle');
                }
            } catch (e) {
                console.error('Failed to process/send audio:', e);
                setState('idle');
            } finally {
                // Stop all tracks
                if (micStream) {
                    micStream.getTracks().forEach(t => t.stop());
                    micStream = null;
                }
            }
        };

        mediaRecorder.start(250);
        isRecording = true;
        setState('listening');
    } catch (e) {
        console.error('Mic error:', e);
        if (e.name === 'NotAllowedError' || e.name === 'PermissionDeniedError') {
            voiceStateText.textContent = 'MIC PERMISSION DENIED (CHECK BROWSER PRIVACY)';
        } else if (e.name === 'NotFoundError' || e.name === 'DevicesNotFoundError') {
            voiceStateText.textContent = 'NO MICROPHONE HARDWARE DETECTED';
        } else if (e.name === 'NotSupportedError') {
            voiceStateText.textContent = 'AUDIO RECORDING NOT SUPPORTED IN THIS BROWSER';
        } else if (e.name === 'OverconstrainedError') {
            voiceStateText.textContent = 'MIC HARDWARE CONSTRAINT ERROR';
        } else {
            voiceStateText.textContent = `MIC ERROR: ${e.name || e.message || 'FAILED'}`;
        }
        voiceStateText.className = 'font-label-mono-sm text-label-mono-sm uppercase text-red-500 tracking-widest select-none';
    }
}

function stopRecording() {
    if (mediaRecorder && isRecording) {
        try {
            mediaRecorder.stop();
        } catch (e) {
            console.error('Error stopping recorder:', e);
        }
        isRecording = false;
    }
}

// ── WAV Conversion ──
async function convertToWav(blob) {
    if (!audioContext) audioContext = new (window.AudioContext || window.webkitAudioContext)();
    if (audioContext.state === 'suspended') {
        await audioContext.resume();
    }

    const arrayBuffer = await blob.arrayBuffer();
    
    // Cross-browser decode supporting Promise and callback forms
    const audioBuffer = await new Promise((resolve, reject) => {
        audioContext.decodeAudioData(arrayBuffer.slice(0), resolve, reject);
    });

    // Resample to 16kHz mono
    const targetLength = Math.max(1, Math.round(audioBuffer.duration * 16000));
    const offlineCtx = new (window.OfflineAudioContext || window.webkitOfflineAudioContext)(1, targetLength, 16000);
    const source = offlineCtx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(offlineCtx.destination);
    source.start(0);

    const rendered = await offlineCtx.startRendering();
    const samples = rendered.getChannelData(0);

    // Encode WAV
    return encodeWav(samples, 16000);
}

function encodeWav(samples, sampleRate) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);

    // WAV header
    writeString(view, 0, 'RIFF');
    view.setUint32(4, 36 + samples.length * 2, true);
    writeString(view, 8, 'WAVE');
    writeString(view, 12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // Mono
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeString(view, 36, 'data');
    view.setUint32(40, samples.length * 2, true);

    // PCM data
    for (let i = 0; i < samples.length; i++) {
        const s = Math.max(-1, Math.min(1, samples[i]));
        view.setInt16(44 + i * 2, s * 0x7fff, true);
    }

    return new Blob([buffer], { type: 'audio/wav' });
}

function writeString(view, offset, string) {
    for (let i = 0; i < string.length; i++) {
        view.setUint8(offset + i, string.charCodeAt(i));
    }
}

// ── Text messaging ──
let pendingSendText = null;

function sendText(text) {
    const cleanText = text ? text.trim() : '';
    if (!cleanText) return;

    if (!requireAuth(() => sendText(cleanText))) {
        return;
    }

    pauseKanyeMusic();
    stopAssistantSpeaking();

    // Ensure user immediately sees dialogue tab and their prompt
    switchTab('dialogue');

    if (!audioContext) {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (audioContext.state === 'suspended') {
        try {
            audioContext.resume();
        } catch (e) {
            console.warn('AudioContext resume failed:', e);
        }
    }

    // Immediately display user message in the dialogue transcript
    addTranscriptBubble('user', cleanText);
    textInput.value = '';

    // If WebSocket is not open, connect and queue message
    if (!ws || ws.readyState !== WebSocket.OPEN) {
        console.warn('WebSocket not open (state: ' + (ws ? ws.readyState : 'null') + '). Queueing text and connecting...');
        pendingSendText = cleanText;
        if (!ws || ws.readyState === WebSocket.CLOSED) {
            connectWS();
        }
        setState('thinking');
        return;
    }

    currentAssistantBubble = null; // reset active response block
    setState('thinking');

    ws.send(JSON.stringify({
        type: 'text',
        text: cleanText
    }));
}

// ── UI Rendering Helpers ──
function setState(state) {
    currentState = state;

    // Reset styles
    orb1.className = 'absolute inset-0 rounded-full border scale-100 opacity-60 transition-all duration-700';
    orb2.className = 'absolute inset-0 rounded-full border scale-100 opacity-40 transition-all duration-700 pulse-ring';
    liveMicBtn.className = 'w-32 h-32 rounded-full bg-black border border-white/10 flex flex-col items-center justify-center relative z-20 group hover:border-electric-blue hover:shadow-[0_0_20px_rgba(46,91,255,0.25)] transition-all duration-300 active:scale-95 cursor-pointer';
    micIcon.className = 'material-symbols-outlined text-[36px] text-white transition-all group-hover:text-electric-blue';

    if (state === 'idle') {
        orb1.classList.add('border-electric-blue/30');
        orb2.classList.add('border-electric-blue/15');
        micIcon.textContent = 'mic';
        micLabel.textContent = 'TAP TO SPEAK';
        voiceStateText.textContent = 'SYS_READY // READY TO SHIFT';
        voiceStateText.className = 'font-label-mono-sm text-label-mono-sm uppercase text-white/90 tracking-widest select-none';
    }
    else if (state === 'listening') {
        orb1.classList.add('border-red-500/50', 'scale-110');
        orb2.classList.add('border-red-500/30');
        liveMicBtn.classList.add('border-red-500', 'shadow-[0_0_25px_rgba(239,68,68,0.4)]');
        micIcon.textContent = 'graphic_eq';
        micIcon.classList.add('text-red-500');
        micLabel.textContent = 'RECORDING';
        voiceStateText.textContent = 'LISTENING // STREAMING SPEECH';
        voiceStateText.className = 'font-label-mono-sm text-label-mono-sm uppercase text-red-500 tracking-widest select-none animate-pulse';
    }
    else if (state === 'thinking') {
        orb1.classList.add('border-electric-blue', 'animate-rotate');
        orb2.classList.add('border-transparent');
        liveMicBtn.classList.add('border-electric-blue/40');
        micIcon.textContent = 'hourglass_empty';
        micIcon.classList.add('text-electric-blue');
        micLabel.textContent = 'THINKING';
        voiceStateText.textContent = 'THINKING // INGESTING INPUT';
        voiceStateText.className = 'font-label-mono-sm text-label-mono-sm uppercase text-electric-blue tracking-widest select-none';
    }
    else if (state === 'speaking') {
        orb1.classList.add('border-status-green/50', 'scale-105');
        orb2.classList.add('border-status-green/30');
        liveMicBtn.classList.add('border-status-green', 'shadow-[0_0_25px_rgba(0,255,65,0.3)]');
        micIcon.textContent = 'volume_up';
        micIcon.classList.add('text-status-green');
        micLabel.textContent = 'SPEAKING';
        voiceStateText.textContent = 'SPEAKING // VĀK REFLECTING';
        voiceStateText.className = 'font-label-mono-sm text-label-mono-sm uppercase text-status-green tracking-widest select-none';
    }
}

function addTranscriptBubble(role, text) {
    // Remove empty placeholder message if present
    if (transcriptArea.querySelector('.select-none')) {
        transcriptArea.innerHTML = '';
    }

    const bubble = document.createElement('div');
    if (role === 'user') {
        bubble.className = 'flex flex-col items-end gap-1 w-full animate-pulse';
        bubble.innerHTML = `
            <span class="font-label-mono-xs text-[9px] text-electric-blue uppercase">// USER</span>
            <div class="bg-electric-blue/10 border border-electric-blue/20 px-4 py-2.5 text-white max-w-[85%] text-right font-body-md text-sm leading-relaxed">
                ${text}
            </div>
        `;
        // Remove pulse after layout settles
        setTimeout(() => bubble.classList.remove('animate-pulse'), 800);
    } else {
        bubble.className = 'flex flex-col items-start gap-1 w-full';
        bubble.innerHTML = `
            <span class="font-label-mono-xs text-[9px] text-status-green uppercase">// VĀK</span>
            <div class="bg-white/5 border border-white/10 px-4 py-2.5 text-white max-w-[85%] font-body-md text-sm leading-relaxed assistant-bubble-text">
                ${text}
            </div>
        `;
    }

    transcriptArea.appendChild(bubble);
    transcriptArea.scrollTop = transcriptArea.scrollHeight;
}

function appendAssistantSentence(text) {
    if (transcriptArea.querySelector('.select-none')) {
        transcriptArea.innerHTML = '';
    }

    if (!currentAssistantBubble) {
        // Create new assistant response container
        const bubble = document.createElement('div');
        bubble.className = 'flex flex-col items-start gap-1 w-full';
        bubble.innerHTML = `
            <span class="font-label-mono-xs text-[9px] text-status-green uppercase">// VĀK</span>
            <div class="bg-white/5 border border-white/10 px-4 py-2.5 text-white max-w-[85%] font-body-md text-sm leading-relaxed assistant-bubble-text">
                ${text}
            </div>
        `;
        transcriptArea.appendChild(bubble);
        currentAssistantBubble = bubble.querySelector('.assistant-bubble-text');
    } else {
        // Append sentence to active bubble
        currentAssistantBubble.textContent += ' ' + text;
    }

    transcriptArea.scrollTop = transcriptArea.scrollHeight;
}

function renderInsights(insights) {
    if (!insights || Object.keys(insights).length === 0) {
        insightsContent.innerHTML = 'Calibrating remote user posture. Say something to start.';
        insightsSnippet.classList.add('hidden');
        return;
    }

    let html = '';
    if (insights.recurring_avoidances && insights.recurring_avoidances.length > 0) {
        html += `<div><span class="text-electric-blue font-semibold">AVOIDANCES:</span> ${insights.recurring_avoidances.join(', ')}</div>`;
    }
    if (insights.emotional_triggers && insights.emotional_triggers.length > 0) {
        html += `<div><span class="text-electric-blue font-semibold">TRIGGERS:</span> ${insights.emotional_triggers.join(', ')}</div>`;
    }
    if (insights.philosophy_alignment) {
        html += `<div class="mt-1"><span class="text-electric-blue font-semibold">POSTURE:</span> ${insights.philosophy_alignment}</div>`;
    }
    if (insights.key_people && Object.keys(insights.key_people).length > 0) {
        const peopleStr = Object.entries(insights.key_people).map(([name, desc]) => `${name} (${desc})`).join(', ');
        html += `<div class="mt-1"><span class="text-electric-blue font-semibold">RELATIONSHIPS:</span> ${peopleStr}</div>`;
    }

    insightsContent.innerHTML = html || 'Profile calibrated.';
    insightsSnippet.classList.remove('hidden');
}

function flashInsightsSnippet() {
    insightsSnippet.classList.add('border-electric-blue', 'shadow-[0_0_15px_rgba(46,91,255,0.2)]');
    setTimeout(() => {
        insightsSnippet.classList.remove('border-electric-blue', 'shadow-[0_0_15px_rgba(46,91,255,0.2)]');
    }, 1500);
}

// ── Pure Dialogue Stream (No Dev Tasks / Action Deck) ──
function switchTab(tab) {
    // Pure dialogue stream - no dev tabs
}
window.switchTab = switchTab;
function loadVault() {}
function renderVault() {}
window.loadVault = loadVault;
window.renderVault = renderVault;

async function fetchHealth() {
    try {
        const res = await fetch(`${API_URL}/health`);
        const data = await res.json();
        const engines = data.engines || {};
        if (activeEnginesHud) {
            activeEnginesHud.textContent = `${engines.stt || '?'} → ${engines.llm || '?'} → ${engines.tts || '?'}`;
        }
    } catch (e) {
        if (activeEnginesHud) {
            activeEnginesHud.textContent = 'BACKEND UNREACHABLE';
        }
    }
}

// ── Base64 / ArrayBuffer Utilities ──
function base64ToArrayBuffer(base64) {
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
    }
    return bytes.buffer;
}

function arrayBufferToBase64(buffer) {
    let binary = '';
    const bytes = new Uint8Array(buffer);
    for (let i = 0; i < bytes.byteLength; i++) {
        binary += String.fromCharCode(bytes[i]);
    }
    return btoa(binary);
}

// ── Interaction Listeners (Tap-To-Talk + Push-To-Talk) ──
let pressStartTime = 0;
let isHoldingPress = false;
let holdTimer = null;

function handleMicDown(e) {
    if (e && e.type === 'touchstart') e.preventDefault();
    if (currentState === 'speaking' || currentState === 'thinking') {
        stopAssistantSpeaking();
        return;
    }

    if (isRecording) {
        // If already recording, clicking immediately stops and sends
        stopRecording();
        return;
    }

    pressStartTime = Date.now();
    isHoldingPress = false;
    clearTimeout(holdTimer);

    // If held for > 350ms, switch to push-to-talk mode
    holdTimer = setTimeout(() => {
        isHoldingPress = true;
    }, 350);

    startRecording();
}

function handleMicUp(e) {
    if (e && e.type === 'touchend') e.preventDefault();
    clearTimeout(holdTimer);

    if (isHoldingPress && isRecording) {
        // Was held down: release stops recording
        stopRecording();
        isHoldingPress = false;
    }
    // If was a quick tap (< 350ms), keep recording until next tap!
}

liveMicBtn.addEventListener('mousedown', handleMicDown);
liveMicBtn.addEventListener('mouseup', handleMicUp);
liveMicBtn.addEventListener('touchstart', handleMicDown, { passive: false });
liveMicBtn.addEventListener('touchend', handleMicUp, { passive: false });

textInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') sendText(textInput.value);
});

textSend.addEventListener('click', () => sendText(textInput.value));

// Expose views globally
window.switchView = switchView;
window.connectWS = connectWS;
window.switchSession = switchSession;

// ── Sidebar Collapsible Interaction ──
const sidebarToggleBtn = document.getElementById('sidebar-toggle-btn');
const chatSidebar = document.getElementById('chat-sidebar');
const sidebarToggleIcon = document.getElementById('sidebar-toggle-icon');
const sidebarToggleText = document.getElementById('sidebar-toggle-text');

if (sidebarToggleBtn && chatSidebar) {
    sidebarToggleBtn.addEventListener('click', () => {
        chatSidebar.classList.toggle('collapsed');
        if (chatSidebar.classList.contains('collapsed')) {
            chatSidebar.style.width = '0px';
            chatSidebar.style.padding = '0px';
            chatSidebar.style.margin = '0px';
            chatSidebar.style.border = 'none';
            if (sidebarToggleIcon) sidebarToggleIcon.textContent = 'menu';
            if (sidebarToggleText) sidebarToggleText.textContent = 'SHOW SHIFTS';
        } else {
            chatSidebar.style.width = '';
            chatSidebar.style.padding = '';
            chatSidebar.style.margin = '';
            chatSidebar.style.border = '';
            if (sidebarToggleIcon) sidebarToggleIcon.textContent = 'menu_open';
            if (sidebarToggleText) sidebarToggleText.textContent = 'HIDE SHIFTS';
        }
    });
}

// ── New Shift Trigger ──
const newShiftBtn = document.getElementById('new-shift-btn');
if (newShiftBtn) {
    newShiftBtn.addEventListener('click', () => {
        const newSessionId = 'web_' + Math.random().toString(36).substring(2, 15);
        switchSession(newSessionId);
    });
}

// ── Session Switcher Logic ──
function switchSession(sessionId) {
    localStorage.setItem('vak_session_id', sessionId);
    if (ws) {
        ws.onclose = null;
        ws.close();
    }
    connectWS();
    fetchSessions();
}

// ── Fetch Past Sessions ──
async function fetchSessions() {
    try {
        const uidParam = currentAuthUser ? `?uid=${encodeURIComponent(currentAuthUser.uid)}` : '';
        const res = await fetch(`${API_URL}/sessions${uidParam}`);
        const data = await res.json();
        renderSessionList(data.sessions || []);
    } catch (e) {
        console.error('Failed to fetch sessions:', e);
    }
}

// ── Render Sidebar Items ──
function renderSessionList(sessions) {
    const sessionList = document.getElementById('session-list');
    if (!sessionList) return;

    if (!sessions || sessions.length === 0) {
        sessionList.innerHTML = '<div class="text-white/30 font-label-mono-xs text-[10px] uppercase text-center mt-8 select-none">// NO PAST SHIFTS</div>';
        return;
    }

    const activeSessionId = localStorage.getItem('vak_session_id');

    sessionList.innerHTML = sessions.map(s => {
        const isActive = s.session_id === activeSessionId;
        const date = new Date(s.last_modified);
        const formattedDate = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ', ' +
            date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: true });

        const activeClass = isActive
            ? 'border-electric-blue bg-electric-blue/10 text-white shadow-[0_0_10px_rgba(46,91,255,0.15)]'
            : 'border-white/10 hover:border-white/30 text-white/70 hover:text-white bg-black/40';

        const displayName = s.title || `SHIFT_${s.session_id.substring(0, 6).toUpperCase()}`;

        return `
            <div class="border p-3 cursor-pointer transition-all duration-200 exact-card flex flex-col gap-1.5 ${activeClass}" onclick="switchSession('${s.session_id}')">
                <div class="flex justify-between items-center">
                    <span class="font-label-mono-xs text-[10px] tracking-wider font-semibold truncate max-w-[120px]">${displayName}</span>
                    <span class="font-label-mono-xs text-[8px] text-white/40">${formattedDate}</span>
                </div>
            </div>
        `;
    }).join('');
}

// ── Whoop Cognitive Report Modal Logic ──
const viewReportBtn = document.getElementById('view-report-btn');
const whoopModal = document.getElementById('whoop-modal');
const closeReportBtn = document.getElementById('close-report-btn');

if (viewReportBtn && whoopModal) {
    viewReportBtn.addEventListener('click', async () => {
        whoopModal.classList.add('active');
        await loadAndRenderReport();
    });
}

if (closeReportBtn && whoopModal) {
    closeReportBtn.addEventListener('click', () => {
        whoopModal.classList.remove('active');
    });
}

async function loadAndRenderReport() {
    const sessionId = localStorage.getItem('vak_session_id');
    if (!sessionId) return;

    // Set timestamp
    const tsEl = document.getElementById('whoop-timestamp');
    if (tsEl) tsEl.textContent = new Date().toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit' });

    // Set loading placeholders
    const textIds = [
        'whoop-entropy-title', 'whoop-entropy-subtitle',
        'whoop-granularity-title', 'whoop-granularity-subtitle',
        'whoop-coherence-title', 'whoop-coherence-subtitle',
        'whoop-avoidance-title', 'whoop-avoidance-subtitle',
        'whoop-momentum-core-title', 'whoop-momentum-core-subtitle',
        'rhythm-peak', 'rhythm-consistency', 'rhythm-distraction',
        'weather-mood', 'weather-drift', 'weather-resilience', 'weather-vocab',
        'momentum-ratio', 'momentum-loops', 'momentum-breakthrough',
        'identity-conflict', 'identity-narrative'
    ];
    textIds.forEach(id => {
        const el = document.getElementById(id);
        if (el) {
            if (id.endsWith('-subtitle')) {
                el.textContent = 'Analyzing dialogue...';
            } else if (id.endsWith('-title')) {
                el.textContent = 'CALIBRATING';
            } else {
                el.textContent = '···';
            }
        }
    });

    const gapTalks = document.getElementById('identity-gap-talks');
    const gapDoes = document.getElementById('identity-gap-does');
    if (gapTalks) gapTalks.textContent = '···';
    if (gapDoes) gapDoes.textContent = '···';

    const reportInsights = document.getElementById('whoop-insights');
    if (reportInsights) {
        reportInsights.innerHTML = '<div class="whoop-insight-card"><p class="font-body-md text-sm text-white/50 animate-pulse">Retrieving commitment ledger and say-do baseline...</p></div>';
    }

    // Reset progress bars
    ['bar-saydo', 'bar-confirmed', 'bar-minwin', 'bar-capacity', 'bar-guard', 'bar-momentum'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.style.width = '0%';
    });

    try {
        const uidParam = currentAuthUser ? `?uid=${encodeURIComponent(currentAuthUser.uid)}` : '';
        const res = await fetch(`${API_URL}/sessions/${sessionId}/report${uidParam}`);
        if (!res.ok) {
            let detail = 'No commitments or dialogue history available for this session.';
            try {
                const errData = await res.json();
                detail = errData.detail || detail;
            } catch (err) {}
            throw new Error(detail);
        }
        const report = await res.json();

        // 1. Say-Do Rate
        const sayDoRateText = report.say_do_rate || 'Calibrating (0 / 0)';
        const elSayDoTitle = document.getElementById('whoop-saydo-title');
        if (elSayDoTitle) elSayDoTitle.textContent = sayDoRateText;
        const elSayDoSub = document.getElementById('whoop-saydo-subtitle');
        if (elSayDoSub) elSayDoSub.textContent = 'Done ÷ confirmed tasks';
        const elSayDoBar = document.getElementById('bar-saydo');
        if (elSayDoBar) {
            let pct = 0;
            const pctMatch = sayDoRateText.match(/(\d+)%/);
            if (pctMatch) {
                pct = parseInt(pctMatch[1]);
            }
            elSayDoBar.style.width = `${pct}%`;
        }

        // 2. Confirmed Commitments
        const summary = report.commitments_summary || {};
        const confirmedCount = summary.confirmed !== undefined ? summary.confirmed : 0;
        const doneCount = summary.completed !== undefined ? summary.completed : 0;
        const elConfirmedTitle = document.getElementById('whoop-confirmed-title');
        if (elConfirmedTitle) elConfirmedTitle.textContent = `${doneCount} / ${confirmedCount}`;
        const elConfirmedBar = document.getElementById('bar-confirmed');
        if (elConfirmedBar) {
            const confirmedPct = confirmedCount > 0 ? Math.round((doneCount / confirmedCount) * 100) : 0;
            elConfirmedBar.style.width = `${confirmedPct}%`;
        }

        // 3. Minimum Win
        const minWin = report.minimum_win || 'None specified';
        const elMinWinTitle = document.getElementById('whoop-minwin-title');
        if (elMinWinTitle) {
            elMinWinTitle.textContent = minWin.length > 22 ? minWin.substring(0, 20) + '...' : minWin;
            elMinWinTitle.title = minWin;
        }
        const elMinWinBar = document.getElementById('bar-minwin');
        if (elMinWinBar) elMinWinBar.style.width = minWin !== 'None specified' ? '100%' : '0%';

        // 4. Planned Capacity
        const cap = report.capacity_status || {};
        const estMin = cap.estimated_minutes || 0;
        const capLimit = cap.capacity_limit_minutes || 180;
        const elCapTitle = document.getElementById('whoop-capacity-title');
        if (elCapTitle) elCapTitle.textContent = `${estMin}m / ${capLimit}m`;
        const elCapBar = document.getElementById('bar-capacity');
        if (elCapBar) {
            const capPct = capLimit > 0 ? Math.min(100, Math.round((estMin / capLimit) * 100)) : 0;
            elCapBar.style.width = `${capPct}%`;
        }

        // 5. Routine Protection
        const elGuardTitle = document.getElementById('whoop-guard-title');
        if (elGuardTitle) elGuardTitle.textContent = 'ACTIVE';
        const elGuardBar = document.getElementById('bar-guard');
        if (elGuardBar) elGuardBar.style.width = '100%';

        // Deep Analysis Grid Elements
        const patterns = report.execution_patterns || {};
        const elRhythmPeak = document.getElementById('rhythm-peak');
        if (elRhythmPeak) elRhythmPeak.textContent = patterns.peak_window || '-- (Calibrating)';
        const elRhythmMult = document.getElementById('rhythm-multiplier');
        if (elRhythmMult) elRhythmMult.textContent = patterns.planning_multiplier || '1.5x (baseline default)';
        const elRhythmBlocker = document.getElementById('rhythm-blocker');
        if (elRhythmBlocker) {
            const blockers = report.blockers_identified || [];
            elRhythmBlocker.textContent = blockers.length > 0 ? blockers.join(', ') : (patterns.top_blocker || 'None detected yet');
        }

        // Say-Do Velocity
        const elSayDoBase = document.getElementById('saydo-baseline');
        if (elSayDoBase) elSayDoBase.textContent = sayDoRateText;
        const elSayDoMiss = document.getElementById('saydo-miss-count');
        if (elSayDoMiss) elSayDoMiss.textContent = `${summary.missed || 0} misses`;

        // Momentum / Conversion
        const elMomRatio = document.getElementById('momentum-ratio');
        if (elMomRatio) elMomRatio.textContent = confirmedCount > 0 ? `${doneCount} of ${confirmedCount} confirmed tasks` : '-- (Awaiting session)';
        const elMomBar = document.getElementById('bar-momentum');
        if (elMomBar) {
            const ratioPct = confirmedCount > 0 ? Math.round((doneCount / confirmedCount) * 100) : 0;
            elMomBar.style.width = `${ratioPct}%`;
        }

        const elMomWin = document.getElementById('momentum-win');
        if (elMomWin) elMomWin.textContent = minWin !== 'None specified' ? minWin : 'None active';

        // Identity / Receipts
        const elGapTalks = document.getElementById('identity-gap-talks');
        if (elGapTalks) elGapTalks.textContent = minWin !== 'None specified' ? minWin : '--';
        const elGapDoes = document.getElementById('identity-gap-does');
        if (elGapDoes) elGapDoes.textContent = doneCount > 0 ? 'Kept' : 'In Flight';

        // Actionable Insights
        const insights = report.actionable_insights || [];
        if (reportInsights) {
            if (insights.length > 0) {
                reportInsights.innerHTML = insights.map((ins, i) =>
                    `<div class="whoop-insight-card" style="animation: fade-slide-up 0.4s ${0.3 + i * 0.1}s cubic-bezier(0.16, 1, 0.3, 1) forwards; opacity: 0;">
                        <div class="flex items-start gap-3">
                            <span class="font-label-mono-xs text-white/40 text-[9px] mt-0.5 flex-shrink-0">[${String(i + 1).padStart(2, '0')}]</span>
                            <p class="font-body-md text-sm text-white/90 leading-relaxed">${ins}</p>
                        </div>
                    </div>`
                ).join('');
            } else {
                reportInsights.innerHTML = '<div class="whoop-insight-card"><p class="font-body-md text-sm text-white/70 leading-relaxed">No commitments logged yet. Start a session in the terminal to set today\'s commitments.</p></div>';
            }
        }
    } catch (e) {
        console.error('Failed to load commitment report:', e);
        if (reportInsights) {
            reportInsights.innerHTML = `
                <div class="whoop-insight-card">
                    <p class="font-body-md text-sm text-white/70 leading-relaxed mb-2">// COMMITMENT_DATA_EMPTY</p>
                    <p class="font-body-md text-sm text-white/50 leading-relaxed">${e.message || 'No commitments logged yet. Start a session in the terminal and speak/type to set today\'s commitments.'}</p>
                </div>
            `;
        }
    }
}

function openReport() {
    const whoopModal = document.getElementById('whoop-modal');
    if (whoopModal) {
        whoopModal.classList.add('active');
        loadAndRenderReport();
    }
}
window.openReport = openReport;



// ─────────────────────────────────────────────────────────────
// COMMITMENT LEDGER & SIZING (§4, §5)
// ─────────────────────────────────────────────────────────────

function getCurrentUserId() {
    return currentAuthUser ? currentAuthUser.uid : (localStorage.getItem('vak_session_id') || 'guest_local_dev');
}

let allCachedCommitments = [];
let activeCommitmentFilter = 'ALL';

async function fetchAndRenderCommitments() {
    const container = document.getElementById('today-commitments-list');
    if (!container) return;
    const uid = getCurrentUserId();

    // Update today's date badge
    const todayBadge = document.getElementById('today-date-badge');
    if (todayBadge) {
        const todayStr = new Date().toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }).toUpperCase();
        todayBadge.textContent = `// TODAY'S DISPATCH · ${todayStr}`;
    }

    try {
        const resp = await fetch(`${API_URL}/api/v1/commitments?user_id=${encodeURIComponent(uid)}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        const rawList = data.commitments || [];

        // Strict filter: Exclude assistant/bot meta-instructions
        const metaPrefixes = [
            "instruct", "provide", "generate", "identify", "await", "acknowledge",
            "receive", "structure", "select", "wait for", "parse", "sync complete",
            "define the", "dsa block with", "ask user", "tell user"
        ];
        const list = rawList.filter(c => {
            const text = (c.text_en || '').toLowerCase().trim();
            if (text.length < 3 || text === ').') return false;
            return !metaPrefixes.some(p => text.startsWith(p));
        });
        allCachedCommitments = list;

        // Calculate capacity planned vs 75 min median
        let plannedMinutes = 0;
        list.forEach(c => {
            if (c.state !== 'DROPPED') {
                plannedMinutes += (c.effort_est_min || 30);
            }
        });

        const capText = document.getElementById('capacity-summary-text');
        if (capText) {
            capText.textContent = `PLANNED: ${plannedMinutes} MIN / CAPACITY: 75 MIN (P50 MEDIAN)`;
        }
        const capBar = document.getElementById('capacity-progress-bar');
        const capPctBadge = document.getElementById('capacity-percentage-badge');
        const pct = Math.round((plannedMinutes / 75) * 100);
        if (capBar) {
            capBar.style.width = `${Math.min(100, pct)}%`;
            capBar.className = pct > 100 ? 'h-full bg-amber-500 transition-all duration-500' : 'h-full bg-electric-blue transition-all duration-500';
        }
        if (capPctBadge) {
            capPctBadge.textContent = `${pct}%`;
        }

        // Render Interactive Local Timeline
        renderTimeline(list);

        // Filter commitments
        let filtered = list;
        if (activeCommitmentFilter === 'PENDING') {
            filtered = list.filter(c => c.state !== 'DONE' && c.state !== 'DROPPED');
        } else if (activeCommitmentFilter === 'DONE') {
            filtered = list.filter(c => c.state === 'DONE');
        }

        if (filtered.length === 0) {
            container.innerHTML = `
                <div class="p-8 border border-white/10 text-center bg-black/40">
                    <span class="font-mono text-xs text-white/50 uppercase block mb-2">// NO COMMITMENTS ${activeCommitmentFilter === 'ALL' ? 'RECORDED FOR TODAY' : `MATCHING [${activeCommitmentFilter}]`}</span>
                    <p class="font-['Manrope'] text-sm text-white/70 max-w-md mx-auto mb-5">
                        Open the Voice Terminal to speak your intentions in Kannada, Hindi, or English. Vāk will sharpen and schedule them into your daily ledger.
                    </p>
                    <button class="bg-electric-blue text-white px-5 py-2.5 font-mono text-xs uppercase tracking-wider hover:bg-white hover:text-electric-blue transition-all cursor-pointer border border-electric-blue" onclick="enterTerminal()">
                        START VOICE SESSION
                    </button>
                </div>
            `;
            return;
        }

        container.innerHTML = filtered.map(c => renderCommitmentCard(c)).join('');
    } catch (err) {
        console.error('Failed to load commitments:', err);
        container.innerHTML = `
            <div class="p-6 border border-red-500/30 bg-red-950/20 text-center font-mono text-xs text-red-300">
                // ERROR RETRIEVING COMMITMENTS: ${err.message}
            </div>
        `;
    }
}

// ─────────────────────────────────────────────────────────────
// INTERACTIVE LOCAL TIMELINE (§5)
// ─────────────────────────────────────────────────────────────

function renderTimeline(commitments) {
    const track = document.getElementById('timeline-track-bar');
    if (!track) return;

    // Timeline spans from 06:00 (360 min) to 23:00 (1380 min) -> 1020 total minutes
    const startMin = 360;
    const totalMin = 1020;

    // Current Time
    const now = new Date();
    const currentMin = (now.getHours() * 60) + now.getMinutes();
    const nowTextEl = document.getElementById('timeline-now-indicator-text');
    if (nowTextEl) {
        nowTextEl.textContent = `CURRENT TIME: ${now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
    }

    // ONLY plot commitments with explicit scheduled times (due_at) that are not dropped
    const scheduled = (commitments || [])
        .filter(c => c.due_at && c.state !== 'DROPPED')
        .sort((a, b) => new Date(a.due_at) - new Date(b.due_at));

    if (scheduled.length === 0) {
        track.innerHTML = `
            <div id="timeline-empty-hint" class="w-full text-center font-mono text-[11px] text-white/30 uppercase">
                // NO SCHEDULED TIME BLOCKS PLOTTED YET — ASK VĀK TO SCHEDULE YOUR TASKS
            </div>
        `;
        return;
    }

    // Dual-lane stacking to prevent overlapping text/chips
    const laneEnds = [0, 0];
    let chipsHtml = '';

    scheduled.forEach((c) => {
        let blockStartMin = startMin;
        try {
            const d = new Date(c.due_at);
            if (!isNaN(d.getTime())) {
                blockStartMin = (d.getHours() * 60) + d.getMinutes();
            }
        } catch (e) {}

        const duration = Math.max(20, c.effort_est_min || 30);
        const blockEndMin = blockStartMin + duration;

        // Determine lane to avoid collisions
        let lane = 0;
        if (blockStartMin < laneEnds[0]) {
            lane = 1;
            laneEnds[1] = Math.max(laneEnds[1], blockEndMin);
        } else {
            laneEnds[0] = blockEndMin;
        }

        // Clamp to timeline window (06:00 - 23:00)
        const clampedStart = Math.max(startMin, Math.min(startMin + totalMin - 30, blockStartMin));
        const leftPct = ((clampedStart - startMin) / totalMin) * 100;
        const widthPct = Math.max(10, Math.min(30, (duration / totalMin) * 100));

        let colorStyle = 'bg-electric-blue/25 border-electric-blue text-white shadow-sm shadow-electric-blue/20';
        if (c.state === 'DONE') {
            colorStyle = 'bg-status-green/25 border-status-green text-status-green';
        } else if (c.state === 'MISSED' || c.state === 'DIAGNOSED') {
            colorStyle = 'bg-amber-500/25 border-amber-500 text-amber-300';
        }

        const topStyle = lane === 1 ? 'top-[28px] h-[22px]' : 'top-[3px] h-[22px]';

        chipsHtml += `
            <div class="absolute ${topStyle} border px-2 py-0.5 flex items-center justify-between text-[10px] font-mono rounded-none overflow-hidden cursor-pointer transition-all hover:z-30 hover:scale-[1.02] ${colorStyle}"
                 style="left: ${leftPct.toFixed(1)}%; width: ${widthPct.toFixed(1)}%;"
                 title="${escapeHtml(c.text_en)} (${duration}m)">
                <span class="truncate font-semibold tracking-tight">${escapeHtml(c.text_en)}</span>
                <span class="text-[9px] opacity-80 ml-1.5 flex-shrink-0 font-mono">${duration}m</span>
            </div>
        `;
    });

    // Render NOW vertical line if within daytime window
    let nowCursorHtml = '';
    if (currentMin >= startMin && currentMin <= (startMin + totalMin)) {
        const nowPct = ((currentMin - startMin) / totalMin) * 100;
        nowCursorHtml = `
            <div class="absolute top-0 bottom-0 z-40 pointer-events-none flex flex-col items-center" style="left: ${nowPct.toFixed(1)}%;">
                <div class="w-2 h-2 rounded-full bg-red-500 shadow-md shadow-red-500/50 -mt-1"></div>
                <div class="w-[2px] h-full bg-red-500/80"></div>
            </div>
        `;
    }

    track.innerHTML = chipsHtml + nowCursorHtml;
}

// ─────────────────────────────────────────────────────────────
// GOOGLE CONNECTION (Calendar + Gmail drafts)
// ─────────────────────────────────────────────────────────────

let googleStatus = { configured: false, connected: false, email: null };

async function refreshGoogleStatus() {
    const btn = document.getElementById('google-connect-btn');
    if (!btn) return;
    if (!currentAuthUser) { btn.classList.add('hidden'); return; }
    try {
        const resp = await fetch(`${API_URL}/api/v1/google/status?uid=${encodeURIComponent(currentAuthUser.uid)}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        googleStatus = await resp.json();
    } catch (e) {
        console.warn('Google status check failed:', e);
        btn.classList.add('hidden');
        return;
    }
    btn.classList.toggle('hidden', !googleStatus.configured);
    document.getElementById('google-connect-label').textContent = googleStatus.connected
        ? `GOOGLE: ${googleStatus.email || 'CONNECTED'}`
        : 'CONNECT GOOGLE';
    document.getElementById('google-connect-dot').className =
        `w-1.5 h-1.5 rounded-full ${googleStatus.connected ? 'bg-status-green' : 'bg-white/30'}`;
}

async function toggleGoogleConnection() {
    const uid = encodeURIComponent(getCurrentUserId());
    if (googleStatus.connected) {
        if (!confirm('Disconnect Google? Vāk will stop reading your calendar and email.')) return;
        await fetch(`${API_URL}/api/v1/google?uid=${uid}`, { method: 'DELETE' });
        return refreshGoogleStatus();
    }
    try {
        const resp = await fetch(`${API_URL}/api/v1/google/auth_url?uid=${uid}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        window.location.href = (await resp.json()).url;
    } catch (e) {
        alert('Could not start Google sign-in: ' + e.message);
    }
}

// Back from Google's consent screen: drop the ?google= flag from the URL
(function handleGoogleRedirect() {
    const params = new URLSearchParams(window.location.search);
    const result = params.get('google');
    if (!result) return;
    params.delete('google');
    const query = params.toString();
    history.replaceState(null, '', window.location.pathname + (query ? `?${query}` : '') + window.location.hash);
    if (result === 'error') alert('Google connection failed. Please try again.');
})();

// ─────────────────────────────────────────────────────────────
// EXPORT COMMITMENTS AS RFC 5545 .ICS FILE (§5)
// ─────────────────────────────────────────────────────────────

async function exportCommitmentsICS() {
    const uid = getCurrentUserId();
    try {
        const resp = await fetch(`${API_URL}/api/v1/calendar/ics?user_id=${encodeURIComponent(uid)}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const icsText = await resp.text();
        if (!icsText || !icsText.includes('BEGIN:VEVENT')) {
            alert("No scheduled time blocks found for today. Ask Vāk to schedule your day with specific times (e.g., '07:00 to 09:00: DSA').");
            return;
        }
        const blob = new Blob([icsText], { type: 'text/calendar;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const downloadLink = document.createElement('a');
        downloadLink.href = url;
        downloadLink.download = `vak_schedule_${new Date().toISOString().split('T')[0]}.ics`;
        document.body.appendChild(downloadLink);
        downloadLink.click();
        document.body.removeChild(downloadLink);
        URL.revokeObjectURL(url);
    } catch (err) {
        alert("Failed to export calendar: " + err.message);
    }
}

function filterCommitments(filterType) {
    activeCommitmentFilter = filterType;
    const filterButtons = document.querySelectorAll('#commitments-filter-group button');
    filterButtons.forEach(btn => {
        if (btn.textContent.trim() === filterType) {
            btn.className = 'px-2.5 py-0.5 font-mono text-[10px] bg-electric-blue text-white uppercase border border-electric-blue';
        } else {
            btn.className = 'px-2.5 py-0.5 font-mono text-[10px] text-white/60 hover:text-white uppercase border border-white/10 hover:border-white/30 transition-all bg-black/40';
        }
    });
    fetchAndRenderCommitments();
}

function renderCommitmentCard(c) {
    const isDone = c.state === 'DONE';
    const isMissed = c.state === 'MISSED' || c.state === 'DIAGNOSED';
    const isSnoozed = c.state === 'SNOOZED';

    let borderClass = 'border-l-4 border-electric-blue';
    let statusBadgeClass = 'bg-electric-blue/20 text-electric-blue border-electric-blue/40';
    let statusLabel = `[${c.state}]`;

    if (isDone) {
        borderClass = 'border-l-4 border-status-green';
        statusBadgeClass = 'bg-status-green/20 text-status-green border-status-green/40';
        statusLabel = '[DONE]';
    } else if (isMissed) {
        borderClass = 'border-l-4 border-amber-500';
        statusBadgeClass = 'bg-amber-500/20 text-amber-400 border-amber-500/40';
        statusLabel = c.miss_reason ? `[MISSED: ${c.miss_reason.toUpperCase()}]` : '[MISSED]';
    } else if (isSnoozed) {
        borderClass = 'border-l-4 border-white/40';
        statusBadgeClass = 'bg-white/10 text-white/80 border-white/20';
        statusLabel = `[DELAYED ${c.defer_count || 1}×]`;
    }

    let timeDisplay = '--:--';
    if (c.due_at) {
        try {
            const d = new Date(c.due_at);
            timeDisplay = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        } catch (e) {
            timeDisplay = c.due_at;
        }
    }

    return `
        <div class="exact-card p-5 bg-black/80 border border-white/10 ${borderClass} flex flex-col md:flex-row justify-between items-start md:items-center gap-4 transition-all">
            <div class="space-y-1.5 flex-1 min-w-0">
                <div class="flex flex-wrap items-center gap-2">
                    <span class="px-2 py-0.5 font-mono text-[9px] uppercase border ${statusBadgeClass} font-semibold">
                        ${statusLabel}
                    </span>
                    <span class="font-mono text-[10px] text-white/40 uppercase">
                        ${c.category ? c.category.toUpperCase() : 'OTHER'} · ${c.effort_est_min || 30} MIN
                    </span>
                    ${c.fallback_min_version ? `
                        <span class="px-1.5 py-0.2 font-mono text-[9px] uppercase border border-electric-blue/30 text-electric-blue/90 bg-electric-blue/5">
                            MIN WIN: ${escapeHtml(c.fallback_min_version)}
                        </span>
                    ` : ''}
                </div>
                <h3 class="font-['Manrope'] text-base font-normal text-white truncate max-w-2xl">
                    ${escapeHtml(c.text_en)}
                </h3>
                ${c.quote_original ? `
                    <p class="font-mono text-[10px] text-white/40 italic truncate max-w-xl">
                        "${escapeHtml(c.quote_original)}"
                    </p>
                ` : ''}
            </div>

            <div class="flex items-center gap-2 flex-shrink-0">
                <div class="text-right font-mono text-[10px] text-white/40 mr-2 hidden sm:block">
                    <span>TIME: </span><span class="text-white">${timeDisplay}</span>
                </div>
                ${!isDone && c.state !== 'DROPPED' ? `
                    <button class="px-3 py-1.5 border border-status-green/60 text-status-green hover:bg-status-green hover:text-white font-mono text-[10px] uppercase transition-all flex items-center gap-1 cursor-pointer bg-black/60" onclick="markCommitmentDone('${c.id}')">
                        <svg class="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg>
                        <span>DONE</span>
                    </button>
                    <button class="px-3 py-1.5 border border-electric-blue/60 text-electric-blue hover:bg-electric-blue hover:text-white font-mono text-[10px] uppercase transition-all flex items-center gap-1 cursor-pointer bg-black/60" onclick="openTimeSetter('${c.id}', '${escapeQuote(c.text_en)}', '${c.due_at || ''}', ${c.defer_count || 0})">
                        <svg class="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                        <span>TIME SETTER</span>
                    </button>
                    <button class="px-3 py-1.5 border border-amber-500/60 text-amber-400 hover:bg-amber-500 hover:text-black font-mono text-[10px] uppercase transition-all flex items-center gap-1 cursor-pointer bg-black/60" onclick="openMissDiagnosis('${c.id}', '${escapeQuote(c.text_en)}')">
                        <svg class="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
                        <span>MISSED</span>
                    </button>
                ` : `
                    <span class="font-mono text-[10px] text-white/30 uppercase">[CLOSED]</span>
                `}
            </div>
        </div>
    `;
}

async function markCommitmentDone(id) {
    try {
        const resp = await fetch(`${API_URL}/api/v1/commitments/${encodeURIComponent(id)}/transition`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                new_state: 'DONE',
                event_type: 'done',
                payload: { completed_at: new Date().toISOString() }
            })
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            throw new Error(err.detail || 'Failed to mark done');
        }
        await fetchAndRenderCommitments();
    } catch (e) {
        alert(`Error: ${e.message}`);
    }
}

function refreshCommitments() {
    fetchAndRenderCommitments();
}

// ─────────────────────────────────────────────────────────────
// TIME SETTER MODAL LOGIC (§6)
// ─────────────────────────────────────────────────────────────

let currentTimeSetterOffset = 30;

function openTimeSetter(commitmentId, title, currentDue, deferCount) {
    const modal = document.getElementById('time-setter-modal');
    if (!modal) return;
    document.getElementById('time-setter-commitment-id').value = commitmentId;
    document.getElementById('time-setter-task-title').textContent = title;

    let displayTime = '--:--';
    if (currentDue) {
        try {
            const d = new Date(currentDue);
            displayTime = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        } catch (e) {
            displayTime = currentDue;
        }
    } else {
        const now = new Date();
        now.setMinutes(now.getMinutes() + 30);
        displayTime = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    }
    document.getElementById('time-setter-current-time').textContent = displayTime;
    document.getElementById('time-setter-defer-count').textContent = `DEFERRED: ${deferCount || 0}× (MAX 3)`;

    setTimeSetterShiftMinutes(30);
    modal.classList.add('active');
}

function closeTimeSetterModal() {
    const modal = document.getElementById('time-setter-modal');
    if (modal) modal.classList.remove('active');
}

function setTimeSetterShiftMinutes(mins) {
    currentTimeSetterOffset = mins;
    const input = document.getElementById('time-setter-minutes-input');
    if (input) input.value = mins;

    // Highlight preset chip
    document.querySelectorAll('.time-shift-chip').forEach(btn => {
        const text = btn.textContent;
        if ((mins === 15 && text.includes('15 MIN')) ||
            (mins === 30 && text.includes('30 MIN')) ||
            (mins === 45 && text.includes('45 MIN')) ||
            (mins === 60 && text.includes('1 HOUR')) ||
            (mins === 120 && text.includes('2 HOURS'))) {
            btn.className = 'time-shift-chip py-2 px-2 border border-electric-blue bg-electric-blue/20 font-mono text-[11px] text-white font-bold transition-all text-center cursor-pointer';
        } else {
            btn.className = 'time-shift-chip py-2 px-2 border border-white/15 hover:border-electric-blue font-mono text-[11px] text-white/80 hover:text-white hover:bg-electric-blue/10 transition-all text-center cursor-pointer';
        }
    });

    // Update clock time input
    const now = new Date();
    now.setMinutes(now.getMinutes() + mins);
    const clockInput = document.getElementById('time-setter-clock-input');
    if (clockInput) {
        const hh = String(now.getHours()).padStart(2, '0');
        const mm = String(now.getMinutes()).padStart(2, '0');
        clockInput.value = `${hh}:${mm}`;
    }
}

function adjustTimeSetterMinutes(delta) {
    const current = parseInt(document.getElementById('time-setter-minutes-input').value || 30, 10);
    const updated = Math.max(5, Math.min(480, current + delta));
    setTimeSetterShiftMinutes(updated);
}

function syncTimeSetterFromMinutes() {
    const val = parseInt(document.getElementById('time-setter-minutes-input').value || 30, 10);
    setTimeSetterShiftMinutes(val);
}

function syncTimeSetterFromClock() {
    const clock = document.getElementById('time-setter-clock-input').value;
    if (!clock) return;
    const [hh, mm] = clock.split(':').map(Number);
    const target = new Date();
    target.setHours(hh, mm, 0, 0);
    let diffMs = target.getTime() - Date.now();
    if (diffMs < 0) {
        diffMs += 24 * 60 * 60 * 1000;
    }
    const diffMin = Math.round(diffMs / 60000);
    currentTimeSetterOffset = diffMin;
    document.getElementById('time-setter-minutes-input').value = diffMin;
}

function setTimeSetterPostpone(mode) {
    const target = new Date();
    target.setDate(target.getDate() + 1);
    if (mode === 'tomorrow_morning') {
        target.setHours(9, 0, 0, 0);
    }
    const clockInput = document.getElementById('time-setter-clock-input');
    if (clockInput) {
        const hh = String(target.getHours()).padStart(2, '0');
        const mm = String(target.getMinutes()).padStart(2, '0');
        clockInput.value = `${hh}:${mm}`;
    }
    const diffMin = Math.round((target.getTime() - Date.now()) / 60000);
    currentTimeSetterOffset = diffMin;
    document.getElementById('time-setter-minutes-input').value = diffMin;
}

function selectTimeSetterReason(reason) {
    document.getElementById('time-setter-selected-reason').value = reason;
    document.querySelectorAll('.reason-chip').forEach(chip => {
        if (chip.getAttribute('onclick') && chip.getAttribute('onclick').includes(reason)) {
            chip.className = 'reason-chip px-2.5 py-1 border border-electric-blue bg-electric-blue/20 font-mono text-[9px] text-white uppercase transition-all cursor-pointer font-bold';
        } else {
            chip.className = 'reason-chip px-2.5 py-1 border border-white/10 hover:border-white/20 font-mono text-[9px] text-white/60 uppercase transition-all bg-black/30 cursor-pointer';
        }
    });
}

async function applyTimeSetterShift() {
    const commitmentId = document.getElementById('time-setter-commitment-id').value;
    const minutes = currentTimeSetterOffset || 30;
    const reason = document.getElementById('time-setter-selected-reason').value || 'user_delayed';
    const applyBtn = document.getElementById('time-setter-apply-btn');

    const newTarget = new Date(Date.now() + minutes * 60000);

    try {
        if (applyBtn) {
            applyBtn.textContent = 'APPLYING SHIFT...';
            applyBtn.disabled = true;
        }

        const resp = await fetch(`${API_URL}/api/v1/commitments/${encodeURIComponent(commitmentId)}/transition`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                new_state: 'SNOOZED',
                event_type: 'snoozed',
                payload: {
                    shift_minutes: minutes,
                    new_due_at: newTarget.toISOString(),
                    reason: reason
                },
                force_defer: false
            })
        });

        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            throw new Error(err.detail || `Transition failed (${resp.status})`);
        }

        closeTimeSetterModal();
        await fetchAndRenderCommitments();
    } catch (err) {
        alert(`Could not shift commitment: ${err.message}`);
    } finally {
        if (applyBtn) {
            applyBtn.textContent = 'APPLY TIME SHIFT';
            applyBtn.disabled = false;
        }
    }
}

// ─────────────────────────────────────────────────────────────
// MISS DIAGNOSIS MODAL LOGIC (§7, §12)
// ─────────────────────────────────────────────────────────────

function openMissDiagnosis(id, title) {
    const modal = document.getElementById('miss-diagnosis-modal');
    if (!modal) return;
    document.getElementById('miss-commitment-id').value = id;
    document.getElementById('miss-task-title').textContent = title;
    modal.classList.add('active');
}

function closeMissDiagnosisModal() {
    const modal = document.getElementById('miss-diagnosis-modal');
    if (modal) modal.classList.remove('active');
}

function selectMissReason(reason, el) {
    document.getElementById('selected-miss-reason').value = reason;
    document.querySelectorAll('.miss-opt').forEach(btn => {
        btn.className = 'miss-opt p-2.5 border border-white/10 hover:border-white/30 text-left font-mono text-[11px] text-white/70 hover:text-white cursor-pointer';
        const titleEl = btn.querySelector('.font-bold');
        if (titleEl) titleEl.className = 'font-bold text-white/90';
    });
    if (el) {
        el.className = 'miss-opt p-2.5 border border-amber-500 bg-amber-500/10 text-left font-mono text-[11px] text-white cursor-pointer';
        const titleEl = el.querySelector('.font-bold');
        if (titleEl) titleEl.className = 'font-bold text-amber-400';
    }
}

async function submitMissDiagnosis() {
    const id = document.getElementById('miss-commitment-id').value;
    const reason = document.getElementById('selected-miss-reason').value || 'too_big';

    try {
        // Step 1: transition to MISSED
        await fetch(`${API_URL}/api/v1/commitments/${encodeURIComponent(id)}/transition`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                new_state: 'MISSED',
                event_type: 'missed',
                payload: { miss_reason: reason }
            })
        });

        // Step 2: transition to DIAGNOSED
        await fetch(`${API_URL}/api/v1/commitments/${encodeURIComponent(id)}/transition`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                new_state: 'DIAGNOSED',
                event_type: 'diagnosed',
                payload: { miss_reason: reason }
            })
        });

        closeMissDiagnosisModal();
        await fetchAndRenderCommitments();
    } catch (e) {
        alert(`Error diagnosing miss: ${e.message}`);
    }
}

// ─────────────────────────────────────────────────────────────
// EVENING CLOSEOUT MODAL LOGIC (§7)
// ─────────────────────────────────────────────────────────────

async function openCloseoutModal() {
    const modal = document.getElementById('closeout-modal');
    if (!modal) return;
    modal.classList.add('active');

    const container = document.getElementById('closeout-items-list');
    const uid = getCurrentUserId();

    try {
        const resp = await fetch(`${API_URL}/api/v1/commitments?user_id=${encodeURIComponent(uid)}`);
        const data = await resp.json();
        const list = data.commitments || [];

        if (list.length === 0) {
            container.innerHTML = `
                <div class="p-6 border border-white/10 text-center font-mono text-xs text-white/50">
                    // NO ACTIVE COMMITMENTS TO CLOSE OUT TODAY.
                </div>
            `;
            return;
        }

        container.innerHTML = list.map(c => `
            <div class="p-3.5 bg-black/60 border border-white/10 flex justify-between items-center gap-3" data-closeout-id="${c.id}">
                <div class="min-w-0">
                    <span class="font-mono text-[9px] text-white/40 uppercase">${c.category} · ${c.effort_est_min || 30} min</span>
                    <div class="font-['Manrope'] text-sm text-white truncate">${escapeHtml(c.text_en)}</div>
                </div>
                <div class="flex items-center gap-2">
                    <select class="closeout-status-select bg-black border border-white/20 text-white font-mono text-xs px-2 py-1">
                        <option value="done" ${c.state === 'DONE' ? 'selected' : ''}>DONE</option>
                        <option value="missed" ${c.state === 'MISSED' || c.state === 'DIAGNOSED' ? 'selected' : ''}>MISSED</option>
                        <option value="deferred" ${c.state === 'SNOOZED' ? 'selected' : ''}>DEFERRED</option>
                    </select>
                </div>
            </div>
        `).join('');
    } catch (err) {
        container.innerHTML = `<div class="p-4 text-red-400 font-mono text-xs">${err.message}</div>`;
    }
}

function closeCloseoutModal() {
    const modal = document.getElementById('closeout-modal');
    if (modal) modal.classList.remove('active');
}

async function completeCloseout() {
    const uid = getCurrentUserId();
    const rows = document.querySelectorAll('[data-closeout-id]');
    const reviews = [];

    rows.forEach(r => {
        const id = r.getAttribute('data-closeout-id');
        const sel = r.querySelector('.closeout-status-select');
        const status = sel ? sel.value : 'done';
        reviews.push({
            commitment_id: id,
            status: status,
            actual_duration_min: 30,
            miss_reason: status === 'missed' ? 'too_big' : null
        });
    });

    try {
        const resp = await fetch(`${API_URL}/api/v1/closeout`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                user_id: uid,
                reviews: reviews
            })
        });

        if (!resp.ok) throw new Error(`Closeout error (${resp.status})`);
        const result = await resp.json();
        alert(`[EVENING CLOSEOUT COMPLETED]\nKept: ${result.summary ? result.summary.kept_commitments : 0} / Total: ${result.summary ? result.summary.total_commitments : 0}\nSay-Do Rate: ${result.summary ? Math.round(result.summary.say_do_rate * 100) : 100}%\nCapacity calibrated for tomorrow.`);
        closeCloseoutModal();
        await fetchAndRenderCommitments();
    } catch (e) {
        alert(`Could not complete closeout: ${e.message}`);
    }
}

// ─────────────────────────────────────────────────────────────
// CALENDAR SYNC (§5)
// ─────────────────────────────────────────────────────────────

async function triggerCalendarSync() {
    const uid = getCurrentUserId();
    try {
        const resp = await fetch(`${API_URL}/api/v1/calendar/sync`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: uid })
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        const count = data.synced_count || 0;
        if (data.primary_google_calendar_link) {
            window.open(data.primary_google_calendar_link, '_blank');
        }
        alert(`[CALENDAR SYNC SUCCESS]\nSynchronized ${count} focus blocks to "Vāk Commitments" calendar.\nDirect Google Calendar block opened.`);
        await fetchAndRenderCommitments();
    } catch (err) {
        alert(`Calendar Sync Error: ${err.message}`);
    }
}

async function triggerNotionSync() {
    const uid = getCurrentUserId();
    try {
        const resp = await fetch(`${API_URL}/api/v1/notion/sync`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: uid, session_id: currentSessionId })
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        if (data.url) {
            window.open(data.url, '_blank');
            alert(`[NOTION SYNC SUCCESS]\nPage created in Notion workspace: ${data.url}`);
        } else {
            alert(`[NOTION EXPORT SUCCESS]\nSaved structured session note to local cache:\n${data.local_file || 'Saved'}`);
        }
    } catch (err) {
        alert(`Notion Sync Error: ${err.message}`);
    }
}

// ─────────────────────────────────────────────────────────────
// LONGITUDINAL INTELLIGENCE DATA LOADER (§8, §14)
// ─────────────────────────────────────────────────────────────

async function loadIntelligenceData() {
    const uid = getCurrentUserId();

    try {
        const [profileResp, reportResp] = await Promise.all([
            fetch(`${API_URL}/api/v1/analytics/profile?user_id=${encodeURIComponent(uid)}`).catch(() => null),
            fetch(`${API_URL}/api/v1/analytics/weekly_report?user_id=${encodeURIComponent(uid)}`).catch(() => null)
        ]);

        let profile = null;
        if (profileResp && profileResp.ok) {
            profile = await profileResp.json();
        }

        let report = null;
        if (reportResp && reportResp.ok) {
            report = await reportResp.json();
        }

        const hasSessions = report && report.total_commitments > 0;
        const elSayDoNum = document.getElementById('intel-say-do-num');
        const elSayDoBar = document.getElementById('intel-say-do-bar');
        if (hasSessions) {
            const sayDoPct = Math.round(report.say_do_rate_pct || 0);
            if (elSayDoNum) elSayDoNum.textContent = `${sayDoPct}%`;
            if (elSayDoBar) elSayDoBar.style.width = `${sayDoPct}%`;
        } else {
            if (elSayDoNum) elSayDoNum.textContent = `CALIBRATING`;
            if (elSayDoBar) elSayDoBar.style.width = `15%`;
        }

        const cap = (profile && profile.capacity_p50_minutes) || 75;
        const elCapNum = document.getElementById('intel-capacity-num');
        if (elCapNum) elCapNum.textContent = `${cap} Min`;

        let chronoText = '09:00 - 12:00';
        if (profile && Array.isArray(profile.peak_window_hours) && profile.peak_window_hours.length === 2) {
            const h1 = String(profile.peak_window_hours[0]).padStart(2, '0');
            const h2 = String(profile.peak_window_hours[1]).padStart(2, '0');
            chronoText = `${h1}:00 - ${h2}:00`;
        }
        const elChrono = document.getElementById('intel-chronotype-window');
        if (elChrono) elChrono.textContent = chronoText;

        const misses = (report && report.never_miss_twice_saves != null) ? report.never_miss_twice_saves : 0;
        const elMisses = document.getElementById('intel-guardrail-status');
        if (elMisses) elMisses.textContent = `${misses} Misses`;

        // Populate Verbatim Spoken Receipts Ledger
        const receiptsContainer = document.getElementById('intel-receipts-container');
        if (receiptsContainer) {
            const commResp = await fetch(`${API_URL}/api/v1/commitments?user_id=${encodeURIComponent(uid)}`);
            if (commResp.ok) {
                const commData = await commResp.json();
                const list = commData.commitments || [];
                if (list.length > 0) {
                    receiptsContainer.innerHTML = list.map(c => `
                        <div class="exact-card p-5 bg-black/80 border border-white/10 flex flex-col md:flex-row justify-between items-start md:items-center gap-4">
                            <div class="space-y-1 max-w-2xl">
                                <div class="flex items-center gap-2 font-mono text-[9px] uppercase text-white/40">
                                    <span class="text-electric-blue">// VERBATIM_SPOKEN_RECORD</span>
                                    <span>·</span>
                                    <span>${c.created_at ? new Date(c.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'TODAY'}</span>
                                    <span>·</span>
                                    <span class="text-white/60">${c.category ? c.category.toUpperCase() : 'GENERAL'}</span>
                                </div>
                                <div class="font-['Manrope'] text-sm text-white/90 italic">
                                    "${escapeHtml(c.quote_original || c.text_en)}"
                                </div>
                                <div class="font-mono text-[11px] text-white/60">
                                    STRUCTURED: <span class="text-white">${escapeHtml(c.text_en)}</span> (${c.effort_est_min || 30} min focus block)
                                </div>
                            </div>
                            <div class="flex items-center gap-3 font-mono text-[10px] flex-shrink-0">
                                <span class="px-2.5 py-1 ${c.state === 'DONE' ? 'bg-status-green/20 text-status-green border border-status-green/40' : c.state === 'SNOOZED' ? 'bg-white/10 text-white/80 border border-white/20' : c.state === 'MISSED' || c.state === 'DIAGNOSED' ? 'bg-amber-500/20 text-amber-400 border border-amber-500/40' : 'bg-electric-blue/20 text-electric-blue border border-electric-blue/40'} font-bold">
                                    [${c.state}]
                                </span>
                            </div>
                        </div>
                    `).join('');
                } else {
                    receiptsContainer.innerHTML = `
                        <div class="p-8 border border-white/10 text-center font-mono text-xs text-white/40 uppercase bg-black/40">
                            // NO SPOKEN PROMISES LOGGED YET. SPEAK IN THE TERMINAL TO CREATE YOUR FIRST RECEIPT.
                        </div>
                    `;
                }
            }
        }
    } catch (err) {
        console.warn('Error loading intelligence data:', err);
    }
}

// Window global bindings for HTML handlers
window.fetchAndRenderCommitments = fetchAndRenderCommitments;
window.refreshCommitments = refreshCommitments;
window.markCommitmentDone = markCommitmentDone;
window.exportCommitmentsICS = exportCommitmentsICS;
window.toggleGoogleConnection = toggleGoogleConnection;
window.filterCommitments = filterCommitments;
window.openTimeSetter = openTimeSetter;
window.closeTimeSetterModal = closeTimeSetterModal;
window.setTimeSetterShiftMinutes = setTimeSetterShiftMinutes;
window.adjustTimeSetterMinutes = adjustTimeSetterMinutes;
window.syncTimeSetterFromMinutes = syncTimeSetterFromMinutes;
window.syncTimeSetterFromClock = syncTimeSetterFromClock;
window.setTimeSetterPostpone = setTimeSetterPostpone;
window.selectTimeSetterReason = selectTimeSetterReason;
window.applyTimeSetterShift = applyTimeSetterShift;
window.openMissDiagnosis = openMissDiagnosis;
window.closeMissDiagnosisModal = closeMissDiagnosisModal;
window.selectMissReason = selectMissReason;
window.submitMissDiagnosis = submitMissDiagnosis;
window.openCloseoutModal = openCloseoutModal;
window.closeCloseoutModal = closeCloseoutModal;
window.completeCloseout = completeCloseout;
window.triggerCalendarSync = triggerCalendarSync;
window.triggerNotionSync = triggerNotionSync;
window.loadIntelligenceData = loadIntelligenceData;

// Initial load
fetchAndRenderCommitments();
loadVault();
const activeView = document.querySelector('.view-content.active');
if (activeView && activeView.id === 'view-chat') {
    connectWS();
}



