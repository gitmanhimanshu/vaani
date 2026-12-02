package com.saathi.agent

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import com.k2fsa.sherpa.onnx.SileroVadModelConfig
import com.k2fsa.sherpa.onnx.Vad
import com.k2fsa.sherpa.onnx.VadModelConfig
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Hands-free listening. The mic stays on; a voice-activity detector finds where a sentence
 * starts and ends, and each finished sentence is handed over as a WAV.
 *
 * The detector is Silero VAD, a small neural network that runs on the phone and tells human
 * speech apart from other sound (fan, traffic, music beats, clicks). If it cannot be loaded,
 * a simple loudness check is used instead.
 *
 *  - sentence starts: ~64 ms of speech
 *  - sentence ends:   ~0.8 s without speech (or 15 s max)
 *  - too short (< 0.4 s of speech) is dropped, e.g. a cough or a door
 *  - while [isPaused] returns true (Jarvis itself is speaking), audio is thrown away
 */
class VoiceListener(
    private val isPaused: () -> Boolean,
    private val onUtterance: (ByteArray) -> Unit,
    private val onState: (State) -> Unit,
) {
    enum class State { OFF, LISTENING, HEARING, PAUSED }

    companion object {
        const val SAMPLE_RATE = 16000
        private const val FRAME = 512                 // 32 ms, the window Silero VAD works on
        private const val FRAME_MS = 32
        private const val END_SILENCE_FRAMES = 800 / FRAME_MS     // 0.8 s without speech ends it
        private const val PREROLL_FRAMES = 320 / FRAME_MS         // keep ~0.3 s before the start
        private const val MIN_SPEECH_FRAMES = 400 / FRAME_MS      // at least 0.4 s of speech
        private const val MAX_FRAMES = 15_000 / FRAME_MS          // 15 s max per sentence

        fun wav(pcm: ByteArray): ByteArray {
            val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN).apply {
                put("RIFF".toByteArray()); putInt(36 + pcm.size); put("WAVE".toByteArray())
                put("fmt ".toByteArray()); putInt(16); putShort(1); putShort(1)
                putInt(SAMPLE_RATE); putInt(SAMPLE_RATE * 2); putShort(2); putShort(16)
                put("data".toByteArray()); putInt(pcm.size)
            }
            return header.array() + pcm
        }
    }

    // ---------------------------------------------------------------- detectors
    /** Decides, frame by frame, whether the frame contains speech. */
    private interface SpeechDetector {
        val name: String
        val startFrames: Int                      // speech frames in a row that start a sentence
        fun isSpeech(frame: ShortArray, n: Int, inSpeech: Boolean): Boolean
        fun reset() {}
        fun release() {}
    }

    /** Silero VAD (on-device neural network, via sherpa-onnx). */
    private class SileroDetector : SpeechDetector {
        override val name = "Silero VAD"
        override val startFrames = 2
        private val vad = Vad(
            Saathi.app.assets,
            VadModelConfig().apply {
                sileroVadModelConfig = SileroVadModelConfig().apply {
                    model = "silero_vad.onnx"
                    windowSize = FRAME
                }
                sampleRate = SAMPLE_RATE
                numThreads = 1
            }
        )
        private val buf = FloatArray(FRAME)

        override fun isSpeech(frame: ShortArray, n: Int, inSpeech: Boolean): Boolean {
            if (n < FRAME) return false
            for (i in 0 until FRAME) buf[i] = frame[i] / 32768f
            val p = vad.compute(buf)
            // Easier to stay in speech than to enter it, so short pauses between words don't cut it
            return p >= (if (inSpeech) 0.35f else 0.5f)
        }

        override fun reset() = vad.reset()
        override fun release() = vad.release()
    }

    /** Fallback: loudness compared with the background noise level. */
    private class EnergyDetector : SpeechDetector {
        override val name = "loudness check"
        override val startFrames = 3
        private var noise = 200.0

        override fun isSpeech(frame: ShortArray, n: Int, inSpeech: Boolean): Boolean {
            var sum = 0.0
            for (i in 0 until n) sum += frame[i].toDouble() * frame[i]
            val level = sqrt(sum / max(n, 1))
            val loud = level > max(350.0, noise * 3.0)
            if (!inSpeech && !loud) noise = min(max(noise * 0.95 + level * 0.05, 50.0), 4000.0)
            return loud
        }
    }

    private fun createDetector(): SpeechDetector =
        try {
            SileroDetector()
        } catch (e: Throwable) {   // missing model or native library: keep working without it
            Saathi.log("Silero VAD load nahi hua (${e.message}), loudness check use kar raha hoon.")
            EnergyDetector()
        }

    // ---------------------------------------------------------------- recording
    @Volatile private var running = false
    private var thread: Thread? = null
    private var lastState: State? = null
    private var aec: AcousticEchoCanceler? = null
    private var ns: NoiseSuppressor? = null

    val isRunning: Boolean get() = running

    /** True when the phone's echo canceller is on, so listening can continue while Jarvis talks. */
    @Volatile var echoCancel = false
        private set

    @SuppressLint("MissingPermission") // caller checks RECORD_AUDIO first
    fun start(): Boolean {
        if (running) return true
        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        if (minBuf <= 0) return false
        // With echo cancellation the mic can stay on while Jarvis talks, so the user can interrupt it.
        // VOICE_COMMUNICATION is the mic mode phones use for calls, where echo cancelling works.
        val aecAvailable = AcousticEchoCanceler.isAvailable()
        val source = if (aecAvailable) MediaRecorder.AudioSource.VOICE_COMMUNICATION
                     else MediaRecorder.AudioSource.VOICE_RECOGNITION
        val rec = try {
            AudioRecord(
                source, SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, max(minBuf, FRAME * 2 * 10) * 2
            )
        } catch (e: Exception) {
            return false
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            return false
        }
        echoCancel = false
        if (aecAvailable) {
            try {
                aec = AcousticEchoCanceler.create(rec.audioSessionId)?.apply { enabled = true }
                echoCancel = aec?.enabled == true
            } catch (_: Exception) {}
        }
        if (NoiseSuppressor.isAvailable()) {
            try { ns = NoiseSuppressor.create(rec.audioSessionId)?.apply { enabled = true } } catch (_: Exception) {}
        }
        val detector = createDetector()
        Saathi.log("Voice detector: ${detector.name}, echo cancel: ${if (echoCancel) "ON" else "not available"}")
        rec.startRecording()
        running = true
        thread = Thread({ loop(rec, detector) }, "saathi-listener").apply { start() }
        return true
    }

    fun stop() {
        running = false
        thread?.join(800)
        thread = null
        setState(State.OFF)
    }

    private fun setState(s: State) {
        if (s != lastState) {
            lastState = s
            Saathi.main.post { onState(s) }
        }
    }

    private fun loop(rec: AudioRecord, detector: SpeechDetector) {
        val frame = ShortArray(FRAME)
        val preroll = ArrayDeque<ShortArray>()
        val utterance = ByteArrayOutputStream()
        var speechRun = 0
        var inSpeech = false
        var speechFrames = 0
        var silenceRun = 0
        var totalFrames = 0
        var wasPaused = false

        fun write(samples: ShortArray, n: Int) {
            val bytes = ByteArray(n * 2)
            for (i in 0 until n) {
                bytes[i * 2] = (samples[i].toInt() and 0xFF).toByte()
                bytes[i * 2 + 1] = (samples[i].toInt() shr 8 and 0xFF).toByte()
            }
            utterance.write(bytes)
        }

        fun reset() {
            preroll.clear(); utterance.reset()
            speechRun = 0; inSpeech = false; speechFrames = 0; silenceRun = 0; totalFrames = 0
        }

        try {
            while (running) {
                // Read a full 32 ms frame (AudioRecord may return less)
                var n = 0
                while (n < FRAME && running) {
                    val r = rec.read(frame, n, FRAME - n)
                    if (r <= 0) break
                    n += r
                }
                if (n <= 0) continue

                if (isPaused()) {
                    if (!wasPaused) { reset(); detector.reset(); wasPaused = true }
                    setState(State.PAUSED)
                    continue
                }
                wasPaused = false

                val speech = detector.isSpeech(frame, n, inSpeech)

                if (!inSpeech) {
                    preroll.addLast(frame.copyOf(n))
                    if (preroll.size > PREROLL_FRAMES) preroll.removeFirst()
                    speechRun = if (speech) speechRun + 1 else 0
                    if (speechRun >= detector.startFrames) {
                        inSpeech = true
                        utterance.reset()
                        preroll.forEach { write(it, it.size) }
                        preroll.clear()
                        speechFrames = speechRun
                        silenceRun = 0
                        totalFrames = 0
                        setState(State.HEARING)
                    } else {
                        setState(State.LISTENING)
                    }
                } else {
                    write(frame, n)
                    totalFrames++
                    if (speech) { speechFrames++; silenceRun = 0 } else silenceRun++
                    if (silenceRun >= END_SILENCE_FRAMES || totalFrames >= MAX_FRAMES) {
                        val pcm = utterance.toByteArray()
                        val enough = speechFrames >= MIN_SPEECH_FRAMES
                        reset()
                        setState(State.LISTENING)
                        if (enough) {
                            val data = wav(pcm)
                            Saathi.main.post { onUtterance(data) }
                        }
                    }
                }
            }
        } finally {
            try { rec.stop() } catch (_: Exception) {}
            try { aec?.release(); ns?.release() } catch (_: Exception) {}
            aec = null; ns = null
            rec.release()
            detector.release()
        }
    }
}
