/* ── Hearing the pump (experimental, WCDA_SOUND_TIMER) ───────────────────── */
/* Times the shot from the machine's hum, next to the taps, so the two can be
   compared. The taps stay the measurement: nothing here writes a shot time.

   Audio is analysed on the phone and thrown away. What is kept, in
   localStorage only, is the learned sound (a spectrum) and, per shot, the
   detected times with a coarse loudness trace to retune the detector from.

   Loaded before app.js. The first half is pure and tested in node
   (tests/test_sound_timer.py); the rest uses app.js helpers when called. */

const SOUND = {
  FFT: 4096,            // ~12 Hz bins at 48 kHz: tells mains harmonics apart
  TICK_MS: 50,
  LOW_HZ: 80, HIGH_HZ: 6000,
  FLOOR_DB: -120,       // digital silence reads -Infinity
  MIN_GAIN_DB: 3,       // a bin the pump raises by less says nothing
  ON_LEVEL: 0.5,        // 0 = the quiet that was taught, 1 = the taught pump
  OFF_LEVEL: 0.35,
  ON_HOLD_MS: 400,      // how long a change must last; it is dated to its start
  OFF_HOLD_MS: 500,
  MAX_CONTRARY: 2,      // stray ticks that do not cancel a change
  MIN_RUN_MS: 1000,
  MAX_REST_MS: 60000,   // a longer gap is a flush, not a pre-infusion
  TARGET_SHOTS: 10,
};

/* ── Pure: spectra in, times out ────────────────────────────────────────── */
function soundMean(values) {
  return values.reduce((sum, v) => sum + v, 0) / values.length;
}

function soundQuantile(values, q) {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.round((sorted.length - 1) * q)];
}

/* The bins worth comparing, as plain numbers. */
function soundBand(spectrum, sampleRate) {
  const hz = sampleRate / SOUND.FFT;
  return Array.from(
    spectrum.slice(Math.ceil(SOUND.LOW_HZ / hz), Math.floor(SOUND.HIGH_HZ / hz)),
    (db) => Math.max(SOUND.FLOOR_DB, db),
  );
}

/* How much of the taught pump is in this frame. `level` is loudness in the
   pump's own frequencies; `shape` is whether the spectrum looks like it, which
   is what tells it from a grinder or a tap that is merely loud. */
function soundScore(frame, model) {
  const { quiet, gain } = model;
  const meanGain = soundMean(gain);
  const rise = frame.map((db, i) => db - quiet[i]);
  const meanRise = soundMean(rise);
  let hit = 0; let full = 0; let cross = 0; let varRise = 0; let varGain = 0;
  gain.forEach((g, i) => {
    if (g >= SOUND.MIN_GAIN_DB) { hit += g * rise[i]; full += g * g; }
    cross += (rise[i] - meanRise) * (g - meanGain);
    varRise += (rise[i] - meanRise) ** 2;
    varGain += (g - meanGain) ** 2;
  });
  return {
    level: full ? hit / full : 0,
    shape: varRise && varGain ? cross / Math.sqrt(varRise * varGain) : 0,
  };
}

/* The loudest separate frequencies the pump adds, for showing. */
function soundPeaks(gain, sampleRate) {
  const hz = sampleRate / SOUND.FFT;
  const first = Math.ceil(SOUND.LOW_HZ / hz);
  const peaks = [];
  gain.map((g, i) => [g, Math.round((first + i) * hz)])
    .sort((a, b) => b[0] - a[0])
    .forEach(([, f]) => {
      if (peaks.length < 3 && peaks.every((p) => Math.abs(p - f) > 40)) peaks.push(f);
    });
  return peaks.sort((a, b) => a - b);
}

/* Learn the pump from frames without it and frames with it. Null when the two
   cannot be told apart, which is better than a detector that guesses. */
