/* ── Version ────────────────────────────────────────────────────────────── */
/* The version this bundle was loaded with, read from its own script tag.
   Deliberately self-reported: if a stale index.html is served from the
   service-worker cache, this reports that stale number, which is exactly
   what makes the chip able to answer "did my deploy actually land?". */
const BUNDLE_VERSION = (() => {
  try {
    return Number(new URL(document.currentScript.src).searchParams.get('v')) || null;
  } catch {
    return null;
  }
})();
let serverAssetVersion = null;
let engineVersion = null;

/* ── State ──────────────────────────────────────────────────────────────── */
/* What's on the bench. currentBeanId is set when the coffee exists in the
   library, which is what lets the engine work from the real row. */
let currentBeanId = null;
let currentCoffeeData = null;
/* The bag photo from a scan. Kept apart from currentCoffeeData, which a
   recompute replaces, and sent with the first shot only: that is the shot the
   photo belongs to. */
let currentImageName = null;
// The engine's structured numbers. Read these directly rather than parsing
// them back out of the prose — the prose is an explanation, not a source.
let currentRecipe = null;
let currentRecommendationId = null;
/* Goes up whenever the bench is cleared for another coffee. An answer that was
   asked for before that is dropped: a scan takes up to 45 seconds, and must not
   put its bag under a shot being logged for the coffee opened meanwhile. */
let benchTurn = 0;
/* The experimental AI card. aiRequest numbers the asks, so an answer that
   arrives after the coffee or recipe changed is dropped. */
let aiEnabled = false;
let aiSuggestion = null;
let aiRequest = 0;
/* The grinder and machine recipes are for, as the server returns them; null
   until the user has chosen. gearDraft holds the ids picked in the meantime:
   the server takes the two together. */
let currentGear = { grinder: null, machine: null };
let gearLoaded = false;   // "none chosen" and "could not ask" look the same otherwise
let gearDraft = { grinder: null, machine: null };
/* Navigation */
let currentTab = 'tab-home';
let editingBeanId = null;
let equipmentEditingId = null;
let equipmentFormType = 'grinder';
let cachedEquipmentLibrary = { grinders: [], machines: [] };

/* ── Helpers ────────────────────────────────────────────────────────────── */
function $(id) { return document.getElementById(id); }

const GEAR_SLOTS = ['grinder', 'machine'];

/* Bind a listener only if the element exists. During a deploy a fresh app.js
   can briefly run against a cached older index.html (or the reverse); without
   this an unguarded addEventListener on a missing id throws and takes the
   whole script — and therefore the whole app — down blank. */
function on(id, event, handler) {
  const el = $(id);
  if (el) el.addEventListener(event, handler);
  return el;
}

/* The dose field always shows the dose the recipe on screen was computed for:
   the server returns it as coffee_data.preferred_dose_g, including the
   roast-aware first guess for a coffee with no shots (dose_from_roast). */
function showRecipeDose(coffee) {
  const dose = Number(coffee?.preferred_dose_g) || 16;
  setScanDose(dose, { fromRoast: Boolean(coffee?.dose_from_roast), roastLevel: coffee?.roast_level });
}

function setScanDose(value, { fromRoast = false, roastLevel = '' } = {}) {
  const rounded = Math.round(value * 2) / 2;
  $('scan-dose-input').value = String(rounded);
  if (currentCoffeeData) currentCoffeeData.preferred_dose_g = rounded;
  $('dose-adjust-hint').textContent = fromRoast && roastLevel
    ? `Auto-set to ${rounded} g for a ${String(roastLevel).toLowerCase()} roast. `
      + 'Adjust to what fits your basket, then tap "Update recipe".'
    : 'Adjust to what fits your basket, then tap "Update recipe".';
}

function currentScanDose() {
  const v = parseDecimal($('scan-dose-input').value);
  return v > 0 ? v : null;
}

/* Data-driven rather than a hard-coded list, so adding a panel to the markup
   is enough — no parallel array to forget to update. */
function showPanel(id) {
  document.querySelectorAll('.flow-panel').forEach(el => {
    el.classList.toggle('hidden', el.id !== id);
  });
}

/* ── State transitions ──────────────────────────────────────────────────── */
/* Only these three touch the recommendation, so a stale recommendation_id
   cannot survive a recompute or be posted after a shot is logged. */
function setRecommendation(data) {
  currentRecipe = data.recipe || null;
  currentRecommendationId = data.recommendation_id ?? null;
  resetAiCard();
}

function clearRecommendation() {
  currentRecipe = null;
  currentRecommendationId = null;
  resetAiCard();
}

function clearCoffee() {
  benchTurn += 1;
  clearRecommendation();
  currentCoffeeData = null;
  currentBeanId = null;
  currentImageName = null;
  hideKnownCoffee();
}

/* "You already have this coffee", with its new bag's roast date on offer.
   The date is only ever offered: a scan can misread one, and the recipe
   depends on it. */
let offeredRoastDate = null;

function hideKnownCoffee() {
  offeredRoastDate = null;
  const box = $('known-coffee');
  if (box) box.hidden = true;
}

function showKnownCoffee(newRoastDate) {
  const box = $('known-coffee');
  if (!box) return;
  offeredRoastDate = newRoastDate || null;
  const stored = currentCoffeeData?.roast_date;
  let text = 'You already have this coffee, so this is its recipe.';
  if (offeredRoastDate) {
    text += ` The new bag was roasted ${offeredRoastDate}; `
      + (stored ? `the recipe still uses ${stored}.` : 'no date is saved yet.');
  }
  $('known-coffee-text').textContent = text;
  $('btn-use-roast-date').hidden = !offeredRoastDate;
  box.hidden = false;
}

async function useOfferedRoastDate() {
  const beanId = currentBeanId;
  const roastDate = offeredRoastDate;
  if (!beanId || !roastDate) return;
  const btn = $('btn-use-roast-date');
  btn.disabled = true;
  try {
    const res = await apiFetch(`/api/beans/${beanId}/roast-date`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roast_date: roastDate }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not update the roast date'));
    // Another coffee may have been opened while this was saving.
    if (currentBeanId !== beanId) return;
    hideKnownCoffee();
    if (await refreshRecommendation({ dose: currentScanDose() })) {
      renderCoffeeCard(currentCoffeeData);
      showToast('Roast date updated');
    }
  } catch (err) {
    showError('❌ ' + (err.message || 'Could not update the roast date'));
  } finally {
    btn.disabled = false;
  }
}

/* ── Keyboard dismissal (iOS 26) ───────────────────────────────────────── */
/* iOS 26 leaves the viewport shifted after the keyboard closes
   (visualViewport.offsetTop never returns to 0), so the fixed nav floats up
   and a bare strip opens below it. Nothing in the app scrolls the window, so
   putting it back at 0 once no field holds focus is always safe. */
function resetViewportAfterKeyboard() {
  if (document.activeElement?.matches('input, textarea, select')) return;
  window.scrollTo(0, 0);
}
document.addEventListener('focusout', () => setTimeout(resetViewportAfterKeyboard, 60));
window.visualViewport?.addEventListener('resize', resetViewportAfterKeyboard);

/* ── Double-tap zoom (iOS) ─────────────────────────────────────────────── */
/* Safari zooms on two quick taps even where the stylesheet asks it not to, so
   the second tap is taken over: its default is cancelled, which also cancels
   its click, and the click is then sent by hand so no press is lost. Swipes,
   pinches and text fields are left alone. */
const DOUBLE_TAP_MS = 500;
let lastTapAt = -Infinity;
let tapStart = null;
document.addEventListener('touchstart', (e) => {
  const [t] = e.touches;
  tapStart = e.touches.length === 1 ? { x: t.clientX, y: t.clientY } : null;
}, { passive: true });
document.addEventListener('touchend', (e) => {
  const [t] = e.changedTouches;
  const start = tapStart;
  tapStart = null;
  if (!start || Math.hypot(t.clientX - start.x, t.clientY - start.y) > 10) return;
  const quick = e.timeStamp - lastTapAt < DOUBLE_TAP_MS;
  lastTapAt = e.timeStamp;
  if (!quick || !e.cancelable || e.target.closest('input, textarea, select')) return;
  e.preventDefault();
  e.target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
}, { passive: false });

/* ── Dialogs ────────────────────────────────────────────────────────────── */
function syncModalScrollLock() {
  const anyOpen = document.querySelector(
    '.dialog-overlay:not(.hidden), .wizard-overlay:not(.hidden)',
  ) !== null;
  document.body.classList.toggle('modal-open', anyOpen);
}

function openDialog(id) {
  const overlay = $(id);
  if (!overlay) return;
  overlay.classList.remove('hidden');
  if (id !== 'report-dialog') noteEvent('screen', id);
  const body = overlay.querySelector('.dialog-body');
  if (body) body.scrollTop = 0;
  syncModalScrollLock();
}

function closeDialog(id) {
  const overlay = $(id);
  if (!overlay) return;
  overlay.classList.add('hidden');
  syncModalScrollLock();
}

let _toastTimer = null;
function showToast(msg, duration = 2800, button = null) {
  const t = $('toast');
  t.textContent = msg;
  if (button) t.append(button);
  t.classList.toggle('has-action', Boolean(button));
  t.classList.remove('hidden');
  if (_toastTimer) clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => t.classList.add('hidden'), duration);
}

function hideToast() {
  clearTimeout(_toastTimer);
  $('toast').classList.add('hidden');
}

/* Something failed: say so, and where reports are taken, offer to report it. */
function showError(msg) {
  noteEvent('error', msg);
  // Not over the sign-in screen, which the form would open underneath.
  if (!reportsEnabled || signInWait) return showToast(msg);
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'toast-action';
  button.textContent = 'Report';
  button.addEventListener('click', openReport);
  showToast(msg, 8000, button);
}

/* ── What happened lately, for a bug report ─────────────────────────────── */
/* Stays on this device unless a report is sent, and the form shows all of it
   first. In sessionStorage, because reloading is the first thing people do. */
const EVENTS = 'wcda-events';
const MAX_EVENTS = 20;
let recentEvents = { owner: null, list: [] };
try {
  recentEvents = JSON.parse(sessionStorage.getItem(EVENTS)) ?? recentEvents;
} catch {
  // Storage is off or damaged: start with none.
}

function storeEvents() {
  try {
    sessionStorage.setItem(EVENTS, JSON.stringify(recentEvents));
  } catch {
    // Storage is off: they last until the page is reloaded.
  }
}

/* By whole characters, so that an emoji is never cut in half. */
function clip(text, length) {
  return Array.from(String(text).replaceAll('\0', '')).slice(0, length).join('');
}

function noteEvent(kind, text) {
  recentEvents.list.push({ at: new Date().toISOString(), kind, text: clip(text, 300) });
  recentEvents.list = recentEvents.list.slice(-MAX_EVENTS);
  storeEvents();
}

function clearEvents() {
  recentEvents = { owner: null, list: [] };
  storeEvents();
}

/* What an earlier account did in this tab is not this one's to send. */
function eventsBelongTo(owner) {
  if (recentEvents.owner && recentEvents.owner !== owner) clearEvents();
  recentEvents.owner = owner;
  storeEvents();
}

window.addEventListener('error', (e) => {
  if (e.message) noteEvent('error', `${e.message} (${(e.filename ?? '').split('/').at(-1)}:${e.lineno})`);
});
window.addEventListener('unhandledrejection', (e) => {
  noteEvent('error', e.reason?.message ?? e.reason);
});

/* What the form calls the fields a refusal can name. */
const FIELD_NAMES = {
  actual_grind: 'Grind setting', grind_setting: 'Grind setting', dose_g: 'Dose',
  yield_g: 'Out', time_s: 'Shot time', brew_temp_c: 'Temperature', rating: 'Rating',
  preinfusion_s: 'Pre-infusion', pause_s: 'Rest', tasting_notes: 'Tasting notes',
  roast_date: 'Roast date', grind_min_clicks: 'Lowest number on the dial',
  grind_max_clicks: 'Highest number on the dial', grind_step_clicks: 'Click step',
  grind_um_per_click: 'Microns per click', basket_size_g: 'Basket size',
  temp_min_c: 'Min temp', temp_max_c: 'Max temp',
};

function refusedField(item) {
  const text = item.msg.replace(/^Value error, /, '');
  const field = FIELD_NAMES[item.loc?.at(-1)];
  return field ? `${field}: ${text.replace(/^Input should/, 'should')}` : text;
}

function getApiErrorMessage(payload, fallback) {
  if (!payload) return fallback;

  const detail = payload.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;

  if (Array.isArray(detail)) {
    const joined = detail
      .map(item => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          if (typeof item.msg === 'string') return refusedField(item);
          if (typeof item.message === 'string') return item.message;
        }
        return null;
      })
      .filter(Boolean)
      .join('; ');
    if (joined) return joined;
  }

  if (detail && typeof detail === 'object') {
    if (typeof detail.msg === 'string') return detail.msg;
    if (typeof detail.message === 'string') return detail.message;
  }

  if (typeof payload.message === 'string' && payload.message.trim()) return payload.message;
  return fallback;
}

/* ── Signing in (accounts mode only) ────────────────────────────────────── */
let authMode = null;
/* Whose data this page has been showing, and whether it has shown any. */
let accountEmail = null;
let accountOwner = null;
let usedAccount = false;
let signInWait = null;
let signInDone = null;
let signInsSoFar = 0;
/* The code on its way: { id, email, sentAt }. Kept across reloads, because a
   phone may drop the app while its owner is in the mail app reading the code.
   It is no use to anyone without that code. */
const PENDING_CODE = 'wcda-pending-code';
const CODE_LIFETIME_MS = 10 * 60_000;
const RESEND_AFTER_MS = 60_000;
let pendingCode = null;

function rememberCode(pending) {
  pendingCode = pending;
  try {
    if (pending) localStorage.setItem(PENDING_CODE, JSON.stringify(pending));
    else localStorage.removeItem(PENDING_CODE);
  } catch {
    // Storage is off: the code still works until the page is reloaded.
  }
}

function recallCode() {
  try {
    pendingCode ??= JSON.parse(localStorage.getItem(PENDING_CODE));
  } catch {
    pendingCode = null;
  }
  const age = Date.now() - (pendingCode?.sentAt ?? 0);
  if (!(age >= 0 && age < CODE_LIFETIME_MS)) rememberCode(null);
  return pendingCode;
}

async function requestCode(email) {
  const data = await authPost('code', { email });
  rememberCode({ id: data.challenge_id, email, sentAt: Date.now() });
}

function showCodeStep() {
  $('signin-sent-to').textContent = pendingCode.email;
  showSignInStep('code');
  countDownResend();
  $('signin-code').focus();
}
let resendTimer = null;

async function getAuthMode() {
  if (!authMode) {
    try {
      const res = await fetch('/api/version', { cache: 'no-store' });
      authMode = (await res.json()).auth_mode ?? null;
    } catch {
      // Offline. Ask again next time rather than remembering a guess.
    }
  }
  return authMode;
}

/* Every API call goes through here. When a session has ended it asks the user
   to sign in and then sends the same request again, so a shot that was being
   saved is saved. In the other modes it is plain fetch. */
async function apiFetch(path, options) {
  const signInsBefore = signInsSoFar;
  // Says whose page this is, so the server can refuse it if another tab has
  // signed in as somebody else since.
  const sent = accountOwner
    ? { ...options, headers: { 'X-WCDA-Account': accountOwner, ...options?.headers } }
    : { ...options };
  if (options?.giveUpAfterMs) sent.signal = AbortSignal.timeout?.(options.giveUpAfterMs);
  // Without its query, which can hold what somebody typed.
  const what = `${options?.method ?? 'GET'} ${path.split('?')[0]}`;
  const started = Date.now();
  let res;
  try {
    res = await fetch(path, sent);
  } catch (err) {
    noteEvent('request', `${what} no answer`);
    // The browser's own words for this are "Load failed" or "Failed to fetch".
    throw new TypeError('No connection. Try again.', { cause: err });
  }
  const errorCode = res.ok ? '' : ` [${res.headers.get('X-Request-ID') ?? '-'}]`;
  noteEvent('request', `${what} ${res.status} ${Date.now() - started} ms${errorCode}`);
  if (res.ok) usedAccount = true;
  // Nothing was chosen to brew with. (A 409 can also mean another account.)
  if (res.status === 409 && !/^\/api\/(gear|equipment)/.test(path)) loadGear();
  if (res.status !== 401 || (await getAuthMode()) !== 'accounts') return res;
  // Someone may have signed in while this answer was on its way.
  if (signInsBefore === signInsSoFar) await signIn();
  return apiFetch(path, options);
}

/* One sign-in, however many requests are waiting for it. */
function signIn() {
  signInWait ??= new Promise((resolve) => {
    signInDone = resolve;
    showSignInStep('email');
    $('signin-email').value = accountEmail ?? '';
    showSignInLayer(true);
    if (recallCode()) showCodeStep();
    else $('signin-email').focus();
  });
  return signInWait;
}

/* The app stays as it was underneath, out of reach of taps and the keyboard. */
function showSignInLayer(open) {
  $('signin').classList.toggle('hidden', !open);
  for (const el of document.body.children) {
    if (el.id !== 'signin' && el.id !== 'toast') el.inert = open;
  }
}

function showSignInStep(step) {
  $('signin-email-form').hidden = step !== 'email';
  $('signin-code-form').hidden = step !== 'code';
  $('signin-email-error').textContent = '';
  $('signin-code-error').textContent = '';
  $('signin-code').value = '';
}

async function authPost(name, body) {
  const res = await fetch('/api/auth/' + name, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(getApiErrorMessage(data, 'Something went wrong. Try again.'));
  return data;
}

/* Run one step of a form: one tap at a time, and errors beside the field. */
async function runStep(button, errorEl, action) {
  if (button.disabled) return;
  button.disabled = true;
  errorEl.textContent = '';
  try {
    await action();
  } catch (err) {
    errorEl.textContent = err instanceof TypeError
      ? 'No connection. Try again.'
      : err.message;
  } finally {
    button.disabled = false;
  }
}

function countDownResend() {
  clearInterval(resendTimer);
  const button = $('btn-signin-resend');
  const until = pendingCode.sentAt + RESEND_AFTER_MS;
  const tick = () => {
    const left = Math.ceil((until - Date.now()) / 1000);
    button.disabled = left > 0;
    button.textContent = left > 0
      ? `Send again (${left} s)`
      : 'Send again';
    if (left <= 0) clearInterval(resendTimer);
  };
  resendTimer = setInterval(tick, 1000);
  tick();
}

on('signin-email-form', 'submit', (event) => {
  event.preventDefault();
  const email = $('signin-email').value.trim().toLowerCase();
  runStep($('btn-signin-send'), $('signin-email-error'), async () => {
    const recent = recallCode();
    // Back to the code that is already on its way, if it only just left.
    if (recent?.email !== email || Date.now() - recent.sentAt >= RESEND_AFTER_MS) {
      await requestCode(email);
    }
    showCodeStep();
  });
});

on('signin-code-form', 'submit', (event) => {
  event.preventDefault();
  const { id, email } = pendingCode;
  runStep($('btn-signin-verify'), $('signin-code-error'), async () => {
    await authPost('verify', { challenge_id: id, code: $('signin-code').value });
    rememberCode(null);
    rememberOwner(null);  // until the server says who this is
    if (usedAccount && email !== accountEmail) {
      // Another person's page. What is half-entered on it is not theirs to
      // save, so start over instead of sending the waiting requests again.
      location.reload();
      return;
    }
    accountEmail = email;
    signInsSoFar += 1;
    clearInterval(resendTimer);
    showSignInLayer(false);
    signInWait = null;
    signInDone();
  });
});

on('btn-signin-resend', 'click', () => {
  const { email } = pendingCode;
  runStep($('btn-signin-resend'), $('signin-code-error'), async () => {
    await requestCode(email);
    showToast('Sent again. Use the code in the newest e-mail.');
  }).then(() => {
    if (!$('signin-code-error').textContent) countDownResend();
  });
});

on('btn-signin-change', 'click', () => {
  showSignInStep('email');
  $('signin-email').focus();
});

/* ── Tab navigation ─────────────────────────────────────────────────────── */
const TAB_LOADERS = {
  'tab-home': () => loadRecents(),
  'tab-settings': () => { loadGear(); loadSettings(); loadAccount(); },
  'tab-recipe': () => {},
};

/* Switching tabs never touches coffee state — that is the point of keeping
   Recipe in the nav: you can detour to Settings and come back to your shot. */
function showTab(id, { push = true } = {}) {
  document.querySelectorAll('.tab-panel').forEach(p => {
    p.classList.toggle('active', p.id === id);
  });
  document.querySelectorAll('.nav-item').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === id);
  });
  currentTab = id;
  noteEvent('screen', id);
  (TAB_LOADERS[id] || (() => {}))();
  // Give the back gesture something to pop; without this it exits the app.
  if (push && history.state?.tab !== id) history.pushState({ tab: id }, '');
}

