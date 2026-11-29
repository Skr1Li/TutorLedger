# Розгортання

Сервер: Debian на флешці (USB 2.0), доступ по SSH. Застосунок легкий: Python + SQLite, один процес,
пише на диск лише тоді, коли щось змінюється.

## 1. Google Cloud (один раз, ~15 хв)

1. https://console.cloud.google.com → створити проєкт «Журнал уроків».
2. **APIs & Services → Library**: увімкнути **Google Calendar API** і **Google Sheets API**.
3. **OAuth consent screen** (Google Auth Platform):
   - User type: **External** (пошти репетиторів — звичайні Gmail).
   - Назва застосунку, пошта підтримки.
   - Scopes: `openid`, `email`, `profile`, `.../auth/calendar.readonly`, `.../auth/spreadsheets`.
   - **Audience → Publish app (In production)**. Це обов'язково: у режимі *Testing* Google
     вимикає доступ через 7 днів, і автоматичне оновлення таблиць перестане працювати.
     Перевірку (verification) проходити не треба: користувачі побачать екран «Google не перевірив
     цей застосунок» → «Додатково» → «Перейти». Ліміт — 100 різних акаунтів.
4. **Credentials → Create credentials → OAuth client ID → Web application**:
   - Authorized redirect URI: `https://<ваша-адреса>/auth/callback`
   - Скопіювати Client ID і Client secret у `.env`.

## 2. Docker + Tailscale Funnel (основний спосіб)

Три контейнери (`docker-compose.yml`, проєкт `journal`; інші docker-проєкти на сервері не зачіпає):
- **tailscale** — приєднує сервер до вашої мережі Tailscale як `journal` і через Funnel віддає
  журнал в інтернет за адресою `https://journal.<tailnet>.ts.net`. Порти на сервері не відкриваються.
- **app** — журнал; слухає лише 127.0.0.1:8000 у мережі контейнера tailscale.
- **scheduler** — 15 числа і в останній день місяця після 22:00 за Києвом оновлює таблиці.

### Ключ Tailscale (один раз)
1. https://login.tailscale.com/admin/settings/keys (той самий акаунт, що на Mac) → **Generate auth key…**
2. Description: `journal`; **Reusable** — вимкнено; **Expiration** — 1 день (ключ потрібен лише для
   першого входу); **Ephemeral** — вимкнено; **Tags** — не ставити; **Pre-approved** — увімкнути, якщо є.
3. **Generate key** → скопіювати `tskey-auth-…` (показується один раз).
4. На сервері: `cp deploy/tailscale.env.example tailscale.env && nano tailscale.env` → `TS_AUTHKEY=tskey-auth-…`
5. Після першого запуску: в адмінці **Machines → journal → ⋯ → Disable key expiry**, інакше через
   180 днів сервер випаде з мережі і журнал стане недоступним.

Funnel має бути дозволений у політиці мережі (`nodeAttrs` → `funnel` для `autogroup:member`); якщо
Funnel уже працював на Mac — він дозволений.

### Код з GitHub (приватний репозиторій)
Сервер лише *читає* репозиторій через окремий deploy key (ключ лише для читання, тільки для цього репозиторію):
```bash
# на сервері, один раз:
ssh-keygen -t ed25519 -f ~/.ssh/journal_deploy -N "" -C journal-server
cat >> ~/.ssh/config <<'CFG'
Host github-journal
    HostName github.com
    User git
    IdentityFile ~/.ssh/journal_deploy
    IdentitiesOnly yes
CFG
cat ~/.ssh/journal_deploy.pub   # → GitHub: репозиторій → Settings → Deploy keys → Add (без «Allow write access»)
ssh -T git@github-journal       # «Hi <user>/<repo>! You've successfully authenticated»
git clone git@github-journal:<user>/<repo>.git ~/journal
```
Якщо `~/journal` уже є (скопійований без git), перетворити на клон, не чіпаючи `.env`, `data/` і т. п.:
`cd ~/journal && git init -b main && git remote add origin git@github-journal:<user>/<repo>.git && git fetch origin && git reset --hard origin/main && git branch -u origin/main`

