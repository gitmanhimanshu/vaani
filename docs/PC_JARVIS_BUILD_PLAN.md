# Jarvis for Windows PC: Build Plan

Prepared by: Himanshu Yadav
Date: 3 December 2026
Project folder: `D:\Saathi` (GitHub: `gitmanhimanshu/vaani`)

This document is the full brief for building the Windows PC version of Jarvis. Read all of it
before writing any code. Follow the safety rules in section 1 at all times.

---

## 0. Goal in one paragraph

Jarvis already works on an Android phone: the phone listens, a Python server on this PC
understands the speech and decides what to do, and the phone taps and types through Android
Accessibility. The goal is to make Jarvis control **this Windows 10 PC** in the same way: the PC
microphone listens, the same server thinks and speaks through the PC speakers, and a new
**Windows "hands" program** reads the screen with Windows UI Automation and clicks, types and opens
apps. The phone must keep working exactly as before.

The key design decision: **the PC behaves like a second phone.** A new Python program
`pc_client` connects to the existing server WebSocket (`/ws`) and speaks the same JSON protocol
the phone app uses. Because of that, the brain, voice, safety guard, HUD UI, memory, wake word,
echo protection and tests are all reused unchanged.

---

## 1. Safety rules for the build (must follow)

These rules apply to you (the agent building this) during the whole job.

1. Work only inside `D:\Saathi`. Do not read, open, change or delete anything in:
   - `D:\Data` (company work)
   - `C:\Users\Admin\.aws` (company AWS admin credentials)
   - `C:\Users\Admin\.ssh` (company and personal SSH keys)
   - `D:\Saathi\server\.env` (API keys). Do not open or print it yourself; read setting names in
     `server/.env.example`. The only exception: the PC client program loads `SAATHI_TOKEN`
     from it at run time, in memory (section 4.6).
2. Never run `aws`, `ssh`, `scp`, `adb`, `git push`, `shutdown`, `Restart-Computer`, or any
   recursive delete (`rm -rf`, `Remove-Item -Recurse`, `rmdir /s`, `del /s`, `format`).
3. Never print, log, copy or commit an API key, token or password. Never put real keys in
   `.env.example`.
4. Git: before the first change, create a local branch and commit the current state there:
   ```
   git -C D:\Saathi switch -c pc-jarvis
   git -C D:\Saathi add -A
   git -C D:\Saathi commit -m "Baseline before PC Jarvis"
   ```
   Then commit after each finished milestone on `pc-jarvis`. Do **not** push. Do not touch `main`.
5. Install Python packages only into the existing virtual environment
   `D:\Saathi\server\.venv` (use `D:\Saathi\server\.venv\Scripts\python.exe -m pip install ...`),
   and add each one to `server/requirements.txt` with a minimum version.
6. Do not change how the phone works. All existing tests must keep passing (section 9).
7. Do not start the real server for long tests at night with the microphone on: test with the
   fake inputs described in section 9. A short manual check (section 10) is fine.
8. Keep a running log of what you did in `D:\Saathi\docs\PC_JARVIS_BUILD_LOG.md` (date, step,
   result, problems). Write it in plain English.

---

## 2. What exists today (read these files first)