const wizardOpen = () => !$('shot-wizard').classList.contains('hidden');
const historyHere = () => ({ tab: currentTab, wiz: wizardOpen() ? wizStep : 0 });

/* Back closes what is on top first; it must not change the page under a dialog,
   or leave a shot that is being timed. Each wizard step has its own entry,
   added by the tap that opened it: browsers step over an entry that was put
   back without a tap, and a second back would then leave the app. */
window.addEventListener('popstate', (e) => {
  const dialog = [...document.querySelectorAll('.dialog-overlay:not(.hidden)')].at(-1);
  if (signInWait || dialog) {
    if (!signInWait) dismissDialog(dialog.id);
    history.pushState(historyHere(), '');
    return;
  }
  if (wizardOpen()) {
    if (savingShot) return;
    if (e.state?.wiz) { showWizStep(e.state.wiz); return; }
    closeShotWizard();
  }
  showTab(e.state?.tab || 'tab-home', { push: false });
});

/* ── Scan flow ──────────────────────────────────────────────────────────── */
const installHint = $('install-hint');
const isIos = /iP(ad|hone|od)/.test(navigator.userAgent);
const isStandalone = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone;
if (installHint && (isIos || window.location.protocol !== 'https:') && !isStandalone) {
  installHint.hidden = false;
}

/* Fill the coffee card from a profile — shared by both entrances. */
function renderCoffeeCard(profile) {
  if (!profile) return;
  $('result-name').textContent = profile.name || '—';
  $('result-roaster').textContent = profile.roaster || '—';

  const chipsEl = $('coffee-chips');
  if (!chipsEl) return;
  chipsEl.innerHTML = '';
  [
    profile.origin,
    profile.process,
    profile.roast_level,
    profile.roast_date ? `Roasted ${profile.roast_date}` : null,
  ].forEach((v) => {
    if (v && v !== 'Unknown') {
      const span = document.createElement('span');
      span.className = 'chip';
      span.textContent = v;
      chipsEl.appendChild(span);
    }
  });
}

/* The single path every recompute goes through: dose change, other gear,
   and refreshing after a shot. Sends bean_id when the coffee is in the
   library so the engine works from the real row. Only opening a coffee asks
   for Gemini's prose (explain); a recompute gets the template, because the
   numbers are the same either way and the wait is what the user notices. */
async function refreshRecommendation({ dose, silent = false, explain = false } = {}) {
  if (!currentBeanId && !currentCoffeeData) return false;
  const body = currentBeanId
    ? { bean_id: currentBeanId, dose_g: dose ?? null, explain }
    : { coffee_data: currentCoffeeData, dose_g: dose ?? null, explain };
  const turn = benchTurn;

  try {
    const res = await apiFetch('/api/recommendation', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (turn !== benchTurn) return false;
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not update recipe'));

    if (data.coffee_data) currentCoffeeData = data.coffee_data;
    renderRecipe(data);
    return true;
  } catch (err) {
    if (!silent && turn === benchTurn) showError('❌ ' + (err.message || 'Could not update recipe'));
    return false;
  }
}

/* ── Dial-in history ────────────────────────────────────────────────────── */
const BAND_LABELS = { in: 'In the band', long: 'Ran long', fast: 'Ran fast' };
const TASTE_LABELS = {
  very_sour: 'Very sour',
  sour: 'Sour',
  balanced: 'Balanced',
  bitter: 'Bitter',
  very_bitter: 'Very bitter',
};

/* One factual sentence about direction of travel, derived from the shots
   themselves — never invented, and silent when there is nothing to say. */
function historyNote(shots) {
  if (shots[0]?.choked) {
    const at = shots[0].grind_clicks;
    return at === null
      ? 'Your last shot choked. Log the grind setting too and the next recipe can stay clear of it.'
      : `Your last shot choked at ${at}, so the next recipe stays coarser than that.`;
  }
  const measured = shots.filter((s) => s.data_quality === 'measured');
  if (!measured.length) {
    return 'No measured shots yet. Log a grind, a time and how it tasted and '
      + 'the next recommendation is computed from it rather than from theory.';
  }
  if (measured.length === 1) {
    return 'One measured shot so far — the next one is what turns a starting '
      + 'guess into a calibration.';
  }
  const [latest, previous] = measured;
  if (latest.band === 'in') return 'Your last shot landed in the target band.';
  // The engine keeps a shot that tasted right wherever the clock landed, so
  // the note must not nag about a time it has already decided to repeat.
  if (latest.tasted_right) {
    return 'Your last shot tasted right — the cup is the target, not the clock.';
  }
  if (latest.band && latest.band === previous.band && !previous.tasted_right) {
    // `direction` comes from the server, which knows which way this grinder's
    // dial runs; a bigger number is not coarser on every grinder.
    const movedRight = (latest.band === 'long' && latest.direction === 'coarser')
      || (latest.band === 'fast' && latest.direction === 'finer');
    return movedRight
      ? `Two in a row ${latest.band === 'long' ? 'ran long' : 'ran fast'} — `
        + 'the last change went the right way, just not far enough.'
      : `Two in a row ${latest.band === 'long' ? 'ran long' : 'ran fast'}.`;
  }
  return '';
}

function renderHistory(shots) {
  const section = $('dial-in-history');
  const rows = $('history-rows');
  if (!section || !rows) return;

  if (!shots.length) { section.hidden = true; return; }
  section.hidden = false;
  rows.innerHTML = '';

  shots.forEach((shot) => {
    const measured = shot.data_quality === 'measured';
    const row = document.createElement('div');
    // A choked shot has no numbers but does move the next recipe.
    row.className = 'history-row' + (measured || shot.choked ? '' : ' is-unmeasured');
    // Outside the band but tasted right reads as a good shot, not a miss.
    const liked = shot.band && shot.band !== 'in' && shot.tasted_right;
    if (shot.band) row.dataset.band = liked ? 'liked' : shot.band;

    const when = new Date(shot.created_at).toLocaleDateString([], {
      month: 'short', day: 'numeric',
    });
    const delta = shot.delta_clicks
      ? `<span class="history-delta">${shot.delta_clicks > 0 ? '+' : '−'}${Math.abs(shot.delta_clicks)}</span>`
      : '';
    // A shot with no measurements is shown, not hidden: it is the only place
    // you learn why it did not move the recommendation.
    const verdict = measured
      ? (shot.band
        ? `<span class="chip chip-band">${escapeHtml(liked
          ? `${BAND_LABELS[shot.band]}, tasted right`
          : BAND_LABELS[shot.band])}</span>`
        : '')
      : `<span class="chip chip-guard">${shot.choked ? 'Choked' : 'Not measured'}</span>`;

    row.innerHTML = `
      <div class="history-when">
        <span class="log-label">${escapeHtml(when)}</span>
      </div>
      <div class="log-grid history-cells">
        <div><span class="log-label">Grind</span><span class="log-value">${
          shot.grind_clicks ?? '—'}${delta}</span></div>
        <div><span class="log-label">Time</span><span class="log-value">${
          shot.time_s ? escapeHtml(String(shot.time_s)) + ' s' : '—'}</span></div>
        <div><span class="log-label">Taste</span><span class="log-value">${
          shot.taste_axis ? escapeHtml(TASTE_LABELS[shot.taste_axis] || shot.taste_axis) : '—'}</span></div>
      </div>
      <div class="history-verdict">
        ${verdict}
        ${shot.astringent ? '<span class="chip chip-guard">Drying</span>' : ''}
        ${typeof shot.rating === 'number' ? `<span class="chip">${escapeHtml(String(shot.rating))}/5</span>` : ''}
        <button type="button" class="history-edit" aria-label="Correct the shot of ${escapeHtml(when)}">Edit</button>
      </div>
    `;
    // The whole row, not only its button, which is there for the keyboard.
    row.addEventListener('click', () => openShotDialog(shot));
    rows.appendChild(row);
  });

  const note = $('history-note');
  if (note) note.textContent = historyNote(shots);
}

async function loadHistory(beanId) {
  const section = $('dial-in-history');
  if (!beanId) { if (section) section.hidden = true; return; }
  const turn = benchTurn;
  try {
    const res = await apiFetch(`/api/beans/${beanId}/shots?limit=5`);
    const data = await res.json();
    if (turn !== benchTurn) return;
    if (!res.ok) throw new Error('history unavailable');
    renderHistory(data.shots || []);
  } catch {
    if (section && turn === benchTurn) section.hidden = true;   // never block the recipe on this
  }
}

/* ── Correcting a logged shot ───────────────────────────────────────────── */
let editingShot = null;

/* A row of buttons of which at most one is chosen; another tap takes it back. */
function pickedIn(groupId) {
  return document.querySelector(`#${groupId} .is-selected`)?.dataset.value ?? null;
}

function pickIn(groupId, value) {
  document.querySelectorAll(`#${groupId} .taste-btn`).forEach((b) => {
    b.classList.toggle('is-selected', b.dataset.value === String(value));
  });
}

['shot-taste', 'shot-rating'].forEach((groupId) => {
  on(groupId, 'click', (e) => {
    const value = e.target.closest('.taste-btn')?.dataset.value;
    if (value) pickIn(groupId, value === pickedIn(groupId) ? null : value);
  });
});

function openShotDialog(shot) {
  editingShot = shot;
  const when = new Date(shot.created_at).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
  $('shot-dialog-which').textContent =
    `${when} · grind ${shot.grind_clicks ?? shot.grind_setting} · ${shot.dose_g} g in`;
  $('shot-yield').value = shot.yield_g ?? '';
  $('shot-time').value = shot.time_s ?? '';
  pickIn('shot-taste', shot.taste_axis);
  pickIn('shot-rating', shot.rating);
  $('shot-astringent').checked = Boolean(shot.astringent);
  $('shot-choked').checked = shot.choked;
  $('shot-outcome').hidden = shot.choked;
  openDialog('shot-dialog');
}

/* Change or delete the open shot, then bring the history and the recipe on
   screen up to date: both were worked out from it. */
async function sendShotChange(options, done) {
  const shot = editingShot;
  const buttons = [$('btn-shot-save'), $('btn-shot-delete')];
  if (!shot || buttons[0].disabled) return;
  const turn = benchTurn;
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const res = await apiFetch(`/api/shots/${shot.id}`, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not save'));
    if (editingShot === shot) closeDialog('shot-dialog');
    showToast(done);
    if (turn !== benchTurn) return;
    loadHistory(currentBeanId);
    await refreshRecommendation({ dose: currentScanDose() });
  } catch (err) {
    showError('❌ ' + (err.message || 'Could not save'));
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

function saveShotChange() {
  const typed = ['shot-yield', 'shot-time'].map((id) => $(id).value.trim());
  const [yieldG, timeS] = typed.map(parseDecimal);
  const choked = $('shot-choked').checked;
  // Said here, because a mistyped number would otherwise be stored as "not
  // measured" and quietly take the shot out of the grind maths.
  if (!choked && [yieldG, timeS].some((n, i) => typed[i] && !(n > 0))) {
    showToast('Check the weight and the time: only numbers above zero');
    return;
  }
  const rating = pickedIn('shot-rating');
  sendShotChange({
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      yield_g: Number.isFinite(yieldG) ? yieldG : null,
      time_s: Number.isFinite(timeS) ? timeS : null,
      taste_axis: pickedIn('shot-taste'),
      astringent: $('shot-astringent').checked,
      rating: rating === null ? null : Number(rating),
      choked,
    }),
  }, 'Shot corrected');
}

on('shot-choked', 'change', (e) => { $('shot-outcome').hidden = e.target.checked; });
on('btn-shot-save', 'click', () => saveShotChange());
on('btn-shot-cancel', 'click', () => closeDialog('shot-dialog'));
on('btn-shot-delete', 'click', () => {
  if (!window.confirm('Delete this shot? The coffee stays.')) return;
  sendShotChange({ method: 'DELETE' }, 'Shot deleted');
});

function setLoadingCopy(title, sub) {
  const t = $('loading-text');
  const s = $('loading-sub');
  if (t) t.textContent = title;
  if (s) s.textContent = sub;
}

/* Journey 2: pick up a coffee already in the library. */
async function openBean(entry) {
  clearCoffee();
  currentBeanId = Number(entry.bean_id);
  showTab('tab-recipe');
  setLoadingCopy('Working out your recipe…', 'Using your shots on this bag');
  showPanel('scan-loading');

  const turn = benchTurn;
  const ok = await refreshRecommendation({ dose: null, explain: true });
  if (turn !== benchTurn) return;
  if (!ok) {
    clearCoffee();
    showPanel('recipe-empty');
    showTab('tab-home');
    return;
  }
  renderCoffeeCard(currentCoffeeData);
  showRecipeDose(currentCoffeeData);
  loadHistory(currentBeanId);
  showPanel('recipe-view');
}

/* A phone photo is often 5 to 12 MB: slow to send away from home, and over the
   server's limit of 8. The writing on a bag reads just as well at this size.
   Whatever cannot be made smaller is sent as it is. */
const SHRINK_ABOVE_BYTES = 2 * 1024 * 1024;
const SENT_PHOTO_SIDE = 3000;

async function smallerPhoto(file) {
  if (file.size <= SHRINK_ABOVE_BYTES) return file;
  try {
    const photo = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const scale = Math.min(1, SENT_PHOTO_SIDE / Math.max(photo.width, photo.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(photo.width * scale);
    canvas.height = Math.round(photo.height * scale);
    const page = canvas.getContext('2d');
    // A JPEG has no transparency, and black would swallow the text.
    page.fillStyle = '#fff';
    page.fillRect(0, 0, canvas.width, canvas.height);
    page.drawImage(photo, 0, 0, canvas.width, canvas.height);
    photo.close();
    const smaller = await new Promise((done) => { canvas.toBlob(done, 'image/jpeg', 0.88); });
    return smaller && smaller.size < file.size ? smaller : file;
  } catch {
    return file;
  }
}

/* Journey 1: a scanned bag, usually one we have never seen. */
async function analyzeFile(file) {
  clearCoffee();
  showTab('tab-recipe');
  setLoadingCopy('Reading the bag…', 'Then working out a starting recipe');
  showPanel('scan-loading');

  const turn = benchTurn;

  try {
    const form = new FormData();
    form.append('file', await smallerPhoto(file), 'bag.jpg');
    const res = await apiFetch('/api/analyze', { method: 'POST', body: form });
    const data = await res.json().catch(() => ({}));
    if (turn !== benchTurn) {
      if (res.ok) showToast('You opened another coffee, so the scan was dropped.', 5000);
      return;
    }
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'The scan did not work. Try again.'));

    currentCoffeeData = data.coffee_data;
    currentBeanId = data.coffee_data?.bean_id ?? null;
    currentImageName = data.coffee_data?.image_name ?? null;
    renderCoffeeCard(currentCoffeeData);
    renderRecipe(data);
    showRecipeDose(currentCoffeeData);
    if (data.library_match) showKnownCoffee(data.library_match.new_roast_date);

    loadHistory(currentBeanId);
    showPanel('recipe-view');
  } catch (err) {
    if (turn !== benchTurn) return;
    clearCoffee();
    showPanel('recipe-empty');
    showTab('tab-home');
    showError('❌ ' + (err.message || 'Something went wrong'));
  }
}

async function recalcForDose() {
  if (!currentBeanId && !currentCoffeeData) return;
  const dose = currentScanDose();
  if (dose === null) { showToast('Enter a valid dose'); return; }

  const btn = $('btn-recalc');
  const prevLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Updating…';
  try {
    const ok = await refreshRecommendation({ dose });
    if (ok) {
      // The basket guardrail can move the dose; show what the recipe is for.
      const used = Number(currentCoffeeData?.preferred_dose_g) || dose;
      $('scan-dose-input').value = String(used);
      $('dose-adjust-hint').textContent = used === dose
        ? `Recipe updated for ${used} g.`
        : `Recipe updated for ${used} g — ${dose} g doesn't fit your basket.`;
      showToast(`Recipe updated for ${used} g`);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = prevLabel;
  }
}

/* ── Flow wiring ───────────────────────────────────────────────────────── */
document.querySelectorAll('.nav-item').forEach((btn) => {
  btn.addEventListener('click', () => showTab(btn.dataset.tab));
});

on('file-input', 'change', async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  e.target.value = '';          // reset so the same file can be re-selected
  await analyzeFile(file);
});

on('scan-dose-input', 'input', () => {
  const dose = currentScanDose();
  if (currentCoffeeData && dose !== null) currentCoffeeData.preferred_dose_g = dose;
});

on('btn-recalc', 'click', () => recalcForDose());

on('btn-scan-again', 'click', () => {
  clearCoffee();
  showPanel('recipe-empty');
  showTab('tab-home');
});

on('btn-go-home', 'click', () => showTab('tab-home'));

// Straight back to the recipe for another shot on the same coffee.
on('btn-log-another', 'click', () => showPanel('recipe-view'));

on('btn-new-scan', 'click', () => {
  clearCoffee();
  showPanel('recipe-empty');
  showTab('tab-home');
});

/* ── Coffees & settings wiring ─────────────────────────────────────────── */
on('btn-add-log', 'click', () => openRecordEditor());
on('btn-save-record', 'click', () => saveRecordFromForm());
on('btn-add-separately', 'click', () => saveRecordFromForm({ ifExists: 'add' }));
on('btn-open-existing', 'click', () => openExistingFromForm());
on('btn-use-roast-date', 'click', () => useOfferedRoastDate());
// The question was about what was typed then; changing it asks again on save.
on('log-editor-dialog', 'input', () => showExistingInForm(null));
on('btn-cancel-record', 'click', () => closeRecordEditor());
GEAR_SLOTS.forEach((slot) => {
  ['gear', 'settings'].forEach((place) => {
    on(`${place}-${slot}`, 'change', (event) => pickGear(slot, Number(event.target.value)));
  });
});
on('btn-add-grinder', 'click', () => openEquipmentForm('grinder'));
on('btn-add-machine', 'click', () => openEquipmentForm('espresso_machine'));
on('btn-gear-add-grinder', 'click', () => openEquipmentForm('grinder'));
on('btn-gear-add-machine', 'click', () => openEquipmentForm('espresso_machine'));
on('gear-chip', 'click', async () => {
  if (!gearLoaded) await loadGear();
  if (gearLoaded) openGearDialog();
});
on('btn-gear-done', 'click', () => finishGearDialog());
on('btn-fit-view', 'click', () => openFitView());
on('btn-close-fit', 'click', () => closeDialog('fit-dialog'));
fitBindProbe();
on('btn-save-equipment', 'click', () => saveEquipmentFromForm());
on('btn-look-up', 'click', () => lookUpDetails());
['brand', 'model'].forEach((name) => on(`equipment-form-${name}`, 'input', () => forgetLookUp()));
on('equipment-form-temp-controllable', 'change', () => { heatTouched = true; });
on('btn-delete-equipment', 'click', () => deleteEquipment());
on('btn-close-equipment', 'click', () => closeDialog('equipment-dialog'));

/* Human "3 days ago" for the card — precise dates are noise here; what matters
   is whether this is the bag you're working through. Counts calendar days, so
   last night's shot is yesterday's, not today's. */
function relativeDay(iso) {
  if (!iso) return 'Not brewed yet';
  const then = new Date(iso);
  const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((midnight(new Date()) - midnight(then)) / 86400000);
  if (days <= 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days < 30) return `${days} days ago`;
  return then.toLocaleDateString('en', { month: 'short', day: 'numeric' });
}

/* YYYY-MM-DD in the phone's own timezone, which is what a date input wants. */
function localIsoDate(d) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function daysSinceRoast(iso) {
  if (!iso) return null;
  return Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
}

/* The last list the server sent. Kept so that switching gear can redraw the
   cards, and so that a failed refresh leaves them on screen. */
let cachedCoffees = null;
let recentsRequest = 0;
let menuBean = null;

/* Bean fields are free text, and both the scan and the form can leave
   "Unknown" in them. A blank says the same without shouting. */
function known(value) {
  const text = String(value || '').trim();
  return /^unknown( origin)?$/i.test(text) ? '' : text;
}

/* "Kingrinder K6", spelled the way /api/logs spells latest_log.grinder. */
function activeGrinderName() {
  return currentGear.grinder ? gearName(currentGear.grinder) : null;
}

async function loadRecents() {
  const list = $('recent-list');
  if (!list) return;
  const request = ++recentsRequest;
  if (!cachedCoffees) list.innerHTML = '<div class="logs-empty">Loading your coffees…</div>';

  try {
    const response = await apiFetch('/api/logs?limit=50');
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) throw new Error(getApiErrorMessage(data, 'Failed to load coffees'));
    if (request !== recentsRequest) return;
    cachedCoffees = data.entries || [];
    renderRecents();
  } catch (err) {
    if (request !== recentsRequest) return;
    if (cachedCoffees) showError('⚠️ Could not refresh your coffees');
    else list.innerHTML = `<div class="logs-empty">${escapeHtml(err.message || 'Could not load coffees')}</div>`;
  }
}

