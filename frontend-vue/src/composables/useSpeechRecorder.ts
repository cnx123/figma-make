// 浏览器端录音（采集麦克风 -> 重采样为 16kHz 单声道 -> PCM16 WAV）
// 后端 whisper.cpp 直接消费 WAV，因此无需任何转码依赖或在线服务。
import { onBeforeUnmount, ref } from 'vue';

export interface RecordedAudio {
  blob: Blob;
  durationMs: number;
}

const TARGET_SAMPLE_RATE = 16000;
const MIN_DURATION_MS = 300;

export function useSpeechRecorder() {
  const isRecording = ref(false);
  const isPreparing = ref(false);
  const durationMs = ref(0);

  let stream: MediaStream | null = null;
  let audioContext: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let processorNode: ScriptProcessorNode | null = null;
  let gainNode: GainNode | null = null;
  let chunks: Float32Array[] = [];
  let sampleRate = 44100;
  let startedAt = 0;
  let timer: number | null = null;
  let sessionId = 0;

  function clearTimer() {
    if (timer !== null) {
      window.clearInterval(timer);
      timer = null;
    }
  }

  function releaseNodes() {
    clearTimer();
    try {
      processorNode?.disconnect();
      sourceNode?.disconnect();
      gainNode?.disconnect();
    } catch {
      // ignore
    }
    processorNode = null;
    sourceNode = null;
    gainNode = null;
    if (stream) {
      stream.getTracks().forEach((track) => track.stop());
      stream = null;
    }
    const ctx = audioContext;
    audioContext = null;
    if (ctx && ctx.state !== 'closed') {
      void ctx.close().catch(() => undefined);
    }
  }

  async function cancelRecording(): Promise<void> {
    sessionId += 1;
    releaseNodes();
    chunks = [];
    isRecording.value = false;
    isPreparing.value = false;
    durationMs.value = 0;
  }

  async function startRecording(): Promise<void> {
    if (isRecording.value || isPreparing.value) return;
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      throw new Error('当前浏览器不支持麦克风录音，请使用最新版 Chrome / Edge');
    }
    if (typeof window === 'undefined' || !(window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext)) {
      throw new Error('当前浏览器不支持音频采集，请使用最新版 Chrome / Edge');
    }

    const mySession = ++sessionId;
    isPreparing.value = true;
    durationMs.value = 0;
    chunks = [];

    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      if (mySession !== sessionId) {
        stream.getTracks().forEach((track) => track.stop());
        stream = null;
        return;
      }

      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      audioContext = new AudioCtx();
      if (audioContext.state === 'suspended') {
        await audioContext.resume().catch(() => undefined);
      }
      sampleRate = audioContext.sampleRate;

      sourceNode = audioContext.createMediaStreamSource(stream);
      // ScriptProcessor 兼容性最好（Chrome/Edge 稳定可用），输出接零增益避免回声
      processorNode = audioContext.createScriptProcessor(4096, 1, 1);
      gainNode = audioContext.createGain();
      gainNode.gain.value = 0;

      processorNode.onaudioprocess = (event: AudioProcessingEvent) => {
        if (mySession !== sessionId) return;
        const input = event.inputBuffer;
        const frames = input.length;
        const mixed = new Float32Array(frames);
        const channels = Math.max(1, input.numberOfChannels);
        for (let c = 0; c < channels; c += 1) {
          const data = input.getChannelData(c);
          for (let i = 0; i < frames; i += 1) mixed[i] += data[i] / channels;
        }
        chunks.push(mixed);
      };

      sourceNode.connect(processorNode);
      processorNode.connect(gainNode);
      gainNode.connect(audioContext.destination);

      startedAt = performance.now();
      isRecording.value = true;
      isPreparing.value = false;
      timer = window.setInterval(() => {
        durationMs.value = Math.round(performance.now() - startedAt);
      }, 100);
    } catch (error) {
      if (mySession === sessionId) {
        releaseNodes();
        isRecording.value = false;
        isPreparing.value = false;
      }
      throw error;
    }
  }

  async function stopRecording(): Promise<RecordedAudio> {
    if (!isRecording.value) {
      throw new Error('当前没有正在进行的录音');
    }
    const recordedMs = durationMs.value || Math.round(performance.now() - startedAt);
    const rate = sampleRate;
    const collected = chunks;
    chunks = [];
    sessionId += 1;
    releaseNodes();
    isRecording.value = false;

    if (recordedMs < MIN_DURATION_MS) {
      durationMs.value = 0;
      throw new Error('录音时间太短，请按住说话至少 0.3 秒');
    }

    // 合并所有 PCM 片段
    let totalLength = 0;
    for (const chunk of collected) totalLength += chunk.length;
    if (totalLength === 0) {
      durationMs.value = 0;
      throw new Error('没有采集到声音，请检查麦克风权限后重试');
    }
    const merged = new Float32Array(totalLength);
    let offset = 0;
    for (const chunk of collected) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }

    // 用 OfflineAudioContext 重采样到 16k 单声道
    let pcm16k: Float32Array;
    const durationSec = merged.length / rate;
    const targetLength = Math.max(1, Math.round(durationSec * TARGET_SAMPLE_RATE));
    try {
      const offline = new OfflineAudioContext(1, targetLength, TARGET_SAMPLE_RATE);
      const buffer = offline.createBuffer(1, merged.length, rate);
      buffer.copyToChannel(merged, 0);
      const src = offline.createBufferSource();
      src.buffer = buffer;
      src.connect(offline.destination);
      src.start();
      const rendered = await offline.startRendering();
      pcm16k = rendered.getChannelData(0);
    } catch {
      // 环境不支持 OfflineAudioContext 时退回线性插值
      pcm16k = new Float32Array(targetLength);
      for (let i = 0; i < targetLength; i += 1) {
        const pos = (i * rate) / TARGET_SAMPLE_RATE;
        const lo = Math.floor(pos);
        const hi = Math.min(merged.length - 1, lo + 1);
        const frac = pos - lo;
        pcm16k[i] = merged[Math.min(merged.length - 1, lo)] * (1 - frac) + merged[hi] * frac;
      }
    }

    durationMs.value = recordedMs;
    return {
      blob: encodeWav(pcm16k, TARGET_SAMPLE_RATE),
      durationMs: recordedMs,
    };
  }

  onBeforeUnmount(() => {
    void cancelRecording();
  });

  return {
    isRecording,
    isPreparing,
    durationMs,
    startRecording,
    stopRecording,
    cancelRecording,
  };
}

/** 将 [-1, 1] 的 Float32 PCM 编码为 16-bit 单声道 WAV Blob */
function encodeWav(samples: Float32Array, sampleRate: number): Blob {
  const bytesPerSample = 2;
  const dataSize = samples.length * bytesPerSample;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  const writeString = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };

  writeString(0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeString(8, 'WAVE');
  writeString(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * bytesPerSample, true);
  view.setUint16(32, bytesPerSample, true);
  view.setUint16(34, 16, true);
  writeString(36, 'data');
  view.setUint32(40, dataSize, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: 'audio/wav' });
}