package com.saathi.agent

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Central hub of the app: holds the server connection, the hands-free listener and the
 * player, and routes server messages (actions, confirmations, replies) to the right place.
 */
object Saathi {
    private const val TAG = "Saathi"
    private const val PREFS = "saathi"

    lateinit var app: Context
        private set
    val main = Handler(Looper.getMainLooper())

    private var link: ServerLink? = null
    lateinit var player: AudioPlayer
        private set
    private var listener: VoiceListener? = null

    @Volatile var busy = false
        private set

    private val logLines = ArrayDeque<String>()
    private val listeners = CopyOnWriteArrayList<(String) -> Unit>()

    fun init(ctx: Context) {
        if (!::app.isInitialized) {
            app = ctx.applicationContext
            player = AudioPlayer(app)
        }
    }

    // ---------------- settings ----------------
    private fun prefs() = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    var serverUrl: String
        get() = prefs().getString("url", "ws://127.0.0.1:8765/ws") ?: ""
        set(v) = prefs().edit().putString("url", v.trim()).apply()

    var token: String
        get() = prefs().getString("token", "") ?: ""
        set(v) = prefs().edit().putString("token", v.trim()).apply()

    /** Mic always on; each sentence is sent to the server. */
    var handsFree: Boolean
        get() = prefs().getBoolean("handsfree", true)
        set(v) = prefs().edit().putBoolean("handsfree", v).apply()

    /** In hands-free mode, only sentences starting with "Jarvis" are commands. */
    var wakeWord: Boolean
        get() = prefs().getBoolean("wake", true)
        set(v) = prefs().edit().putBoolean("wake", v).apply()

    val isConnected: Boolean get() = link?.isOpen == true

    // ---------------- connection ----------------
    fun connect() {
        link?.close()
        log("Server se jud raha hoon: $serverUrl")
        link = ServerLink(serverUrl, token, ::onServerMessage) { ok, info ->
            log(if (ok) "✓ Connected" else "✗ Connection: $info")
        }.also { it.open() }
    }

    fun disconnect() {
        stopHandsFree()
        link?.close()
        link = null
        busy = false
        log("Disconnected")
    }

    // ---------------- logging / status ----------------
    fun log(text: String) {
        Log.i(TAG, text)
        val line = SimpleDateFormat("HH:mm:ss", Locale.US).format(Date()) + "  " + text
        main.post {
            logLines.addLast(line)
            while (logLines.size > 200) logLines.removeFirst()
            listeners.forEach { it(line) }
        }
    }

    fun history(): List<String> = logLines.toList()
    fun addLogListener(l: (String) -> Unit) = listeners.add(l)
    fun removeLogListener(l: (String) -> Unit) = listeners.remove(l)

    fun status(text: String) {
        log(text)
        main.post { AgentAccessibilityService.instance?.showStatus(text) }
    }

    fun hasMicPermission(): Boolean =
        app.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    // ---------------- hands-free listening ----------------
    fun startHandsFree() {
        if (!handsFree) { log("Hands-free OFF hai (app settings)."); return }
        if (listener?.isRunning == true) return
        if (!hasMicPermission()) { status("Mic permission nahi hai. App kholke allow karo."); return }
        val l = VoiceListener(
            // With echo cancellation, keep listening while Jarvis talks so the user can interrupt
            isPaused = { (player.isSpeaking && listener?.echoCancel != true) || !isConnected },
            onUtterance = ::onUtterance,
            onState = { s ->
                AgentAccessibilityService.instance?.showListenState(s)
                if (s == VoiceListener.State.HEARING) onSpeechStart()
            },
        )
        if (l.start()) {
            listener = l
            status(if (wakeWord) "👂 Sun raha hoon. \"Jarvis\" bolke command dijiye." else "👂 Sun raha hoon.")
        } else {
            status("Mic start nahi hua.")
        }
    }

    fun stopHandsFree() {
        listener?.stop()
        listener = null
        AgentAccessibilityService.instance?.showListenState(VoiceListener.State.OFF)
    }

    /** True if the sentence being heard started while Jarvis itself was talking. */
    private var heardWhileSpeaking = false

    private fun onSpeechStart() {
        heardWhileSpeaking = player.isSpeaking
        // Lets the server wait for the rest of a sentence the user paused in
        link?.send(JSONObject().put("type", "vad").put("speaking", true))
    }

    private fun onUtterance(wav: ByteArray) {
        if (!isConnected) return
        val seconds = (wav.size - 44) / 32000.0
        log("Awaaz suni (%.1f sec)%s, samajh raha hoon...".format(seconds,
            if (heardWhileSpeaking) " [Jarvis bolte waqt]" else ""))
        val b64 = Base64.encodeToString(wav, Base64.NO_WRAP)
        link?.send(
            JSONObject().put("type", "audio").put("wav_b64", b64)
                .put("handsfree", true).put("wake", wakeWord)
                .put("during_speech", heardWhileSpeaking)
        )
        heardWhileSpeaking = false
    }