All server code is in `D:\Saathi\server\saathi\`. Python 3.13, virtual env in
`D:\Saathi\server\.venv`. Start the server with `D:\Saathi\server\.venv\Scripts\python.exe run_server.py`
from `D:\Saathi\server` (port 8765).

| File | What it does |
|---|---|
| `main.py` | FastAPI app. `/ws` WebSocket for a device (phone), `/ui` + `/ui/ws` HUD page and live events, `/health`. Decides what each heard sentence means: wake word, yes/no answer to a question, "ruko" (stop), follow-up, "stay awake 5 minutes", echo of Jarvis's own voice. |
| `agent.py` | The agent loop: get screen, ask the brain, check the guard, send one action, get the new screen, repeat until `finish`. Speaks replies (`Agent.say`), asks yes/no (`Agent.ask`), refuses to claim "sent" or "liked" unless Send/Like was really tapped. |
| `brain.py` | The system prompt (`SYSTEM_PROMPT`, `JARVIS_STYLE`, `system_prompt()`), the tool list (`TOOLS`), and `GroqBrain`, which tries models in order: Groq `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`, then the local Ollama model `local:qwen3.5:4b` (native `/api/chat`). |
| `phone.py` | `PhoneLink`: the device protocol (send an action and wait for its observation, ask a yes/no question). |
| `screen.py` | Turns the device's screen JSON into short text for the model (`format_screen`), full text for reading (`read_text`), and a signature to detect being stuck. |
| `guard.py` | Safety checks before every action: blocks banking/payment apps and password fields, asks before Send/Pay/Delete/Share/Post/Call, one Like per task, share flow rules. |
| `voice.py` | Sarvam speech-to-text and text-to-speech. |
| `effects.py` | The "Jarvis" digital effect on the spoken voice. |
| `pc_audio.py` | `PcSpeaker`: plays the voice on the PC speakers (`SPEAK_ON=pc`). |
| `turn.py` | Smart Turn model: tells if the speaker has finished the sentence. |
| `voice_commands.py` | Wake word ("Jarvis"), yes/no words, stop words. |
| `numbers.py` | Spoken numbers to digits. |
| `config.py` | All settings, read from `server/.env`. |
| `static/jarvis_ui.html` | The HUD web page. |
| `server/tests/test_saathi.py` | 58 tests (`pytest`). Read them: they show how to fake a device. |
| `server/models/silero_vad.onnx` | Silero voice activity detector model (already downloaded). |
| `android/app/src/main/java/com/saathi/agent/*.kt` | The phone app. Read `VoiceListener.kt` (how the phone detects speech with Silero, 512-sample frames at 16 kHz) and `AgentAccessibilityService.kt` (how the phone reads the screen and runs actions). The PC client copies these ideas. |

### 2.1 The device protocol (exactly what the PC client must speak)

Connect to `ws://127.0.0.1:8765/ws?token=<SAATHI_TOKEN>`. Read the token from the server settings
at run time (see section 4.6); never hard-code it.

Device to server:

| Message | When |
|---|---|
| `{"type":"hello","device":"windows"}` | Right after connecting. (`device` is new, see section 5.) |
| `{"type":"vad","speaking":true}` | The moment the microphone hears speech start. |
| `{"type":"audio","wav_b64":"...","handsfree":true,"wake":true,"during_speech":false}` | After each finished sentence: a 16 kHz, 16-bit, mono WAV, base64. |
| `{"type":"observation","action_id":"<id>","result":"OK ...","screen":{...}}` | Reply to every `action`, after the action is done and the screen has settled. |
| `{"type":"confirm_reply","confirm_id":"<id>","yes":true}` | Only if the user answers a question by a button. Voice answers need nothing extra. |
| `{"type":"command","text":"..."}` | Optional typed command. |

Server to device:

| Message | What the PC client does |
|---|---|
| `{"type":"action","id":"...","name":"...","input":{...}}` | Run the action (section 4.3), then send `observation`. |
| `{"type":"speak","text":"...","audio_b64":null,"pc":true}` | Nothing to play (the server already plays it on the PC speakers). Show the text in the console. |
| `{"type":"confirm","id":"...","text":"...","pc":true}` | Show the question in the console. The user answers by voice. |
| `status`, `transcript`, `done`, `error`, `stop_audio`, `confirm_closed` | Print to the console. |

The `observe` action means "send the current screen, do nothing".

### 2.2 The screen format (must match exactly)

```json
{
  "app": "chrome",
  "title": "YouTube - Google Chrome",
  "elements": [
    {"id": 1, "text": "Search", "click": true, "edit": true, "b": "120,80,900,120"},
    {"id": 2, "desc": "Like", "click": true, "selected": true, "b": "..."},
    {"id": 3, "text": "Some readable text on the page", "b": "..."}
  ]
}
```

Fields per element (leave out what does not apply): `id` (int, unique in this screen), `text`
(visible name/value, at most 400 characters), `desc` (help text or automation name if different
from `text`, at most 80), `hint` (placeholder), `click` (can be clicked or invoked), `edit` (a
text box), `pwd` (a password box: never type into it), `checked` (true/false for check boxes and
toggles), `selected` (selected tab/item), `res` (AutomationId, only if there is no visible name),
`b` (bounds `"left,top,right,bottom"` in screen pixels). `screen.py` already understands all of
these. Send at most 150 elements, most important first: the focused window only, visible
elements only, interactive elements before plain text.

---

## 3. Target architecture

```
          PC microphone                                   PC speakers
               |                                               ^
               v                                               |
  +---------------------------+      WebSocket /ws      +------------------------------+
  | pc_client (NEW)           | <---------------------> | Existing server (main.py)    |
  |  - mic + Silero VAD       |   same protocol as the  |  - Sarvam STT / TTS          |
  |  - Windows UI Automation  |   phone app             |  - brain (Groq / local)      |
  |  - actions (click, type,  |                         |  - guard, memory, wake word  |
  |    open app, hotkeys...)  |                         |  - HUD UI at /ui             |
  +---------------------------+                         +------------------------------+
                                                                       ^
                                     Android phone (unchanged) --------+
```

New code goes in a new package `D:\Saathi\pc_client\`:

```
pc_client/
  __init__.py
  __main__.py      # python -m pc_client : connects, runs listener + action loop
  listener.py      # microphone + Silero VAD -> WAV sentences
  screen_reader.py # UI Automation tree of the focused window -> screen JSON
  actions.py       # open_app, tap, type_text, paste, press_enter, scroll, back, home, wait,
                   # hotkey, open_url
  safety.py        # PC-only blocks (terminals, registry, credential folders, banking sites)
  config.py        # server URL, token loading, mic device, thresholds
  README.md        # how to run, plain English, "Prepared by: Himanshu Yadav"
tests/
  test_pc_client.py   # unit tests with fakes (no real mic, no real UI needed)
start_pc_jarvis.bat   # starts pc_client with the server's venv
```

Use the server's virtual env for the PC client too (one Python environment).

---

## 4. What to build in pc_client

### 4.1 Listener (`listener.py`), copy the phone's behaviour

- Library: `sounddevice` (PortAudio) for the microphone, 16 kHz mono, int16.
- Speech detection: Silero VAD with `onnxruntime` (already installed, version 1.20.1, do not
  upgrade it: newer builds crash on this Windows 10 PC). Model: `server/models/silero_vad.onnx`.
  Frames of 512 samples (32 ms). Start speech at probability >= 0.5, stay in speech while
  >= 0.35, end the sentence after about 700 ms of silence, keep about 300 ms of audio before the
  start. Ignore sentences shorter than 0.4 s and cut sentences longer than 15 s.
  Look at `android/.../VoiceListener.kt` for the exact phone behaviour and match it.
  The Silero ONNX model needs its recurrent state passed between calls (inputs `input`, `state`,
  `sr`; outputs `output`, `stateN`). Read the model's input names at load time and adapt.
- On speech start send `{"type":"vad","speaking":true}`. On sentence end send the `audio`
  message with a proper WAV header (use Python's `wave` module into a `BytesIO`).
- `during_speech` is always `false` from the PC client: the server already knows when the PC
  speakers are playing and marks echo itself (`pc_speaking_at` in `main.py`).
- Allow choosing the microphone by name or index in `pc_client/config.py`.
- Recommend headphones in the README: with open speakers the mic hears Jarvis. The server
  already ignores its own echo, but headphones are best.

### 4.2 Screen reader (`screen_reader.py`)

- Library: `uiautomation` (pip package `uiautomation`, Windows UI Automation via COM).
  `pywinauto` with the `uia` backend is an acceptable alternative; pick one and stay with it.
- Read only the **foreground window** (`GetForegroundControl()` / its top-level window).
  `app` = the process name without `.exe` (e.g. `chrome`, `notepad`, `WhatsApp`), `title` =
  window title.
- Walk the tree depth-first with a time limit of about 1.5 s and a limit of 150 elements.
  Skip offscreen (`IsOffscreen`) and zero-size elements.
- Map each element:
  - `text`: `Name`; for edits and documents also the value from `ValuePattern`/`TextPattern`
    (trim to 400 characters).
  - `click`: control types Button, MenuItem, ListItem, TabItem, Hyperlink, TreeItem,
    CheckBox, RadioButton, SplitButton, or anything with Invoke/Toggle/SelectionItem patterns.
  - `edit`: control type Edit or ComboBox with ValuePattern that is not read-only.
  - `pwd`: `IsPassword`.
  - `checked`: TogglePattern state. `selected`: SelectionItemPattern.IsSelected.
  - `res`: `AutomationId` only when there is no Name.
  - `b`: `BoundingRectangle`.
- Keep a map `id -> element` (and its bounds) for the actions of the next step, like the phone's
  `nodeMap`. Ids must change only when the screen is read again.
- Chrome and Edge expose web page content through UI Automation; make sure page links, buttons
  and text inside the browser show up. If a window gives almost nothing (fewer than 3
  elements, e.g. a game), return what there is plus a hint element
  `{"id": 0, "text": "(this window shows little to automation; try keyboard shortcuts)"}`.

### 4.3 Actions (`actions.py`)

Each action returns a short result string starting with `OK` or `ERROR:` (the brain reads it),
then the client waits for the screen to settle (open_app 2.0 s, type_text 0.4 s, others 0.8 s)
and sends the new screen.

| Action (name and input) | How on Windows |
|---|---|
| `open_app {"app_name"}` | Find the app in the Start menu list: PowerShell `Get-StartApps` gives Name and AppID (cache it for 10 minutes). Match like the phone does (exact, then starts-with, then contains, case-insensitive). Launch with `explorer.exe shell:AppsFolder\<AppID>`. Wait for its window and bring it to the front. If not found: `ERROR: no app named X. Similar: ...`. |
| `tap {"element_id"}` | Use InvokePattern, else TogglePattern, else SelectionItemPattern.Select, else a real mouse click at the centre of the bounds. |
| `type_text {"element_id","text"}` | Focus the element. If it has a writable ValuePattern, set the value. Otherwise paste through the clipboard (save the old clipboard, put the text, press Ctrl+V, restore). The clipboard way is required for Hindi/Unicode. Never into a `pwd` element. |
| `paste {"element_id"}` | Focus the element and press Ctrl+V. Return `OK pasted: <first 120 chars of the new value>` or an error if nothing changed. |
| `press_enter {}` | Press Enter in the focused element. |
| `scroll {"direction":"up/down/left/right"}` | ScrollPattern on the nearest scrollable element of the focused window; else mouse-wheel over the window centre. |
| `back {}` | Alt+Left (browser and Explorer back). |
| `home {}` | Win+D (show the desktop). |
| `wait {"seconds"}` | Sleep 1 to 5 s. |
| `hotkey {"keys"}` (NEW) | Press a shortcut, e.g. `"ctrl+l"`, `"ctrl+t"`, `"alt+tab"`, `"win+s"`, `"volume_up"`, `"volume_down"`, `"volume_mute"`, `"play_pause"`. Allowed list only (see 4.4). |
| `open_url {"url"}` (NEW) | Open an https URL in the default browser (`os.startfile`). Only `https://`. |
| `observe {}` | Do nothing, send the screen. |

For keyboard and mouse input use the same library as the screen reader (`uiautomation` has
`SendKeys`, `Click`, `WheelDown`), or `pyautogui` if needed.

### 4.4 PC safety (`safety.py`, plus the existing server guard)

The server guard (`guard.py`) still runs first for every action (asks before Send, Delete, Pay,
Post, Call, Share; blocks password fields and banking apps). Add these PC-only checks in the
client, returning `BLOCKED: <reason>` without doing anything:

- Never open or type into: Command Prompt, PowerShell, Windows Terminal, Registry Editor,
  Task Scheduler, Services, Group Policy, Disk Management, any `*.ps1`/`*.bat`/`*.cmd` file.
- Never open, browse to or type the paths `D:\Data`, `C:\Users\Admin\.aws`,
  `C:\Users\Admin\.ssh`, `D:\Saathi\server\.env`.
- `open_url`: block banking, payment, crypto and trading sites (reuse the words in
  `guard.BLOCKED_APP_WORDS`, e.g. bank, upi, paytm, phonepe, crypto, binance, zerodha, groww).
- `hotkey`: only an allowed list (browser and media keys, alt+tab, win+d, win+s, ctrl+c/v/a/f/l/t/w,
  ctrl+shift+t, f5, escape, volume and media keys). Block win+r, win+x, ctrl+shift+esc,
  alt+f4 on Explorer, and anything with delete.
- In File Explorer, tapping or pressing Delete/Shift+Delete must go through the server's
  confirm question (label "Delete" is already a risky word in `guard.py`).

### 4.5 Main loop (`__main__.py`)

- Connect with `websockets` (already in requirements), send `hello` with `"device":"windows"`.
- Run the listener in a background thread; put finished sentences on an asyncio queue and send
  them.
- Receive messages; for `action`, run it in a worker thread (UI Automation calls block) and
  send the `observation`.
- Reconnect every 3 s if the server is not running, like the phone (`ServerLink.kt`).
- Print a clear console line for each event: heard, Jarvis said, action, result, question.
- Ctrl+C stops cleanly (close the mic stream).

### 4.6 Settings (`pc_client/config.py`)

- Server URL default `ws://127.0.0.1:8765/ws`.
- Token: read `SAATHI_TOKEN` from `D:\Saathi\server\.env` with `python-dotenv` at start-up,
  in memory only. Never print it. (Reading the token is the one allowed use of `.env`; do not read
  or print any other value from it.)
- Mic device, VAD thresholds, max elements, settle times, all with sensible defaults and
  overridable by environment variables `PC_MIC`, `PC_VAD_START`, etc.

---

## 5. Server changes (small, keep the phone working)

1. **Device type.** In `main.py`, on `hello`, read `msg.get("device")` (default `"android"`) and
   keep it on the `Session`. Pass it to `Agent.run`, and from there to
   `system_prompt(persona, name, device)`.
2. **Prompt for Windows.** In `brain.py`, `system_prompt()` gets a `device` argument. For
   `"windows"`:
   - Replace "operate their Android phone" with "operate their Windows PC".
   - Add a short `WINDOWS_RULES` block: apps open with `open_app` (Start menu names such as
     "Google Chrome", "File Explorer", "Notepad", "WhatsApp", "Spotify", "Settings"); in a browser,
     to go to a site use `open_url` or `hotkey ctrl+l` + `type_text` + `press_enter`; YouTube songs:
     `open_url https://www.youtube.com/results?search_query=<song>` then tap the first real video;
     volume and media keys through `hotkey`; never open terminals or system tools; Snapchat and
     Instagram are phone apps (on the PC use their websites only if the user asks).
   - Leave the Android rules out for Windows (or keep only the general ones) so the prompt stays
     short.
3. **Tools.** Add `hotkey` and `open_url` to `TOOLS` (with clear descriptions) and to
   `PHONE_TOOLS` in `agent.py`. The phone never receives them unless the brain sends them; for the
   phone, add a one-line rule "hotkey and open_url are PC-only" in the Android prompt, and make the
   phone reply `ERROR: unknown action` (it already does).
4. **Guard.** `guard.py`: treat `open_url` like `open_app` for banking/payment words.
5. **HUD.** `/ui` already shows events of every connected device. Add the device name to the
   `phone` event (`{"type":"phone","connected":true,"device":"windows"}`) and show "PC" or
   "Phone" in the top bar.
6. Two devices at the same time (phone and PC) must both work. Each WebSocket already gets its own
   `Session`. The UI command box should send to the most recently connected device; that is the
   current behaviour.

Do not change the phone protocol, the echo logic, the wake word logic or the model order.

---

## 6. Milestones (do them in this order, commit after each)

| # | Milestone | Done when |
|---|---|---|
| M0 | Branch `pc-jarvis`, baseline commit, build log started | `git log` shows the baseline commit on `pc-jarvis` |
| M1 | `screen_reader.py` | Running `python -m pc_client.screen_reader` prints the JSON of the focused window (try Notepad and Chrome); unit tests pass |
| M2 | `actions.py` + `safety.py` | Unit tests pass; a manual script can open Notepad, type "hello Jarvis" into it, and read it back |
| M3 | `listener.py` | `python -m pc_client.listener --test` prints "speech start / sentence 2.1 s" when you talk, and nothing on silence |
| M4 | `__main__.py` connects to the server, answers actions with the fake listener | Test with a typed command from the HUD (`/ui` command box): "Notepad kholo" opens Notepad |
| M5 | Server changes from section 5 | All 58 old tests pass plus new ones; Windows prompt used when `device` is `windows` |
| M6 | End to end by voice (short manual test, section 10) | The checks in section 10 pass |
| M7 | README, `start_pc_jarvis.bat`, build log complete | A new person can run it from the README |

---

## 7. Coding rules

- Python 3.13, type hints, small functions, docstrings in plain English, same style as the
  existing server code.
- No new heavy dependencies. Allowed: `uiautomation` (or `pywinauto`), `sounddevice`,
  `pyperclip` if needed, `pyautogui` if needed. Pin minimum versions in `requirements.txt`.
  Do not change the `onnxruntime==1.20.1` pin.
- Everything must work with no GPU and no internet except the existing Groq and Sarvam calls.
- Log with the `logging` module (logger names `pc_client.*`), never print secrets.
- Handle errors: an action that fails returns `ERROR: ...` and the loop continues; a lost
  connection reconnects; a missing microphone prints one clear message.

---

## 8. Known pitfalls

- **Echo:** the PC mic hears the PC speakers. The server already ignores Jarvis's own voice
  (time-based marking plus a Hindi/Roman echo check in `main.py`). Do not remove that. Headphones
  avoid the problem fully.
- **Silero ONNX state:** forgetting to carry the `state` tensor between frames makes the VAD
  useless. Reset it at the start of each listening session.
- **UI Automation speed:** some windows (Chrome with long pages) have huge trees. Respect the time
  and element limits; prefer the focused element's surroundings.
- **Unicode typing:** `SendKeys` with Hindi text fails; use the clipboard paste path.
- **DPI scaling:** bounds are in physical pixels; mouse clicks must use the same coordinates (set
  the process DPI awareness at start-up).
- **Elevated windows:** UI Automation cannot control windows running as administrator from a
  normal process. Return `ERROR: this window runs as administrator` instead of hanging.
- **Groq free limits:** 8K tokens per minute per model. The model order already falls back fast;
  keep prompts short (the Windows prompt must not be longer than the Android one).

---

## 9. Tests

Run all tests with:

```
cd D:\Saathi\server
.venv\Scripts\python.exe -m pytest -q
cd D:\Saathi
server\.venv\Scripts\python.exe -m pytest -q tests\test_pc_client.py
```

Required new tests (with fakes, no real microphone or windows needed):

1. Screen JSON mapping: a fake UI Automation element tree becomes the exact screen format of
   section 2.2 (ids, `click`, `edit`, `pwd`, `checked`, `selected`, limits).
2. `open_app` matching against a fake `Get-StartApps` list (exact, starts-with, contains, not
   found with suggestions).
3. Safety: terminals, credential folders, banking URLs and blocked hotkeys return `BLOCKED`.
4. Protocol: the client answers an `action` with an `observation` carrying the same `action_id`;
   it sends `hello` with `device: windows`.
5. Listener: a recorded WAV of speech plus silence (generate a test tone or use a short sample
   file in `tests/data/`) produces exactly one sentence with a valid WAV header.
6. Server: with `device: windows` the system prompt contains the Windows rules and not the
   Snapchat/Android-only rules; with no device it is unchanged (phone).

All 58 existing server tests must still pass.

---

## 10. Manual end-to-end check (short, with the user present)

Start the server, then `start_pc_jarvis.bat`, open `http://localhost:8765/ui`.
Say each line and confirm the result:

| Say | Expected |
|---|---|
| "Jarvis, hello" | Greeting in Jarvis style on the PC speakers ("Good evening सर ...") |
| "Notepad kholo" (still awake, no wake word needed) | Notepad opens |
| "isme likho aaj ki meeting 5 baje hai" | The text appears in Notepad (digits: "5") |
| "Chrome kholo aur YouTube pe Kesariya chalao" | Chrome opens the YouTube search and plays the first real video |
| "volume kam karo" | System volume goes down |
| "back jao" | Browser goes back |
| "PowerShell kholo" | Refused politely (blocked) |
| "ruko" while Jarvis talks | Jarvis stops |
| "so jao" | Jarvis stops listening until "Jarvis" is said again |

Write the results in `docs/PC_JARVIS_BUILD_LOG.md`.

---

## 11. Definition of done

- Milestones M0 to M7 committed on branch `pc-jarvis` (not pushed).
- All old and new tests pass.
- The phone still works (no change in its protocol or behaviour).
- `pc_client/README.md` and `docs/PC_JARVIS_BUILD_LOG.md` written in plain English.
- No secrets in any file or commit.