function soundLearn(quietFrames, pumpFrames, sampleRate) {
  if (!quietFrames.length || !pumpFrames.length) return null;
  const average = (frames) => frames[0].map((_, i) => soundMean(frames.map((f) => f[i])));
  const quiet = average(quietFrames);
  const gain = average(pumpFrames).map((db, i) => db - quiet[i]);
  const model = { sampleRate, quiet, gain, minShape: 0 };
  const without = quietFrames.map((f) => soundScore(f, model));
  const withPump = pumpFrames.map((f) => soundScore(f, model));
  if (soundQuantile(without.map((s) => s.level), 0.95) >= SOUND.OFF_LEVEL
      || soundQuantile(withPump.map((s) => s.level), 0.05) <= SOUND.ON_LEVEL) return null;
  // Half the usual likeness: pressure changes the pump's note somewhat.
  model.minShape = Math.max(0, soundQuantile(withPump.map((s) => s.shape), 0.5) / 2);
  model.peaks = soundPeaks(gain, sampleRate);
  return model;
}

/* Turns scores into pump runs. A change counts once it has lasted, and is then
   dated back to when it began. Starting needs the right shape; stopping goes by
   loudness alone, so a noise over the pump does not end the shot. */
function soundTracker(model) {
  let on = false;
  let since = null;
  let contrary = 0;
  const runs = [];
  return {
    runs,
    isOn: () => on,
    push(t, { level, shape }) {
      const heard = on
        ? level > SOUND.OFF_LEVEL
        : level > SOUND.ON_LEVEL && shape >= model.minShape;
      if (heard === on) {
        contrary += 1;
        if (contrary > SOUND.MAX_CONTRARY) since = null;
        return;
      }
      contrary = 0;
      if (since === null) since = t;
      if (t - since < (on ? SOUND.OFF_HOLD_MS : SOUND.ON_HOLD_MS)) return;
      if (on) runs[runs.length - 1].off = since; else runs.push({ on: since, off: null });
      on = !on;
      since = null;
    },
  };
}

/* The last run is the pull; the one just before it, the pre-infusion. */
function soundMarks(runs) {
  const real = runs.filter((r) => r.off === null || r.off - r.on >= SOUND.MIN_RUN_MS);
  const pull = real[real.length - 1] ?? null;
  const before = real[real.length - 2] ?? null;
  const pre = before && pull.on - before.off <= SOUND.MAX_REST_MS ? before : null;
  return {
    start: pre?.on ?? null, pressure: pre?.off ?? null,
    pull: pull?.on ?? null, stop: pull?.off ?? null,
  };
}

function soundTimes(marks) {
  const span = (a, b) => (a === null || b === null ? null : Math.round((b - a) / 100) / 10);
  return {
    pre: span(marks.start, marks.pressure),
    rest: span(marks.pressure, marks.pull),
    shot: span(marks.pull, marks.stop),
  };
}

/* ── Storage ────────────────────────────────────────────────────────────── */
const SOUND_KEYS = { model: 'wcda-sound-model', on: 'wcda-sound-on', shots: 'wcda-sound-shots' };

function soundLoad(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function soundStore(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; }
}

/* ── Microphone ─────────────────────────────────────────────────────────── */
let soundMic = null;       // { stop } while the microphone is open
let soundMicAsk = 0;       // numbers the asks, so a late permission is dropped

function soundMicError(err) {
  if (!navigator.mediaDevices?.getUserMedia) return 'The microphone only works at the HTTPS address.';
  if (err?.name === 'NotAllowedError') return 'The microphone is blocked. Allow it for this site in the browser settings.';
  if (err?.name === 'NotFoundError') return 'No microphone found.';
  return 'The microphone could not be opened.';
}

function soundMicStop() {
  soundMicAsk += 1;
  soundMic?.stop();
  soundMic = null;
}

/* Calls onFrame(time, band, sampleRate) every tick. Resolves to the open
   microphone, or null when it was closed again while permission was asked. */
