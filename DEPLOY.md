# Розгортання

Сервер: Debian на SSD (до грудня 2026 — на флешці USB 2.0), доступ по SSH. Застосунок легкий: Python + SQLite, один процес,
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
- **app** — журнал; його порт 8000 видно лише у внутрішній мережі цих контейнерів, там його й знаходить tailscale
  (`http://app:8000`, файл `deploy/tailscale/serve.json`).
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

### Код з GitHub
Репозиторій публічний, тож сервер забирає код через HTTPS без жодних ключів:
```bash
git clone https://github.com/Skr1Li/TutorLedger.git ~/journal
```
Якщо `~/journal` уже є (скопійований без git), перетворити на клон, не чіпаючи `.env`, `data/` і т. п.:
`cd ~/journal && git init -b main && git remote add origin https://github.com/Skr1Li/TutorLedger.git && git fetch origin && git reset --hard origin/main && git branch -u origin/main`

Якщо репозиторій колись стане приватним — потрібен deploy key лише для читання: `ssh-keygen -t ed25519 -f ~/.ssh/journal_deploy`,
публічний ключ → GitHub → Settings → Deploy keys, у `~/.ssh/config` окремий `Host github-journal` з `IdentitiesOnly yes`,
і `git remote set-url origin git@github-journal:Skr1Li/TutorLedger.git`.

### Перший запуск
```bash
cd ~/journal && mkdir -p data && chmod 700 data
cp .env.example .env && nano .env     # BASE_URL=https://journal.<tailnet>.ts.net, GOOGLE_*, SECRET_KEY, ADMIN_EMAILS
cp deploy/tailscale.env.example tailscale.env && nano tailscale.env
docker compose up -d                  # образ журналу завантажиться з GitHub Container Registry
docker compose logs -f                # адреса, запити і помилки
# підстраховка після перезавантаження сервера: ще раз піднімає те, що не запустилося саме
sed "s#@JOURNAL_DIR@#$HOME/journal#" deploy/journal-up.service | sudo tee /etc/systemd/system/journal-up.service
sudo systemctl daemon-reload && sudo systemctl enable journal-up.service
```
У журналу й tailscale окремі мережі, тож кожен із них може перезапуститися сам, а порядок запуску не важливий. Якщо
перезапускається tailscale, адреса кілька секунд не відповідає, а сам журнал працює далі. Після перезавантаження сервера
Docker піднімає контейнери сам; служба `journal-up` через 10 с ще раз запускає весь стек через `docker compose`.

### Образ журналу збирає GitHub
Збирати образ на самому сервері довго (на старій флешці — ~20 хв навіть для дрібної правки), тому сервер нічого
не збирає. Гілка `main` захищена: зміни потрапляють туди лише через pull request, у якого пройшла перевірка
`build`: спершу тести, потім збирання образу без публікації. Якщо хоч один тест не пройшов, злити PR не вийде.
Після кожного злиття в `main`, що змінює код, `Dockerfile` або залежності, GitHub Actions
(`.github/workflows/image.yml`) проганяє тести, збирає образ для x86 (разом близько хвилини) і кладе його в GitHub
Container Registry:
`ghcr.io/skr1li/tutorledger:latest` і `:sha-<коміт>`. Сервер завантажує лише змінені шари —
для звичайної правки коду це менше 1 МБ.

Один раз після першого збирання пакет треба зробити публічним, інакше сервер не завантажить його без входу:
GitHub → профіль → **Packages** → `tutorledger` → **Package settings** → **Change visibility** → **Public**.
У образі лише код (він і так публічний) і залежності — `.env`, `data/` та інші секрети туди не потрапляють.

