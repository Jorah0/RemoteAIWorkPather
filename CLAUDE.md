# Pather: project contract

Read README.md first: it is also the contract that other apps rely on ("For apps").

- **Verify:** `python test_pather.py` (all of it; a failing test first for a fix). The page: look at it on a spare port at 1100 and 390 px.
- **Pather only receives.** No code here may choose a computer or send an app's request to another one. `look()` reads linked computers' readouts for the page, nothing else. That is `for-apps/`, copied into the apps:
  a change there is copied to every app that has it (Hushfang `server/core/pather-route.ts`, Reelwright `reelwright/pather_route.py`).
- **Standard library only.** No prompt or answer in a log, a file or the page.
- **Never:** open a port to the network; turn lending on by itself; close a model it did not open; replace a model it did not make;
  take an update that Pather's certificate did not sign; put the key anywhere but the Windows store.
- Colibri's gate imports `pather.py` (`Receiver`, `serve`, `lend_too`, `adopt`): run its `test_pather_front.py` after changing those.
- Denwright writes `ollama-links.json` and brings linked computers to port 11436: its `Receiver.cs` relies on both.
- A release: raise `VERSION` in `pather.py`, `python build.py`, then publish both files of `dist` (`Pather-Setup.exe` and `Pather-Setup.exe.sig`) as a GitHub release `v<VERSION>`:
  without the second one no installed copy takes it.