async function soundMicStart(onFrame, onLost) {
  soundMicStop();
  const ask = soundMicAsk;
  if (!navigator.mediaDevices?.getUserMedia) throw new Error('no microphone API');
  // Made before the await: iOS only lets a tap start one.
  const ctx = new AudioContext();
  let stream;
  try {
    // The phone's voice clean-up exists to remove a steady hum.
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    });
    await ctx.resume();
  } catch (err) {
    stream?.getTracks().forEach((t) => t.stop());
    ctx.close();
    throw err;
  }
  if (ask !== soundMicAsk) {
    stream.getTracks().forEach((t) => t.stop());
    ctx.close();
    return null;
  }
  const analyser = ctx.createAnalyser();
  analyser.fftSize = SOUND.FFT;
  analyser.smoothingTimeConstant = 0;
  ctx.createMediaStreamSource(stream).connect(analyser);
  const spectrum = new Float32Array(analyser.frequencyBinCount);
  // A spectrum describes the window behind it, so it is dated to the middle.
  const lag = (SOUND.FFT / ctx.sampleRate) * 500;
  const opened = performance.now();
  const [track] = stream.getAudioTracks();
  track.addEventListener('ended', () => { soundMicStop(); onLost(); });
  const ticker = setInterval(() => {
    const now = performance.now();
    // Skips the first moments, which are the microphone settling.
    if (ctx.state !== 'running' || now - opened < 300) return;
    analyser.getFloatFrequencyData(spectrum);
    onFrame(now - lag, soundBand(spectrum, ctx.sampleRate), ctx.sampleRate);
  }, SOUND.TICK_MS);
  soundMic = {
    filtered: track.getSettings?.().noiseSuppression === true,
    stop() {
      clearInterval(ticker);
      stream.getTracks().forEach((t) => t.stop());
      ctx.close();
    },
  };
  return soundMic;
}

/* ── Listening during a shot ────────────────────────────────────────────── */
let soundEnabled = false;  // the server's switch
let soundEar = null;       // { model, tracker, trace } for the shot in progress
let soundStopTimer = null;

function soundStatus(text) { $('sound-status').textContent = text; }

function soundRenderPanel() {
  const taught = soundLoad(SOUND_KEYS.model, null);
  const shots = soundLoad(SOUND_KEYS.shots, []);
  $('sound-panel').hidden = !soundEnabled;
  $('sound-on').checked = Boolean(taught) && soundLoad(SOUND_KEYS.on, false);
  $('btn-sound-teach').textContent = taught ? 'Teach it again' : 'Teach it the pump';
  $('btn-sound-compare').textContent = `Compare (${shots.length}/${SOUND.TARGET_SHOTS})`;
}

function soundNewEar(model) {
  return { model, tracker: soundTracker(model), trace: [] };
}

/* Step 2 of the wizard is on screen. */
async function soundListen() {
  clearTimeout(soundStopTimer);
  soundRenderPanel();
  if (!soundEnabled) return;
  const model = soundLoad(SOUND_KEYS.model, null);
  if (!model) { soundStatus('Teach it your pump first, then it can time shots by ear.'); return; }
  if (!soundLoad(SOUND_KEYS.on, false)) { soundStatus(''); return; }
  // Back from another step: still open, or this shot is already heard.
  if (soundEar && (soundMic || wizTimerStage() === 'done')) return;
  const ear = soundNewEar(model);
  soundEar = ear;
  soundStatus('Opening the microphone…');
  const lost = (text) => { if (soundEar) soundEar = null; soundStatus(text); };
  try {
    const mic = await soundMicStart((t, band, sampleRate) => {
      if (!soundEar) return;
      if (sampleRate !== model.sampleRate) {
        soundMicStop();
        lost('This microphone differs from the one it was taught with. Teach it again.');
        return;
      }
      const score = soundScore(band, model);
      soundEar.tracker.push(t, score);
      soundEar.trace.push([t, score.level, score.shape]);
    }, () => lost('The microphone was taken away. This shot is timed by taps only.'));
    if (mic) {
      soundStatus(mic.filtered
        ? 'Listening, but the phone filters out steady noise, so it may miss the pump.'
        : 'Listening. Tap as usual; the comparison appears once the shot is logged.');
    }
  } catch (err) {
    lost(soundMicError(err));
  }
}

/* Forget what was heard so far: a new shot, or Reset. */
function soundForget() {
  clearTimeout(soundStopTimer);
  if (soundEar) soundEar = soundNewEar(soundEar.model);
  // Reset after a finished shot: the microphone has closed by then.
  const timing = wizStep === 2 && !$('shot-wizard').classList.contains('hidden');
  if (timing && !soundMic) soundListen();
}