### Оновлення
```bash
# на Mac: зміни в окремій гілці → pull request → зелена перевірка build → злити (rebase) у main
gh pr merge <номер> --rebase
# дочекатися зеленого збирання image для main (вкладка Actions або: gh run list --workflow image.yml --branch main)
# на сервері (база в ./data лишається):
cd ~/journal && sh deploy/update.sh
```
Скрипт на весь час оновлення показує на всіх сторінках плашку «Йде оновлення журналу…» (файл `data/notice.txt`),
забирає код і новий образ, перезапускає спершу журнал, а планувальник — лише коли журнал уже відповідає
(разом вони довше ділять диск), і прибирає плашку. Поки журнал перезапускається (на SSD це ~10–15 с, на флешці
тривало кілька хвилин), телефони показують збережену версію сторінки з поясненням, позначки чекають у телефоні й надсилаються
самі, а сторінка оновлюється, щойно журнал запрацює. Своє повідомлення можна показати так само:
`echo "текст" > data/notice.txt` (прибрати — `rm data/notice.txt`).
Вручну без скрипта: `git pull && docker compose pull app && docker compose up -d --no-build`.
`--no-build` — щоб сервер ніколи не почав збирати сам. Відкат на попередню версію: у `.env` додати
`JOURNAL_IMAGE=ghcr.io/skr1li/tutorledger:sha-<коміт>` (теги видно на сторінці пакета) і повторити `pull` + `up`;
повернутися на свіжу — прибрати цей рядок. Зібрати на самому сервері (якщо GitHub недоступний):
`docker compose up -d --build`.
Ручне оновлення таблиці: `docker compose exec app tutorledger sync-now пошта@gmail.com`.
Резервна копія вручну, наприклад перед ризикованою зміною (журнал може працювати, програма `sqlite3` не потрібна):
```bash
docker compose exec app python -c "import sqlite3; d = sqlite3.connect('/data/backups/manual-$(date +%F).sqlite3'); sqlite3.connect('/data/tutorledger.sqlite3').backup(d); d.execute('pragma journal_mode=delete'); d.close()"
```
Така копія сама не видаляється й на Google Диск не йде (туди потрапляють лише `tutorledger-*.sqlite3`): приберіть її,
коли вона стане не потрібна. Відновлюють з неї так само, як із нічної (див. нижче).

### Резервні копії на Google Диск
Планувальник щоночі одразу після 00:00 кладе цілісну копію бази в `data/backups/` (на сервері — 30 останніх).
Сервіс `backup` (rclone) кожні 6 годин відправляє їх у теку «TutorLedger backups» на Google Диску
і тримає там 30 днів. Доступ rclone — `drive.file`: він бачить лише файли, які сам створив.

Один раз — вхід у Google з Mac через SSH-тунель (rclone на сервері чекає відповіді Google на порту 53682):
```bash
# на Mac, у першому вікні (тунель на час входу):
ssh -N -L 53682:127.0.0.1:53682 user@server
# на сервері:
cd ~/journal && mkdir -p rclone data/backups && docker run --rm --network host --user 1000:1000 -e HOME=/tmp \
  -v "$PWD/rclone:/config/rclone" rclone/rclone:1.76.0 config create gdrive drive scope=drive.file
# відкрити на Mac посилання http://127.0.0.1:53682/auth?state=… з виводу → увійти в Google → Allow
echo COMPOSE_PROFILES=backup >> .env && docker compose up -d backup
docker compose logs backup            # «копії на Google Диску оновлено»
```
### Відновлення з резервної копії
Копія `tutorledger-<дата>.sqlite3` — це стан журналу одразу після 00:00 того дня: усе, що внесли пізніше, після
відновлення доведеться внести знову. Команди — на сервері:
```bash
cd ~/journal && ls data/backups                   # які копії є
F=tutorledger-2026-12-25.sqlite3                  # потрібна копія
docker compose exec app python -c "import sqlite3; print(sqlite3.connect('file:/data/backups/$F?mode=ro', uri=True).execute('pragma integrity_check').fetchone()[0])"   # має бути ok
docker compose stop app scheduler                 # обидва працюють з базою; tailscale і backup не чіпати
mkdir -p data/before-restore && mv data/tutorledger.sqlite3* data/before-restore/   # поточна база разом із -wal і -shm
cp data/backups/$F data/tutorledger.sqlite3       # без sudo: журнал у контейнері працює під користувачем 1000
docker compose up -d --no-build app scheduler
docker compose ps                                 # усі Up; відкрити журнал і перевірити уроки за дату копії
```
Файли `-wal` і `-shm` треба відкласти разом із базою. У `-wal` лежать останні зміни поточної бази: якщо лишити його
поруч, SQLite накладе їх на копію, і відновлення тихо не спрацює або змішає дві бази. Під час запуску журнал сам
переведе копію у свій режим (WAL), а якщо копія старіша за код, додасть у неї нові колонки.

Якщо щось пішло не так, повернути базу, що була до відновлення:
`docker compose stop app scheduler && rm data/tutorledger.sqlite3* && mv data/before-restore/tutorledger.sqlite3* data/ && docker compose up -d --no-build app scheduler`.
Коли все гаразд, видаліть `data/before-restore`: там повна копія даних.