function renderRecents() {
  const list = $('recent-list');
  if (!list || !cachedCoffees) return;
  if (!cachedCoffees.length) {
    list.innerHTML = '<div class="logs-empty">No coffees yet. Scan a bag to get started.</div>';
    return;
  }
  list.replaceChildren(...cachedCoffees.map(beanCard));
}

/* The name is the button and its ::after covers the card, so the whole card
   opens the coffee while the ⋯ stays a separate control beside it. */
function beanCard(entry) {
  const latest = entry.latest_log;
  const origin = known(entry.origin);
  const flags = flagsForOrigin(origin);
  const roast = known(entry.roast_level);
  const rested = daysSinceRoast(entry.roast_date);
  // A grind number means something on one grinder only.
  const grind = latest && latest.grinder === activeGrinderName() ? known(latest.grind_setting) : '';

  const about = [
    roast && (/roast/i.test(roast) ? roast : `${roast} roast`),
    known(entry.roaster),
  ].filter(Boolean).join(' · ');
  const when = [
    relativeDay(entry.last_brewed_at),
    rested !== null && rested >= 0 && `${rested} day${rested === 1 ? '' : 's'} off roast`,
  ].filter(Boolean).join(' · ');

  const card = document.createElement('article');
  card.className = 'bean-card';
  card.innerHTML = `
    ${originArtwork(flags, entry.bean_name)}
    <div class="bean-card-top">
      <span class="bean-origin">${flags.length === 1 ? `${flags[0]} ` : ''}${escapeHtml(origin)}</span>
      <button class="bean-more" type="button" aria-haspopup="dialog" aria-label="More for ${escapeHtml(entry.bean_name)}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="M5 12h.01M12 12h.01M19 12h.01"/></svg>
      </button>
    </div>
    <div class="bean-card-foot">
      <div class="bean-text">
        <h3 class="bean-name"><button class="bean-open" type="button">${escapeHtml(entry.bean_name)}</button></h3>
        ${about ? `<p class="bean-line">${escapeHtml(about)}</p>` : ''}
        <p class="bean-line">${escapeHtml(when)}</p>
      </div>
      ${grind ? `<p class="bean-grind"><span class="bean-grind-value${grind.length > 5 ? ' is-long' : ''}">${escapeHtml(grind)}</span> last grind</p>` : ''}
    </div>
  `;
  card.querySelector('.bean-open').addEventListener('click', () => openBean(entry));
  card.querySelector('.bean-more').addEventListener('click', () => openBeanMenu(entry));
  return card;
}

function openBeanMenu(entry) {
  menuBean = entry;
  $('bean-menu-title').textContent = entry.bean_name;
  $('bean-menu-roaster').textContent = known(entry.roaster);
  $('btn-bean-photo').hidden = !entry.latest_log?.image_url;
  openDialog('bean-menu-dialog');
}

function pickFromBeanMenu(action) {
  const entry = menuBean;
  closeDialog('bean-menu-dialog');
  if (entry) action(entry);
}
on('btn-bean-photo', 'click', () => pickFromBeanMenu((entry) => openPhotoViewer(entry.latest_log.image_url)));
on('btn-bean-edit', 'click', () => pickFromBeanMenu(openRecordEditor));
on('btn-bean-delete', 'click', () => pickFromBeanMenu(deleteRecord));

/* ── Pull to refresh ───────────────────────────────────────────────────── */
/* The installed app has no browser chrome, so nothing else offers a reload.
   Only a pull that starts at the very top counts, and only while no dialog is
   open; the direction of the first move decides whether it is ours. */
const PULL_TRIGGER = 60;    // px of travel on screen; the finger moves twice that
const PULL_MAX = 96;

function wirePullToRefresh() {
  const panel = $('tab-home');
  const strip = $('pull-refresh');
  if (!panel || !strip) return;

  let start = null;      // where the finger went down, while the pull may be ours
  let pulling = false;
  let distance = 0;
  let refreshing = false;

  const show = (px) => {
    distance = px;
    strip.style.setProperty('--pull', `${px}px`);
    strip.style.setProperty('--turn', `${px * 3}deg`);
  };

  panel.addEventListener('touchstart', (e) => {
    const [t] = e.touches;
    const ours = e.touches.length === 1 && !refreshing && panel.scrollTop <= 0
      && !document.body.classList.contains('modal-open');
    start = ours ? { x: t.clientX, y: t.clientY } : null;
    if (pulling) { pulling = false; strip.classList.remove('is-pulling'); show(0); }
  }, { passive: true });

  panel.addEventListener('touchmove', (e) => {
    if (!start) return;
    const [t] = e.touches;
    const dx = t.clientX - start.x;
    const dy = t.clientY - start.y;
    if (!pulling) {
      if (!dx && !dy) return;
      if (dy <= Math.abs(dx)) { start = null; return; }
      pulling = true;
      strip.classList.add('is-pulling');
    }
    if (e.cancelable) e.preventDefault();
    show(Math.min(PULL_MAX, Math.max(0, dy / 2)));
  }, { passive: false });

  const release = async (e) => {
    start = null;
    if (!pulling) return;
    pulling = false;
    strip.classList.remove('is-pulling');
    if (e.type === 'touchcancel' || distance < PULL_TRIGGER) { show(0); return; }

    refreshing = true;
    show(PULL_TRIGGER);
    strip.classList.add('is-refreshing');
    // On a fast network the reload is over before the eye has seen it start.
    await Promise.all([loadRecents(), new Promise((done) => setTimeout(done, 500))]);
    strip.classList.remove('is-refreshing');
    refreshing = false;
    show(0);
  };
  panel.addEventListener('touchend', release);
  panel.addEventListener('touchcancel', release);
}
wirePullToRefresh();

/* Where a value the nightly lookup filled in came from. Built with DOM calls:
   the address is a stranger's. */
function renderLookupSources(box, entry) {
  if (!box) return;
  box.textContent = '';
  const found = Object.entries(entry?.looked_up || {});
  box.hidden = !found.length;
  found.forEach(([field, url]) => {
    let host;
    try { host = new URL(url); } catch { return; }
    if (host.protocol !== 'https:' && host.protocol !== 'http:') return;
    const line = document.createElement('span');
    line.textContent = `${field === 'process' ? 'Process' : 'Roast level'} found online: `;
    const link = document.createElement('a');
    link.href = host.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = host.hostname.replace(/^www\./, '');
    link.addEventListener('click', (e) => e.stopPropagation());
    link.addEventListener('keydown', (e) => e.stopPropagation());
    line.appendChild(link);
    box.appendChild(line);
  });
}

function openRecordEditor(entry = null) {
  editingBeanId = entry ? Number(entry.bean_id) : null;
  showExistingInForm(null);
  $('log-editor-title').textContent = editingBeanId ? 'Edit Record' : 'Add Record';

  $('form-roaster').value = entry?.roaster || '';
  $('form-name').value = entry?.bean_name || '';
  $('form-origin').value = entry?.origin || '';
  $('form-process').value = entry?.process || '';
  $('form-roast-level').value = entry?.roast_level || '';
  // The scan can misread the date; this is where it gets put right.
  $('form-roast-date').value = entry?.roast_date || '';
  $('form-roast-date').max = localIsoDate(new Date());
  renderLookupSources($('form-lookup-sources'), entry);
  $('form-grind-setting').value = entry?.latest_log?.grind_setting || '';
  $('form-dose').value = entry?.latest_log?.dose_g ?? '';
  $('form-yield').value = entry?.latest_log?.yield_g ?? '';
  $('form-time').value = entry?.latest_log?.time_s ?? '';
  $('form-rating').value = entry?.latest_log?.rating ?? '';
  $('form-notes').value = entry?.latest_log?.tasting_notes || '';

  openDialog('log-editor-dialog');
}

function closeRecordEditor() {
  editingBeanId = null;
  closeDialog('log-editor-dialog');
}

/* The coffee being added is already in the library: open that one, or add a
   second one on purpose. `saved` is the server's answer, null to clear. */
let existingBeanId = null;

function showExistingInForm(saved) {
  existingBeanId = saved ? Number(saved.bean_id) : null;
  const box = $('form-existing');
  if (!box) return;
  box.hidden = !saved;
  $('btn-save-record').hidden = Boolean(saved);
  if (!saved) return;
  const { name, roaster, shots_count: shots } = saved.existing;
  const typedShot = ['form-grind-setting', 'form-dose', 'form-yield', 'form-time', 'form-rating', 'form-notes']
    .some((id) => $(id).value.trim());
  $('form-existing-text').textContent =
    `You already have ${name} from ${roaster}, with ${shots} ${shots === 1 ? 'shot' : 'shots'}.`
    + (typedShot ? ' Opening it discards the dial-in you typed here.' : '');
}

async function openExistingFromForm() {
  const beanId = existingBeanId;
  if (!beanId) return;
  const typedDate = $('form-roast-date').value || null;
  closeRecordEditor();
  await openBean({ bean_id: beanId });
  if (currentBeanId !== beanId || !currentCoffeeData) return;
  showKnownCoffee(typedDate !== currentCoffeeData.roast_date ? typedDate : null);
}

