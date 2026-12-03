# PC Jarvis Build Log

Running log for building the Windows PC version of Jarvis in `D:\Saathi` on branch `pc-jarvis`.

| Date | Milestone / Step | Result | Problems / Notes |
|---|---|---|---|
| 2026-12-03 | M0: Branch & baseline | Created `pc-jarvis` branch from `main`, ran existing 58 server tests (all passed), committed `"Baseline before PC Jarvis"`. | None |
| 2026-12-03 | M1: `pc_client/screen_reader.py` | Installed `uiautomation>=2.0.29` in `server/.venv` and added to `server/requirements.txt`. Built `pc_client/config.py` and `pc_client/screen_reader.py` with DPI awareness, elevated-window check, depth-first bounded UIA tree walk, and `node_map`. 3 unit tests pass; CLI `python -m pc_client.screen_reader` prints valid JSON. | Note: in non-interactive shell sessions `GetForegroundControl()` is None (returns sparse-window hint cleanly); real window reading runs in interactive desktop session. |
| 2026-12-03 | M2: `pc_client/actions.py` + `safety.py` | Built `pc_client/safety.py` (blocks terminals, system admin tools, restricted paths, non-https/banking URLs, disallowed hotkeys) and `pc_client/actions.py` (`open_app` via cached `Get-StartApps`, `tap`, `type_text` with clipboard fallback, `paste`, `press_enter`, `scroll`, `back`, `home`, `wait`, `hotkey`, `open_url`, `observe`). All 6 tests in `tests/test_pc_client.py` pass. | Tested with fakes only (per user instruction not to run live apps/server). |
