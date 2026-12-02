# Leo: Voice Phone Agent for Android

The assistant is called **Leo** (wake word). The project folder and code keep the earlier name `Saathi`.

Prepared by: Himanshu Yadav

Leo controls an Android phone by voice. You hold the floating mic button, speak a command in Hindi, English or Hinglish (for example *"WhatsApp kholo aur Rahul ko bolo main 10 minute late hoon"*), and Leo opens the app, taps, types, asks you before anything final such as Send, and replies by voice.

## How it works

```
Phone (Leo app)                         Laptop (Leo server)                  Cloud
------------------                         ----------------------                  -----
Mic button -> 16 kHz WAV  --WebSocket-->   Sarvam STT (saaras:v4, codemix)  ---->  Sarvam AI
                                           Agent loop:
Screen reader (UI tree   <--action--          screen -> Groq LLM -> tool call ---->  Groq (gpt-oss-120b)
 + on-device OCR)        --new screen-->      safety guard (block / confirm)
Taps / typing / open app                   Sarvam TTS (bulbul:v3)           ---->  Sarvam AI
Plays reply audio        <--speak------
```

- **Phone app** (Kotlin, `android/`): an Accessibility Service that reads the screen and performs actions, a floating mic button, and a foreground service that keeps the connection and microphone alive.
- **Server** (Python, `server/`): FastAPI WebSocket server. It turns voice into text with Sarvam, runs the agent loop with Groq, applies the safety rules, and turns the reply into speech with Sarvam.
- API keys stay on the laptop in `server/.env`. They are never put inside the APK.

## Folder layout

| Path | What |
|---|---|
| `Saathi.apk` | Ready-to-install phone app (debug build) |
| `start_server.bat` | Double-click to start the server |
| `server/saathi/` | Server code: `agent.py` (loop), `brain.py` (Groq), `voice.py` (Sarvam), `guard.py` (safety), `screen.py`, `phone.py`, `main.py` |
| `server/.env` | Your keys and settings (private, do not share) |
| `server/.env.example` | Template for `.env` (should contain no real keys) |
| `server/tools/check_keys.py` | Checks that the Groq and Sarvam keys work |
| `server/tools/fake_phone.py` | Pretend phone (mini WhatsApp) to test the server without a real phone |
| `server/tests/` | Offline tests (`python -m pytest -q`) |
| `android/` | Android Studio / Gradle project |

## Setup on the laptop (one time)

Already done on this laptop: Python virtual environment in `server/.venv`, Android SDK in `D:\Tools\android-sdk`, Gradle in `D:\Tools\gradle-8.10.2`.

1. Open `server/.env` in Notepad and check:
   - `GROQ_API_KEY`: key from https://console.groq.com (if it is empty here, the server also picks up a `GROQ_API_KEY` environment variable).
   - `SARVAM_API_KEY`: key from https://dashboard.sarvam.ai. If empty, voice is off but typed commands still work.
   - `SAATHI_TOKEN`: a random password the phone must send. Note it down.
2. Check the keys:

   ```powershell
   cd D:\Saathi\server
   .\.venv\Scripts\python.exe tools\check_keys.py
   ```

3. Start the server: double-click `start_server.bat`. It prints the URL to use on the phone, for example `ws://192.168.1.20:8765/ws`.
4. The first time, Windows Firewall may ask whether Python can accept connections. Allow it on **Private networks** only.

## Setup on the phone (one time)

Needs Android 11 or newer, on the **same Wi-Fi** as the laptop.

1. Copy `Saathi.apk` to the phone (USB, Google Drive, etc.) and install it. Allow "install unknown apps" for the file manager if asked.
2. Open **Leo**. Allow microphone and notifications.
3. Type the **Server URL** and **Token** shown by the server.
4. Tap **Accessibility settings kholo** and turn on **Leo**.
   - On Android 13+, a sideloaded app may show "Restricted setting". Then go to *Settings > Apps > Leo > ⋮ (top right) > Allow restricted settings*, and try again.
5. Tap **Start Leo**. The status should show all three ticks: Accessibility ON, Service running, Server connected.

## Option: connect with a USB cable (no Wi-Fi or firewall setup)