/* The taps are done. Listen a little longer: the pump may outlast the tap, and
   its end only counts once the quiet has lasted. */
function soundFinish() {
  clearTimeout(soundStopTimer);
  soundStopTimer = setTimeout(soundMicStop, 3000);
}

function soundClose() {
  clearTimeout(soundStopTimer);
  soundMicStop();
  soundEar = null;
}

/* The shot was saved: keep both timings. A shot the ear missed is kept too,
   with blanks, or the comparison would only count its successes. */
function soundKeepShot(taps) {
  if (!soundEar || !soundEar.trace.length || taps.pull === null || taps.stop === null) return;
  const zero = taps.start ?? taps.pull;
  const relative = (t) => (t === null ? null : Math.round(t - zero));
  const relativeMarks = (marks) => Object.fromEntries(
    Object.entries(marks).map(([name, t]) => [name, relative(t)]),
  );
  const { runs } = soundEar.tracker;
  const heard = soundMarks(runs);
  const shots = soundLoad(SOUND_KEYS.shots, []);
  shots.push({
    at: new Date().toISOString(),
    taught: soundEar.model.taught,
    tap: soundTimes(taps),
    sound: soundTimes(heard),
    tap_ms: relativeMarks(taps),
    sound_ms: relativeMarks(heard),
    runs_ms: runs.map((r) => [relative(r.on), relative(r.off)]),
    // [ms, level %, shape %], ten a second from 5 s before the first tap.
    trace: soundEar.trace
      .filter(([t], i) => i % 2 === 0 && t >= zero - 5000)
      .map(([t, level, shape]) => [relative(t), Math.round(level * 100), Math.round(shape * 100)]),
  });
  if (!soundStore(SOUND_KEYS.shots, shots.slice(-30))) showToast('Sound timing could not be kept: storage is full');
}

/* ── Teaching ───────────────────────────────────────────────────────────── */
const SOUND_TEACH = {
  quiet: { button: 'Record the quiet', seconds: 3, text: 'Put the phone where it will lie during a shot. Machine on, pump off, no grinder. Then record the quiet.' },
  pump: { button: 'The pump is running: record', seconds: 5, text: 'Now start the pump, best with coffee in: under pressure it sounds the way it does in a shot. Once it hums, record it.' },
};
let soundLesson = null;    // { stage, frames, quiet, until, model, tracker }

function soundTeachShow(stage, text) {
  soundLesson.stage = stage;
  const spec = SOUND_TEACH[stage];
  $('sound-teach-text').textContent = text ?? spec.text;
  const button = $('btn-sound-record');
  button.hidden = !spec;
  button.disabled = false;
  if (spec) button.textContent = spec.button;
}

function soundTeachOpen() {
  soundClose();
  soundLesson = {};
  $('sound-teach-live').textContent = '';
  openDialog('sound-teach-dialog');
  soundTeachShow('quiet');
}

function soundTeachClose() {
  soundLesson = null;
  soundMicStop();
  closeDialog('sound-teach-dialog');
  soundListen();
}

function soundTeachFrame(t, band, sampleRate) {
  const lesson = soundLesson;
  if (!lesson) return;
  if (lesson.model) {              // taught: show live whether it works
    lesson.tracker.push(t, soundScore(band, lesson.model));
    $('sound-teach-live').textContent = lesson.tracker.isOn() ? 'Pump: running' : 'Pump: off';
    return;
  }
  if (!lesson.frames) return;
  lesson.frames.push(band);
  const left = Math.ceil((lesson.until - performance.now()) / 1000);
  $('sound-teach-live').textContent = left > 0 ? `Recording… ${left}` : '';
  if (left > 0) return;
  const { frames } = lesson;
  lesson.frames = null;
  if (lesson.stage === 'quiet') {
    lesson.quiet = frames;
    soundTeachShow('pump');
    return;
  }
  const model = soundLearn(lesson.quiet, frames, sampleRate);
  if (!model) {
    soundTeachShow('quiet', 'The pump did not stand out from the quiet. Move the phone closer and record the quiet again.');
    return;
  }
  model.taught = new Date().toISOString();
  // Three decimals of a decibel nobody hears would only fill the storage.
  ['quiet', 'gain'].forEach((k) => { model[k] = model[k].map((v) => Math.round(v * 10) / 10); });
  if (!soundStore(SOUND_KEYS.model, model)) {
    soundTeachShow('quiet', 'Learned it, but this browser refused to store it.');
    return;
  }
  soundStore(SOUND_KEYS.on, true);
  lesson.model = model;
  lesson.tracker = soundTracker(model);
  soundTeachShow('done', `Learned. The pump stands out most near ${model.peaks.join(', ')} Hz. Try it: switch the pump off and on and watch the line below.`);
}