**З Google Диска** (якщо копій на сервері немає): завантажити потрібний файл із теки «TutorLedger backups», перекласти
його на сервер (`scp tutorledger-2026-12-25.sqlite3 user@server:journal/data/backups/`) і далі так само. На новому
сервері спершу налаштувати все за цим файлом, а в `.env` вписати той самий `SECRET_KEY`: ним у копії зашифровано
токени Google і реквізити для виплат. Тому збережіть його окремо (менеджер паролів): без нього реквізити з копії не
прочитати, а входи в Google доведеться повторити.

**Після відновлення**
- Позначки, оплати батьків, виплати й уроки, додані в журналі після часу копії, внести знову. Уроки з Google Календаря
  повернуться самі.
- Позначки, які телефони зробили, поки журнал стояв, вони надішлють самі.
- Хто входив після часу копії, увійде ще раз.
- Google Таблицю відновлення не чіпає. Якщо її оновлювали вже після копії, журнал не пам'ятатиме своїх тодішніх записів:
  ті клітинки він вважатиме ручними й сам їх не перезапише.

### Вимкнення на ніч (економія світла)
Таймер `night-off` о 01:00 ставить будильник годинника (RTC) на 07:00 і вимикає сервер; о 07:00 він
вмикається сам, і Docker піднімає журнал. Копія бази робиться до вимкнення (одразу після 00:00).
Спершу один раз перевірити, що будильник вмикає саме цей комп'ютер (журнал буде недоступний ~3–4 хв):
```bash
sudo rtcwake -m no -u -t $(( $(date +%s) + 180 )) && sudo systemctl poweroff   # має увімкнутися за ~3 хв
```
Якщо увімкнувся — встановити таймер і сказати журналу про нічну перерву:
```bash
sudo cp deploy/night-off.service deploy/night-off.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now night-off.timer
echo NIGHT_OFF=01:00-07:00 >> .env && docker compose up -d --no-build app   # сторінки: «вимкнено на ніч»
systemctl list-timers night-off.timer                                         # наступне вимкнення
```
Інші години: `OnCalendar` у `night-off.timer`, `WAKE` у `night-off.service` і `NIGHT_OFF` у `.env`.
Вимкнути: `sudo systemctl disable --now night-off.timer` (і прибрати `NIGHT_OFF` з `.env`).
Таймер не наздоганяє пропущене: сервер, увімкнений вручну вночі, лишиться увімкненим до наступної ночі.

### Увімкнення після відключення світла
Щоб сервер сам вмикався, коли повертається живлення, у BIOS має бути щось на кшталт «Restore on AC power loss →
Power On». На старих ноутбуках такого пункту часто немає; тоді це вирішує біт чипсета (на Intel — `AFTERG3_EN`
у регістрі `GEN_PMCON_3`), який можна скидати службою systemd під час кожного запуску й вимкнення. Це залежить від
конкретного заліза, тому такої служби в репозиторії немає. Перевірка: вимкнути живлення, увімкнути знову, не
торкаючись кнопки, — сервер має завантажитися сам.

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
# з Mac, у теці репозиторію:
rsync -a --exclude .venv --exclude data --exclude .env ./ user@server:~/tutorledger/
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

## 5. Дані і диск

- Дані: `/opt/tutorledger/data/tutorledger.sqlite3` (+ `-wal`). Резервна копія:
  `sqlite3 /opt/tutorledger/data/tutorledger.sqlite3 ".backup /куди/backup.sqlite3"`.
- Якщо система на флешці, щоб менше її зношувати: у `/etc/systemd/journald.conf` поставити `Storage=volatile`
  і монтувати корінь з `noatime`. На SSD це не потрібно (`noatime` можна лишити).

## 6. Перший вхід

Адміністратори з `ADMIN_EMAILS` входять одразу. Репетиторів додають на вкладці «Адмін → Доступ».
Кожен репетитор: «Ще → Налаштування» → вибрати календар з уроками → вставити посилання на свою таблицю
«Облік уроків» (або «Створити нову таблицю за зразком») → «Учні → Назви з календаря й ПІБ»: заповнити ПІБ і клас.

Ставки вчителя задає адміністратор: «Адмін» → вчитель у таблиці «Вчителі» → картка «Ставки». Нова ставка діє
з 1-го числа поточного місяця, на весь місяць; попередні місяці лишаються за старою. У таблицю вчителя вона
потрапляє під час наступного вивантаження (рядок «Оплата заняття»).

Облік оплат батьків («Адмін → Оплати») починається з місяця першого запуску, тож давніші уроки не стають боргом.
Інший місяць можна вибрати внизу цієї сторінки, у «Початок обліку».