With a data cable, the phone reaches the server through the cable using `adb reverse`, so the phone and laptop do not need to share a Wi-Fi network.

1. On the phone: *Settings > About phone*, tap **Build number** 7 times to unlock Developer options. Then *Settings > Developer options*, turn on **USB debugging**.
2. Connect the cable. On the phone, accept **Allow USB debugging?** (tick "Always allow from this computer").
3. Check the phone is visible (it should show `device`, not `unauthorized`):

   ```powershell
   D:\Tools\android-sdk\platform-tools\adb.exe devices
   ```

4. Install the app:

   ```powershell
   D:\Tools\android-sdk\platform-tools\adb.exe install -r D:\Saathi\Saathi.apk
   ```

5. Start the server (`start_server.bat`), then forward the phone's port 8765 to the laptop:

   ```powershell
   D:\Tools\android-sdk\platform-tools\adb.exe reverse tcp:8765 tcp:8765
   ```

6. In the Leo app, use Server URL `ws://127.0.0.1:8765/ws` and the token from `server/.env`.

`adb reverse` stops when the cable is unplugged or the phone restarts. Run step 5 again after reconnecting. Phone logs: `adb logcat -s Saathi`.

## Using it

- **Voice (hands-free):** no button. The phone keeps listening. Start a sentence with the wake word, for example *"Leo, WhatsApp kholo"*. When you stop speaking (about 0.8 seconds of quiet), Leo takes it as a command. Saying only *"Leo"* makes it reply *"Ji, boliye"*, and the next sentence within 10 seconds is the command.
- **Indicator:** a small 👂 dot on the right edge. Green = listening, red = hearing you, grey = paused while Leo speaks. It does not block taps.
- **Wake word off:** untick *Sirf "Leo" bolne par kaam karo* in the app. Then every sentence it hears is treated as a command, including TV or people nearby, so keep it on in shared places.
- **Typed command:** type in the box in the Leo app and tap **Bhejo**. The app moves to the background so the agent works on the phone.
- **Confirmation:** before Send / Pay / Delete / Submit / Call and similar buttons, Leo speaks the question. Say **"Haan"** or **"Nahi"**, or tap the **Haan ✓ / Nahi ✗** buttons. Nothing final happens without "Haan".
- **Numbers:** spoken numbers are written as digits. *"paintalis minute"* becomes *"45 minute"*, *"ek sau bees"* becomes *"120"*, and a phone number said digit by digit becomes one number. Small words that are also normal words (*"bhej do"*, *"ek message"*, *"saath"*) are left as they are; the model still types them as digits when they mean a number (*"saat baje"* → *"7 baje"*).
- **Stop a running task:** say **"Ruko"** (or "Bas", "Stop").
- **Talking like a person:** Leo says a quick "ok" when a command needs phone work, stays quiet while it works, and then gives the result or asks a question. It remembers the last 4 exchanges, so "isme", "usko" and "haan bhej do" make sense.
- **Conversation without the wake word:** for 8 seconds after Leo replies (`FOLLOW_UP_SECONDS`), you can answer without saying "Leo".
- **Pausing to think:** if you stop mid-sentence (*"Leo, Rahul ko bolo ki..."*), Leo waits about 1.5 seconds, and joins the rest if you go on. This uses Smart Turn v3.2 (open source, Pipecat, `server/models/`), which judges from the voice whether you finished, plus a check of the last word ("aur", "ki", "ko"...).
- **Interrupting Leo:** on phones with echo cancellation, the mic stays on while Leo talks. Say *"ruko"* to stop it, *"Leo, ..."* for a new command, or *"haan"* / *"nahi"* to answer its question early. Other sounds heard while Leo talks are ignored (they may be Leo's own voice).
- **Models:** the brain uses open models on Groq: `gpt-oss-120b`, and `gpt-oss-20b` / `qwen3.8-27b` when the first one hits its free per-minute limit (`GROQ_FALLBACK_MODELS`).
- **Speech detection on the phone:** the app uses Silero VAD (open source, runs on the phone through the sherpa-onnx library) to tell human speech apart from other sound. Fan noise, traffic, beeps and knocks are not sent anywhere. If the model cannot load, the app falls back to a simple loudness check and logs "loudness check".
- **Cost note:** every sentence of human speech the phone hears (even without the wake word) is sent to Sarvam to be transcribed, so background talk and TV dialogue still use Sarvam credits.
- **Stop:** "Stop" in the notification, or **Stop Leo** in the app.

Good first tests: *"Settings kholo"*, *"Settings mein WiFi dikhao"*, *"Calculator kholo"*. Then try WhatsApp with a contact you trust.

## Testing without a phone

```powershell
cd D:\Saathi\server
.\.venv\Scripts\python.exe -m pytest -q
```

With the server running in another window:

```powershell
cd D:\Saathi\server
.\.venv\Scripts\python.exe tools\fake_phone.py --yes "WhatsApp kholo aur Rahul ko bolo main 10 minute late hoon"
```

## Safety rules (in `server/saathi/guard.py` and the phone app)

| Rule | Behaviour |
|---|---|
| Banking, UPI, wallet, trading apps | Never opened or operated (blocked on the server and on the phone) |
| Password fields | Never typed into |
| Send, Pay, Delete, Submit, Call, Post, Check in, etc. | Asks you first (voice + Haan/Nahi buttons) |
| Step limit | Stops after 25 steps (`MAX_STEPS` in `.env`) |
| Stuck detection | Stops if the screen stays the same 4 times |
| Server access | Phone must send `SAATHI_TOKEN`; keep the server on a private Wi-Fi |

Screens are sent to Groq as text (the UI element list). Do not use Leo on screens with private information you do not want sent to Groq. WhatsApp's terms do not allow automated bulk messaging; use Leo only for your own single messages.

## Free-tier limits (as of November 2026)

- **Groq free tier** for `openai/gpt-oss-120b`: about 30 requests/minute, 1,000 requests/day, 8,000 tokens/minute. A task takes about 4 to 10 requests, so a long task can pause for a few seconds when the per-minute limit is hit (the app shows "Groq free-tier limit, ruk raha hoon"). Exact limits: https://console.groq.com/settings/limits
- **Sarvam:** about ₹100 of free credits on signup. Speech-to-text is about ₹0.49 per minute and text-to-speech about ₹3 per 1,000 characters (Bulbul v3). After credits run out, voice returns an error and typed commands still work.

## Changing settings

All in `server/.env`, then restart the server:

| Setting | Example | Note |
|---|---|---|
| `GROQ_MODEL` | `openai/gpt-oss-20b` | Any Groq model with tool use |
| `SARVAM_TTS_SPEAKER` | `priya`, `rahul`, `neha`, `amit` | Voice for `bulbul:v3` |
| `SARVAM_STT_LANGUAGE` | `unknown`, `hi-IN`, `en-IN` | `unknown` = auto-detect |
| `MAX_STEPS` | `25` | Upper limit per task |

To use another OpenAI-compatible provider, change `GROQ_BASE_URL` and the model in `server/saathi/brain.py`.

## Rebuilding the APK after code changes

```powershell
cd D:\Saathi\android
.\gradlew.bat assembleDebug
```

The new APK is at `android\app\build\outputs\apk\debug\app-debug.apk`. You can also open the `android` folder in Android Studio.

## Troubleshooting

| Problem | Fix |
|---|---|
| "Server connected nahi" | Phone and laptop on the same Wi-Fi? URL uses the laptop IP printed by the server? Firewall allowed for Python? Try opening `http://<laptop-ip>:8765/health` in the phone browser |
| "Token galat hai" | Token in the app must match `SAATHI_TOKEN` in `server/.env` |
| Floating mic button not visible | Accessibility for Leo is off; turn it on again |
| No voice reply | Check `check_keys.py`. Without Sarvam, the phone uses Android's own text-to-speech (needs the Hindi voice installed) |
| App stops after some time | Turn off battery optimisation for Leo (Settings > Apps > Leo > Battery > Unrestricted) |
| Agent taps the wrong thing | It sees only the text element list; very icon-heavy apps work less well. On-device OCR helps for apps with little text in the UI tree |
