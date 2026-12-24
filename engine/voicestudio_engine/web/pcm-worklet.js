'use strict';
// The microphone's AudioWorklet: blocks at the context's rate (often 44.1 or 48 kHz) in, mono 16-bit samples out at
// processorOptions.rate (16 kHz, what Whisper takes, unless the page asks for another), posted as Int16Array chunks.
class Pcm extends AudioWorkletProcessor {
  constructor({ processorOptions } = {}) {
    super();
    this.rate = processorOptions?.rate || 16000;
    // Integer phase in units of 1/(input rate × output rate) s, so 44.1 kHz never drifts over a 10-minute take.
    this.phase = 0;
    this.sum = 0;
    this.count = 0;
    this.last = 0;
  }

  process([input]) {
    const ch = input?.[0];
    if (!ch?.length) return true;
    const out = new Int16Array(Math.ceil((ch.length * this.rate) / sampleRate) + 1);
    let k = 0;
    for (const v of ch) {
      this.sum += v;
      this.count++;
      this.phase += this.rate;
      while (this.phase >= sampleRate) {
        this.phase -= sampleRate;
        // Mean of the input samples since the last output: a box low-pass, so hiss above the output's Nyquist
        // doesn't fold into speech.
        if (this.count) { this.last = this.sum / this.count; this.sum = 0; this.count = 0; }
        out[k++] = Math.round(Math.max(-1, Math.min(1, this.last)) * 32767);
      }
    }
    if (k) this.port.postMessage(out.slice(0, k));
    return true;
  }
}

registerProcessor('pcm', Pcm);