async function saveRecordFromForm({ ifExists = 'ask' } = {}) {
  const payload = {
    roaster: $('form-roaster').value.trim(),
    name: $('form-name').value.trim(),
    origin: $('form-origin').value.trim(),
    process: $('form-process').value.trim(),
    roast_level: $('form-roast-level').value.trim(),
    roast_date: $('form-roast-date').value || null,
    log: {
      grind_setting: $('form-grind-setting').value.trim() || null,
      dose_g: parseNullableNumber($('form-dose').value),
      yield_g: parseNullableNumber($('form-yield').value),
      time_s: parseNullableInt($('form-time').value),
      rating: parseNullableInt($('form-rating').value),
      tasting_notes: $('form-notes').value.trim() || null,
    },
  };

  if (!payload.roaster || !payload.name || !payload.origin || !payload.process || !payload.roast_level) {
    showToast('Please fill bean details first');
    return;
  }

  if (!editingBeanId) payload.if_exists = ifExists;

  try {
    const url = editingBeanId ? `/api/logs/${editingBeanId}` : '/api/logs/manual';
    const method = editingBeanId ? 'PUT' : 'POST';
    const res = await apiFetch(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Save failed'));
    if (data.existing) {
      showExistingInForm(data);
      return;
    }

    closeRecordEditor();
    await loadRecents();
    showToast('Record saved');
  } catch (err) {
    showError('❌ ' + (err.message || 'Could not save record'));
  }
}

async function deleteRecord(entry) {
  const beanId = Number(entry?.bean_id);
  if (!beanId) return;
  if (!window.confirm(`Delete ${entry.roaster} ${entry.bean_name}?`)) return;

  try {
    const res = await apiFetch(`/api/logs/${beanId}`, { method: 'DELETE' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Delete failed'));
    // If the deleted coffee is the one on the bench, take it off.
    if (currentBeanId === beanId) {
      clearCoffee();
      showPanel('recipe-empty');
    }
    await loadRecents();
    showToast('Record deleted');
  } catch (err) {
    showError('❌ ' + (err.message || 'Could not delete record'));
  }
}

/* ── Origin artwork ─────────────────────────────────────────────────────────
   Each coffee gets a stylised highland scene in the colours of its origin's
   flag. The drawing is a pure function of origin and name, so a coffee always
   looks the same - no fetching, no caching, works offline. */

// Coffee-growing origins -> flag emoji. Regions map to their country so
// "Ethiopia Yirgacheffe" and "Yirgacheffe" both resolve.
const ORIGIN_FLAGS = [
  ['ethiopia', '🇪🇹'], ['yirgacheffe', '🇪🇹'], ['sidamo', '🇪🇹'], ['guji', '🇪🇹'],
  ['kenya', '🇰🇪'], ['tanzania', '🇹🇿'], ['rwanda', '🇷🇼'], ['burundi', '🇧🇮'],
  ['uganda', '🇺🇬'], ['congo', '🇨🇩'], ['malawi', '🇲🇼'], ['zambia', '🇿🇲'],
  ['colombia', '🇨🇴'], ['huila', '🇨🇴'], ['nariño', '🇨🇴'], ['narino', '🇨🇴'],
  ['brazil', '🇧🇷'], ['brasil', '🇧🇷'], ['cerrado', '🇧🇷'], ['mogiana', '🇧🇷'],
  ['peru', '🇵🇪'], ['bolivia', '🇧🇴'], ['ecuador', '🇪🇨'], ['venezuela', '🇻🇪'],
  ['guatemala', '🇬🇹'], ['antigua', '🇬🇹'], ['huehuetenango', '🇬🇹'],
  ['costa rica', '🇨🇷'], ['tarrazu', '🇨🇷'], ['tarrazú', '🇨🇷'],
  ['nicaragua', '🇳🇮'], ['honduras', '🇭🇳'], ['el salvador', '🇸🇻'],
  ['panama', '🇵🇦'], ['panamá', '🇵🇦'], ['mexico', '🇲🇽'], ['méxico', '🇲🇽'],
  ['chiapas', '🇲🇽'], ['jamaica', '🇯🇲'], ['cuba', '🇨🇺'], ['haiti', '🇭🇹'],
  ['dominican', '🇩🇴'], ['indonesia', '🇮🇩'], ['sumatra', '🇮🇩'],
  ['java', '🇮🇩'], ['sulawesi', '🇮🇩'], ['bali', '🇮🇩'], ['flores', '🇮🇩'],
  ['papua', '🇵🇬'], ['new guinea', '🇵🇬'], ['timor', '🇹🇱'],
  ['vietnam', '🇻🇳'], ['viet nam', '🇻🇳'], ['india', '🇮🇳'], ['mysore', '🇮🇳'],
  ['thailand', '🇹🇭'], ['laos', '🇱🇦'], ['china', '🇨🇳'], ['yunnan', '🇨🇳'],
  ['philippines', '🇵🇭'], ['yemen', '🇾🇪'], ['hawaii', '🇺🇸'], ['kona', '🇺🇸'],
];

/* Hue, saturation, and how light the tone sits against its neighbours. Flag
   colours, but dulled to the range the rest of the app lives in. */
const TONES = {
  blue: [220, 38, 1.05], sky: [206, 40, 1.2], green: [141, 31, 0.92],
  yellow: [44, 46, 0.9], orange: [26, 48, 0.95], red: [4, 44, 1],
  black: [30, 12, 0.55], white: [208, 16, 1.3], dusk: [262, 16, 0.95],
  slate: [216, 16, 0.75],
  // Suns.
  gold: [47, 72, 62], pale: [24, 40, 78], ember: [14, 60, 58],
};
/* Sky, sun, then the ridges from far to near. The far ridge is the one a
   blend borrows, so it carries the country's most telling colour. */
const FLAG_SCENES = {
  '🇪🇹': 'blue gold green yellow red', '🇰🇪': 'red pale green red black',
  '🇹🇿': 'sky gold green black green', '🇷🇼': 'sky gold yellow green green',
  '🇧🇮': 'red pale green white green', '🇺🇬': 'yellow gold red black black',
  '🇨🇩': 'sky gold red yellow blue', '🇲🇼': 'black ember red green green',
  '🇿🇲': 'green ember orange red black', '🇨🇴': 'blue gold yellow blue red',
  '🇧🇷': 'blue gold green green green', '🇵🇪': 'red pale white red red',
  '🇧🇴': 'red gold yellow green green', '🇪🇨': 'yellow gold blue blue red',
  '🇻🇪': 'yellow gold blue red red', '🇬🇹': 'sky pale white sky white',
  '🇨🇷': 'blue pale red red blue', '🇳🇮': 'sky pale white sky sky',
  '🇭🇳': 'sky pale sky white sky', '🇸🇻': 'blue pale white blue blue',
  '🇵🇦': 'blue pale white red blue', '🇲🇽': 'green pale white red red',
  '🇯🇲': 'green gold yellow black green', '🇨🇺': 'blue pale red white blue',
  '🇭🇹': 'blue pale blue red red', '🇩🇴': 'blue pale white red red',
  '🇮🇩': 'red pale red white white', '🇵🇬': 'red gold yellow black black',
  '🇹🇱': 'red gold black yellow red', '🇻🇳': 'red gold red red yellow',
  '🇮🇳': 'orange pale orange white green', '🇹🇭': 'red pale white blue blue',
  '🇱🇦': 'red pale blue blue red', '🇨🇳': 'red gold red red red',
  '🇵🇭': 'blue gold red white red', '🇾🇪': 'red pale white black black',
  '🇺🇸': 'blue pale white red blue',
};
const DUSK_SCENE = 'dusk ember dusk dusk dusk';

/* Every country an origin names, in the order it names them. */
function flagsForOrigin(origin) {
  const text = String(origin || '').toLowerCase();
  const found = ORIGIN_FLAGS
    .map(([needle, flag]) => ({ flag, at: text.indexOf(needle) }))
    .filter(({ at }) => at >= 0)
    .sort((a, b) => a.at - b.at);
  return [...new Set(found.map(({ flag }) => flag))];
}

function sceneFor(flags) {
  if (!flags.length) return DUSK_SCENE.split(' ');
  if (flags.length === 1) return FLAG_SCENES[flags[0]].split(' ');
  // A blend: a neutral sky and one ridge from each of up to three countries.
  const ridges = [0, 1, 2].map((i) => FLAG_SCENES[flags[i % Math.min(3, flags.length)]].split(' ')[2]);
  return ['slate', 'gold', ...ridges];
}

// FNV-1a: small, stable, and well spread for short strings.
function hashString(value) {
  let h = 2166136261;
  const text = String(value || '').toLowerCase().trim();
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

let artworkCount = 0;

function originArtwork(flags, name) {
  const W = 400;
  const H = 120;
  const h = hashString(name);
  // Two coffees from one country share the colours, never the skyline.
  const sunX = 200 + ((h >>> 5) % 120);
  const sunY = 30 + ((h >>> 11) % 16);
  const seed = ((h >>> 3) % 1000) / 100;
  const uid = `oa${++artworkCount}`;

  const [sky, sun, ...ridges] = sceneFor(flags);
  const tone = (key, light) => {
    const [hue, sat, lift] = TONES[key];
    return `hsl(${hue} ${sat}% ${(light * lift).toFixed(1)}%)`;
  };
  const glow = `hsl(${TONES[sun][0]} ${TONES[sun][1]}% ${TONES[sun][2]}%)`;

  // Ridge lines: two sine components so the skyline is irregular, not a wave.
  const ridge = (base, amp, phase) => {
    const y = (x) =>
      base - amp * (0.62 * Math.sin((x / W) * 5.2 + phase) +
                    0.38 * Math.sin((x / W) * 11.3 + phase * 1.9));
    const pts = [];
    for (let x = 0; x <= W; x += 10) pts.push(`${x},${y(x).toFixed(1)}`);
    return `M0,${H} L${pts.join(' L')} L${W},${H} Z`;
  };

  return `
    <svg class="bean-art" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMax slice" aria-hidden="true">
      <defs>
        <linearGradient id="${uid}s" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${tone(sky, 28)}"/>
          <stop offset="100%" stop-color="${tone(sky, 15)}"/>
        </linearGradient>
        <radialGradient id="${uid}g">
          <stop offset="0%" stop-color="${glow}" stop-opacity=".62"/>
          <stop offset="45%" stop-color="${glow}" stop-opacity=".24"/>
          <stop offset="100%" stop-color="${glow}" stop-opacity="0"/>
        </radialGradient>
      </defs>
      <rect width="${W}" height="${H}" fill="url(#${uid}s)"/>
      <circle cx="${sunX}" cy="${sunY}" r="44" fill="url(#${uid}g)"/>
      <path d="${ridge(66, 24, seed * 1.3)}"      fill="${tone(ridges[0], 26)}"/>
      <path d="${ridge(86, 18, seed * 2.1 + 2)}"  fill="${tone(ridges[1], 17)}"/>
      <path d="${ridge(106, 12, seed * 1.7 + 4)}" fill="${tone(ridges[2], 10)}"/>
    </svg>
  `;
}

/* Full-screen photo viewer. Shows the photo at its own aspect ratio; the
   overlay is a .dialog-overlay so Escape / backdrop-tap / scroll-lock all
   come from the shared dialog handling. */
function openPhotoViewer(src, alt) {
  const img = $('photo-viewer-img');
  img.src = src;
  img.alt = alt || 'Coffee bag photo';
  openDialog('photo-viewer');
}

function closePhotoViewer() {
  closeDialog('photo-viewer');
  // Drop the decoded image so a big JPEG is not held in memory while closed.
  setTimeout(() => {
    if ($('photo-viewer').classList.contains('hidden')) $('photo-viewer-img').removeAttribute('src');
  }, 250);
}

on('btn-close-photo', 'click', () => closePhotoViewer());

/* Decimal fields are type="text" inputmode="decimal", not type="number": a
   phone set to a comma locale (hu, de, ...) offers only "," on that keypad,
   and a number input then reads back as "" or a truncated value. So both
   separators are accepted here. Returns NaN for blank or unparseable text. */
function parseDecimal(value) {
  const v = String(value ?? '').trim().replace(',', '.');
  return v ? Number(v) : NaN;
}

function parseNullableNumber(value) {
  const n = parseDecimal(value);
  return Number.isFinite(n) ? n : null;
}

function parseNullableInt(value) {
  const v = String(value ?? '').trim();
  if (!v) return null;
  const n = Number.parseInt(v, 10);
  return Number.isNaN(n) ? null : n;
}

/* ── Rendering the recipe ───────────────────────────────────────────────── */
/* Numbers come from data.recipe as labelled fields; the prose sits underneath
   as explanation. Every clamp the engine applied is shown as a chip rather
   than silently changing what was asked for. */
const GUARDRAIL_LABELS = {
  grind_channeling_floor: 'Held back from finer — channeling',
  grind_channeling_warning: 'Possible channeling — watch it',
  grind_finer_than_best: 'Held near what has worked',
  grind_hardware_min: 'At the lowest number on your dial',
  grind_hardware_max: 'At the highest number on your dial',
  grind_choked: 'Kept coarser — it choked',
  grind_snapped_to_step: 'Rounded to a real click',
  dose_basket_capacity: 'Fitted to your basket',
  dose_plausible_range: 'Dose clamped',
  ratio_out_of_band: 'Ratio pulled into range',
  yield_below_dose_rejected: 'Yield looked mis-logged',
  temp_not_controllable: 'Your machine’s temp is fixed',
  temp_machine_range: 'Temp clamped to your machine',
};

const STEP_LABELS = {
  experiment: 'Small experiment',
  return_to_best: 'Back to your best shot',
};

/* The number tiles, shared by the engine's recipe and the AI card. */
function renderRecipeGrid(grid, r) {
  grid.innerHTML = '';
  if (!r) return;
  const fields = [
    ['Grind', r.grind_clicks !== null && r.grind_clicks !== undefined ? r.grind_clicks : '—'],
    ['Dose', r.dose_g != null ? `${r.dose_g} g` : '—'],
    ['Out', r.yield_g != null ? `${r.yield_g} g` : '—'],
    ['Time', r.target_time_s == null ? '—'
      : r.target_time_lo_s != null && r.target_time_lo_s !== r.target_time_s
        ? `${r.target_time_lo_s}–${r.target_time_s} s`
        : `${r.target_time_s} s`],
  ];
  if (r.brew_temp_c != null) fields.push(['Temp', `${r.brew_temp_c} °C`]);
  if (r.preinfusion_s != null) fields.push(['Pre-inf', `${r.preinfusion_s} s`]);
  if (r.pause_s != null) fields.push(['Rest', `${r.pause_s} s`]);
  fields.forEach(([label, value]) => {
    const cell = document.createElement('div');
    cell.className = 'recipe-cell';
    cell.innerHTML = `<span class="recipe-label"></span><span class="recipe-value"></span>`;
    cell.querySelector('.recipe-label').textContent = label;
    cell.querySelector('.recipe-value').textContent = value;
    grid.appendChild(cell);
  });
}

/* ── The AI card (experimental) ─────────────────────────────────────────── */
/* The one place the numbers are not the engine's. They stay in their own card
   and never fill in the shot wizard. Every shot is stored with the engine's
   recipe, the AI's proposal and what was actually set, so there is nothing to
   choose here: the comparison is made from the data later. */
function resetAiCard() {
  aiRequest += 1;
  aiSuggestion = null;
  const card = $('ai-card');
  if (!card) return;
  card.hidden = !aiEnabled;
  $('ai-result').hidden = true;
  $('ai-status').textContent = '';
  $('btn-ai-ask').disabled = false;
  $('btn-ai-ask').textContent = 'Ask the AI';
}

async function askAi() {
  if (!currentBeanId && !currentCoffeeData) return;
  resetAiCard();
  const ticket = aiRequest;
  const ask = $('btn-ai-ask');
  ask.disabled = true;
  ask.textContent = 'Thinking…';
  $('ai-status').textContent = 'Reading your shots and similar roasts. This can take up to 45 seconds.';
  try {
    const res = await apiFetch('/api/ai-suggestion', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(currentBeanId
        ? { bean_id: currentBeanId }
        : { coffee_data: currentCoffeeData }),
    });
    const data = await res.json().catch(() => ({}));
    if (ticket !== aiRequest) return;
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not get an AI suggestion'));

    aiSuggestion = data;
    renderRecipeGrid($('ai-grid'), { ...data, target_time_s: data.target_time_hi_s });
    $('ai-text').textContent = [data.headline, data.why, data.what_to_watch]
      .filter(Boolean).join('\n\n');
    const n = data.similar_coffees;
    $('ai-confidence').textContent = `The AI’s own confidence: ${data.confidence}. `
      + (n ? `It also saw ${n} similarly roasted ${n === 1 ? 'coffee' : 'coffees'}.`
        : 'It had no similarly roasted coffees to compare.');
    $('ai-result').hidden = false;
    $('ai-status').textContent = '';
  } catch (err) {
    if (ticket !== aiRequest) return;
    $('ai-status').textContent = err.message || 'Could not get an AI suggestion';
  }
  ask.disabled = false;
  ask.textContent = 'Ask again';
}

on('btn-ai-ask', 'click', () => askAi());

function renderRecipe(data) {
  setRecommendation(data);

  const r = currentRecipe;
  renderRecipeGrid($('recipe-grid'), r);

  const flags = $('recipe-flags');
  flags.innerHTML = '';
  if (r?.step) {
    const chip = document.createElement('span');
    chip.className = 'chip chip-step';
    chip.textContent = STEP_LABELS[r.step] || r.step;
    flags.appendChild(chip);
  }
  (r?.guardrails_hit || []).forEach((key) => {
    const chip = document.createElement('span');
    chip.className = 'chip chip-guard';
    chip.textContent = GUARDRAIL_LABELS[key] || key;
    flags.appendChild(chip);
  });

  // Only ever the engine's words and numbers; textContent, so nothing in
  // them is parsed as markup.
  const suggestion = $('recipe-suggestion');
  if (suggestion) {
    const s = data.suggestion;
    suggestion.hidden = !s;
    if (s) {
      const text = s.note.charAt(0).toUpperCase() + s.note.slice(1).replaceAll('; ', '. ');
      $('recipe-suggestion-text').textContent = text.endsWith('.') ? text : `${text}.`;
    }
  }

  const prose = data.rationale
    ? [data.rationale.headline, data.rationale.why, data.rationale.what_to_watch]
        .filter(Boolean).join('\n\n')
    : '';
  $('recommendation-text').textContent = prose || '—';
  $('recipe-confidence').textContent = data.confidence_label || '';

  // The working is only offered once there is a recipe to explain.
  const fitBtn = $('btn-fit-view');
  if (fitBtn) fitBtn.hidden = !r;

  // Attribute the numbers to the gear: the same grind means something
  // different on a different grinder.
  const gearLine = $('recipe-gear-line');
  if (gearLine) gearLine.textContent = gearChosen() ? `for ${gearLabel()}` : '';
}

/* ── Behind the curtain: the fit ────────────────────────────────────────── */
/* The recommendation is a number with no working shown, and that gap once hid
   a real bug for months: the slope was being fitted across coffees instead of
   within one, and nothing in the app could have revealed it. This view draws
   the fit rather than asserting it.

   Every number is read from GET /api/fit, which re-runs the engine pass the
   recipe came from with the prose switched off. Nothing is recomputed here —
   a picture that did its own arithmetic could disagree with the number the
   user was actually given, which would be worse than no picture. */

/* Three hues, and never hue alone: clay against green measures ΔE 7.1 under
   protanopia, inside the band that is only legal with a second encoding. So
   every coffee also gets a shape, and every line is direct-labelled. */
const FIT_HUES = ['var(--cat-1)', 'var(--cat-2)', 'var(--cat-3)'];

/* What each tier has and what the engine does with it. Static: it describes
   the engine, not this particular fit. */
const FIT_TIERS = [
  ['A', '3+ shots on this coffee, at 2+ settings', 'full fit, own offset'],
  ['B', 'shots on this gear, none on this bag', 'law solved, offset borrowed'],
  ['C', 'one measured shot', 'anchors on it, physical slope'],
  ['D', 'no shots, grinder specs known', 'derives a starting point'],
  ['E', 'no shots, no specs', 'refuses to name a number'],
];

const FIT_Y_TICKS = [2, 2.5, 3, 4, 5, 6, 8, 10, 12.5, 15, 20, 25, 30, 40, 50];

/* The payload behind the view that is currently open, kept so tapping a mark
   can read the shot back out. Hover is not available on a phone, so the marks
   are tap targets and the caption under the chart is the tooltip. */
let fitPayload = null;

function fitN(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return Number(value).toFixed(digits);
}

function fitMark(shape, x, y, hue, opacity = 1) {
  const common = `fill="${hue}" fill-opacity="${opacity}" stroke="var(--bg-card)" stroke-width="2"`;
  if (shape === 1) return `<rect x="${x - 5}" y="${y - 5}" width="10" height="10" ${common}/>`;
  if (shape === 2) return `<polygon points="${x},${y - 6} ${x + 6},${y + 4} ${x - 6},${y + 4}" ${common}/>`;
  return `<circle cx="${x}" cy="${y}" r="5.6" ${common}/>`;
}

async function openFitView() {
  openDialog('fit-dialog');
  const status = $('fit-status');
  const content = $('fit-content');
  if (content) content.hidden = true;
  if (status) { status.hidden = false; status.textContent = 'Reading the fit…'; }

  try {
    const query = currentBeanId ? `?bean_id=${encodeURIComponent(currentBeanId)}` : '';
    const res = await apiFetch(`/api/fit${query}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    renderFit(await res.json());
  } catch (err) {
    if (status) {
      status.hidden = false;
      status.textContent = 'Could not read the fit. Check your connection and try again.';
    }
    if (content) content.hidden = true;
  }
}

function renderFit(data) {
  fitPayload = data;
  const law = data.law || {};
  const beans = data.beans || [];
  const shots = data.shots || [];
  const pairs = (data.pairs || []).filter((p) => p.slope !== null);

  // Identity per coffee, assigned once and shared by every panel.
  const meta = new Map();
  beans.forEach((bean, i) => meta.set(bean.id, {
    ...bean, hue: FIT_HUES[i % FIT_HUES.length], shape: i % 3,
  }));

  const host = $('fit-chart');
  const width = host && host.clientWidth ? host.clientWidth : window.innerWidth;
  const narrow = width < 520;

  $('fit-status').hidden = true;
  $('fit-content').hidden = false;

  // A law with no slope cannot be drawn: below tier C there is nothing fitted
  // to show, and an empty pair of axes would imply there is.
  const drawable = Number.isFinite(law.beta_used) && law.beta_used !== 0
    && Number.isFinite(law.alpha) && shots.some((s) => s.tr && s.clicks !== null);

  $('fit-chart-section').hidden = !drawable;
  if (drawable) fitDrawChart(data, meta, narrow);

  $('fit-strip-section').hidden = pairs.length === 0;
  if (pairs.length) fitDrawStrip(data, pairs, meta, narrow);

  fitDrawConfidence(law);
  $('fit-empty').hidden = drawable;
}

/* The fit chart: shots, the law through them, and the recommendation as the
   place that line crosses the target band. T_r on a log axis, because the law
   is linear in ln T_r — so the fit draws straight while the reader still sees
   seconds per ratio. */
function fitDrawChart(data, meta, narrow) {
  const law = data.law, beans = data.beans || [], shots = data.shots || [];
  const target = data.target || {}, floor = data.floor || {}, recipe = data.recipe || {};
  const warning = data.warning || {};
  const finerIsLower = (data.grinder?.finer_direction || 'lower_is_finer') === 'lower_is_finer';

  // The bottom band is deep because four things stack under the axis: the
  // ticks, where the law points, what you were actually told, and which way
  // is finer. Overlap any two of them and the chart starts lying.
  const G = narrow
    ? { W: 420, H: 412, L: 36, R: 62, T: 26, B: 72, f: 13, chars: 8 }
    : { W: 700, H: 440, L: 48, R: 118, T: 24, B: 70, f: 12, chars: 16 };
  const pw = G.W - G.L - G.R, ph = G.H - G.T - G.B;

  const current = beans.find((b) => b.is_current) || beans[0] || null;
  const trAim = (target.tr_lo != null && target.tr_hi != null)
    ? (target.tr_lo + target.tr_hi) / 2 : null;
  const solve = (tr, delta) => (Math.log(tr) - law.alpha - delta) / law.beta_used;
  // Where the law says the band is reached, before any guardrail clamps it.
  const wants = (trAim !== null && current) ? solve(trAim, current.delta_bean) : null;

  const drawn = shots.filter((s) => s.tr && s.clicks !== null);
  const xs = drawn.map((s) => s.clicks)
    .concat([floor.clicks, warning.clicks, recipe.grind_clicks, wants].filter((v) => v !== null && v !== undefined));
  const x0 = Math.floor(Math.min(...xs) - 2), x1 = Math.ceil(Math.max(...xs) + 2);
  const trs = drawn.map((s) => s.tr)
    .concat([target.tr_lo, target.tr_hi].filter((v) => v != null));
  const y0 = Math.min(...trs) * 0.82, y1 = Math.max(...trs) * 1.18;

  const X = (c) => G.L + ((c - x0) / (x1 - x0)) * pw;
  const Y = (tr) => G.T + ((Math.log(y1) - Math.log(tr)) / (Math.log(y1) - Math.log(y0))) * ph;
  const clampX = (x) => Math.max(G.L + 4, Math.min(x, G.L + pw - 4));

  const p = [];
  p.push(`<defs><pattern id="fit-hatch" width="7" height="7" patternTransform="rotate(45)" patternUnits="userSpaceOnUse">
    <rect width="7" height="7" fill="var(--bad)" fill-opacity=".035"/>
    <line x1="0" y1="0" x2="0" y2="7" stroke="var(--bad)" stroke-opacity=".2" stroke-width="1.4"/>
  </pattern></defs>`);

  // The band we are aiming at, drawn first so everything reads on top of it.
  if (target.tr_lo != null && target.tr_hi != null) {
    p.push(`<rect x="${G.L}" y="${Y(target.tr_hi)}" width="${pw}" height="${Y(target.tr_lo) - Y(target.tr_hi)}" fill="var(--cat-3)" fill-opacity=".12"/>`);
    p.push(`<text x="${G.L + pw - 4}" y="${Y(target.tr_hi) - 6}" text-anchor="end" font-size="${G.f}" fill="var(--cat-3)">target ${fitN(target.tr_lo, 1)}–${fitN(target.tr_hi, 1)}</text>`);
  }

  // Everything finer than the floor is refused, so it is struck out rather
  // than merely annotated.
  if (floor.clicks != null) {
    const fx = X(floor.clicks);
    const from = finerIsLower ? G.L : fx;
    const w = finerIsLower ? fx - G.L : G.L + pw - fx;
    p.push(`<rect x="${from}" y="${G.T}" width="${Math.max(0, w)}" height="${ph}" fill="url(#fit-hatch)"/>`);
    p.push(`<line x1="${fx}" y1="${G.T}" x2="${fx}" y2="${G.T + ph}" stroke="var(--bad)" stroke-width="1.5" stroke-dasharray="5 4"/>`);
    p.push(`<text x="${fx + (finerIsLower ? -6 : 6)}" y="${G.T + 14}" text-anchor="${finerIsLower ? 'end' : 'start'}" font-size="${G.f}" fill="var(--bad)">⚠ no finer</text>`);
  }
  // A single channeling sign only warns, so it is a line, not a struck-out
  // region: the engine still lets the grind through.
  if (warning.clicks != null) {
    const wx = X(warning.clicks);
    p.push(`<line x1="${wx}" y1="${G.T}" x2="${wx}" y2="${G.T + ph}" stroke="var(--warn)" stroke-width="1.5" stroke-dasharray="2 4"/>`);
    p.push(`<text x="${wx + (finerIsLower ? -6 : 6)}" y="${G.T + 30}" text-anchor="${finerIsLower ? 'end' : 'start'}" font-size="${G.f}" fill="var(--warn)">watch</text>`);
  }

  const step = [1, 2, 5, 10, 20, 50].find((s) => (x1 - x0) / s <= 7) || 100;
  for (let c = Math.ceil(x0 / step) * step; c <= x1; c += step) {
    p.push(`<line x1="${X(c)}" y1="${G.T}" x2="${X(c)}" y2="${G.T + ph}" stroke="var(--border)" stroke-width="1"/>`);
    p.push(`<text x="${X(c)}" y="${G.T + ph + 18}" text-anchor="middle" font-size="${G.f}" fill="var(--text-3)">${c}</text>`);
  }
  FIT_Y_TICKS.filter((v) => v >= y0 && v <= y1).forEach((v) => {
    p.push(`<line x1="${G.L}" y1="${Y(v)}" x2="${G.L + pw}" y2="${Y(v)}" stroke="var(--border)" stroke-width="1"/>`);
    p.push(`<text x="${G.L - 6}" y="${Y(v) + 4}" text-anchor="end" font-size="${G.f}" fill="var(--text-3)">${v}</text>`);
  });
  p.push(`<text x="${G.L - 6}" y="${G.T - 8}" text-anchor="end" font-size="${G.f}" fill="var(--text-3)">T_r</text>`);
  p.push(`<text x="${G.L}" y="${G.H - 6}" font-size="${G.f}" fill="var(--text-3)">${finerIsLower ? '← finer' : 'coarser →'}</text>`);
  p.push(`<text x="${G.L + pw}" y="${G.H - 6}" text-anchor="end" font-size="${G.f}" fill="var(--text-3)">clicks ${finerIsLower ? 'coarser →' : '← finer'}</text>`);

  // One line per coffee: the same slope, shifted by that bag's offset. They
  // are parallel by construction, and that parallelism is exactly what
  // δ_bean means — it is the clearest argument for why pairing shots across
  // two bags was wrong.
  beans.forEach((bean) => {
    const m = meta.get(bean.id);
    if (!m) return;
    const tr = (c) => Math.exp(law.alpha + bean.delta_bean + law.beta_used * c);
    const a = Math.max(y0, Math.min(y1, tr(x0))), z = Math.max(y0, Math.min(y1, tr(x1)));
    const ca = solve(a, bean.delta_bean), cz = solve(z, bean.delta_bean);
    p.push(`<line x1="${X(ca)}" y1="${Y(a)}" x2="${X(cz)}" y2="${Y(z)}" stroke="${m.hue}" stroke-width="${bean.is_current ? 2.4 : 1.6}" stroke-opacity="${bean.is_current ? 1 : 0.6}"/>`);
    const name = bean.name.length > G.chars ? `${bean.name.slice(0, G.chars - 1)}…` : bean.name;
    p.push(`<text x="${Math.min(X(cz) + 8, G.L + pw + 6)}" y="${Math.max(G.T + 10, Math.min(Y(z) + 4, G.T + ph))}" font-size="${G.f}" fill="${m.hue}">${escapeHtml(name)}</text>`);
  });

  // The shots. Ghosted when they did not feed the fit, and each one is a tap
  // target — the caption under the chart is this app's tooltip.
  drawn.forEach((s) => {
    const m = meta.get(s.bean_id) || { hue: 'var(--text-3)', shape: 0, name: 'shot' };
    p.push(`<g class="fit-shot" data-shot="${s.index}" role="button" tabindex="0"><title>${escapeHtml(fitShotLine(s, m))}</title>
      <circle cx="${X(s.clicks)}" cy="${Y(s.tr)}" r="13" fill="transparent"/>
      ${fitMark(m.shape, X(s.clicks), Y(s.tr), m.hue, s.used_in_fit ? 1 : 0.28)}</g>`);
  });

  // The answer, as a place on the axis rather than a pronouncement.
  if (wants !== null && wants >= x0 && wants <= x1) {
    p.push(`<line x1="${X(wants)}" y1="${Y(trAim)}" x2="${X(wants)}" y2="${G.T + ph}" stroke="var(--cat-1)" stroke-width="1.2" stroke-dasharray="3 4" stroke-opacity=".8"/>`);
    p.push(`<circle cx="${X(wants)}" cy="${Y(trAim)}" r="4" fill="none" stroke="var(--cat-1)" stroke-width="2"/>`);
    p.push(`<text x="${clampX(X(wants))}" y="${G.T + ph + 36}" text-anchor="middle" font-size="${G.f}" fill="var(--cat-1)">law: ${fitN(wants, 1)}</text>`);
  }
  if (recipe.grind_clicks != null) {
    p.push(`<line x1="${X(recipe.grind_clicks)}" y1="${G.T}" x2="${X(recipe.grind_clicks)}" y2="${G.T + ph}" stroke="var(--text-1)" stroke-width="2"/>`);
    p.push(`<text x="${clampX(X(recipe.grind_clicks))}" y="${G.T + ph + 52}" text-anchor="middle" font-size="${G.f}" fill="var(--text-1)">you were told ${fitN(recipe.grind_clicks, 0)}</text>`);
  }

  $('fit-chart').innerHTML =
    `<svg viewBox="0 0 ${G.W} ${G.H}" role="img" aria-label="Normalised shot time against grinder clicks, with the fitted law for each coffee">${p.join('')}</svg>`;

  $('fit-legend').innerHTML = beans.map((bean) => {
    const m = meta.get(bean.id);
    return `<span><svg width="13" height="13" aria-hidden="true">${fitMark(m.shape, 6.5, 6.5, m.hue)}</svg>${escapeHtml(bean.name)}${bean.is_current ? ' (in the basket)' : ''} · δ ${bean.delta_bean > 0 ? '+' : ''}${fitN(bean.delta_bean, 3)}</span>`;
  }).join('') + (floor.clicks != null
    ? `<span><svg width="22" height="13" aria-hidden="true"><line x1="0" y1="6.5" x2="22" y2="6.5" stroke="var(--bad)" stroke-width="2" stroke-dasharray="5 4"/></svg>channeling floor</span>`
    : '') + (warning.clicks != null
    ? `<span><svg width="22" height="13" aria-hidden="true"><line x1="0" y1="6.5" x2="22" y2="6.5" stroke="var(--warn)" stroke-width="2" stroke-dasharray="2 4"/></svg>one channeling sign</span>`
    : '');

  fitSetProbe(law.gamma > 0 && law.dose_ref_g
    ? `Tap a shot to read it. T_r is the shot time per unit of brew ratio, carried to ${fitN(law.dose_ref_g, 1)} g with the dose term (T_r ∝ dose^${fitN(law.gamma, 2)}), so shots at different doses compare.`
    : 'Tap a shot to read it. T_r is the shot time per unit of brew ratio, so shots at different ratios compare.');

  // The headline, written out of the numbers rather than asserted over them.
  const gap = $('fit-gap');
  if (wants !== null && recipe.grind_clicks != null && floor.clicks != null) {
    const blocked = finerIsLower ? wants < floor.clicks : wants > floor.clicks;
    gap.hidden = false;
    gap.innerHTML = blocked
      ? `<h5>The gap you can feel</h5>
         <p>Solved outright, your law puts the target band at about
         <b>${fitN(wants, 1)} clicks</b>. The anti-channeling floor will not go
         finer than <b>${fitN(floor.clicks, 0)}</b>, so the number you were given
         is <b>${fitN(recipe.grind_clicks, 0)}</b> — no finer than shots you have
         already pulled. That is the engine declining to chase a target it
         believes is on the far side of channeling, and it is why the advice can
         read as “go finer” while naming a setting that is not.</p>
         ${floor.reason ? `<p class="fit-why">Why the floor is there: ${escapeHtml(floor.reason)}.</p>` : ''}`
      : `<h5>Where the number comes from</h5>
         <p>Your law crosses the target band at about <b>${fitN(wants, 1)} clicks</b>,
         and nothing is blocking it, so you were told
         <b>${fitN(recipe.grind_clicks, 0)}</b>.</p>`;
  } else if (wants !== null && recipe.grind_clicks != null) {
    gap.hidden = false;
    gap.innerHTML = `<h5>Where the number comes from</h5>
      <p>Your law crosses the target band at about <b>${fitN(wants, 1)} clicks</b>,
      so you were told <b>${fitN(recipe.grind_clicks, 0)}</b>.</p>
      ${warning.reason ? `<p class="fit-why">One possible sign of channeling was seen — ${escapeHtml(warning.reason)}. A single shot varies too much to act on it alone, so the engine lets the grind through; a second sign would stop it.</p>` : ''}`;
  } else {
    gap.hidden = true;
  }
}

function fitShotLine(shot, m) {
  const when = shot.created_at
    ? new Date(shot.created_at).toLocaleDateString([], { month: 'short', day: 'numeric' })
    : '';
  const bits = [
    when, m.name || '', `${fitN(shot.clicks, 0)} clicks`,
    shot.time_s != null ? `${fitN(shot.time_s, 0)} s` : null,
    // With a dose term the point is drawn at the recipe's dose; the measured
    // value is what the shot actually ran.
    shot.tr_measured != null && Math.abs(shot.tr_measured - shot.tr) > 0.005
      ? `T_r ${fitN(shot.tr)} at the recipe's dose (measured ${fitN(shot.tr_measured)})`
      : `T_r ${fitN(shot.tr)}`,
    shot.dose_g != null ? `${fitN(shot.dose_g, 1)} g in` : null,
    shot.yield_g != null ? `${fitN(shot.yield_g, 1)} g out` : null,
    shot.brew_temp_c != null ? `${fitN(shot.brew_temp_c, 0)} °C` : null,
    shot.taste_axis || null,
  ].filter(Boolean);
  const tail = shot.used_in_fit ? '' : ` — left out: ${shot.excluded_reason || 'not comparable'}`;
  return bits.join(' · ') + tail;
}

function fitSetProbe(text) {
  const probe = $('fit-probe');
  if (probe) probe.textContent = text;
}

/* Theil–Sen is the median of every pairwise slope, so the honest way to show
   it is to show the terms. The spread is the point: it is the noise the
   engine cannot yet see past. */
function fitDrawStrip(data, pairs, meta, narrow) {
  const law = data.law;
  const slopes = pairs.map((p) => p.slope).slice().sort((a, b) => a - b);
  const G = narrow
    ? { W: 420, H: 210, L: 20, R: 20, T: 40, B: 44, f: 12 }
    : { W: 700, H: 220, L: 30, R: 30, T: 42, B: 46, f: 11.5 };
  const pw = G.W - G.L - G.R;

  const q = (frac) => {
    const i = (slopes.length - 1) * frac, lo = Math.floor(i), hi = Math.ceil(i);
    return slopes[lo] + (slopes[hi] - slopes[lo]) * (i - lo);
  };
  const marks = [law.beta_prior, law.beta_used, law.beta_fitted].filter((v) => Number.isFinite(v));
  const lo = Math.min(...slopes.concat(marks)) - 0.06;
  const hi = Math.max(...slopes.concat(marks)) + 0.06;
  const X = (v) => G.L + ((v - lo) / (hi - lo)) * pw;
  const clampX = (x) => Math.max(G.L + 26, Math.min(x, G.L + pw - 26));
  const mid = G.T + 42;
  const p = [];

  // The interquartile box is captioned in the legend rather than over the
  // plot: in here it lands on top of the prior's label.
  p.push(`<rect x="${X(q(0.25))}" y="${mid - 24}" width="${Math.max(1, X(q(0.75)) - X(q(0.25)))}" height="48" fill="var(--text-2)" fill-opacity=".1" rx="2"/>`);

  // Zero is the sign boundary the physics check cares about: a term on the
  // wrong side says the finer shot ran faster.
  if (lo < 0 && hi > 0) {
    p.push(`<line x1="${X(0)}" y1="${G.T + 2}" x2="${X(0)}" y2="${mid + 36}" stroke="var(--bad)" stroke-width="1.2" stroke-dasharray="4 4" stroke-opacity=".75"/>`);
    p.push(`<text x="${clampX(X(0))}" y="${G.T - 6}" text-anchor="middle" font-size="${G.f}" fill="var(--bad)">0 — finer ran faster →</text>`);
  }
  p.push(`<line x1="${G.L}" y1="${mid}" x2="${G.L + pw}" y2="${mid}" stroke="var(--border-2)" stroke-width="1"/>`);

  pairs.forEach((pair) => {
    const m = meta.get(pair.bean_id) || { hue: 'var(--text-3)', shape: 0 };
    p.push(`<g><title>${fitN(pair.slope, 4)} per click — the pair of shots ${pair.a_index} and ${pair.b_index}</title>${fitMark(m.shape, X(pair.slope), mid, m.hue, 0.92)}</g>`);
  });

  // These three land within a few hundredths of each other, so they are
  // stacked at separate depths; labelled in place they overprint.
  // Every leader first, then every label: the deepest label's leader has to
  // pass the shallower one's text, and a struck-through number is unreadable.
  // The halo on the text then keeps that crossing clean.
  const callouts = [['textbook', law.beta_prior, 'var(--text-3)', -32],
    ['you were given', law.beta_used, 'var(--text-1)', 32],
    ['your shots alone', law.beta_fitted, 'var(--cat-1)', 54]]
    .filter(([, v]) => Number.isFinite(v));
  callouts.forEach(([, v, hue, dy]) => {
    const up = dy < 0;
    p.push(`<line x1="${X(v)}" y1="${mid + (up ? -12 : 12)}" x2="${X(v)}" y2="${mid + dy + (up ? 5 : -5)}" stroke="${hue}" stroke-width="2"/>`);
  });
  callouts.forEach(([label, v, hue, dy]) => {
    const up = dy < 0, y = mid + dy;
    p.push(`<text x="${clampX(X(v))}" y="${up ? y - 4 : y + 11}" text-anchor="middle" font-size="${G.f}" fill="${hue}" stroke="var(--bg-input)" stroke-width="3.5" paint-order="stroke" stroke-linejoin="round">${label} ${fitN(v, 3)}</text>`);
  });

  p.push(`<text x="${G.L}" y="${G.H - 8}" font-size="${G.f}" fill="var(--text-3)">← one click does less</text>`);
  p.push(`<text x="${G.L + pw}" y="${G.H - 8}" text-anchor="end" font-size="${G.f}" fill="var(--text-3)">steeper →</text>`);

  $('fit-strip').innerHTML =
    `<svg viewBox="0 0 ${G.W} ${G.H}" role="img" aria-label="Every pairwise slope that fed the median">${p.join('')}</svg>`;

  const rejected = data.pairs_rejected_by_reason || {};
  const rejectedTotal = Object.values(rejected).reduce((a, b) => a + b, 0);
  $('fit-strip-legend').innerHTML =
    `<span>${slopes.length} pairs used</span><span>${rejectedTotal} turned away</span>` +
    `<span><svg width="14" height="12" aria-hidden="true"><rect width="14" height="12" rx="2" fill="var(--text-2)" fill-opacity=".22"/></svg>middle half of the terms</span>` +
    Object.entries(rejected).map(([k, v]) => `<span>· ${v} — ${escapeHtml(k)}</span>`).join('');

  const wrongSign = slopes.filter((s) => s > 0).length;
  const crossBean = rejected['a different coffee'] || 0;
  const spread = $('fit-spread');
  spread.hidden = false;
  spread.innerHTML =
    `<h5>Read the spread, not just the median</h5>
     <p>These ${slopes.length} terms run from <b>${fitN(slopes[0], 3)}</b> to
     <b>${fitN(slopes[slopes.length - 1], 3)}</b> for a median of
     <b>${fitN(law.beta_fitted, 3)}</b>${wrongSign ? ` — ${wrongSign} of them even come out the wrong sign` : ''}.
     That disagreement is the noise the engine cannot yet see past: a single
     shot carries several clicks of it, which is why a one-click correction is
     often below the resolution of the measurement.</p>
     ${crossBean ? `<p>The <b>${crossBean} pairs turned away for being a different coffee</b>
     are the ones that used to be counted. Nothing in the shots above looks
     excluded — every shot still pairs with its own bag — so this count is the
     only place that fix is visible.</p>` : ''}`;
}

/* Confidence is a composition, so it is decomposed rather than printed as one
   opaque number. */
function fitDrawConfidence(law) {
  const w = law.shrink_weight;
  const prov = $('fit-prov');
  if (Number.isFinite(w)) {
    prov.hidden = false;
    // The CSP forbids inline styles, so the widths go through the CSSOM.
    const bar = $('fit-prov-bar');
    bar.innerHTML = '<i class="fit-prov-mine"></i><i class="fit-prov-prior"></i>';
    bar.querySelector('.fit-prov-mine').style.setProperty('width', `${(w * 100).toFixed(1)}%`);
    bar.querySelector('.fit-prov-prior').style.setProperty('width', `${((1 - w) * 100).toFixed(1)}%`);
    $('fit-prov-key').innerHTML =
      `<span class="fit-key-mine">${(w * 100).toFixed(0)}% your shots</span>
       <span class="fit-key-prior">${((1 - w) * 100).toFixed(0)}% textbook prior</span>
       <span>w = n/(n+κ) = ${law.n_eff}/(${law.n_eff}+${fitN(law.kappa, 0)})</span>`;
  } else {
    prov.hidden = true;
  }

  // exp(β) − 1 is the per-click change in shot time, which is the only form
  // of β anyone can act on.
  const perClick = Number.isFinite(law.beta_used)
    ? `β · ${fitN((Math.exp(law.beta_used) - 1) * 100, 1)}% shot time per click`
    : 'β · not fitted yet';
  $('fit-tiles').innerHTML = [
    ['slope used', fitN(law.beta_used, 3), perClick],
    ['distinct settings', law.n_eff ?? '—', 'not shots — repeats teach nothing'],
    ['click span', fitN(law.click_span, 0), 'range the fit can see'],
    ['confidence', fitN(law.confidence, 2), `tier ${law.tier || '—'}`],
  ].map(([k, v, n]) =>
    `<div class="fit-tile"><div class="k">${escapeHtml(k)}</div><div class="v">${escapeHtml(String(v))}</div><div class="n">${escapeHtml(n)}</div></div>`
  ).join('');

  $('fit-ladder').innerHTML = FIT_TIERS.map(([tier, has, does]) =>
    `<li class="${tier === law.tier ? 'on' : ''}"><span class="t">${tier}</span><span>${escapeHtml(has)}</span><span class="c">${escapeHtml(does)}</span></li>`
  ).join('');
}

/* Tap a mark to read the shot: there is no hover on a phone, so the caption
   under the chart carries what a tooltip would. */
function fitBindProbe() {
  const host = $('fit-chart');
  if (!host) return;
  const read = (event) => {
    const group = event.target.closest('.fit-shot');
    if (!group || !fitPayload) return;
    const shot = (fitPayload.shots || []).find((s) => s.index === Number(group.dataset.shot));
    if (!shot) return;
    host.querySelectorAll('.fit-shot.is-read').forEach((el) => el.classList.remove('is-read'));
    group.classList.add('is-read');
    const bean = (fitPayload.beans || []).find((b) => b.id === shot.bean_id) || {};
    fitSetProbe(fitShotLine(shot, bean));
  };
  host.addEventListener('click', read);
  host.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); read(event); }
  });
}

