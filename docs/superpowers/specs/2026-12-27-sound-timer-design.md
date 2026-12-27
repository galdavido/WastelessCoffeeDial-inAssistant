# Sound timer (experiment, dev only)

**Why.** Timing the shot without touching the phone. First it has to be shown
that the phone hears the pump reliably: ten shots timed by ear and by tap,
compared.

**What.** The pump runs in pre-infusion, is switched off for the rest, runs for
the pull: on-off-on-off gives the four marks the taps give.

- *Teach*: 3 s of quiet, 5 s of pump; the difference of the two spectra is the
  template. Refused when the two overlap.
- *Listen*: during step 2 of the wizard. The taps remain the logged time.
- *Compare*: a table of both timings per logged shot, missed ones included, and
  a copy button for the raw measurements.

**Approaches.** (1) One taught frequency: simplest, but anything loud there
triggers it. (2) The whole taught spectrum, by loudness and by shape: chosen,
because it tells a grinder from the pump. (3) A trained classifier: needs
recordings nobody has.

**Limits.** HTTPS address only. Everything stays in `localStorage`: no audio is
kept, no database change. `WCDA_SOUND_TIMER` is set in `compose.yaml` only.

**Next.** After ten shots: let the ear drive the timer with taps overriding it,
retune from the traces, or drop it.
