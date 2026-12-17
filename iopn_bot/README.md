# IOPN Testnet Bot

Десктоп-GUI (PyQt6) для мультиаккаунтинга в тестнете **IOPn** (OPN Chain, chainId **984**,
RPC `https://testnet-rpc.iopn.tech`). Это не TON и не The Open Network — совсем другой проект.

> **Важно.** Инструмент предназначен только для собственных аккаунтов и согласно правилам
> тестнета IOPn. Приватные ключи и пароли прокси хранятся локально, зашифрованные
> AES-256-GCM мастер-паролем. Мастер-пароль нигде не сохраняется — вводится при каждом запуске.

---

## 1. Что умеет

- 1–1000 EVM-кошельков, жёсткая привязка 1 кошелёк = 1 прокси.
- Прокси HTTP / HTTPS / SOCKS5 с авторизацией, автоматическая пометка «dead».
- Импорт `wallets.txt` / `proxies.txt` при запуске (идемпотентно).
- Импорт HAR-файлов с `learn.iopn.tech` / `faucet.iopn.tech` → банк ответов на квизы.
- Модули:
  - **faucet** — `faucet.iopn.tech`, капча через 2captcha / anti-captcha, 2 OPN.
  - **auth** — SIWE-логин на `learn.iopn.tech`, JWT кэшируется.
  - **quiz:week1-lessonN** — `POST /lessons/.../start → GET /quiz → POST /submit
    → on-chain `claimQuizReward()` → `POST /confirm-claim`.
- Human-like паузы между модулями, рандомизация порядка задач, «выходные» у части кошельков.
- Telegram-уведомления.
- Живой лог, прогресс-бар, таблица задач.

---

## 2. Требования

- **Windows 10/11**, macOS 12+ или Linux (Ubuntu 22.04+).
- **Python 3.10 или новее** (проверено на 3.10, 3.11, 3.12).
  - Windows: [python.org/downloads/windows](https://www.python.org/downloads/windows/)
    (при установке обязательно поставьте галочку **«Add Python to PATH»**).
  - macOS: `brew install python@3.12`.
- Интернет + прокси (опционально, но строго рекомендуется — по одному на аккаунт).
- Ключ **2captcha** или **anti-captcha** — для разгадывания капчи фаусета.
  Цена одной разгадки ~ $0.001–$0.003.

---

## 3. Установка и запуск (проще всего)

### Windows

1. Скачайте / разархивируйте папку `iopn_bot`.
2. Откройте её и **дважды кликните по `run.bat`**.
   Скрипт сам создаст виртуальное окружение `.venv`, поставит зависимости и запустит GUI.
3. При первом запуске будет предложено создать мастер-пароль (≥ 8 символов).
   Запишите его — без него нельзя будет ни расшифровать ключи в БД, ни перезапустить бот.

Альтернатива для PowerShell:

```powershell
cd iopn_bot
.\run.ps1
```

Если PowerShell ругается на политику выполнения:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### macOS / Linux

```bash
cd iopn_bot
chmod +x run.sh
./run.sh
```

### Ручная установка (любая ОС)

```bash
cd iopn_bot
python3 -m venv .venv
# Windows:
.\.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
python app.py
```

---

## 4. Первый запуск: что куда класть

### 4.1. `wallets.txt`

Список приватных ключей ИЛИ мнемоник, по одной строке на кошелёк. Пример:

```text
0xYOUR_PRIVATE_KEY_HERE
YOUR_12_WORD_RECOVERY_PHRASE
```

Строки, начинающиеся с `#`, и пустые — игнорируются. При старте приложения всё
автоматически импортируется в БД (дубликаты не добавляются).

### 4.2. `proxies.txt`

Список прокси, по одной строке на прокси. Поддерживаемые форматы:

```text
http://user:pass@host:port
socks5://host:port
host:port:user:pass
host:port
user:pass@host:port
```

**Правило**: на каждый кошелёк должен быть свой прокси. Один IP на несколько кошельков
→ IP-rate-limit фаусета (`429 "already claimed recently"`). Бот привязывает 1:1 в том
порядке, в котором строки идут в файле.

### 4.3. API-ключ капчи

Запустите бот → вкладка **Settings** → «Captcha provider» = `2captcha` или `anticaptcha`,
вставьте API-ключ → **Save**.

### 4.4. HAR-файлы (один раз)

