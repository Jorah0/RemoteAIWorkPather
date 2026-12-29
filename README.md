# Pather

A small receiver for local AI requests on Windows. It takes the requests of the apps on this computer, and of your other
computers when you allow it, and has this computer's [Ollama](https://ollama.com) answer them.

It only receives. **Which computer gets a request is chosen by the app that asks**; Pather tells it which ones are ready.

- **Your computer comes first.** "I'm using this computer" stops the answers being made, closes what Pather opened, and tells
  other computers it is in use. AI is let in again after 30 minutes without load (you set the number). The wait exists only after
  you pressed the button.
- **Busy means a game or a render, not AI.** While something else uses the graphics card or the processor, other computers are
  told "busy". Work of AI programs (Ollama, LM Studio, ChatGPT and others, a list you can change) does not count as busy: the computer still
  takes requests, but an idle one is chosen first.
- **It closes only what it opened.** A model that was already open stays open.
- **A readout of every linked computer** on Pather's page: free, busy or in use, its AI work, graphics card, processor and memory, the answers
  being made, the open models and the ones it can run. A computer shows it only while it lends.
- **Quiet when unused.** No request and the page closed: no polling, no timer, no load check.
- **Tuning.** Make a new model from one you have, with other settings and instructions. It never overwrites a model it did not make.

## Install

Run `Pather-Setup.exe`. It installs for your Windows user only (no administrator), starts at sign-in and opens its page:
<http://127.0.0.1:11434/pather/>. Remove it in Windows Settings, Apps.

Pather takes Ollama's usual port, 11434, so that apps need no change, and runs Ollama itself on 11435. If Ollama's own tray app is running,
quit it and switch off its start at sign-in. While another program holds 11434, Pather leaves the apps alone and only lends (its page is then on 11437).

Updates: the page has a button that looks at this repository's releases. An update is installed only when it carries the
signature of Pather's own certificate (`pather.cer`), and only when you press the button.

## Other computers

1. Install Denwright and Pather on both, and link the two in Denwright.
2. On the computer that answers: tick "Apps on linked computers too" on Pather's page, and share with the other one in Denwright.
3. Have the same model on both. In the app, choose `auto`, or that computer.

Requests travel through Denwright's encrypted link between computers that know each other's certificate. Pather itself opens no port to the network.

## For apps

Ask `http://127.0.0.1:11434` as you ask Ollama (its own paths or `/v1/...`). An optional header `X-Pather-App: <name>` is shown in the list of recent requests.

To choose a computer, copy one file into the app: [pather_route.py](for-apps/pather_route.py) or [pather-route.ts](for-apps/pather-route.ts) (no
dependencies), and keep an address in the app's settings:

```python
base = route(address, model)   # just before each request; then ask base + "/api/chat" as always
```

| address | goes to |
|---|---|
| `http://...` | that address, unchanged |
| `auto` | the best computer that is ready and has the model: free before busy with AI, then one with the model open, the fewest answers, the largest card |
| `pc:<name>` | that linked computer while it is ready and has the model, else this one |

**Expect it to be taken back.** When its user presses the button, a request ends with 503 or a cut connection: call `failed(base)`, so that it is
left alone for a minute, and ask this computer (`HERE`) once instead.

**Through ZeroClaw or Slipway instead.** An app can also leave the choice to one of these; both run on this computer and ask Ollama through Pather in the end.

| | address | what it does |
|---|---|---|
| ZeroClaw Labs | `http://127.0.0.1:11439`, or with `/v1` for the OpenAI form | picks the model itself (`zeroclaw-auto`, `zeroclaw-coding`, ...). Text only, start it in ZeroClaw Labs under Connections. While it runs it answers every program on this computer by itself, one request at a time |
| Slipway | `http://127.0.0.1:11440/v1`, with the key from its AI page | follows your names and rules: any provider, ZeroClaw, or the best PC through Pather. Switch it on under AI |

Set that address as it is; `route()` leaves it unchanged.

**All tools at once.** Denwright tells the tools it starts where Ollama is. On its Wiring page, set the port of Ollama to 11439 (ZeroClaw) or 11440 (Slipway),
and to 11434 to come back to Pather. It holds from a tool's next start. What that can't do:

- Tools that need pictures, or a model of their own, can't use ZeroClaw.
- Without a key, Slipway takes only Ollama's own language. For Scripty and Algorhythm, untick the wire and enter address and key in the tool. Hearsay can't send a key: use ZeroClaw or Pather.
- A page in a browser that asks the AI by itself is refused by both.

`GET /pather/status`, on this computer and through a link:

```json
{"ready": true, "load": "free", "active": 0, "models": ["good:12b"], "vision": ["good:12b"], "open": [], "memory": 24}
```

`GET /pather/readout` through a link gives the whole readout. `load` is `free`, `ai` (busy with AI only), `busy` (with something else) or `used` (its user wants it); `ready` is true for the first two.
`vision` lists the models that see pictures; `memory` is the graphics card's, in GB. Linked computers are in `%LOCALAPPDATA%\Denwright\ollama-links.json`: `[{"fp", "name", "port"}]`, each a port on 127.0.0.1.

## Security

- All ports listen on this computer only. Web pages from elsewhere are refused, and so is a wrong `Host` (DNS rebinding).
- Lending is off until you turn it on. Another computer may only ask for answers from models installed here: no pulling, deleting or making of models, no
  cloud models or web searches on your account, limits on size, context and number.
- A computer that you lend to can also read how this one is doing (load, memory, card, model names). It never learns which apps or programs run here.
- No prompt or answer is stored or logged. The page shows the time, app, model and duration of recent requests, in memory only.
- What it does not do: a program running as you on this computer can use the AI, and stop it, as it can with Ollama itself.

## Work on it

Python 3, standard library only; the exe is made with PyInstaller.

```
python test_pather.py     # all checks, no Ollama needed
python build.py           # dist/Pather-Setup.exe, signed with this computer's Pather certificate
```

To try it beside the real one, on another port and with settings of its own: `PATHER_PORT=18434 PATHER_HOME=<a folder> python app.py`.
