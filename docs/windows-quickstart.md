# Windows Quickstart

Tested in PowerShell on Windows 10/11 with Python 3.10+.

## 1. Install Python + create a project folder

If you don't have Python yet, get it from https://python.org/downloads/ — tick **"Add Python to PATH"** during install. Or use the Microsoft Store version.

```powershell
# Open PowerShell, then:
mkdir C:\code\vault
cd C:\code\vault
python --version    # should be 3.10 or newer
```

If `python` doesn't work, try `py --version` (the Windows launcher).

## 2. Create a venv + install vault

```powershell
cd C:\code\vault
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip

# install vault (editable so edits to the source are live)
pip install -e .

# optional extras — install only what you'll use
pip install "vault[linkedin]"      # playwright for the LinkedIn poster
pip install "vault[telegram]"      # python-telegram-bot
pip install "vault[ai]"            # openai + anthropic SDKs
```

If PowerShell blocks the activate script with an execution policy error:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
# then re-run the Activate.ps1 line
```

## 3. Run the setup wizard

```powershell
vault setup
```

Walks you through: pick LLM backend → paste API key → seed voice samples → import LinkedIn cookies. Everything saves to `config.yaml` and `.env` as you go.

## 4. (Optional) Install Ollama on Windows

If you picked the `ollama` (local) backend, the wizard will point you to download the installer from https://ollama.com/download. After installing:

```powershell
# in a separate PowerShell window, leave running:
ollama serve

# then in your vault folder:
ollama pull qwen2.5:7b
```

If you picked **Gemini** or **Groq** instead, you can skip this entirely — those are online backends, no install needed. The wizard sets the API key for you.

## 5. Test it works

```powershell
vault doctor
vault draft new 1 --no-save          # preview a draft (no LLM call if ollama isn't running)
vault voice add "paste a real post you wrote..."     # seed your voice
vault voice analyze
vault draft new 1                    # full draft
vault drafts show 1
```

## 6. (Optional) Schedule the weekly scrape

Windows doesn't have cron. Use **Task Scheduler** instead.

```powershell
# Create the task (runs every Monday at 9 AM)
$action = New-ScheduledTaskAction -Execute "C:\code\vault\.venv\Scripts\vault.exe" -Argument "scrape" -WorkingDirectory "C:\code\vault"
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At 9am
Register-ScheduledTask -TaskName "vault weekly scrape" -Action $action -Trigger $trigger

# verify it's there
Get-ScheduledTask -TaskName "vault weekly scrape"
```

Logs go to `data\scrape.log` (or stdout — Task Scheduler captures it).

## 7. (Optional) Run the Telegram bot 24/7

The bot is a long-running Python process. To keep it alive when you close the terminal, run it as a **scheduled task that runs on logon** (or use NSSM for a real Windows service).

Quick & dirty — runs at logon, restarts on crash:

```powershell
# task that starts at logon and restarts on failure
$action = New-ScheduledTaskAction -Execute "C:\code\vault\.venv\Scripts\vault.exe" -Argument "telegram start" -WorkingDirectory "C:\code\vault"
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "vault telegram bot" -Action $action -Trigger $trigger -Settings $settings
```

The task picks up `TELEGRAM_BOT_TOKEN` from the user environment variables (set via System → About → Advanced system settings → Environment Variables, OR `setx TELEGRAM_BOT_TOKEN "..."` in PowerShell).

For a proper Windows service, install [NSSM](https://nssm.cc) and run:
```powershell
nssm install vault-telegram "C:\code\vault\.venv\Scripts\vault.exe" "telegram start"
nssm set vault-telegram AppDirectory "C:\code\vault"
nssm start vault-telegram
```

## 8. (Optional) LinkedIn cookie export on Windows

Same as Mac — use the **Cookie Editor** extension in Chrome/Edge → Export as JSON → save somewhere. Then:

```powershell
vault linkedin login --cookies-file C:\Users\you\Downloads\linkedin.com_cookies.json
```

Cookies are encrypted and stored in `data\linkedin_cookies.enc`. The poster uses the same Playwright-based flow as on Mac/Linux — no Windows-specific quirks.

## Common Windows gotchas

| Problem | Fix |
|---------|-----|
| `python` not found | `py` instead, or reinstall Python with "Add to PATH" |
| `vault` not found after install | check the venv is activated (the prompt should show `(.venv)`) |
| PowerShell blocks `.ps1` scripts | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Long path errors | move your vault folder to `C:\code\vault` (not Desktop or Documents) |
| Ollama "connection refused" | make sure `ollama serve` is running in a separate window |
| Playwright browser missing | `playwright install chromium` |
| Newlines in Telegram messages | bot is set up to use Markdown — replies may look weird on Telegram Desktop with certain renderers, but work fine in the mobile app |

## What's the same as Mac/Linux

- All Python code — pure cross-platform, uses `pathlib` everywhere
- SQLite database — same file format
- All 11 LLM backends — pure HTTP, OS-independent
- Active learning + voice samples — same DB schema
- LinkedIn poster — Playwright runs on Windows fine
- Telegram bot — pure Python, works anywhere

## Want to test without installing anything?

```powershell
# quick check that the smoke test passes
cd C:\code\vault
python dev_smoke.py
```

Should print 46 tests, all green.
