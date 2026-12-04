# Jarvis for Windows PC (`pc_client`)

Prepared by: Himanshu Yadav

`pc_client` lets Jarvis control your Windows 10/11 PC in the same way it controls an Android phone. It listens on the PC microphone using Silero VAD, sends finished sentences to the existing Saathi server over WebSocket (`/ws`), reads the active window with Windows UI Automation, and runs safe desktop actions (opening Start Menu apps, clicking, typing, scrolling, media/browser hotkeys, and opening `https://` URLs).

## Requirements

- Windows 10 or 11
- The existing Saathi server Python 3.13 virtual environment at `D:\Saathi\server\.venv`
- `D:\Saathi\server\.env` configured with your `GROQ_API_KEY`, `SARVAM_API_KEY`, and `SAATHI_TOKEN` (never share or commit `.env`)
- **Headphones recommended:** when using open speakers, the PC microphone can hear Jarvis's own voice. The server already includes echo protection, but headphones give the cleanest hands-free experience.

If setting up on a fresh machine, install dependencies into `server\.venv`:

```bat
cd D:\Saathi\server
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Note: `onnxruntime` must stay pinned at `1.20.1` on Windows 10.

## How to run

1. Start the Saathi server (double-click `start_server.bat`, or run from `D:\Saathi\server`):
   ```bat
   .venv\Scripts\python.exe run_server.py
   ```
2. Start the PC client (double-click `start_pc_jarvis.bat`, or run from `D:\Saathi`):
   ```bat
   server\.venv\Scripts\python.exe -m pc_client
   ```
   To run without a microphone (sending commands from the HUD web UI instead):
   ```bat
   server\.venv\Scripts\python.exe -m pc_client --no-mic
   ```
3. On connect, `pc_client` automatically opens the robotic HUD at `http://localhost:8765/ui` in your browser (pass `--no-ui` or set `PC_OPEN_UI=false` to disable). The top bar shows **PC online**.

## Helpful checks

- **Test the screen reader** (prints the JSON of the currently focused window):
  ```bat
  server\.venv\Scripts\python.exe -m pc_client.screen_reader
  ```
- **Test the microphone and Silero VAD** (prints `speech start` and `sentence X.X s` when you speak):
  ```bat
  server\.venv\Scripts\python.exe -m pc_client.listener --test
  ```
  Or test offline with the bundled sample WAV:
  ```bat
  server\.venv\Scripts\python.exe -m pc_client.listener --wav tests\data\sample_speech.wav
  ```

## Settings (environment variables)

`pc_client` reads `SAATHI_TOKEN` automatically from `server\.env` in memory at start-up. You can override defaults with environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `PC_SERVER_URL` | `ws://127.0.0.1:8765/ws` | Server WebSocket URL |
| `PC_MIC` | system default | Microphone index or partial device name |
| `PC_VAD_START` | `0.5` | Silero probability to start speech |
| `PC_VAD_STAY` | `0.35` | Silero probability to stay in speech |
| `PC_VAD_SILENCE_MS` | `700` | Silence duration (ms) to end a sentence |
| `PC_MAX_ELEMENTS` | `150` | Max UI elements sent per screen |
| `PC_SCAN_TIMEOUT` | `1.5` | Max seconds spent walking a window's UI tree |
| `PC_OPEN_UI` | `true` | Auto-open the robotic HUD (`/ui`) when connecting |

## Safety protections

Both the server guard (`server/saathi/guard.py`) and PC safety checks (`pc_client/safety.py`) protect the machine:

- Terminals and admin tools are blocked (`Command Prompt`, `PowerShell`, `Windows Terminal`, `Registry Editor`, `Task Scheduler`, `Services`, `Group Policy`, `Disk Management`, `.ps1`/`.bat`/`.cmd` scripts).
- Sensitive folders and files (`D:\Data`, `C:\Users\Admin\.aws`, `C:\Users\Admin\.ssh`, `D:\Saathi\server\.env`) cannot be opened or typed.
- Password fields are never read or typed into.
- Banking, payment, and trading apps/websites are blocked, and `open_url` only accepts `https://` links.
- Only safe browser, window, and media hotkeys are allowed (`win+r`, `win+x`, `ctrl+shift+esc`, `alt+f4` on Explorer, and delete shortcuts are blocked).
- Elevated (Administrator) windows are not automated from a non-elevated client (`ERROR: this window runs as administrator`).

## Running tests

```bat
cd D:\Saathi\server
.venv\Scripts\python.exe -m pytest -q

cd D:\Saathi
server\.venv\Scripts\python.exe -m pytest -q tests\test_pc_client.py
```
