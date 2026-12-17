# Как передать бота другу

Перед тем как отдавать архив, убедитесь что в нём **нет ваших приватных данных**.

## Что НУЖНО включить

```
iopn_bot/
  app.py
  run.bat
  run.ps1
  run.sh
  requirements.txt
  README.md
  .env.example
  .gitignore
  wallets.txt          # пустой шаблон с комментариями
  proxies.txt          # пустой шаблон с комментариями
  answers.txt          # можно оставить — это публичные ответы квизов
  core/
  services/
  modules/
  runner/
  gui/
  assets/
```

## Что НЕЛЬЗЯ включать

```
data/                  # SQLite БД (содержит зашифрованные приватники)
logs/                  # логи с адресами кошельков
hars/                  # ваши HAR-файлы (там ваш IP, ваш JWT, ваша история)
_analysis/             # отладочные скрипты, другу не нужны
.venv/                 # виртуальное окружение (создаётся автоматически)
wallets.local.txt      # ваши реальные приватники
proxies.local.txt      # ваши реальные прокси
.env                   # ваши API-ключи
```

## Простой способ на Windows (PowerShell)

Запустите из папки `iopn_bot`:

```powershell
# создаёт iopn_bot_share.zip в родительской папке без приватных файлов
$exclude = @(
    "data", "logs", "hars", "_analysis", ".venv",
    "wallets.local.txt", "proxies.local.txt", ".env",
    "*.pyc", "__pycache__"
)
$items = Get-ChildItem -Force | Where-Object {
    $n = $_.Name
    -not ($exclude | Where-Object { $n -like $_ })
}
Compress-Archive -Path $items -DestinationPath "..\iopn_bot_share.zip" -Force
```

Готовый `iopn_bot_share.zip` можно спокойно отдавать — в нём пустые
`wallets.txt` / `proxies.txt`, нет БД, нет логов, нет HAR-файлов.

## Что друг делает у себя

1. Распаковывает `iopn_bot_share.zip`.
2. Ставит **Python 3.10+** с галочкой «Add to PATH».
3. Дважды кликает `run.bat` (Windows) или запускает `./run.sh` (macOS/Linux).
4. При первом запуске — придумывает и запоминает свой мастер-пароль.
5. В `wallets.txt` кладёт свои приватники, в `proxies.txt` — свои прокси.
   Перезапускает приложение — они импортируются автоматически.
6. В **Settings** указывает свой API-ключ 2captcha / anti-captcha.
7. Во вкладке **Runner** выбирает кошельки и задачи, жмёт **Start**.
