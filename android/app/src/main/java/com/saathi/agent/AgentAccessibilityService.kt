package com.saathi.agent

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.annotation.SuppressLint
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.os.Build
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.util.TypedValue
import android.view.Display
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.Text
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.devanagari.DevanagariTextRecognizerOptions
import org.json.JSONArray
import org.json.JSONObject

/**
 * The "hands" of Saathi: reads the current screen (UI tree + OCR fallback) and performs
 * taps, typing, scrolling and app launches. Also shows a small floating mic button.
 */
class AgentAccessibilityService : AccessibilityService() {

    companion object {
        @Volatile var instance: AgentAccessibilityService? = null
            private set

        private const val MAX_NODES = 150

        // Never operate these apps (the server also blocks them)
        private val BLOCKED_PACKAGES = listOf(
            "com.phonepe.app", "net.one97.paytm", "com.google.android.apps.nbu.paisa.user",
            "in.org.npci.upiapp", "com.sbi.lotusintouch", "com.csam.icici.bank.imobile",
            "com.snapwork.hdfc", "com.axis.mobile", "com.mobikwik_new", "com.dreamplug.androidapp",
        )
    }

    private val nodeMap = mutableMapOf<Int, AccessibilityNodeInfo>()
    private val ocrMap = mutableMapOf<Int, Rect>()
    private val recognizer by lazy {
        TextRecognition.getClient(DevanagariTextRecognizerOptions.Builder().build())
    }

