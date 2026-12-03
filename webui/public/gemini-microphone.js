// The Live AudioContext runs at 16 kHz. Post one 20 ms mono PCM16 packet at a time.
class GeminiMicrophone extends AudioWorkletProcessor {
  constructor() {
    super()
    this.packet = new DataView(new ArrayBuffer(640))
    this.offset = 0
  }
  process(inputs) {
    const channel = inputs[0]?.[0]
    if (channel) for (const sample of channel) {
      const s = Math.min(1, Math.max(-1, sample))
      this.packet.setInt16(this.offset, s * (s < 0 ? 32768 : 32767), true)
      this.offset += 2
      if (this.offset === this.packet.byteLength) {
        this.port.postMessage(this.packet.buffer, [this.packet.buffer])
        this.packet = new DataView(new ArrayBuffer(640))
        this.offset = 0
      }
    }
    return true
  }
}
registerProcessor('gemini-microphone', GeminiMicrophone)
