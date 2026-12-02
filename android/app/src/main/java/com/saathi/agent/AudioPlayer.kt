package com.saathi.agent

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Base64
import android.util.Log
import java.io.File
import java.util.Locale

/**
 * Plays Saathi's spoken replies: the Sarvam WAV from the server if there is one,
 * otherwise Android's built-in text-to-speech.
 *
 * [isSpeaking] stays true while audio plays and for a short moment after, so the
 * hands-free listener does not hear Saathi's own voice as a command.
 */
class AudioPlayer(context: Context) : TextToSpeech.OnInitListener {
    companion object {
        private const val QUIET_AFTER_MS = 600L
    }

    private val ctx = context.applicationContext
    private var player: MediaPlayer? = null
    private val tts = TextToSpeech(ctx, this)
    private var ttsReady = false

    @Volatile private var wavPlaying = false
    @Volatile private var ttsTalking = false
    @Volatile private var quietUntil = 0L

    val isSpeaking: Boolean
        get() = wavPlaying || ttsTalking || System.currentTimeMillis() < quietUntil

    private fun finished() {
        quietUntil = System.currentTimeMillis() + QUIET_AFTER_MS
    }

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            val r = tts.setLanguage(Locale("hi", "IN"))
            if (r == TextToSpeech.LANG_MISSING_DATA || r == TextToSpeech.LANG_NOT_SUPPORTED) {
                tts.setLanguage(Locale.ENGLISH)
            }
            tts.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                override fun onStart(utteranceId: String?) { ttsTalking = true }
                override fun onDone(utteranceId: String?) { ttsTalking = false; finished() }
                @Deprecated("Deprecated in Java")
                override fun onError(utteranceId: String?) { ttsTalking = false; finished() }
            })
            ttsReady = true
        }
    }

    fun play(audioB64: String?, fallbackText: String) {
        stop()
        if (!audioB64.isNullOrEmpty()) {
            try {
                val file = File(ctx.cacheDir, "saathi_reply.wav")
                file.writeBytes(Base64.decode(audioB64, Base64.DEFAULT))
                wavPlaying = true
                player = MediaPlayer().apply {
                    setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_ASSISTANT)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                            .build()
                    )
                    setDataSource(file.absolutePath)
                    setOnCompletionListener { mp ->
                        mp.release()
                        if (player === mp) player = null
                        wavPlaying = false
                        finished()
                    }
                    prepare()
                    start()
                }
                return
            } catch (e: Exception) {
                wavPlaying = false
                Log.w("Saathi", "WAV play failed, using Android TTS", e)
            }
        }
        if (ttsReady && fallbackText.isNotBlank()) {
            ttsTalking = true
            tts.speak(fallbackText, TextToSpeech.QUEUE_FLUSH, null, "saathi")
        }
    }

    fun stop() {
        player?.let {
            try { it.stop() } catch (_: Exception) {}
            it.release()
        }
        player = null
        if (wavPlaying) { wavPlaying = false; finished() }
        if (ttsReady) tts.stop()
        if (ttsTalking) { ttsTalking = false; finished() }
    }
}