    // overlay views
    private var wm: WindowManager? = null
    private var overlay: LinearLayout? = null
    private var overlayParams: WindowManager.LayoutParams? = null
    private lateinit var statusText: TextView
    private lateinit var confirmBox: LinearLayout
    private lateinit var confirmText: TextView
    private lateinit var listenDot: TextView
    private var confirmCallback: ((Boolean) -> Unit)? = null
    private val hideStatus = Runnable { if (::statusText.isInitialized) statusText.visibility = View.GONE }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        Saathi.init(this)
        createOverlay()
        registerTestHook()
        Saathi.log("Accessibility service ON")
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}
    override fun onInterrupt() {}

    // Test hook for end-to-end testing over USB, debug builds only. Only the adb shell can send it
    // (it holds android.permission.DUMP, normal apps can't get it):
    //   adb shell am broadcast -a com.saathi.agent.TEST --es text "Instagram kholo"
    //   adb shell am broadcast -a com.saathi.agent.TEST --es answer yes
    private var testHook: BroadcastReceiver? = null

    private fun registerTestHook() {
        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE == 0 || testHook != null) return
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context?, i: Intent?) {
                i?.getStringExtra("text")?.let { Saathi.sendText(it) }
                i?.getStringExtra("answer")?.let { Saathi.testAnswer(it.equals("yes", true)) }
            }
        }
        val filter = IntentFilter("com.saathi.agent.TEST")
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(r, filter, "android.permission.DUMP", null, Context.RECEIVER_EXPORTED)
        } else {
            registerReceiver(r, filter, "android.permission.DUMP", null)
        }
        testHook = r
    }

    private fun unregisterTestHook() {
        testHook?.let { try { unregisterReceiver(it) } catch (_: Exception) {} }
        testHook = null
    }

    override fun onUnbind(intent: Intent?): Boolean {
        unregisterTestHook()
        removeOverlay()
        instance = null
        Saathi.log("Accessibility service OFF")
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        unregisterTestHook()
        removeOverlay()
        instance = null
        super.onDestroy()
    }

    // =====================================================================
    // 1. Reading the screen
    // =====================================================================

    private fun activeRoot(): AccessibilityNodeInfo? =
        rootInActiveWindow ?: windows.firstOrNull { it.isActive }?.root

    fun observe(): JSONObject {
        nodeMap.clear()
        ocrMap.clear()
        val root = activeRoot()
        val arr = JSONArray()
        if (root != null) walk(root, arr, 0)
        return JSONObject()
            .put("app", root?.packageName?.toString() ?: "")
            .put("elements", arr)
    }

    private fun walk(n: AccessibilityNodeInfo, out: JSONArray, depth: Int) {
        if (depth > 40 || nodeMap.size >= MAX_NODES) return
        if (n.isVisibleToUser) {
            val text = n.text?.toString()?.trim().orEmpty()
            val desc = n.contentDescription?.toString()?.trim().orEmpty()
            val clickable = n.isClickable || n.isCheckable
            if (clickable || n.isEditable || text.isNotEmpty() || desc.isNotEmpty()) {
                val r = Rect().also { n.getBoundsInScreen(it) }
                if (r.width() > 0 && r.height() > 0) {
                    val id = nodeMap.size
                    nodeMap[id] = n
                    val o = JSONObject().put("id", id)
                    var label = text
                    if (label.isEmpty() && desc.isEmpty() && clickable) label = childText(n)
                    // Long enough for a whole chat message; the server shortens it again for
                    // normal steps and sends it in full only when the user asks to read messages
                    if (label.isNotEmpty()) o.put("text", label.take(400))
                    if (desc.isNotEmpty() && desc != label) o.put("desc", desc.take(80))
                    n.hintText?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { o.put("hint", it.take(60)) }
                    if (clickable) o.put("click", true)
                    if (n.isEditable) o.put("edit", true)
                    if (n.isCheckable) o.put("checked", n.isChecked)
                    if (n.isSelected) o.put("selected", true)   // e.g. a Like button after liking
                    if (n.isPassword) o.put("pwd", true)
                    n.viewIdResourceName?.substringAfterLast('/')?.let { o.put("res", it) }
                    o.put("b", "${r.left},${r.top},${r.right},${r.bottom}")
                    out.put(o)
                }
            }
        }
        for (i in 0 until n.childCount) {
            n.getChild(i)?.let { walk(it, out, depth + 1) }
        }
    }

    /** For a clickable container with no label, collect the text of its children. */
    private fun childText(n: AccessibilityNodeInfo): String {
        val parts = mutableListOf<String>()
        fun collect(c: AccessibilityNodeInfo, d: Int) {
            if (d > 4 || parts.size >= 3) return
            val t = (c.text ?: c.contentDescription)?.toString()?.trim().orEmpty()
            if (t.isNotEmpty()) parts.add(t)
            for (i in 0 until c.childCount) c.getChild(i)?.let { collect(it, d + 1) }
        }
        for (i in 0 until n.childCount) n.getChild(i)?.let { collect(it, 1) }
        return parts.joinToString(" | ")
    }

    private fun treeIsPoor(elements: JSONArray): Boolean {
        var labeled = 0
        var unlabeledClickable = 0
        for (i in 0 until elements.length()) {
            val e = elements.getJSONObject(i)
            val hasLabel = e.optString("text").isNotBlank() || e.optString("desc").isNotBlank()
            if (hasLabel) labeled++
            if (e.optBoolean("click") && !hasLabel) unlabeledClickable++
        }
        return labeled < 3 || unlabeledClickable > elements.length() / 2
    }

    /** observe(), plus on-device OCR when the UI tree has too little text (Flutter apps, games, images). */
    fun observeSmart(onReady: (JSONObject) -> Unit) {
        val screen = try {
            observe()
        } catch (e: Exception) {
            JSONObject().put("app", "").put("elements", JSONArray()).put("note", "could not read screen: ${e.message}")
        }
        val elements = screen.getJSONArray("elements")
        if (!treeIsPoor(elements)) {
            onReady(screen)
            return
        }
        try {
            takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor, object : TakeScreenshotCallback {
                override fun onSuccess(result: ScreenshotResult) {
                    val hw = Bitmap.wrapHardwareBuffer(result.hardwareBuffer, result.colorSpace)
                    val bmp = hw?.copy(Bitmap.Config.ARGB_8888, false)
                    hw?.recycle()
                    result.hardwareBuffer.close()
                    if (bmp == null) { onReady(screen); return }
                    recognizer.process(InputImage.fromBitmap(bmp, 0))
                        .addOnSuccessListener { vt ->
                            val added = addOcr(vt, elements)
                            if (added > 0) screen.put("note", "Items marked ocr were read from the screen image.")
                            bmp.recycle()
                            onReady(screen)
                        }
                        .addOnFailureListener {
                            bmp.recycle()
                            onReady(screen)
                        }
                }

                override fun onFailure(errorCode: Int) {
                    // FLAG_SECURE screens (banking, OTP) or rate limit: just send the tree
                    screen.put("note", "Screenshot not available on this screen (code $errorCode).")
                    onReady(screen)
                }
            })
        } catch (e: Exception) {
            onReady(screen)
        }
    }

    private fun addOcr(vt: Text, elements: JSONArray): Int {
        val existing = HashSet<String>()
        for (i in 0 until elements.length()) {
            existing.add(elements.getJSONObject(i).optString("text").lowercase())
        }
        val overlayRect = overlayRect()
        var added = 0
        for (block in vt.textBlocks) for (line in block.lines) {
            val box = line.boundingBox ?: continue
            val text = line.text.trim()
            if (text.isEmpty() || text.lowercase() in existing) continue
            if (overlayRect != null && Rect.intersects(overlayRect, box)) continue
            val id = nodeMap.size + ocrMap.size
            ocrMap[id] = box
            elements.put(
                JSONObject().put("id", id).put("text", text.take(80)).put("src", "ocr")
                    .put("b", "${box.left},${box.top},${box.right},${box.bottom}")
            )
            added++
        }
        return added
    }

    // =====================================================================
    // 2. Doing actions
    // =====================================================================

    fun execute(name: String, input: JSONObject): String {
        val current = activeRoot()?.packageName?.toString().orEmpty()
        if (name !in setOf("observe", "back", "home", "wait") && current in BLOCKED_PACKAGES) {
            return "BLOCKED: payment/banking app is open"
        }
        return when (name) {
            "observe", "wait" -> "OK"
            "open_app" -> openApp(input.optString("app_name"))
            "tap" -> tap(input.optInt("element_id", -1))
            "type_text" -> typeText(input.optInt("element_id", -1), input.optString("text"))
            "scroll" -> scroll(input.optString("direction", "down"))
            "press_enter" -> pressEnter()
            "paste" -> paste(input.optInt("element_id", -1))
            "back" -> if (performGlobalAction(GLOBAL_ACTION_BACK)) "OK" else "ERROR: back failed"
            "home" -> if (performGlobalAction(GLOBAL_ACTION_HOME)) "OK" else "ERROR: home failed"
            else -> "ERROR: unknown action '$name'"
        }
    }

    private fun openApp(name: String): String {
        val q = name.trim().lowercase()
        if (q.isEmpty()) return "ERROR: app_name is empty"
        val pm = packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val apps = pm.queryIntentActivities(launcher, 0).map {
            it.loadLabel(pm).toString() to it.activityInfo.packageName
        }
        val match = apps.firstOrNull { it.first.lowercase() == q }
            ?: apps.firstOrNull { it.second.lowercase() == q }
            ?: apps.firstOrNull { it.first.lowercase().startsWith(q) }
            ?: apps.firstOrNull { it.first.lowercase().contains(q) }
            ?: apps.firstOrNull { it.first.length >= 3 && q.contains(it.first.lowercase()) }
        if (match == null) {
            val similar = apps.map { it.first }.filter { it.lowercase().contains(q.take(3)) }.take(5)
            return "ERROR: no installed app named '$name'." +
                if (similar.isNotEmpty()) " Similar: ${similar.joinToString()}" else ""
        }
        if (match.second in BLOCKED_PACKAGES) return "BLOCKED: payment/banking app"
        val intent = pm.getLaunchIntentForPackage(match.second)
            ?: return "ERROR: '${match.first}' cannot be launched"
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)
        startActivity(intent)
        return "OK opened ${match.first}"
    }

    private fun tap(id: Int): String {
        val node = nodeMap[id]
        if (node != null) {
            node.refresh()
            var p: AccessibilityNodeInfo? = node
            var hops = 0
            while (p != null && !p.isClickable && hops < 6) { p = p.parent; hops++ }
            if (p != null && p.isClickable && p.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return "OK"
            val r = Rect().also { node.getBoundsInScreen(it) }
            gestureTap(r.exactCenterX(), r.exactCenterY())
            return "OK (gesture tap)"
        }
        ocrMap[id]?.let {
            gestureTap(it.exactCenterX(), it.exactCenterY())
            return "OK (tap on ocr text)"
        }
        return "ERROR: element $id not found; use ids from the latest screen"
    }

    private fun typeText(id: Int, text: String): String {
        var node = nodeMap[id]
        if (node != null && !node.isEditable) node = findEditable(node)
        if (node == null) node = activeRoot()?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
        if (node == null || !node.isEditable) return "ERROR: element $id is not a text input"
        if (node.isPassword) return "BLOCKED: password field"
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        return if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) "OK typed" else "ERROR: could not type"
    }

    private fun findEditable(n: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val queue = ArrayDeque<AccessibilityNodeInfo>().apply { add(n) }
        var seen = 0
        while (queue.isNotEmpty() && seen < 60) {
            val c = queue.removeFirst()
            seen++
            if (c.isEditable) return c
            for (i in 0 until c.childCount) c.getChild(i)?.let { queue.add(it) }
        }
        return null
    }

    /** Pastes what was copied (e.g. a link) into a text box. The app itself reads the clipboard. */
    private fun paste(id: Int): String {
        var node = nodeMap[id]
        if (node != null && !node.isEditable) node = findEditable(node)
        if (node == null) node = activeRoot()?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
        if (node == null || !node.isEditable) return "ERROR: element $id is not a text input"
        if (node.isPassword) return "BLOCKED: password field"
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        if (!node.performAction(AccessibilityNodeInfo.ACTION_PASTE)) return "ERROR: could not paste"
        node.refresh()
        val now = node.text?.toString().orEmpty()
        return if (now.isNotBlank()) "OK pasted: ${now.take(120)}" else "ERROR: nothing was pasted (clipboard empty?)"
    }

    /** The keyboard's Enter / Search key on the text box that has focus (Android 11+). */
    private fun pressEnter(): String {
        val focused = activeRoot()?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            ?: return "ERROR: no text box is focused; tap the search box and type first"
        val ok = focused.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
        return if (ok) "OK" else "ERROR: this box has no Enter action; tap a suggestion or the search button instead"
    }

    private fun scroll(direction: String): String {
        if (direction == "up" || direction == "down") {
            val target = activeRoot()?.let { findScrollable(it) }
            val action = if (direction == "down") AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
            else AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
            if (target != null && target.performAction(action)) return "OK"
        }
        gestureSwipe(direction)
        return "OK (swipe)"
    }

    private fun findScrollable(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        var best: AccessibilityNodeInfo? = null
        var bestArea = 0
        val queue = ArrayDeque<AccessibilityNodeInfo>().apply { add(root) }
        var seen = 0
        while (queue.isNotEmpty() && seen < 400) {
            val c = queue.removeFirst()
            seen++
            if (c.isScrollable && c.isVisibleToUser) {
                val r = Rect().also { c.getBoundsInScreen(it) }
                val area = r.width() * r.height()
                if (area > bestArea) { best = c; bestArea = area }
            }
            for (i in 0 until c.childCount) c.getChild(i)?.let { queue.add(it) }
        }
        return best
    }

    private fun gestureTap(x: Float, y: Float) {
        val path = Path().apply { moveTo(x, y) }
        dispatch(GestureDescription.StrokeDescription(path, 0, 60))
    }

    private fun gestureSwipe(direction: String) {
        val dm = resources.displayMetrics
        val w = dm.widthPixels.toFloat()
        val h = dm.heightPixels.toFloat()
        val path = Path()
        when (direction) {
            "down" -> { path.moveTo(w / 2, h * 0.72f); path.lineTo(w / 2, h * 0.30f) }  // see content below
            "up" -> { path.moveTo(w / 2, h * 0.30f); path.lineTo(w / 2, h * 0.72f) }
            "right" -> { path.moveTo(w * 0.80f, h / 2); path.lineTo(w * 0.20f, h / 2) }
            else -> { path.moveTo(w * 0.20f, h / 2); path.lineTo(w * 0.80f, h / 2) }
        }
        dispatch(GestureDescription.StrokeDescription(path, 0, 350))
    }

    /** Sends a gesture, making the floating overlay click-through while it runs. */
    private fun dispatch(stroke: GestureDescription.StrokeDescription) {
        setOverlayTouchable(false)
        val gesture = GestureDescription.Builder().addStroke(stroke).build()
        val restore = object : GestureResultCallback() {
            override fun onCompleted(g: GestureDescription?) { Saathi.main.postDelayed({ restoreTouch() }, 150) }
            override fun onCancelled(g: GestureDescription?) { Saathi.main.postDelayed({ restoreTouch() }, 150) }
        }
        if (!dispatchGesture(gesture, restore, null)) restoreTouch()
    }

    // =====================================================================
    // 3. Floating overlay: listening indicator, status line, Haan/Nahi confirmation.
    //    The overlay lets touches pass through, except while the Haan/Nahi box is shown.
    // =====================================================================

    private fun dp(v: Int): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics).toInt()

    private fun rounded(color: Int, radius: Int) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(radius).toFloat()
    }

    @SuppressLint("ClickableViewAccessibility", "SetTextI18n")
    private fun createOverlay() {
        if (overlay != null) return
        val windowManager = getSystemService(WINDOW_SERVICE) as WindowManager
        wm = windowManager

        statusText = TextView(this).apply {
            setTextColor(Color.WHITE)
            textSize = 13f
            minWidth = dp(200)
            maxWidth = dp(240)
            maxLines = 4
            background = rounded(0xDD222222.toInt(), 10)
            setPadding(dp(10), dp(6), dp(10), dp(6))
            visibility = View.GONE
        }

        confirmText = TextView(this).apply {
            setTextColor(Color.BLACK)
            textSize = 15f
            maxWidth = dp(240)
        }
        val yes = Button(this).apply { text = "Haan ✓"; setOnClickListener { answer(true) } }
        val no = Button(this).apply { text = "Nahi ✗"; setOnClickListener { answer(false) } }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            addView(yes)
            addView(no)
        }
        confirmBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(Color.WHITE, 12)
            setPadding(dp(12), dp(10), dp(12), dp(6))
            elevation = dp(6).toFloat()
            addView(confirmText)
            addView(row)
            visibility = View.GONE
        }

        // Small round indicator (not a button): green = listening, red = hearing you,
        // grey = paused while Saathi speaks
        listenDot = TextView(this).apply {
            text = "👂"
            textSize = 16f
            gravity = Gravity.CENTER
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(0xFF9E9E9E.toInt()) }
            elevation = dp(4).toFloat()
            alpha = 0.85f
            layoutParams = LinearLayout.LayoutParams(dp(38), dp(38)).apply { topMargin = dp(6) }
            visibility = View.GONE
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.END
            setPadding(dp(4), dp(4), dp(4), dp(4))
            addView(statusText)
            addView(confirmBox, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(6) })
            addView(listenDot)
        }
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            x = dp(6)
        }
        windowManager.addView(root, params)
        overlay = root
        overlayParams = params
    }

    fun showListenState(state: VoiceListener.State) {
        if (overlay == null) return
        val color = when (state) {
            VoiceListener.State.LISTENING -> 0xFF2E7D32.toInt()   // green
            VoiceListener.State.HEARING -> 0xFFD32F2F.toInt()     // red
            VoiceListener.State.PAUSED -> 0xFF9E9E9E.toInt()      // grey
            VoiceListener.State.OFF -> 0
        }
        if (state == VoiceListener.State.OFF) {
            listenDot.visibility = View.GONE
        } else {
            (listenDot.background as? GradientDrawable)?.setColor(color)
            listenDot.visibility = View.VISIBLE
        }
    }

    /** Touchable only while the Haan/Nahi box is on screen; otherwise taps pass through. */
    private fun restoreTouch() {
        setOverlayTouchable(::confirmBox.isInitialized && confirmBox.visibility == View.VISIBLE)
    }

    private fun overlayRect(): Rect? {
        val v = overlay ?: return null
        val loc = IntArray(2)
        v.getLocationOnScreen(loc)
        return Rect(loc[0], loc[1], loc[0] + v.width, loc[1] + v.height)
    }

    private fun setOverlayTouchable(touchable: Boolean) {
        val v = overlay ?: return
        val p = overlayParams ?: return
        p.flags = if (touchable) p.flags and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE.inv()
        else p.flags or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
        try { wm?.updateViewLayout(v, p) } catch (_: Exception) {}
    }

    fun showStatus(text: String) {
        if (overlay == null) return
        statusText.removeCallbacks(hideStatus)
        statusText.text = text
        statusText.visibility = View.VISIBLE
        if (!Saathi.busy) statusText.postDelayed(hideStatus, 6000)
    }

    fun idleSoon() {
        if (overlay == null) return
        statusText.removeCallbacks(hideStatus)
        statusText.postDelayed(hideStatus, 6000)
    }

    fun showConfirm(text: String, callback: (Boolean) -> Unit) {
        if (overlay == null) { callback(false); return }
        confirmCallback = callback
        confirmText.text = text
        confirmBox.visibility = View.VISIBLE
        setOverlayTouchable(true)
    }

    /** Hides the Haan/Nahi box without answering (answered by voice, or the task ended). */
    fun closeConfirm() {
        if (overlay == null) return
        confirmBox.visibility = View.GONE
        confirmCallback = null
        restoreTouch()
    }

    private fun answer(yes: Boolean) {
        confirmBox.visibility = View.GONE
        restoreTouch()
        val cb = confirmCallback
        confirmCallback = null
        cb?.invoke(yes)
    }

    private fun removeOverlay() {
        overlay?.let { try { wm?.removeView(it) } catch (_: Exception) {} }
        overlay = null
    }
}
