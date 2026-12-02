package com.saathi.agent

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** Setup screen: server URL + token, Start/Stop, accessibility shortcut, text command box, log. */
class MainActivity : Activity() {

    private lateinit var urlEdit: EditText
    private lateinit var tokenEdit: EditText
    private lateinit var startBtn: Button
    private lateinit var a11yBtn: Button
    private lateinit var stateView: TextView
    private lateinit var cmdEdit: EditText
    private lateinit var logView: TextView
    private lateinit var logScroll: ScrollView

    private val logListener: (String) -> Unit = { line ->
        logView.append(line + "\n")
        logScroll.post { logScroll.fullScroll(View.FOCUS_DOWN) }
        refreshState()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Saathi.init(this)
        setContentView(buildUi())
        askPermissions()
    }

    override fun onStart() {
        super.onStart()
        logView.text = Saathi.history().joinToString("\n", postfix = "\n")
        Saathi.addLogListener(logListener)
        refreshState()
    }

    override fun onStop() {
        Saathi.removeLogListener(logListener)
        super.onStop()
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    @SuppressLint("ClickableViewAccessibility", "SetTextI18n")
    private fun buildUi(): View {
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(16), dp(16), dp(16))
        }
        fun label(t: String) = TextView(this).apply {
            text = t; setTypeface(typeface, Typeface.BOLD); setPadding(0, dp(10), 0, dp(2))
        }

        col.addView(TextView(this).apply {
            text = "Jarvis 🎤"
            textSize = 26f
            setTypeface(typeface, Typeface.BOLD)
        })
        col.addView(TextView(this).apply {
            text = "Aapka voice phone agent (Groq + Sarvam)"
            setTextColor(Color.DKGRAY)
        })

        stateView = TextView(this).apply { setPadding(0, dp(10), 0, dp(4)); textSize = 14f }
        col.addView(stateView)

        col.addView(label("1. Server URL (laptop pe run_server.py jo dikhaye)"))
        urlEdit = EditText(this).apply {
            setText(Saathi.serverUrl)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            isSingleLine = true
        }
        col.addView(urlEdit)

        col.addView(label("2. Token (server\\.env ka SAATHI_TOKEN)"))
        tokenEdit = EditText(this).apply {
            setText(Saathi.token)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
            isSingleLine = true
        }
        col.addView(tokenEdit)

        col.addView(label("3. Accessibility ON karo (ek baar)"))
        a11yBtn = Button(this).apply {
            text = "Accessibility settings kholo"
            setOnClickListener { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
        }
        col.addView(a11yBtn)

        col.addView(label("4. Start"))
        startBtn = Button(this).apply { setOnClickListener { toggleService() } }
        col.addView(startBtn)

        col.addView(label("Test: likh ke command bhejo"))
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        cmdEdit = EditText(this).apply {
            hint = "jaise: Settings kholo aur WiFi dikhao"
            imeOptions = EditorInfo.IME_ACTION_SEND
            isSingleLine = true
            setOnEditorActionListener { _, id, _ ->
                if (id == EditorInfo.IME_ACTION_SEND) { sendCmd(); true } else false
            }
        }
        row.addView(cmdEdit, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Button(this).apply { text = "Bhejo"; setOnClickListener { sendCmd() } })
        col.addView(row)

        col.addView(label("Voice settings"))
        col.addView(CheckBox(this).apply {
            text = "Hands-free: hamesha suno (button ki zaroorat nahi)"
            isChecked = Saathi.handsFree
            setOnCheckedChangeListener { _, on ->
                Saathi.handsFree = on
                if (SaathiService.running) {
                    if (on) Saathi.startHandsFree() else Saathi.stopHandsFree()
                }
            }
        })
        col.addView(CheckBox(this).apply {
            text = "Sirf \"Jarvis\" bolne par kaam karo (safe, recommended)"
            isChecked = Saathi.wakeWord
            setOnCheckedChangeListener { _, on ->
                Saathi.wakeWord = on
                Saathi.log(if (on) "Ab \"Jarvis, ...\" bolke command dijiye." else "Ab har baat command maani jayegi.")
            }
        })
        col.addView(TextView(this).apply {
            text = "Bolo: \"Jarvis, WhatsApp kholo\". Confirm ke liye \"Haan\" / \"Nahi\", rokne ke liye \"Ruko\"."
            setTextColor(Color.DKGRAY)
        })

        col.addView(label("Log"))
        logView = TextView(this).apply {
            textSize = 12f
            typeface = Typeface.MONOSPACE
            setTextIsSelectable(true)
        }
        logScroll = ScrollView(this).apply { addView(logView) }
        col.addView(logScroll, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(260)))

        return ScrollView(this).apply { addView(col) }
    }

    private fun sendCmd() {
        val text = cmdEdit.text.toString()
        if (text.isBlank()) return
        cmdEdit.setText("")
        // Go home so the agent works on the phone, not on this screen
        Saathi.sendText(text)
        moveTaskToBack(true)
    }

    private fun toggleService() {
        if (SaathiService.running) {
            startService(Intent(this, SaathiService::class.java).setAction(SaathiService.ACTION_STOP))
            startBtn.postDelayed({ refreshState() }, 500)
            return
        }
        val url = urlEdit.text.toString().trim()
        if (!url.startsWith("ws://") && !url.startsWith("wss://")) {
            Saathi.log("URL ws:// se shuru hona chahiye, jaise ws://192.168.1.10:8765/ws")
            return
        }
        Saathi.serverUrl = url
        Saathi.token = tokenEdit.text.toString()
        if (!Saathi.hasMicPermission()) {
            askPermissions()
            Saathi.log("Pehle microphone permission allow karo, phir Start dabao.")
            return
        }
        startForegroundService(Intent(this, SaathiService::class.java))
        startBtn.postDelayed({ refreshState() }, 800)
    }

    private fun askPermissions() {
        val need = mutableListOf<String>()
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            need += Manifest.permission.RECORD_AUDIO
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            need += Manifest.permission.POST_NOTIFICATIONS
        }
        if (need.isNotEmpty()) requestPermissions(need.toTypedArray(), 1)
    }

    @SuppressLint("SetTextI18n")
    private fun refreshState() {
        val a11y = AgentAccessibilityService.instance != null
        val svc = SaathiService.running
        val conn = Saathi.isConnected
        stateView.text = buildString {
            append(if (a11y) "✅ Accessibility ON" else "❌ Accessibility OFF (step 3)")
            append("\n")
            append(if (svc) "✅ Service chal rahi hai" else "⏸ Service band hai (step 4)")
            append("\n")
            append(if (conn) "✅ Server connected" else "❌ Server connected nahi")
        }
        startBtn.text = if (svc) "Stop Jarvis" else "Start Jarvis"
        a11yBtn.visibility = if (a11y) View.GONE else View.VISIBLE
    }
}