async function soundTeachRecord() {
  const lesson = soundLesson;
  const button = $('btn-sound-record');
  button.disabled = true;
  if (!soundMic) {
    try {
      const mic = await soundMicStart(soundTeachFrame, () => {
        if (!soundLesson) return;
        soundLesson = {};
        soundTeachShow('quiet', 'The microphone was taken away. Start again with the quiet.');
      });
      if (!mic) return;
    } catch (err) {
      if (soundLesson === lesson) soundTeachShow('quiet', soundMicError(err));
      return;
    }
  }
  if (soundLesson !== lesson) return;
  // The tap on the glass is itself a noise, so recording starts after it.
  $('sound-teach-live').textContent = 'Recording…';
  setTimeout(() => {
    lesson.until = performance.now() + SOUND_TEACH[lesson.stage].seconds * 1000;
    lesson.frames = [];
  }, 400);
}

/* ── Comparing ──────────────────────────────────────────────────────────── */
function soundSummary(shots) {
  if (!shots.length) return 'No shots yet. Switch listening on and log a shot with the timer.';
  const off = shots.filter((s) => s.sound.shot !== null)
    .map((s) => Math.abs(s.sound.shot - s.tap.shot));
  const heard = `The pull was heard in ${off.length} of ${shots.length} shots.`;
  if (!off.length) return heard;
  return `${heard} Its time differs from your taps by ${soundQuantile(off, 0.5).toFixed(1)} s typically, `
    + `${Math.max(...off).toFixed(1)} s at most.`;
}

function soundCompareOpen() {
  const shots = soundLoad(SOUND_KEYS.shots, []);
  $('sound-summary').textContent = soundSummary(shots);
  const cell = (value) => (value === null ? '–' : value.toFixed(1));
  const pair = (s, phase) => {
    const [tap, sound] = [s.tap[phase], s.sound[phase]];
    const gap = tap === null || sound === null ? null : sound - tap;
    const signed = gap === null ? '–' : `${gap > 0 ? '+' : ''}${gap.toFixed(1)}`;
    return `<td>${cell(tap)}</td><td>${cell(sound)}</td><td>${signed}</td>`;
  };
  $('sound-rows').innerHTML = shots.map((s, i) => `<tr><th scope="row">${i + 1}</th>${pair(s, 'pre')}${pair(s, 'shot')}</tr>`).join('');
  $('sound-table').hidden = !shots.length;
  $('btn-sound-copy').hidden = !shots.length;
  $('btn-sound-clear').hidden = !shots.length;
  openDialog('sound-compare-dialog');
}

async function soundCopy() {
  try {
    await navigator.clipboard.writeText(JSON.stringify(soundLoad(SOUND_KEYS.shots, [])));
    showToast('Measurements copied');
  } catch {
    showToast('Could not copy');
  }
}

function soundClear() {
  if (!window.confirm('Delete every sound comparison? Your logged shots stay.')) return;
  localStorage.removeItem(SOUND_KEYS.shots);
  soundRenderPanel();
  soundCompareOpen();
}

function soundToggle(checked) {
  if (checked && !soundLoad(SOUND_KEYS.model, null)) {
    soundRenderPanel();
    soundTeachOpen();
    return;
  }
  soundStore(SOUND_KEYS.on, checked);
  if (!checked) soundClose();
  soundListen();
}