/* ── Shot wizard ────────────────────────────────────────────────────────── */
/* Three steps, because the middle one wants the whole screen: set up, time
   the shot, then record what came out. Exit is available on every step. */
let wizStep = 1;
let wizTaste = null;
let wizRating = null;
/* Marks captured by the timer, in ms. The pull is t3 -> t4, which is the
   pressurised phase and therefore the shot time the grind law wants. */
let wizMarks = { start: null, pressure: null, pull: null, stop: null };
let wizTicker = null;
/* Last temperature used, so it carries to the next shot rather than being
   retyped. Temperature is a covariate on every comparison, so a blank one
   costs the engine real information. */
let lastBrewTempC = null;

const TIMER_STAGES = {
  idle:     { phase: 'Pre-infusion', prompt: 'Tap to start' },
  infusing: { phase: 'Pre-infusion', prompt: 'Tap when the gauge starts to move' },
  resting:  { phase: 'Resting',      prompt: 'Tap when you start the pull' },
  pulling:  { phase: 'Pulling',      prompt: 'Tap when you stop the shot' },
  done:     { phase: 'Shot',         prompt: 'Tap Next to record what came out' },
};

function wizTimerStage() {
  return $('timer-surface')?.dataset.stage || 'idle';
}

function secs(from, to) {
  if (from === null || to === null) return null;
  return Math.round(((to - from) / 1000) * 10) / 10;
}

/* Whichever interval is currently running. */
function liveElapsed() {
  const now = performance.now();
  const stage = wizTimerStage();
  if (stage === 'infusing') return secs(wizMarks.start, now);
  if (stage === 'resting') return secs(wizMarks.pressure, now);
  if (stage === 'pulling') return secs(wizMarks.pull, now);
  if (stage === 'done') return secs(wizMarks.pull, wizMarks.stop);
  return 0;
}

/* What a phase aims for, straight from the recipe: `lo`-`hi` seconds, or null
   when the engine has nothing to say. `usual` marks the user's own habit;
   `proven` is the shot time that already tasted right on this coffee. */
function timerTarget(phase) {
  const r = currentRecipe;
  if (!r) return null;
  if (phase === 'shot') {
    const hi = r.band_time_hi_s ?? r.target_time_s ?? null;
    return hi === null ? null : {
      lo: r.band_time_lo_s ?? r.target_time_lo_s ?? hi, hi, usual: false,
      proven: r.proven_time_s ?? null,
    };
  }
  const s = (phase === 'pre' ? r.preinfusion_s : r.pause_s) ?? null;
  return s === null ? null : { lo: s, hi: s, usual: Boolean(r.prep_is_usual) };
}