    // ---------------- typed commands ----------------
    fun sendText(text: String) {
        val t = text.trim()
        if (t.isEmpty()) return
        if (!isConnected) { status("Server se connected nahi hoon. App mein Start dabao."); return }
        if (busy) { status("Pehla kaam chal raha hai. \"Ruko\" bolke rok sakte ho."); return }
        busy = true
        log("Aap: $t")
        link?.send(JSONObject().put("type", "command").put("text", t))
    }

    fun cancel() {
        link?.send(JSONObject().put("type", "cancel"))
        player.stop()
        status("Cancel kar diya.")
    }

    // ---------------- server messages ----------------
    private fun onServerMessage(msg: JSONObject) {
        main.post { handleServerMessage(msg) }
    }

    private fun handleServerMessage(msg: JSONObject) {
        when (msg.optString("type")) {
            "status" -> status(msg.optString("text"))
            "transcript" -> {
                val t = msg.optString("text")
                if (msg.optBoolean("ignored")) {
                    // Tell the user on screen why nothing happened
                    status("Suna: \"${t.take(60)}\"\n👉 \"Jarvis\" se shuru karo, jaise: \"Jarvis, WhatsApp kholo\"")
                } else {
                    status("Aapne kaha: ${t.take(80)}")
                }
            }
            "action" -> { busy = true; runAction(msg) }
            "confirm" -> onConfirm(msg)
            "confirm_closed" -> AgentAccessibilityService.instance?.closeConfirm()
            "stop_audio" -> player.stop()   // the user interrupted Jarvis
            "speak" -> {
                val text = msg.optString("text")
                log("Jarvis: $text")
                AgentAccessibilityService.instance?.showStatus(text)
                // "pc": the PC speakers say it; the phone only shows the text
                if (!msg.optBoolean("pc")) player.play(msg.optString("audio_b64").ifEmpty { null }, text)
            }
            "done" -> {
                busy = false
                AgentAccessibilityService.instance?.closeConfirm()
                AgentAccessibilityService.instance?.idleSoon()
            }
            "error" -> status("⚠ ${msg.optString("text")}")
        }
    }

    private var openConfirmId: String? = null

    /** Test hook: answers the open question as if the user said haan / nahi. */
    fun testAnswer(yes: Boolean) {
        val id = openConfirmId ?: run { log("Test: koi sawaal khula nahi hai"); return }
        log("Test jawab: ${if (yes) "Haan" else "Nahi"}")
        openConfirmId = null
        AgentAccessibilityService.instance?.closeConfirm()
        reply(id, yes)
    }

    private fun onConfirm(msg: JSONObject) {
        val id = msg.optString("id")
        openConfirmId = id
        val text = msg.optString("text")
        log("Poochh raha hai: $text  (\"Haan\" ya \"Nahi\" boliye)")
        if (!msg.optBoolean("pc")) player.play(msg.optString("audio_b64").ifEmpty { null }, text)
        val svc = AgentAccessibilityService.instance
        if (svc == null) {
            reply(id, false)
            return
        }
        if (listener?.isRunning == true) {
            // Hands-free: answer by voice only. Show the question, but no buttons and nothing
            // that blocks touches; the server reads "haan" / "nahi" from the next sentence.
            svc.showStatus("❓ $text\n🎤 \"Haan\" ya \"Nahi\" boliye")
            return
        }
        // Mic is off (typed commands): buttons are the only way to answer
        svc.showConfirm(text) { yes ->
            log(if (yes) "Aapne dabaya: Haan" else "Aapne dabaya: Nahi")
            reply(id, yes)
        }
    }

    private fun reply(confirmId: String, yes: Boolean) {
        link?.send(JSONObject().put("type", "confirm_reply").put("confirm_id", confirmId).put("yes", yes))
    }

    private fun runAction(msg: JSONObject) {
        val id = msg.optString("id")
        val name = msg.optString("name")
        val input = msg.optJSONObject("input") ?: JSONObject()
        val svc = AgentAccessibilityService.instance
        if (svc == null) {
            sendObservation(id, "ERROR: Jarvis accessibility service is OFF on the phone. Tell the user to turn it on.",
                JSONObject().put("app", "").put("elements", JSONArray()))
            return
        }
        val result = try {
            svc.execute(name, input)
        } catch (e: Exception) {
            Log.w(TAG, "action failed", e)
            "ERROR: ${e.message}"
        }
        if (name != "observe") log("→ $name $input : $result")
        val settleMs = when (name) {
            "observe" -> 0L
            "open_app" -> 2200L
            "wait" -> input.optInt("seconds", 2).coerceIn(1, 5) * 1000L
            "type_text" -> 500L
            else -> 1100L
        }
        main.postDelayed({
            svc.observeSmart { screen -> sendObservation(id, result, screen) }
        }, settleMs)
    }

    private fun sendObservation(actionId: String, result: String, screen: JSONObject) {
        link?.send(
            JSONObject().put("type", "observation").put("action_id", actionId)
                .put("result", result).put("screen", screen)
        )
    }
}