### Перший запуск
```bash
cd ~/journal && mkdir -p data && chmod 700 data
cp .env.example .env && nano .env     # BASE_URL=https://journal.<tailnet>.ts.net, GOOGLE_*, SECRET_KEY, ADMIN_EMAILS
cp deploy/tailscale.env.example tailscale.env && nano tailscale.env
docker compose up -d --build
docker compose logs -f                # адреса і помилки
```

### Оновлення
```bash
# на Mac: закомітити і відправити
git push
# на сервері: забрати і перезібрати (база в ./data лишається)
cd ~/journal && git pull && docker compose build app && docker compose up -d
```
Ручне оновлення таблиці: `docker compose exec app tutorledger sync-now пошта@gmail.com`.
Резервна копія: `sqlite3 data/tutorledger.sqlite3 ".backup ../journal-backup.sqlite3"` (або зупинити і скопіювати `data/`).

## 3. Без Docker: HTTPS-адреса без білої IP

Google-вхід працює лише через HTTPS. Домену немає — два варіанти:

**A. Tailscale Funnel (безкоштовно, без домену).** Дає постійну адресу
`https://<ім'я-сервера>.<tailnet>.ts.net`.
```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up                 # увійти в акаунт Tailscale
sudo tailscale funnel --bg 8000   # відкрити журнал в інтернет за HTTPS
tailscale funnel status           # тут видно адресу
```
В адмінці Tailscale треба один раз дозволити Funnel (посилання покаже сама команда).

**B. Cloudflare Tunnel з власним доменом** (домен .com ≈ 10 $/рік; можна купити прямо в Cloudflare
Registrar). Після того як домен у Cloudflare:
```bash
# пакет cloudflared: https://pkg.cloudflare.com
cloudflared tunnel login
cloudflared tunnel create tutorledger
cloudflared tunnel route dns tutorledger journal.<ваш-домен>
sudo cp deploy/cloudflared-config.yml /etc/cloudflared/config.yml   # вписати ID тунелю і домен
sudo cloudflared service install
```

Адресу з A або B вписати в `BASE_URL` і в redirect URI у Google Cloud.

## 4. Без Docker: встановлення (systemd)

```bash
# з Mac:
rsync -a --exclude .venv --exclude data --exclude .env ~/Desktop/TutorLedger/ user@server:~/tutorledger/
# на сервері:
cd ~/tutorledger && sudo bash deploy/install.sh   # перший раз створить /opt/tutorledger/.env
sudo nano /opt/tutorledger/.env                   # BASE_URL, GOOGLE_*, SECRET_KEY, ADMIN_EMAILS
sudo bash deploy/install.sh                       # ще раз — запуск
```
`SECRET_KEY`: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`. Якщо його змінити,
усім доведеться увійти знову (токени Google зашифровані цим ключем).

Перевірка: `curl -s localhost:8000/healthz`, логи: `journalctl -u tutorledger -f`.
Таймер: `systemctl list-timers tutorledger-cron.timer`.
Ручне оновлення таблиці: `sudo -u tutorledger /opt/tutorledger/.venv/bin/tutorledger sync-now пошта@gmail.com`
(з теки `/opt/tutorledger`, щоб підхопився `.env`).

## 5. Флешка

- Дані: `/opt/tutorledger/data/tutorledger.sqlite3` (+ `-wal`). Резервна копія:
  `sqlite3 /opt/tutorledger/data/tutorledger.sqlite3 ".backup /куди/backup.sqlite3"`.
- Щоб менше зношувати флешку: у `/etc/systemd/journald.conf` поставити `Storage=volatile`
  і монтувати корінь з `noatime`.

## 6. Перший вхід

Адміністратори з `ADMIN_EMAILS` входять одразу. Репетиторів додають в «Ще → Адміністрування → Доступ».
Кожен репетитор: «Ще» → вибрати календар → вставити посилання на свою таблицю «Облік уроків»
(або «Створити нову таблицю за зразком») → «Учні»: заповнити ПІБ і клас.