function secondsLabel(target) {
  const n = (v) => String(Math.round(v * 10) / 10);
  return target.lo === target.hi ? `${n(target.hi)} s` : `${n(target.lo)}–${n(target.hi)} s`;
}

/* Where the running shot is against its window. A single number, the proven
   time included, counts as met while the clock rounds to it. */
function shotBand(elapsed, target) {
  if (!target) return 'none';
  const pad = target.lo === target.hi ? 0.5 : 0;
  const proven = target.proven ?? null;
  if (proven !== null && Math.abs(elapsed - proven) <= 0.5) return 'in';
  if (elapsed >= target.lo - pad && elapsed <= target.hi + pad) return 'in';
  return elapsed < Math.max(target.lo, proven ?? 0) ? 'before' : 'past';
}

function renderTimerTarget(target) {
  const arc = $('timer-ring-target');
  arc.classList.toggle('hidden', !target);
  // One full turn is 60 s, and the arc's pathLength is 60, so a second is a unit.
  const point = target && target.lo === target.hi;
  if (target) {
    const from = point ? Math.max(0, target.lo - 0.4) : target.lo;
    const length = point ? 0.8 : target.hi - target.lo;
    arc.style.strokeDasharray = `${length} ${60 - length}`;
    arc.style.strokeDashoffset = String(-from);
  }
  const proven = target?.proven ?? null;
  const mark = $('timer-ring-proven');
  mark.classList.toggle('hidden', proven === null);
  if (proven !== null) mark.style.strokeDashoffset = String(-Math.max(0, proven - 0.3));
  $('timer-proven').textContent = proven === null ? ''
    : `Tasted right at ${Math.round(proven)} s`;
  [['timer-label-lo', target?.lo], ['timer-label-hi', point ? null : target?.hi]]
    .forEach(([id, at]) => {
      const label = $(id);
      const angle = ((at ?? 0) / 60) * 2 * Math.PI;
      label.setAttribute('x', String(120 + 130 * Math.sin(angle)));
      label.setAttribute('y', String(124 - 130 * Math.cos(angle)));
      label.textContent = at == null ? '' : String(Math.round(at * 10) / 10);
    });
}

function renderTimer() {
  const stage = wizTimerStage();
  const spec = TIMER_STAGES[stage];
  const elapsed = liveElapsed() ?? 0;
  $('timer-phase').textContent = spec.phase;
  $('timer-prompt').textContent = spec.prompt;
  $('timer-clock').textContent = elapsed.toFixed(1);

  // One full turn per minute, like a stopwatch face. 2 * PI * r, r = 108.
  const CIRCUMFERENCE = 678.58;
  $('timer-ring-arc').style.strokeDashoffset =
    String(CIRCUMFERENCE * (1 - ((elapsed % 60) / 60)));

  const inShot = stage === 'pulling' || stage === 'done';
  const current = inShot ? 'shot' : stage === 'resting' ? 'rest' : 'pre';
  const target = timerTarget(current);
  const band = inShot ? shotBand(elapsed, target) : 'none';
  $('timer-surface').dataset.band = band;
  renderTimerTarget(target);
  $('timer-aim').textContent = !target ? ''
    : target.usual ? `Your usual: ${secondsLabel(target)}`
      : band === 'in' ? `On target: ${elapsed >= target.lo && elapsed <= target.hi
        ? secondsLabel(target) : `${Math.round(target.proven ?? target.hi)} s`}`
        : band === 'past' ? `Past ${secondsLabel(target)}`
          : `Aim for ${secondsLabel(target)}`;

  // The scale ends a shot, not the clock: the engine aims at taste, and times
  // that were steered to a window would teach it nothing.
  const stop = $('timer-stop');
  const yieldG = currentRecipe?.yield_g ?? null;
  stop.hidden = !inShot || yieldG === null;
  stop.textContent = yieldG === null ? '' : `Stop at ${yieldG} g`;

  const now = performance.now();
  const timed = {
    pre: secs(wizMarks.start, wizMarks.pressure ?? now),
    rest: secs(wizMarks.pressure, wizMarks.pull ?? now),
    shot: secs(wizMarks.pull, wizMarks.stop ?? now),
  };
  $('timer-marks').innerHTML = [['pre', 'Pre-infusion'], ['rest', 'Rest'], ['shot', 'Shot']]
    .map(([phase, label]) => {
      const goal = timerTarget(phase);
      return `<div class="timer-cell${phase === current ? ' is-current' : ''}">
        <span class="timer-cell-label">${label}</span>
        <span class="timer-cell-value">${timed[phase] === null ? '–' : timed[phase].toFixed(1)}</span>
        <span class="timer-cell-goal">${goal ? `${goal.usual ? 'usual ' : ''}${secondsLabel(goal)}` : ''}</span>
      </div>`;
    }).join('');
}

/* What is in the machine for this shot, as set in step 1. */
function renderTimerPlan() {
  const parts = [
    ['Grind', $('wiz-grind').value.trim(), ''],
    ['In', $('wiz-dose').value.trim(), ' g'],
    ['Temp', $('wiz-temp').value.trim(), ' °C'],
  ].filter(([, value]) => value);
  const plan = $('timer-plan');
  plan.replaceChildren(...parts.map(([label, value, unit]) => {
    const item = document.createElement('span');
    const strong = document.createElement('b');
    strong.textContent = value + unit;
    item.append(`${label} `, strong);
    return item;
  }));
}

function startTicker() {
  stopTicker();
  wizTicker = setInterval(renderTimer, 100);
}
function stopTicker() {
  if (wizTicker) { clearInterval(wizTicker); wizTicker = null; }
}

function setTimerStage(stage) {
  const surface = $('timer-surface');
  if (surface) surface.dataset.stage = stage;
  if (stage === 'idle' || stage === 'done') stopTicker(); else startTicker();
  renderTimer();
  updateWizardChrome();
}

function advanceTimer() {
  const now = performance.now();
  switch (wizTimerStage()) {
    case 'idle':
      wizMarks = { start: now, pressure: null, pull: null, stop: null };
      setTimerStage('infusing');
      break;
    case 'infusing':
      wizMarks.pressure = now;
      setTimerStage('resting');
      break;
    case 'resting':
      wizMarks.pull = now;
      setTimerStage('pulling');
      break;
    case 'pulling':
      wizMarks.stop = now;
      setTimerStage('done');
      soundFinish();
      break;
    default:
      break;    // 'done' — use Next; another tap must not restart the shot
  }
}

/* Straight to the pull: no pre-infusion on this shot. */
function skipToPull() {
  wizMarks = { start: null, pressure: null, pull: performance.now(), stop: null };
  setTimerStage('pulling');
}

function resetTimer() {
  wizMarks = { start: null, pressure: null, pull: null, stop: null };
  setTimerStage('idle');
  soundForget();
}

function wizTimedShot() {
  return {
    preinfusion_s: secs(wizMarks.start, wizMarks.pressure),
    pause_s: secs(wizMarks.pressure, wizMarks.pull),
    time_s: secs(wizMarks.pull, wizMarks.stop),
  };
}

function showWizStep(step) {
  wizStep = step;
  [1, 2, 3].forEach((n) => {
    const pane = $(`wizard-step-${n}`);
    if (pane) pane.classList.toggle('hidden', n !== step);
  });
  const titles = { 1: 'Grind & dose', 2: 'Time the shot', 3: 'What came out' };
  const title = $('wizard-title');
  const label = $('wizard-step-label');
  if (title) title.textContent = titles[step];
  if (label) label.textContent = `Step ${step} of 3`;

  if (step === 3) {
    // Carry the timed shot forward, but leave it editable.
    const timed = wizTimedShot();
    const timeField = $('wiz-time');
    if (timeField && timed.time_s !== null) timeField.value = String(timed.time_s);
    const hint = $('wiz-time-hint');
    if (hint) {
      hint.textContent = timed.time_s !== null
        ? 'Taken from the timer — adjust if you stopped it late.'
        : 'Not timed. Type the shot time if you know it, or leave it blank.';
    }
  }
  if (step === 1) Object.keys(dials).forEach(syncDial);
  if (step === 2) { renderTimerPlan(); soundListen(); } else soundFinish();
  updateWizardChrome();
}

function updateWizardChrome() {
  const back = $('btn-wiz-back');
  const next = $('btn-wiz-next');
  if (back) back.classList.toggle('hidden', wizStep === 1);
  if (!next) return;
  if (wizStep === 3) { next.textContent = 'Log this shot'; return; }
  if (wizStep === 2) {
    const stage = wizTimerStage();
    // Nudge toward finishing the shot rather than skipping past it.
    next.textContent = stage === 'done' ? 'Next' : 'Skip timing';
    return;
  }
  next.textContent = 'Next';
}

/* ── The step 1 rulers ──────────────────────────────────────────────────── */
/* The number field stays the one source of truth: dragging writes into it, and
   typing or a nudge moves the tape. `mark` is the engine's number, or null. */
const DIAL_PX = 22;          // width of one ruler step
const DIAL_STEP = 0.5;
const dials = {};

const roundDial = (v) => Math.round(v * 1000) / 1000;

function dialSpecs() {
  const { grinder, machine } = currentGear;
  const r = currentRecipe;
  const step = grinder?.grind_step_clicks || 1;
  const higherIsFiner = grinder?.finer_direction === 'higher_is_finer';
  const mark = r?.grind_clicks ?? null;
  return {
    grind: {
      mark, nudge: step,
      // A dial that clicks in whole numbers has no half to stop on.
      grid: Math.max(DIAL_STEP, step),
      min: grinder?.grind_min_clicks ?? 0,
      max: grinder?.grind_max_clicks ?? Math.max(50, (mark ?? 0) * 2),
      more: higherIsFiner ? 'finer' : 'coarser',
      less: higherIsFiner ? 'coarser' : 'finer',
    },
    dose: {
      mark: r?.dose_g ?? null, nudge: 0.1, grid: DIAL_STEP, min: 5, max: 30,
      more: 'g more', less: 'g less',
    },
    temp: {
      mark: r?.brew_temp_c ?? null, nudge: DIAL_STEP, grid: DIAL_STEP,
      min: machine?.temp_min_c ?? 80, max: machine?.temp_max_c ?? 100,
      more: '°C hotter', less: '°C cooler',
    },
  };
}

function drawDial(name, spec) {
  const values = [];
  const count = Math.floor((spec.max - spec.min) / spec.grid + 1e-6);
  for (let i = 0; i <= count; i += 1) values.push(roundDial(spec.min + i * spec.grid));
  const marked = spec.mark !== null && spec.mark >= spec.min && spec.mark <= spec.max;
  const x = (v) => ((v - spec.min) / spec.grid) * DIAL_PX;
  const ticks = values.map((v) => {
    const major = Math.abs(v / (spec.grid * 2) - Math.round(v / (spec.grid * 2))) < 1e-6;
    // The recommendation prints its own label, so a neighbour's would collide.
    const label = major && !(marked && Math.abs(x(v) - x(spec.mark)) < DIAL_PX);
    return `<line class="${major ? 'is-major' : ''}" x1="${x(v)}" x2="${x(v)}" y1="4" y2="${major ? 28 : 18}"/>`
      + (label ? `<text x="${x(v)}" y="45" text-anchor="middle">${v}</text>` : '');
  });
  if (marked) {
    ticks.push(`<line class="is-mark" x1="${x(spec.mark)}" x2="${x(spec.mark)}" y1="4" y2="46"/>`
      + `<text class="is-mark" x="${x(spec.mark)}" y="62" text-anchor="middle">${spec.mark}</text>`);
  }
  const tape = $(`dial-${name}-tape`);
  tape.innerHTML = `<svg width="${Math.max(1, x(spec.max))}" height="66" aria-hidden="true">${ticks.join('')}</svg>`;
  tape.setAttribute('aria-valuemin', String(spec.min));
  tape.setAttribute('aria-valuemax', String(spec.max));
  if (marked && !values.includes(spec.mark)) values.push(spec.mark);
  const reset = $(`dial-${name}-reset`);
  reset.textContent = spec.mark === null ? '' : `Back to ${spec.mark}`;
  dials[name] = { ...spec, values, dragging: false, held: false, settle: null };
}

/* The difference from the recommendation, in words. */
function renderDialNote(name) {
  const dial = dials[name];
  const value = parseDecimal($(`wiz-${name}`).value);
  const note = $(`dial-${name}-note`);
  const known = Number.isFinite(value);
  const diff = known && dial.mark !== null ? Math.round((value - dial.mark) * 10) / 10 : null;
  note.classList.toggle('is-off', Boolean(diff));
  note.classList.toggle('is-none', dial.mark === null);
  note.textContent = dial.mark === null ? 'No recommendation'
    : diff === null ? `Recommended ${dial.mark}`
      : diff === 0 ? '✓ As recommended'
        : `${Math.abs(diff)} ${diff > 0 ? dial.more : dial.less}`;
  $(`dial-${name}-reset`).hidden = !diff;
  const tape = $(`dial-${name}-tape`);
  if (known) tape.setAttribute('aria-valuenow', String(value));
  else tape.removeAttribute('aria-valuenow');
}

/* Move the tape to the number in the field, without that counting as a drag. */
function syncDial(name) {
  const dial = dials[name];
  if (!dial) return;
  clearTimeout(dial.settle);
  dial.dragging = false;
  const typed = parseDecimal($(`wiz-${name}`).value);
  const value = Number.isFinite(typed) ? typed : dial.mark ?? (dial.min + dial.max) / 2;
  const at = Math.min(dial.max, Math.max(dial.min, value));
  $(`dial-${name}-tape`).scrollLeft = ((at - dial.min) / dial.grid) * DIAL_PX;
  renderDialNote(name);
}

function setDial(name, value) {
  const dial = dials[name];
  if (!dial) return;
  $(`wiz-${name}`).value =
    String(roundDial(Math.min(dial.max, Math.max(dial.min, value))));
  syncDial(name);
}

/* One step from the current number; the first press on an empty field lands on
   the recommendation, or the middle of the range. */
function stepDial(name, by) {
  const dial = dials[name];
  if (!dial) return;
  const value = parseDecimal($(`wiz-${name}`).value);
  setDial(name, Number.isFinite(value) ? value + by
    : dial.mark ?? Math.round((dial.min + dial.max) / 2));
}

/* Snapping is done here rather than with scroll-snap: that would also pull a
   typed or nudged tenth onto the nearest half as soon as it was shown. */
function settleDial(name) {
  const dial = dials[name];
  clearTimeout(dial.settle);
  dial.settle = setTimeout(() => {
    if (dial.dragging && !dial.held) syncDial(name);
  }, 140);
}

function dialScrolled(name) {
  const dial = dials[name];
  if (!dial?.dragging) return;
  const at = dial.min + ($(`dial-${name}-tape`).scrollLeft / DIAL_PX) * dial.grid;
  const value = dial.values.reduce((best, v) =>
    (Math.abs(v - at) < Math.abs(best - at) ? v : best));
  const field = $(`wiz-${name}`);
  if (field.value !== String(value)) {
    field.value = String(value);
    // A tick per step, a firmer one on the recommendation. Android only:
    // Safari has no vibration API, and iOS 26.5 closed the ways around that.
    navigator.vibrate?.(value === dial.mark ? 25 : 8);
  }
  renderDialNote(name);
  settleDial(name);
}

['grind', 'dose', 'temp'].forEach((name) => {
  const tape = $(`dial-${name}-tape`);
  if (!tape) return;
  let mouseX = null;
  const grab = () => { if (dials[name]) { dials[name].dragging = true; dials[name].held = true; } };
  const release = () => {
    if (!dials[name]?.held) return;
    dials[name].held = false;
    settleDial(name);
  };
  tape.addEventListener('scroll', () => dialScrolled(name), { passive: true });
  tape.addEventListener('touchstart', grab, { passive: true });
  tape.addEventListener('touchend', release);
  tape.addEventListener('touchcancel', release);
  tape.addEventListener('wheel', (e) => {
    if (dials[name] && Math.abs(e.deltaX) > Math.abs(e.deltaY)) dials[name].dragging = true;
  }, { passive: true });
  // A mouse cannot drag a scroller by itself.
  tape.addEventListener('pointerdown', (e) => {
    if (e.pointerType !== 'mouse') return;
    grab();
    mouseX = e.clientX;
    tape.setPointerCapture(e.pointerId);
  });
  tape.addEventListener('pointermove', (e) => {
    if (mouseX === null) return;
    tape.scrollLeft -= e.clientX - mouseX;
    mouseX = e.clientX;
  });
  ['pointerup', 'pointercancel'].forEach((type) => tape.addEventListener(type, () => {
    if (mouseX === null) return;
    mouseX = null;
    release();
  }));
  tape.addEventListener('keydown', (e) => {
    const by = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[e.key];
    if (!by || !dials[name]) return;
    e.preventDefault();
    stepDial(name, by * dials[name].grid);
  });
  on(`wiz-${name}`, 'input', () => syncDial(name));
});
document.querySelectorAll('.dial-nudge').forEach((btn) => btn.addEventListener('click', () => {
  const name = btn.dataset.dial;
  if (dials[name]) stepDial(name, Number(btn.dataset.nudge) * dials[name].nudge);
}));
document.querySelectorAll('.dial-reset').forEach((btn) => btn.addEventListener('click', () => {
  const dial = dials[btn.dataset.dialReset];
  if (dial && dial.mark !== null) setDial(btn.dataset.dialReset, dial.mark);
}));

function openShotWizard() {
  if (!currentCoffeeData && !currentBeanId) {
    showToast('Nothing to log — pick a coffee first');
    return;
  }
  const plan = currentRecipe;
  const dose = currentScanDose() ?? currentCoffeeData?.preferred_dose_g ?? '';
  $('wiz-grind').value = plan?.grind_clicks ?? '';
  $('wiz-dose').value = dose === '' ? '' : String(dose);
  // Never filled in: whoever did not weigh it would log the target as measured.
  $('wiz-yield').value = '';
  $('wiz-yield').placeholder = plan?.yield_g != null ? `aim ${plan.yield_g}` : '36';
  $('wiz-time').value = '';
  // The engine's target if it recommends one, else whatever you used last.
  const temp = plan?.brew_temp_c ?? lastBrewTempC;
  $('wiz-temp').value = temp === null || temp === undefined ? '' : String(temp);
  const tempHint = $('wiz-temp-hint');
  if (tempHint) {
    tempHint.textContent = plan?.brew_temp_c != null
      ? ''
      : 'Recorded either way — shots at different temperatures are not '
        + 'compared as evidence about the grind.';
  }
  const aiHint = $('wiz-ai-hint');
  if (aiHint) {
    const ai = aiSuggestion;
    aiHint.hidden = !ai;
    aiHint.textContent = ai
      ? `The AI suggested: grind ${ai.grind_clicks}, ${ai.dose_g} g in, ${ai.yield_g} g out`
        + (ai.brew_temp_c != null ? `, ${ai.brew_temp_c} °C.` : '.')
      : '';
  }
  $('wiz-astringent').checked = false;
  wizTaste = null;
  document.querySelectorAll('#taste-scale .taste-btn')
    .forEach((b) => b.classList.remove('is-selected'));
  wizRating = null;
  document.querySelectorAll('#rating-scale .taste-btn')
    .forEach((b) => b.classList.remove('is-selected'));

  const skip = $('btn-timer-skip');
  if (skip) skip.hidden = false;

  resetTimer();

  Object.entries(dialSpecs()).forEach(([name, spec]) => drawDial(name, spec));
  // Shown first: a tape inside a hidden overlay cannot be scrolled into place.
  $('shot-wizard').classList.remove('hidden');
  noteEvent('screen', 'shot-wizard');
  showWizStep(1);
  history.pushState(historyHere(), '');
  document.body.classList.add('modal-open');
  acquireWakeLock();
}

function closeShotWizard() {
  stopTicker();
  soundClose();
  $('shot-wizard')?.classList.add('hidden');
  syncModalScrollLock();
  releaseWakeLock();
  // Its steps are not places to go back to any more.
  if (history.state?.wiz) history.go(-history.state.wiz);
}

