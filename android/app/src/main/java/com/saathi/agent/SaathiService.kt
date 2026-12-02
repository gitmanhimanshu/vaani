package com.saathi.agent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.os.IBinder

/**
 * Foreground service (type "microphone"). While it runs, Saathi stays connected to the
 * server and can use the mic even when another app (e.g. WhatsApp) is on screen.
 */
class SaathiService : Service() {

    companion object {
        const val ACTION_STOP = "com.saathi.agent.STOP"
        private const val CHANNEL = "saathi"
        @Volatile var running = false
            private set
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Saathi.init(this)
        if (intent?.action == ACTION_STOP) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }

        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Jarvis", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        val stop = PendingIntent.getService(
            this, 1, Intent(this, SaathiService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE
        )
        val notification = Notification.Builder(this, CHANNEL)
            .setContentTitle("Jarvis chal raha hai")
            .setContentText(if (Saathi.wakeWord) "Sun raha hoon — \"Jarvis\" bolke command dijiye" else "Sun raha hoon")
            .setSmallIcon(R.drawable.ic_saathi)
            .setContentIntent(open)
            .setOngoing(true)
            .addAction(
                Notification.Action.Builder(
                    Icon.createWithResource(this, R.drawable.ic_saathi), "Stop", stop
                ).build()
            )
            .build()

        try {
            startForeground(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } catch (e: Exception) {
            Saathi.log("Service start nahi hui: ${e.message}. App khol ke Start dabao.")
            stopSelf()
            return START_NOT_STICKY
        }
        if (!running) {
            running = true
            Saathi.connect()
            Saathi.startHandsFree()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        running = false
        Saathi.disconnect()
        Saathi.player.stop()
        super.onDestroy()
    }
}
