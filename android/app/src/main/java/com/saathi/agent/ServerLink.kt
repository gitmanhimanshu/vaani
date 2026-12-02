package com.saathi.agent

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/** WebSocket connection to the Saathi server, with automatic reconnect. */
class ServerLink(
    private val url: String,
    private val token: String,
    private val onMessage: (JSONObject) -> Unit,
    private val onState: (Boolean, String) -> Unit,
) {
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private var ws: WebSocket? = null
    @Volatile var isOpen = false
        private set
    @Volatile private var wanted = true

    fun open() {
        wanted = true
        val full = buildString {
            append(url.trim())
            append(if (url.contains("?")) "&" else "?")
            append("token=").append(URLEncoder.encode(token, "UTF-8"))
        }
        val request = try {
            Request.Builder().url(full).build()
        } catch (e: IllegalArgumentException) {
            onState(false, "Server URL galat hai: $url")
            return
        }
        ws = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                isOpen = true
                onState(true, "connected")
                webSocket.send(JSONObject().put("type", "hello").toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                try {
                    onMessage(JSONObject(text))
                } catch (e: Exception) {
                    onState(isOpen, "bad message: ${e.message}")
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                isOpen = false
                if (wanted) {
                    onState(false, "band ho gaya ($code), dobara jud raha hoon...")
                    retry()
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                isOpen = false
                if (!wanted) return
                if (response?.code == 403) {
                    onState(false, "Token galat hai (server ne mana kiya). App mein token check karo.")
                    wanted = false
                    return
                }
                onState(false, "${t.message ?: t.javaClass.simpleName} — 3 sec mein dobara try")
                retry()
            }
        })
    }

    private fun retry() {
        Saathi.main.postDelayed({ if (wanted) open() }, 3000)
    }

    fun send(msg: JSONObject): Boolean = ws?.send(msg.toString()) ?: false

    fun close() {
        wanted = false
        isOpen = false
        ws?.close(1000, "bye")
        ws = null
    }
}