/* Keep the screen on while the shot wizard is open: the phone dims around
   25 s, mid-shot, and a tap to wake it lands on the timer. Wake Lock needs a
   secure context, so it is a no-op over plain HTTP. The OS drops the lock
   whenever the page is hidden, so it is re-taken on return. */
let wakeLock = null;
async function acquireWakeLock() {
  if (!('wakeLock' in navigator) || wakeLock) return;
  try {
    wakeLock = await navigator.wakeLock.request('screen');
    wakeLock.addEventListener('release', () => { wakeLock = null; });
  } catch {
    wakeLock = null; // Denied (e.g. low battery): the screen just dims as before.
  }
}
function releaseWakeLock() {
  wakeLock?.release().catch(() => {});
  wakeLock = null;
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible'
      && !$('shot-wizard')?.classList.contains('hidden')) {
    acquireWakeLock();
  }
});

on('timer-surface', 'click', () => advanceTimer());
on('btn-timer-skip', 'click', (e) => { e.stopPropagation(); skipToPull(); });
on('btn-timer-reset', 'click', (e) => { e.stopPropagation(); resetTimer(); });
on('btn-timer-choked', 'click', () => logChokedShot());
on('sound-on', 'change', (e) => soundToggle(e.target.checked));
on('btn-sound-teach', 'click', () => soundTeachOpen());
on('btn-sound-record', 'click', () => soundTeachRecord());
on('btn-sound-teach-close', 'click', () => soundTeachClose());
on('btn-sound-compare', 'click', () => soundCompareOpen());
on('btn-sound-copy', 'click', () => soundCopy());
on('btn-sound-clear', 'click', () => soundClear());
on('btn-sound-compare-close', 'click', () => closeDialog('sound-compare-dialog'));
on('btn-wizard-exit', 'click', () => { if (!savingShot) closeShotWizard(); });
on('btn-wiz-back', 'click', () => {
  if (savingShot) return;
  if (history.state?.wiz > 1) history.back();
  else showWizStep(Math.max(1, wizStep - 1));
});

on('btn-wiz-next', 'click', () => {
  if (wizStep < 3) {
    showWizStep(wizStep + 1);
    history.pushState(historyHere(), '');
    return;
  }
  const timed = wizTimedShot();
  const typedTime = parseDecimal($('wiz-time').value);
  saveFeedback({
    grind: $('wiz-grind').value.trim().replace(',', '.'),
    dose: parseDecimal($('wiz-dose').value),
    yield_g: parseDecimal($('wiz-yield').value),
    time_s: Number.isFinite(typedTime) ? typedTime : timed.time_s,
    preinfusion_s: timed.preinfusion_s,
    pause_s: timed.pause_s,
    taste_axis: wizTaste,
    rating: wizRating,
    astringent: $('wiz-astringent').checked,
    brew_temp_c: parseDecimal($('wiz-temp').value),
  });
});

/* Nothing came out, so there is nothing to time, weigh or taste. */
function logChokedShot() {
  if (savingShot) return;
  const grind = $('wiz-grind').value.trim().replace(',', '.');
  const question = grind
    ? `Log that the shot choked at grind ${grind}? The next recipe will be coarser.`
    : 'Log that the shot choked? Without a grind setting the next recipe cannot avoid it.';
  if (!window.confirm(question)) return;
  saveFeedback({
    grind,
    dose: parseDecimal($('wiz-dose').value),
    brew_temp_c: parseDecimal($('wiz-temp').value),
    choked: true,
  });
}

document.querySelectorAll('#taste-scale .taste-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const value = btn.dataset.taste;
    wizTaste = wizTaste === value ? null : value;
    document.querySelectorAll('#taste-scale .taste-btn').forEach((b) => {
      b.classList.toggle('is-selected', b.dataset.taste === wizTaste);
    });
  });
});

document.querySelectorAll('#rating-scale .taste-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const value = Number(btn.dataset.rating);
    wizRating = wizRating === value ? null : value;
    document.querySelectorAll('#rating-scale .taste-btn').forEach((b) => {
      b.classList.toggle('is-selected', Number(b.dataset.rating) === wizRating);
    });
  });
});

on('btn-worked', 'click', () => openShotWizard());

/* The wizard cannot be left while its shot is being saved: the answer would
   land on whichever coffee was opened meanwhile. That is why the save gives up
   by itself. Sending it again is safe, the server stores a shot once. */
let savingShot = false;
const SAVE_GIVES_UP_MS = 30000;

async function saveFeedback(worked) {
  if (!currentCoffeeData && !currentBeanId) {
    // Was a silent early-return, which swallowed the shot with no explanation.
    showToast('Nothing to log — pick a coffee first');
    return;
  }
  // The wizard stays open until the save is known to have worked. Closing it
  // first threw away everything the user had just typed whenever the request
  // failed, so a failed save cost them the shot as well as the log.
  const next = $('btn-wiz-next');
  const nextLabel = next ? next.textContent : '';
  if (next) { next.disabled = true; next.textContent = 'Saving…'; }
  savingShot = true;
  const letGo = () => {
    savingShot = false;
    if (next) { next.disabled = false; next.textContent = nextLabel; }
  };

  const actualGrind = worked && worked.grind ? worked.grind : null;
  const doseUsed = worked && worked.dose > 0
    ? worked.dose
    : (currentScanDose() ?? currentCoffeeData.preferred_dose_g ?? null);
  const num = (v) => (Number.isFinite(v) && v > 0 ? v : null);
  // Nobody pre-infuses for five minutes: the timer was left running.
  const prep = (v) => (num(v) !== null && v <= 300 ? v : null);
  if (num(worked?.brew_temp_c) !== null) lastBrewTempC = worked.brew_temp_c;

  try {
    const res = await apiFetch('/api/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        // By id once it has one: a coffee without a readable name has nothing
        // else to be known by.
        coffee_data:    currentBeanId
          ? { ...currentCoffeeData, bean_id: currentBeanId } : currentCoffeeData,
        actual_grind:   actualGrind,
        dose_g:         doseUsed,
        // Anything left blank is sent as null and stored as unmeasured.
        // Never filled in with a plausible-looking default.
        yield_g:        num(worked?.yield_g),
        time_s:         num(worked?.time_s),
        taste_axis:     worked?.taste_axis ?? null,
        rating:         worked?.rating ?? null,
        astringent:     worked?.astringent ?? null,
        choked:         worked?.choked ?? false,
        preinfusion_s:  prep(worked?.preinfusion_s),
        pause_s:        prep(worked?.pause_s),
        brew_temp_c:    num(worked?.brew_temp_c),
        recommendation_id: currentRecommendationId,
        ai_recommendation_id: aiSuggestion?.recommendation_id ?? null,
        image_name:     currentImageName,
      }),
      giveUpAfterMs: SAVE_GIVES_UP_MS,
    });
    if (!res.ok) {
      // getApiErrorMessage, not `d.detail`: a 422 sends detail as an array of
      // objects, and stringifying that is where "❌ [object Object]" came from.
      const d = await res.json().catch(() => ({}));
      throw new Error(getApiErrorMessage(d, 'Save failed'));
    }

    // A bag's first shot creates the coffee; from here on it is addressed by
    // id, which is what lets its history show straight away.
    const saved = await res.json().catch(() => ({}));
    letGo();  // before the refresh below: the next shot may start meanwhile
    if (saved.bean_id) currentBeanId = Number(saved.bean_id);
    currentImageName = null;

    if (!worked?.choked) soundKeepShot(wizMarks);
    closeShotWizard();
    hideToast();  // an earlier try's error is no longer true
    // That recommendation has been consumed. Clearing it here is what stops
    // a second shot being logged against the same recommendation_id.
    clearRecommendation();
    showPanel('scan-success');
    loadHistory(currentBeanId);

    // Fold the shot into the next suggestion, so "Next shot" already has it.
    const refreshed = await refreshRecommendation({
      dose: currentScanDose(),
      silent: true,
    });
    const sub = $('success-sub');
    if (sub) {
      sub.textContent = refreshed
        ? 'Recipe updated with that shot. Tap "Next shot" to see it.'
        : 'Every measured shot sharpens the next recommendation.';
    }
  } catch (err) {
    if (savingShot) letGo();
    showError('❌ ' + (err.message || 'Could not save'));
  }
}

/* ── Reporting a problem (accounts mode only) ───────────────────────────── */
let reportsEnabled = false;
/* What the open form will send, fixed when it opened: { id, details }, and
   whose report it is. */
let reportDraft = null;
let reportOwner = null;
let reportTried = null;
let reportSending = false;
let reportFiles = [];
const MAX_SCREENSHOTS = 3;
const MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024;
const SCREENSHOT_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

/* Who used the app last, so that a page opened without a connection knows
   whose report it is keeping. */
const REPORT_OWNER = 'wcda-report-owner';

function lastOwner() {
  try {
    return localStorage.getItem(REPORT_OWNER);
  } catch {
    return null;
  }
}

function rememberOwner(owner) {
  try {
    if (owner) localStorage.setItem(REPORT_OWNER, owner);
    else localStorage.removeItem(REPORT_OWNER);
  } catch {
    // Storage is off: reports are not kept while offline.
  }
}

function setReporting(enabled) {
  reportsEnabled = enabled;
  if ($('report-group')) $('report-group').hidden = !enabled;
}

/* For someone who cannot sign in, and so cannot reach the form. */
function showContact(address) {
  const link = $('signin-contact');
  if (!link) return;
  link.hidden = !address;
  if (!address) return;
  const body = `\n\n---\nApp v${BUNDLE_VERSION}\n${navigator.userAgent}`;
  link.href = `mailto:${address}?subject=${encodeURIComponent("Barista AI: can't sign in")}`
    + `&body=${encodeURIComponent(body)}`;
}

function reportDetails() {
  const whole = (value) => (Number.isInteger(value) ? value : null);
  const wizardOpen = !$('shot-wizard').classList.contains('hidden');
  return {
    app_version: BUNDLE_VERSION,
    server_version: serverAssetVersion,
    engine_version: engineVersion,
    user_agent: clip(navigator.userAgent, 500),
    screen_size: `${window.innerWidth}x${window.innerHeight}`,
    language: clip(navigator.language ?? '', 100),
    installed: matchMedia('(display-mode: standalone)').matches || navigator.standalone === true,
    online: navigator.onLine,
    screen: wizardOpen ? `shot-wizard step ${wizStep}` : currentTab,
    dialog: [...document.querySelectorAll('.dialog-overlay:not(.hidden)')].at(-1)?.id ?? null,
    bean_id: whole(currentBeanId),
    recommendation_id: whole(currentRecommendationId),
    events: [...recentEvents.list],
  };
}

/* What was typed or picked stays if the form is closed without sending. */
function openReport() {
  hideToast();
  if (reportSending) {
    openDialog('report-dialog');  // the one still on its way
    return;
  }
  reportOwner = accountOwner ?? lastOwner();
  if (reportOwner) eventsBelongTo(reportOwner);
  reportTried = null;
  reportDraft = { id: crypto.randomUUID(), details: reportDetails() };
  $('report-details').textContent = JSON.stringify(reportDraft.details, null, 2);
  $('report-more').open = false;
  $('report-reply').textContent = accountEmail
    ? `We can answer you at ${accountEmail}.`
    : 'We can answer you at the address you sign in with.';
  $('report-error').textContent = '';
  openDialog('report-dialog');
}

function renderReportFiles() {
  const list = $('report-shots');
  list.replaceChildren(...reportFiles.map((file, i) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'report-shot';
    button.setAttribute('aria-label', `Remove screenshot ${i + 1}`);
    const img = document.createElement('img');
    img.alt = '';
    // A data: URL, because the CSP allows no blob: pictures.
    const reader = new FileReader();
    reader.onload = () => { img.src = reader.result; };
    reader.readAsDataURL(file);
    button.append(img);
    button.addEventListener('click', () => {
      reportFiles = reportFiles.filter((f) => f !== file);
      renderReportFiles();
    });
    return button;
  }));
  $('btn-report-add').hidden = reportFiles.length >= MAX_SCREENSHOTS;
}

function postReport(owner, report, files) {
  const body = new FormData();
  body.append('report', JSON.stringify(report));
  files.forEach((file, i) => body.append('screenshots', file, `screenshot-${i + 1}`));
  // Refused if somebody else has signed in here since it was written.
  const headers = owner ? { 'X-WCDA-Account': owner } : {};
  return apiFetch('/api/reports', { method: 'POST', body, headers });
}

/* Reports that could not be sent yet, screenshots included, by their id. */
function keptReports(mode, action) {
  return new Promise((resolve, reject) => {
    const opening = indexedDB.open('wcda-reports', 1);
    opening.onupgradeneeded = () => opening.result.createObjectStore('reports', { keyPath: 'id' });
    opening.onerror = () => reject(opening.error);
    opening.onsuccess = () => {
      const db = opening.result;
      const work = db.transaction('reports', mode);
      const request = action(work.objectStore('reports'));
      work.oncomplete = () => { db.close(); resolve(request.result); };
      work.onabort = () => { db.close(); reject(work.error); };
    };
  });
}

/* Copies the pictures: the phone may move or delete the originals. */
async function keepReport(owner, report, files) {
  const pictures = await Promise.all(files.map(async (file) => (
    { type: file.type, data: await file.arrayBuffer() }
  )));
  await keptReports('readwrite', (store) => store.put({ id: report.id, owner, report, pictures }));
}

function dropReport(id) {
  return keptReports('readwrite', (store) => store.delete(id));
}

let sendingReports = false;

/* Only this account's: another person's wait until they are back. */
async function sendWaitingReports() {
  if (sendingReports || !reportsEnabled || !accountOwner) return;
  sendingReports = true;
  try {
    const kept = await keptReports('readonly', (store) => store.getAll());
    for (const { id, owner, report, pictures } of kept) {
      if (owner !== accountOwner) continue;
      if (reportSending && id === reportDraft.id) continue;  // on its way already
      const files = pictures.map(({ type, data }) => new Blob([data], { type }));
      const refused = (res) => [400, 413, 422].includes(res.status);
      let res = await postReport(owner, report, files);
      const withoutPictures = refused(res) && files.length > 0;
      // The words matter more than a picture the server cannot read.
      if (withoutPictures) res = await postReport(owner, report, []);
      if (res.ok) {
        await dropReport(id);
        showToast(withoutPictures
          ? 'Your saved report was sent, but its screenshots could not be read.'
          : 'Your saved report was sent.', 6000);
      } else if (refused(res) && !$('report-text').value) {
        // It would be refused every time, so hand it back instead.
        openReport();
        $('report-text').value = report.text;
        $('report-error').textContent = 'This saved report could not be sent. Please send it again.';
        await dropReport(id);
        break;
      }
    }
  } catch {
    // Still no connection, or no storage: next time.
  } finally {
    sendingReports = false;
  }
}

async function forgetReports(owner) {
  try {
    const kept = await keptReports('readonly', (store) => store.getAll());
    await Promise.all(kept.filter((r) => r.owner === owner).map((r) => dropReport(r.id)));
  } catch {
    // Without storage there are none.
  }
}

window.addEventListener('online', () => {
  if (accountOwner) sendWaitingReports();
  else if (reportsEnabled) loadVersion();  // which finds out who this is, then sends
});

function reportDone(message) {
  $('report-text').value = '';
  reportFiles = [];
  renderReportFiles();
  closeDialog('report-dialog');
  showToast(message, 4000);
}

on('btn-report', 'click', openReport);
on('btn-report-cancel', 'click', () => closeDialog('report-dialog'));
on('btn-report-add', 'click', () => $('report-files').click());
on('report-files', 'change', (event) => {
  const picked = [...event.target.files];
  // Checked here too, because a report kept offline cannot ask again.
  const good = picked.filter((file) => (
    SCREENSHOT_TYPES.includes(file.type) && file.size <= MAX_SCREENSHOT_BYTES
  ));
  reportFiles = [...reportFiles, ...good].slice(0, MAX_SCREENSHOTS);
  event.target.value = '';  // so that the same picture can be picked again
  $('report-error').textContent = good.length === picked.length
    ? ''
    : 'Screenshots must be JPEG, PNG or WebP pictures of at most 8 MB.';
  renderReportFiles();
});

/* Kept on the phone before it is sent, not after sending fails: while it waits
   for a sign-in code or a slow upload, the phone may drop the app. */
async function sendReport() {
  const text = $('report-text').value;
  if (!text.trim()) {
    $('report-text').focus();
    throw new Error('Say what happened first.');
  }
  const owner = reportOwner;
  const files = reportFiles;
  // Changed after a send whose fate is unknown: a new report, or the server
  // would take it for the old one and drop the change.
  if (reportTried && (reportTried.text !== text || reportTried.files !== files)) {
    reportDraft.id = crypto.randomUUID();
  }
  reportTried = { text, files };
  const report = { ...reportDraft, text };
  let kept = false;
  if (owner) {
    kept = await keepReport(owner, report, files).then(() => true, () => false);
  }

  let res = null;
  try {
    res = await postReport(owner, report, files);
  } catch {
    // No connection.
  }
  const later = !res || res.status >= 500 || res.status === 409;
  if (later && !kept) {
    throw new Error(res ? 'Something went wrong. Try again.' : 'No connection. Try again.');
  }
  if (!later && kept) await dropReport(report.id).catch(() => {});
  if (res?.status === 409) {
    reportDone('Another account is signed in here now. Your report waits until you are back.');
  } else if (later) {
    reportDone(res
      ? 'It could not be sent now. The app will try again later.'
      : 'No connection. Your report will be sent when you are back online.');
  } else if (res.ok) {
    reportDone('Thanks, your report was sent.');
  } else {
    const data = await res.json().catch(() => ({}));
    throw new Error(getApiErrorMessage(data, 'Something went wrong. Try again.'));
  }
}

on('btn-report-send', 'click', () => {
  if (reportSending) return;
  const button = $('btn-report-send');
  const fields = $('report-dialog').querySelector('.dialog-body');
  reportSending = true;
  fields.inert = true;
  button.textContent = 'Sending…';
  runStep(button, $('report-error'), sendReport).finally(() => {
    reportSending = false;
    fields.inert = false;
    button.textContent = 'Send';
  });
});

/* ── Settings ───────────────────────────────────────────────────────────── */
// Who the server says we are. Only meaningful on the shared instance, so the
// card stays hidden in single-user mode rather than showing a placeholder name.
async function loadAccount() {
  const group = $('account-group');
  if (!group) return;
  try {
    const res = await apiFetch('/api/whoami');
    if (!res.ok) return;
    const data = await res.json();
    if (data.auth_mode === 'single' || !data.owner) return;
    if (data.auth_mode === 'accounts') {
      accountEmail = data.email;
      accountOwner = data.owner;
      eventsBelongTo(accountOwner);
      if (reportsEnabled) rememberOwner(accountOwner);
      sendWaitingReports();
    }
    $('account-owner').textContent = data.email ?? data.owner;
    // Signing out, downloading and deleting exist in accounts mode only.
    $('account-actions').hidden = data.auth_mode !== 'accounts';
    group.hidden = false;
  } catch {
    // Non-fatal: the rest of Settings is still usable without it.
  }
}

on('btn-export', 'click', async () => {
  try {
    // Asks to sign in first if need be: a plain link would save the refusal.
    if (!(await apiFetch('/api/whoami')).ok) throw new Error();
    $('export-link').click();
  } catch {
    showError('❌ Could not download your data');
  }
});

on('btn-sign-out', 'click', async () => {
  try {
    await authPost('sign-out', {});
    clearEvents();
    rememberOwner(null);
    location.reload();
  } catch {
    showError('❌ Could not sign out. Try again.');
  }
});

/* Deleting the account: say what goes, mail a code, then do it. */
let deleteChallenge = null;

function syncDeleteButton() {
  const button = $('btn-delete-confirm');
  const typed = $('delete-code').value.trim() !== '';
  button.textContent = deleteChallenge && typed ? 'Delete everything' : 'E-mail me a code';
  button.classList.toggle('btn-danger', Boolean(deleteChallenge && typed));
  // Once the code is on its way, there is nothing to press until it is typed.
  button.hidden = Boolean(deleteChallenge) && !typed;
  $('delete-code-field').hidden = !deleteChallenge;
}