Положите файлы `learn.iopn.tech.har` и `faucet.iopn.tech.har` (экспорт из DevTools Network)
в папку `iopn_bot/hars/`. Они автоматически подхватятся и наполнят банк ответов. Без HAR
квизы тоже работают, но часть ответов придётся вводить вручную через `answers.txt`.

### 4.5. `answers.txt` (опционально)

Ручной банк ответов. Формат очень свободный — заголовки вроде «IOPn: Answer 6 Lessons»
распознаются и привязывают следующие 10 пар Q/A к `week1-lesson6`.

Пример:

```text
IOPn: Answer 6 Lessons
What is the core principle behind IOPn's approach to digital identity?
Users carry a sovereign digital identity across apps and services.

What is the primary focus of ATLAS data centers?
Building sovereign AI environments for governments.
...
```

---

## 5. Запуск задач

1. Вкладка **Runner**.
2. Выберите аккаунты (или «All»).
3. Выберите задачи: `faucet`, `auth`, `quiz:week1-lesson1`, … `quiz:week1-lesson10`.
4. Настройте **Concurrency** (параллельные воркеры), **Delay between accounts** и
   **Pause between modules [x — y]** (пауза между задачами одного кошелька).
5. **Start**.

Рекомендуемый первый прогон для нового кошелька:

- только `faucet` → подождите пока придут 2 OPN на адрес;
- затем все `quiz:...` → каждый квиз сдаёт 100%, минтит награду on-chain и вызывает
  `confirm-claim`.

---

## 6. Структура проекта

```
iopn_bot/
  app.py                — точка входа
  run.bat / run.ps1     — запуск на Windows
  run.sh                — запуск на macOS/Linux
  requirements.txt
  wallets.txt           — ваши приватники / мнемоники (шаблон в репозитории пустой)
  proxies.txt           — ваши прокси (шаблон в репозитории пустой)
  answers.txt           — ручной банк ответов на квизы
  hars/                 — сюда кладутся HAR-файлы
  data/                 — SQLite БД (создаётся автоматически)
  logs/                 — лог-файлы и unanswered_questions.txt
  core/                 — config, db, модели, логгер
  services/             — шифрование, HAR-парсер, прокси-менеджер, captcha, telegram, on-chain
  modules/              — бизнес-логика задач (faucet, auth, learn_quiz, base)
  runner/               — асинхронный scheduler
  gui/                  — PyQt6 окна, вкладки, диалоги
```

---

## 7. Безопасность

- Мастер-пароль **не сохраняется** на диск, вводится только в рантайме.
- Приватные ключи и пароли прокси хранятся в БД только зашифрованными (AES-256-GCM,
  PBKDF2 с 480 000 итераций).
- Файлы `wallets.txt` / `proxies.txt` с реальными данными **не должны попадать в Git**
  — в репозитории лежат пустые шаблоны, а ваш рабочий вариант называйте
  `wallets.local.txt` / `proxies.local.txt` (они в `.gitignore`) или держите только
  локально.
- `.gitignore` уже исключает `data/`, `logs/`, `hars/*.har`, `.env`, `.venv/`.

---

## 8. Частые проблемы

| Симптом | Причина | Решение |
|---|---|---|
| `Python not found in PATH` | Python не установлен или без PATH | Переустановите с галочкой «Add Python to PATH» |
| `417 Expectation Failed` у прокси | Бот уже отправляет `Expect:""`, это кривой прокси | Замените прокси |
| `429 "already claimed recently"` у всех кошельков сразу | Один прокси на несколько кошельков | Дайте каждому кошельку свой прокси с уникальным IP |
| `ERROR_IMAGE_TYPE_NOT_SUPPORTED` на 2captcha | Не установлен `resvg-py` | `pip install resvg-py` (должно стоять из `requirements.txt`) |
| `failed to check sender balance` при on-chain claim | У кошелька 0 OPN | Сначала прогоните `faucet`, дождитесь 2 OPN |
| `403 Invalid session` на квизе | Устаревшая версия кода | Обновите код, проверьте что `x-frontend-token` отправляется с GET /quiz |
| Бот говорит «cooldown», а фаусет не взят | Устаревшая запись в БД от прошлого кошелька | Удалить `data/iopn.db` и импортировать кошелёк заново |

---

## 9. Disclaimer

Автор не несёт ответственности за потерю средств, бан аккаунтов или нарушение правил
IOPn. Тестнет есть тестнет — токены не имеют цены, но флуд приведёт к бану.
