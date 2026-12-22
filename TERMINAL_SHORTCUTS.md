# Terminal shortcuts for the Chemical Catalog app

## Linux (bash) — already added to `~/.bashrc`

Reload with `source ~/.bashrc`, then:

| Command | What it does |
|---|---|
| `catalog` | cd into the project folder |
| `catalog-run` | cd into the project and run the app (`.venv/bin/python main.py`) |

## Windows (PowerShell)

1. Open PowerShell and run `notepad $PROFILE` (create the profile if asked).
2. Paste this, replacing `C:\path\to` with your actual folder path:

```powershell
function catalog {
    Set-Location "C:\path\to\Chemical-Catalog"
}
function catalog-run {
    Set-Location "C:\path\to\Chemical-Catalog"
    .\.venv\Scripts\python.exe main.py
}
```

3. Save, close, and reopen PowerShell (or run `. $PROFILE`).

Now `catalog` jumps to the folder and `catalog-run` starts the app on Windows too.