on('btn-delete-account', 'click', () => {
  deleteChallenge = null;
  $('delete-code').value = '';
  $('delete-error').textContent = '';
  syncDeleteButton();
  openDialog('delete-account-dialog');
});
on('btn-delete-export', 'click', () => $('btn-export').click());
on('btn-close-delete', 'click', () => closeDialog('delete-account-dialog'));
on('delete-code', 'input', () => {
  $('delete-error').textContent = '';
  syncDeleteButton();
});

on('btn-delete-confirm', 'click', () => {
  runStep($('btn-delete-confirm'), $('delete-error'), async () => {
    const sending = !deleteChallenge;
    const res = sending
      ? await apiFetch('/api/account/delete-code', { method: 'POST' })
      : await apiFetch('/api/account', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ challenge_id: deleteChallenge, code: $('delete-code').value }),
      });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Something went wrong. Try again.'));
    if (!sending) {
      clearEvents();
      rememberOwner(null);
      await forgetReports(accountOwner);
      location.reload();
      return;
    }
    deleteChallenge = data.challenge_id;
    syncDeleteButton();
    $('delete-code').focus();
  });
});

async function loadSettings() {
  try {
    const res = await apiFetch('/api/settings');
    const set = await res.json();
    $('dose-input').value = set.dose_g ?? '';
  } catch {
    showError('⚠️ Could not load settings');
  }
}

/* ── Gear ───────────────────────────────────────────────────────────────── */
const slotFor = (type) => (type === 'grinder' ? 'grinder' : 'machine');
const gearName = (item) => `${item.brand} ${item.model}`;
const gearChosen = () => Boolean(currentGear.grinder && currentGear.machine);
/* Models alone: two full names do not fit in the header. */
const gearLabel = () => `${currentGear.grinder.model} · ${currentGear.machine.model}`;

async function loadGear() {
  try {
    const [gearRes, libraryRes] = await Promise.all([
      apiFetch('/api/gear'),
      apiFetch('/api/equipment/library'),
    ]);
    const [gear, library] = await Promise.all([gearRes.json(), libraryRes.json()]);
    if (!gearRes.ok) throw new Error(getApiErrorMessage(gear, 'Could not load your gear'));
    if (!libraryRes.ok) throw new Error(getApiErrorMessage(library, 'Could not load your gear'));

    currentGear = gear;
    gearLoaded = true;
    cachedEquipmentLibrary = library;
    renderGear();
    if (!gearChosen()) openGearDialog();
  } catch (err) {
    showError('⚠️ ' + (err.message || 'Could not load your gear'));
  }
}

function renderGear() {
  $('gear-chip-name').textContent = gearChosen() ? gearLabel() : 'Your gear';
  renderRecents();  // the last grind shows only for this grinder

  GEAR_SLOTS.forEach((slot) => {
    const items = cachedEquipmentLibrary[`${slot}s`];
    // A pick that has been deleted since is no pick.
    if (!items.some((item) => item.id === gearDraft[slot])) gearDraft[slot] = null;
    const picked = currentGear[slot]?.id ?? gearDraft[slot];
    ['gear', 'settings'].forEach((place) => {
      const options = items.map((item) => new Option(gearName(item), String(item.id)));
      if (!picked) options.unshift(new Option('Choose…', ''));
      $(`${place}-${slot}`).replaceChildren(...options);
      $(`${place}-${slot}`).value = String(picked ?? '');
    });
  });

  const first = !gearChosen();
  $('gear-dialog-title').textContent = first ? 'What do you brew with?' : 'Brewing with';
  $('gear-dialog-sub').textContent = first
    ? 'Every recipe is worked out for your own grinder and machine.'
    : 'A change recalculates the recipe on screen.';
  $('btn-gear-done').textContent = first ? 'Continue' : 'Done';
  $('btn-gear-done').disabled = first && !(gearDraft.grinder && gearDraft.machine);

  const own = [...cachedEquipmentLibrary.grinders, ...cachedEquipmentLibrary.machines]
    .filter((item) => item.editable);
  $('own-gear').hidden = !own.length;
  $('own-gear-list').replaceChildren(...own.map((item) => {
    const row = document.createElement('div');
    row.className = 'gear-list-item';
    row.innerHTML = `
      <span class="gear-list-name">${escapeHtml(gearName(item))}</span>
      <button class="btn btn-sm btn-ghost">Edit</button>
    `;
    row.querySelector('button').addEventListener('click', () => openEquipmentForm(item.type, item));
    return row;
  }));
}

function openGearDialog() {
  renderGear();
  openDialog('gear-dialog');
}

/* The first time, both are saved together; after that each pick is a switch. */
async function pickGear(slot, id) {
  if (!id) return;
  if (!gearChosen()) {
    gearDraft[slot] = id;
    renderGear();
    return;
  }
  const next = { grinder: currentGear.grinder.id, machine: currentGear.machine.id, [slot]: id };
  await saveGear(next.grinder, next.machine);
}

async function finishGearDialog() {
  if (gearChosen() || await saveGear(gearDraft.grinder, gearDraft.machine)) {
    closeDialog('gear-dialog');
  }
}

/* Each save names both, so a second pick has to wait for the first. */
function lockGearLists(locked) {
  ['gear', 'settings'].forEach((place) => {
    GEAR_SLOTS.forEach((slot) => { $(`${place}-${slot}`).disabled = locked; });
  });
}

async function saveGear(grinderId, machineId) {
  lockGearLists(true);
  try {
    const res = await apiFetch('/api/gear', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ grinder_id: grinderId, machine_id: machineId }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not save your gear'));

    currentGear = data;
    renderGear();
    lockGearLists(false);

    // The recipe on screen belongs to the gear it was computed for. Leaving it
    // there after a switch would show one grinder's numbers under another.
    if (currentBeanId || currentCoffeeData) {
      await refreshRecommendation({ dose: currentScanDose() });
      loadHistory(currentBeanId);
    } else {
      clearRecommendation();
    }
    showToast(`Now on ${gearLabel()}`);
    return true;
  } catch (err) {
    lockGearLists(false);
    renderGear();  // the lists go back to what is really chosen
    showError('❌ ' + (err.message || 'Could not save your gear'));
    return false;
  }
}

/* Capability fields, mapped to their inputs. Blank means "unknown", which the
   engine treats as a reason to abstain rather than a reason to guess. */
const CAP_FIELDS = {
  grind_min_clicks: 'equipment-form-grind-min',
  grind_max_clicks: 'equipment-form-grind-max',
  grind_step_clicks: 'equipment-form-grind-step',
  grind_um_per_click: 'equipment-form-grind-um',
  finer_direction: 'equipment-form-finer-direction',
  burr_type: 'equipment-form-burr-type',
  basket_size_g: 'equipment-form-basket',
  temp_min_c: 'equipment-form-temp-min',
  temp_max_c: 'equipment-form-temp-max',
  spec_source: 'equipment-form-spec-source',
};

const EQUIPMENT_FORMS = {
  grinder: { title: 'Add a grinder', brand: 'e.g. Kingrinder', model: 'e.g. K6' },
  espresso_machine: { title: 'Add a machine', brand: 'e.g. DeLonghi', model: 'e.g. Dedica EC685' },
};

/* One entry: a new one of this type, or one of the user's own to change. */
function openEquipmentForm(type, item = null) {
  const form = EQUIPMENT_FORMS[type];
  equipmentFormType = type;
  equipmentEditingId = item?.id ?? null;
  $('equipment-form-title').textContent = item ? gearName(item) : form.title;
  $('equipment-form-brand').placeholder = form.brand;
  $('equipment-form-model').placeholder = form.model;
  $('equipment-form-brand').value = item?.brand ?? '';
  $('equipment-form-model').value = item?.model ?? '';
  Object.entries(CAP_FIELDS).forEach(([key, id]) => {
    $(id).value = item?.[key] ?? '';
  });
  $('equipment-form-finer-direction').value = item?.finer_direction || 'lower_is_finer';
  $('equipment-form-temp-controllable').checked = Boolean(item?.temp_controllable);
  // A grinder has no basket; a machine has no burrs.
  $('equipment-grinder-caps').hidden = type !== 'grinder';
  $('equipment-machine-caps').hidden = type === 'grinder';
  $('btn-delete-equipment').hidden = !item;
  resetLookUp();
  openDialog('equipment-dialog');
}

/* ── Looking a product up ───────────────────────────────────────────────── */
/* The server searches the web with its own small model, which takes a minute or
   two. The answer only fills blanks; the user reads it over and saves. */
const LOOK_UP_POLL_MS = 3000;
const LOOK_UP_TRIES = 5;     // a locked phone drops its connection for a while
const MAX_SOURCE_CHARS = 2000;
const LOOK_UP_FIELDS = 4;    // how many values are searched for, of either type
let lookUpToken = 0;         // an answer to anything but the latest is dropped
let lookedUp = new Map();    // {input id: the value the search put there}
let heatTouched = false;     // an unticked box does not say whether it was left so

const looksUpStatus = (text) => { $('look-up-status').textContent = text; };

function syncLookUpButton(searching = false) {
  $('btn-look-up').disabled = searching
    || !$('equipment-form-brand').value.trim() || !$('equipment-form-model').value.trim();
}

function resetLookUp() {
  lookUpToken += 1;
  lookedUp = new Map();
  heatTouched = false;
  document.querySelectorAll('.field-source').forEach((note) => note.remove());
  looksUpStatus('');
  $('look-up').hidden = !currentGear.can_look_up;
  syncLookUpButton();
}

/* Another name is another product: what was found for the last one goes, unless
   the user has changed it since. */
function forgetLookUp() {
  lookedUp.forEach((value, id) => {
    const input = $(id);
    if (input.type === 'checkbox') input.checked = heatTouched ? input.checked : false;
    else if (input.value === value) input.value = '';
  });
  const touched = heatTouched;
  resetLookUp();
  heatTouched = touched;
}

function sourceNote(answer) {
  const note = document.createElement('span');
  note.className = 'field-source';
  let url = null;
  try {
    url = new URL(answer.source_url);
  } catch {
    // Shown without a link.
  }
  if (url && /^https?:$/.test(url.protocol)) {
    const link = document.createElement('a');
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener';
    link.textContent = url.hostname.replace(/^www\./, '');
    note.append('From ', link);
  }
  if (answer.single_source) note.append(note.hasChildNodes() ? ' · ' : '', 'one site only, please check');
  return note;
}

function fillLookedUp(answers) {
  const sources = new Set();
  answers.forEach((answer) => {
    const heat = answer.field === 'temp_controllable';
    const id = heat ? 'equipment-form-temp-controllable' : CAP_FIELDS[answer.field];
    const input = $(id);
    if (!input || (heat ? heatTouched || input.checked : input.value.trim() !== '')) return;
    if (heat) input.checked = true;
    else input.value = String(answer.value);
    lookedUp.set(id, input.value);
    const note = sourceNote(answer);
    input.closest('.field').append(note);
    // Once the user changes it, it is no longer what that page says.
    input.addEventListener('input', () => note.remove(), { once: true });
    sources.add(answer.source_url);
  });
  const source = $('equipment-form-spec-source');
  if (sources.size && !source.value.trim()) {
    const urls = [...sources];
    while (urls.join(' ').length > MAX_SOURCE_CHARS) urls.pop();
    source.value = urls.join(' ');
    lookedUp.set(source.id, source.value);
  }
}

async function pollLookUp(id) {
  for (let tries = 1; ; tries += 1) {
    try {
      return await apiFetch(`/api/gear/lookup/${id}`);
    } catch (err) {
      if (tries === LOOK_UP_TRIES) throw err;
      await new Promise((resolve) => { setTimeout(resolve, LOOK_UP_POLL_MS); });
    }
  }
}

async function lookUpDetails() {
  lookUpToken += 1;
  const token = lookUpToken;
  const stale = () => token !== lookUpToken || $('equipment-dialog').classList.contains('hidden');
  syncLookUpButton(true);
  looksUpStatus('Searching… about 1–2 minutes');

  try {
    let res = await apiFetch('/api/gear/lookup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        type: equipmentFormType,
        brand: $('equipment-form-brand').value.trim(),
        model: $('equipment-form-model').value.trim(),
      }),
    });
    for (;;) {
      const data = await res.json().catch(() => ({}));
      if (stale()) return;
      if (res.status === 429 || res.status === 400) {
        looksUpStatus(getApiErrorMessage(data, 'Try again later.'));
        break;
      }
      if (!res.ok || data.status === 'failed') throw new Error('lookup failed');
      if (data.status === 'done') {
        fillLookedUp(data.values);
        looksUpStatus(data.values.length
          ? `Found ${data.values.length} of ${LOOK_UP_FIELDS}. Check them before saving.`
          : "Nothing certain found. Leave blank what you don't know.");
        break;
      }
      looksUpStatus(data.ahead ? `In line, ${data.ahead} ahead` : 'Searching… about 1–2 minutes');
      await new Promise((resolve) => { setTimeout(resolve, LOOK_UP_POLL_MS); });
      if (stale()) return;
      res = await pollLookUp(data.id);
    }
  } catch {
    if (stale()) return;
    looksUpStatus("The search isn't available now. You can fill it in yourself.");
  }
  syncLookUpButton();
}

async function saveEquipmentFromForm() {
  const payload = {
    type: equipmentFormType,
    brand: $('equipment-form-brand').value.trim(),
    model: $('equipment-form-model').value.trim(),
    temp_controllable: $('equipment-form-temp-controllable').checked,
  };

  // A blank is unknown, never a zero the engine would treat as a real limit. On
  // an entry that exists it is sent, to take back what was there.
  Object.entries(CAP_FIELDS).forEach(([key, id]) => {
    const raw = $(id).value.trim();
    if (raw === '') {
      if (equipmentEditingId) payload[key] = null;
      return;
    }
    const numeric = key !== 'finer_direction' && key !== 'burr_type'
      && key !== 'spec_source';
    payload[key] = numeric ? parseDecimal(raw) : raw;
  });

  if (!payload.brand || !payload.model) {
    showToast('Enter the maker and the model');
    return;
  }
  // NaN would travel as null, and quietly blank the field.
  const wrong = Object.keys(payload).find((key) => Number.isNaN(payload[key]));
  if (wrong) {
    showToast(`"${$(CAP_FIELDS[wrong]).value}" is not a number`);
    $(CAP_FIELDS[wrong]).focus();
    return;
  }

  const button = $('btn-save-equipment');
  if (button.disabled) return;
  button.disabled = true;
  try {
    const url = equipmentEditingId
      ? `/api/equipment/library/${equipmentEditingId}`
      : '/api/equipment/library';
    const method = equipmentEditingId ? 'PUT' : 'POST';
    const res = await apiFetch(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not save equipment'));

    const added = !equipmentEditingId;
    closeDialog('equipment-dialog');
    await loadGear();
    // Whoever adds a grinder means to brew with it.
    if (added) await pickGear(slotFor(data.equipment.type), data.equipment.id);
    else showToast('Saved');
  } catch (err) {
    showError('❌ ' + (err.message || 'Could not save equipment'));
  } finally {
    button.disabled = false;
  }
}

async function deleteEquipment() {
  const name = $('equipment-form-title').textContent;
  if (!equipmentEditingId || !window.confirm(`Delete ${name}?`)) return;

  try {
    const res = await apiFetch(`/api/equipment/library/${equipmentEditingId}`, { method: 'DELETE' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(getApiErrorMessage(data, 'Could not delete it'));

    closeDialog('equipment-dialog');
    await loadGear();
    showToast('Deleted');
  } catch (err) {
    showError('❌ ' + (err.message || 'Could not delete it'));
  }
}

on('btn-save-dose', 'click', async () => {
  const val = parseDecimal($('dose-input').value);
  if (!val || val <= 0) { showToast('Enter a valid dose'); return; }
  await putJson('/api/settings/dose', { dose_g: val }, `Dose set to ${val}g ✓`);
});

async function putJson(url, body, successMsg) {
  try {
    const res = await apiFetch(url, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(getApiErrorMessage(d, 'Update failed'));
    }
    showToast('' + successMsg);
  } catch (err) {
    showError('❌ ' + (err.message || 'Request failed'));
  }
}

function escapeHtml(value) {
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

/* ── Dismiss dialogs: tap the backdrop or press Escape ─────────────────── */
const DIALOG_DISMISS = {
  'photo-viewer': () => closePhotoViewer(),
  'grind-dialog': () => closeDialog('grind-dialog'),
  'sound-teach-dialog': () => soundTeachClose(),
  'log-editor-dialog': () => closeRecordEditor(),
  // Until both are chosen there is nothing behind it to go back to.
  'gear-dialog': () => { if (gearChosen()) closeDialog('gear-dialog'); },
};

function dismissDialog(id) {
  (DIALOG_DISMISS[id] || (() => closeDialog(id)))();
}

document.querySelectorAll('.dialog-overlay').forEach(overlay => {
  overlay.addEventListener('click', event => {
    if (event.target === overlay) dismissDialog(overlay.id);
  });
});

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || signInWait) return;
  // The last one is the one on top: the report form can open over another.
  const open = [...document.querySelectorAll('.dialog-overlay:not(.hidden)')].at(-1);
  if (open) dismissDialog(open.id);
});

/* ── Version chip ───────────────────────────────────────────────────────── */
/* Two numbers, because one cannot answer the question: what this bundle is,
   and what the server is currently serving. When they differ, the deploy has
   not reached this device yet. */
async function loadVersion() {
  const chip = $('version-chip');
  if (!chip) return;
  chip.textContent = BUNDLE_VERSION ? `v${BUNDLE_VERSION}` : 'v?';

  try {
    const res = await fetch('/api/version', { cache: 'no-store' });
    const data = await res.json();
    serverAssetVersion = data.asset_version ?? null;
    engineVersion = data.engine_version ?? null;
    authMode = data.auth_mode ?? null;
    // Early, so a page knows whose it is before a session can end on it.
    if (authMode === 'accounts') loadAccount();
    $('scan-notice').hidden = authMode !== 'accounts';
    setReporting(data.bug_reports === true);
    showContact(data.contact_email);
    aiEnabled = data.ai_suggestion === true;
    soundEnabled = data.sound_timer === true;
    if ($('ai-card')) $('ai-card').hidden = !aiEnabled;

    if (serverAssetVersion && BUNDLE_VERSION && serverAssetVersion !== BUNDLE_VERSION) {
      chip.classList.add('is-stale');
      chip.textContent = `v${BUNDLE_VERSION} → v${serverAssetVersion}`;
      chip.title = 'A newer version is available — tap to update';
    } else {
      chip.title = 'App version';
    }
  } catch {
    // Offline: keep showing the honest local number rather than guessing.
    // Somebody remembered here means that this server takes reports.
    if (lastOwner()) setReporting(true);
  }
}

async function updateToLatest() {
  showToast('⏳ Fetching the new version…');
  try {
    const regs = (await navigator.serviceWorker?.getRegistrations?.()) ?? [];
    await Promise.all(regs.map((r) => r.update().catch(() => {})));
    const keys = (await caches?.keys?.()) ?? [];
    await Promise.all(keys.map((k) => caches.delete(k).catch(() => {})));
  } catch {
    // Even if clearing fails, a reload against a no-cache shell usually works.
  }
  location.reload();
}

on('version-chip', 'click', () => {
  if (serverAssetVersion && BUNDLE_VERSION && serverAssetVersion !== BUNDLE_VERSION) {
    // Never automatic: a reload loop against a broken deploy is worse than
    // running a stale bundle for another minute.
    updateToLatest();
    return;
  }
  const engine = engineVersion ? ` · engine ${engineVersion}` : '';
  showToast(`Up to date (v${BUNDLE_VERSION ?? '?'})${engine}`);
});

/* ── Service worker registration ────────────────────────────────────────── */
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
  });
}

/* ── Boot ───────────────────────────────────────────────────────────────── */
clearCoffee();
showPanel('recipe-empty');
showTab('tab-home', { push: false });
history.replaceState({ tab: 'tab-home' }, '');
loadGear();
loadVersion();
