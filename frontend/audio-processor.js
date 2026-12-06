/**
 * AudioWorkletProcessor: resamples browser mic audio (44.1kHz/48kHz Float32)
 * to 16kHz 16-bit signed PCM in 20ms chunks (320 samples = 640 bytes)
 * per Gemini Live API Best Practices.
 */
class Pcm16DownsamplerProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.chunkSamples = 320; // 20ms at 16kHz
    this.outBuffer = new Int16Array(this.chunkSamples);
    this.outIndex = 0;
    this.ratio = sampleRate / this.targetRate;
    this.phase = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) {
      return true;
    }
    const channel = input[0];

    while (this.phase < channel.length) {
      const idx = Math.floor(this.phase);
      const frac = this.phase - idx;
      const s0 = channel[idx];
      const s1 = idx + 1 < channel.length ? channel[idx + 1] : s0;
      const sample = s0 + (s1 - s0) * frac;
      const clamped = Math.max(-1, Math.min(1, sample));
      this.outBuffer[this.outIndex++] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;

      if (this.outIndex >= this.chunkSamples) {
        const copy = new Int16Array(this.outBuffer);
        this.port.postMessage(copy.buffer, [copy.buffer]);
        this.outIndex = 0;
      }
      this.phase += this.ratio;
    }

    this.phase -= channel.length;
    return true;
  }
}

registerProcessor("pcm16-downsampler", Pcm16DownsamplerProcessor);
