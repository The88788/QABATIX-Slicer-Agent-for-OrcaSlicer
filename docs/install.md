# Установка и подключение

Агент ставится на компьютер с Linux (Debian 13 или Ubuntu 24.04) в Docker. Сначала агент ставится и проверяется на самом компьютере. Потом выбирается, как до него будет достучаться ваша программа: [доступ извне](#доступ-извне).

Все команды выполняются в терминале этого компьютера или по SSH. Долгие команды лучше запускать внутри `tmux`, чтобы сборка не прервалась при обрыве связи:
- запуск — `tmux new -s work`;
- отключиться, не останавливая работу, — `Ctrl+B`, затем `D`;
- вернуться — `tmux attach -t work`.

## 1. Docker

Поставьте Docker Engine с плагином compose по официальной инструкции: [Debian](https://docs.docker.com/engine/install/debian/), [Ubuntu](https://docs.docker.com/engine/install/ubuntu/). Проверка:

```bash
sudo docker compose version
```

Образ занимает несколько гигабайт. Если в разделе `/var` мало места (нужно около 10 ГБ), до первой сборки укажите другой каталог для данных Docker в `/etc/docker/daemon.json` и перезапустите Docker (`sudo systemctl restart docker`):

```json
{"data-root": "/home/docker"}
```

## 2. Код агента

```bash
sudo git clone <адрес этого репозитория> /opt/qabatix-slicer-agent
cd /opt/qabatix-slicer-agent
```

Если `git` нет, скачайте архив репозитория и распакуйте его в `/opt/qabatix-slicer-agent`.

## 3. Настройки `.env`

```bash
sudo cp .env.example .env
URL=$(curl -s https://api.github.com/repos/OrcaSlicer/OrcaSlicer/releases/latest | grep -o 'https://[^"]*Ubuntu2404[^"]*\.AppImage' | head -1)
echo "$URL"
sudo sed -i "s|^ORCA_URL=.*|ORCA_URL=$URL|" .env
sudo nano .env
```

Что задаётся в `.env`:
- `ORCA_URL` — ссылка на AppImage OrcaSlicer для Ubuntu 24.04. Команда выше подставляет последнюю версию. Образ собран и проверен на OrcaSlicer 2.5.3.
- `SLICER_DOMAIN` — домен для HTTPS, если агент открывается через Caddy этого проекта (варианты Б и В ниже).
- `SLICER_MEM_LIMIT` и `SLICER_CPUS` — сколько памяти и ядер отдать нарезке, например `16g` и `6` для 32 ГБ и 8 потоков. Подробно — в [hardware.md](hardware.md).

Сколько заданий резать одновременно, задаётся в `config.toml`: `workers` (по умолчанию 1) или по нагрузке — `auto_workers = true`. См. [hardware.md](hardware.md#несколько-заданий-одновременно).

## 4. Сборка и ключ

`config.toml` должен существовать до первого `docker compose run`, иначе Docker создаст на его месте пустую папку.

```bash
sudo cp config.example.toml config.toml
sudo docker compose build                                   # 5–15 минут
sudo docker compose run --rm --no-deps qabatix-slicer --new-key
```

Команда `--new-key` печатает две строки:
- **ключ `qsl_…`** — его вы вставите в свою программу. На сервере он не сохраняется: запишите его в менеджер паролей;
- **строку `api_key_sha256 = "…"`** — её нужно вставить в `config.toml`.

```bash
sudo nano config.toml                                 # вставить строку api_key_sha256
sudo chmod 600 config.toml .env && sudo chown 10001 config.toml
```

Потерянный ключ не восстанавливается: выпустите новый и замените строку в `config.toml`.

## 5. Проверка без программы

```bash
sudo docker compose run --rm --no-deps qabatix-slicer --check
sudo docker compose run --rm --no-deps qabatix-slicer --profiles | grep -i kobra
sudo docker compose run --rm --no-deps qabatix-slicer --profiles "Anycubic Kobra X 0.4 nozzle"
```

- `--check` — версия агента и слайсера и число профилей.
- `--profiles` — список принтеров. С именем принтера — профили печати и пластики для него.

Пробная нарезка любой модели (вместо Kobra X подставьте свой принтер и профили из списка):

```bash
sudo mkdir -p test && sudo cp ~/model.3mf test/ && sudo chmod a+rwx test
sudo docker compose run --rm --no-deps -v "$PWD/test:/test" qabatix-slicer \
    --slice-file /test/model.3mf --out /test/model.gcode.3mf \
    --machine "Anycubic Kobra X 0.4 nozzle" \
    --process "0.20mm Standard @Anycubic Kobra X" \
    --filament "Generic PLA @System" \
    --set sparse_infill_density=8%
```

Команда печатает расход в формате JSON и сохраняет нарезанный файл. Откройте его в слайсере на своём компьютере: время и граммы должны совпасть.

- `--filament` указывается для каждого цвета (слота) по порядку. Пластик берётся из этого параметра, а не из файла: модель, сохранённую под PLA, можно нарезать как PETG.
- `--set КЛЮЧ=ЗНАЧЕНИЕ` меняет параметр профиля печати, например `sparse_infill_density=8%` или `enable_support=1`. Параметр можно указать несколько раз.
- `--inspect-file /test/model.3mf` — посмотреть столы и модели файла без нарезки.

## Доступ извне

Ваша программа должна достучаться до агента. Варианты:

| Вариант | Когда подходит | Нужно |
|---|---|---|
| **А. Только локальная сеть** | программа работает в той же сети | ничего |
| **Б. Свой компьютер + недорогой VPS** (рекомендуем) | программа на хостинге или в облаке, компьютер дома или в офисе | VPS от 3 $ в месяц, домен |
| **В. Проброс портов** | у вас «белый» IP-адрес и доступ к настройкам роутера | домен, белый IP, порты 80 и 443 на роутере |
| **Г. Агент прямо на сервере с доменом** | мощный сервер с публичным IP | домен, порты 80 и 443 |

Ключ передаётся в каждом запросе, поэтому через интернет работайте только по HTTPS. Варианты Б, В и Г дают HTTPS с бесплатным сертификатом Let's Encrypt.

### А. Только локальная сеть

Caddy не нужен, порт агента открывается в локальной сети. Создайте `compose.override.yaml`, указав адрес компьютера в сети:

```yaml
services:
  qabatix-slicer:
    ports: ["192.168.1.50:8080:8080"]
  caddy:
    profiles: ["off"]
```

```bash
sudo chmod 600 compose.override.yaml
sudo docker compose up -d
curl http://192.168.1.50:8080/health        # {"ok": true}
```

Без HTTPS ключ идёт по сети открытым текстом. Так можно только в сети, где нет посторонних.

### Б. Свой компьютер + недорогой VPS

Так работает наш сервер. Компьютер с агентом сам подключается к VPS по туннелю WireGuard. VPS принимает запросы по HTTPS на домене и передаёт их на компьютер:

```
Программа ──HTTPS──> VPS: Caddy ──WireGuard──> компьютер: агент :8080
```

- Белый IP и проброс портов на роутере не нужны: соединение открывает сам компьютер.
- VPS нужен самый простой: 1 ядро, 1 ГБ памяти. Например, [hip.hosting](https://hip.hosting/?code=1b890e361ec6ae343e57) — от 3 $ в месяц (*реферальная ссылка автора проекта*). Подойдёт любой VPS с Ubuntu или Debian.
- Домен (или поддомен вроде `slicer.example.com`) направьте на IP-адрес VPS: запись A в настройках DNS.

В примере туннель — `10.99.0.0/24`, VPS — `10.99.0.1`, компьютер с агентом — `10.99.0.2`. Эта сеть не должна совпадать с вашей локальной сетью и сетями Docker. Команды выполняются под root (`sudo -i`).

1. **Ключи WireGuard.** На обеих машинах поставьте `wireguard-tools` и `nftables` (`apt install wireguard-tools nftables`). Закрытый ключ остаётся на своей машине, команда печатает только открытый:
   ```bash
   umask 077; mkdir -p /etc/wireguard; cd /etc/wireguard
   wg genkey > wg0.key; wg pubkey < wg0.key
   ```
2. **VPS**, `/etc/wireguard/wg0.conf`. Порт UDP 51820 на VPS должен быть открыт (при ufw: `ufw allow 51820/udp`):
   ```ini
   [Interface]
   Address = 10.99.0.1/24
   ListenPort = 51820
   PreUp = nft -f /etc/wireguard/wg0.nft
   PostUp = wg set %i private-key /etc/wireguard/wg0.key
   PostDown = nft delete table inet wg_slicer

   [Peer]
   PublicKey = <открытый ключ компьютера с агентом>
   AllowedIPs = 10.99.0.2/32
   ```
   `/etc/wireguard/wg0.nft` — из туннеля VPS принимает только ответы, компьютер с агентом не может подключиться к VPS сам:
   ```
   table inet wg_slicer
   delete table inet wg_slicer
   table inet wg_slicer {
     chain input {
       type filter hook input priority -10; policy accept;
       iifname "wg0" ct state established,related accept
       iifname "wg0" meta l4proto icmp accept
       iifname "wg0" drop
     }
   }
   ```
3. **Компьютер с агентом**, `/etc/wireguard/wg0.conf`:
   ```ini
   [Interface]
   Address = 10.99.0.2/24
   PreUp = nft -f /etc/wireguard/wg0.nft
   PostUp = wg set %i private-key /etc/wireguard/wg0.key
   PostDown = nft delete table inet wg_slicer

   [Peer]
   PublicKey = <открытый ключ VPS>
   Endpoint = <IP-адрес VPS>:51820
   AllowedIPs = 10.99.0.1/32
   PersistentKeepalive = 25
   ```
   `Endpoint` задавайте IP-адресом, а не именем: тогда туннель поднимается и без DNS. `PersistentKeepalive` держит соединение через роутер.

   `/etc/wireguard/wg0.nft` — из туннеля доступны только порт агента и SSH, а из локальной сети адрес туннеля закрыт. Межсетевой экран ufw порты Docker не закрывает, поэтому правило стоит в `prerouting`:
   ```
   table inet wg_slicer
   delete table inet wg_slicer
   table inet wg_slicer {
     chain raw {
       type filter hook prerouting priority raw; policy accept;
       ip daddr 10.99.0.2 iifname != { "wg0", "lo" } drop
     }
     chain input {
       type filter hook input priority -10; policy accept;
       iifname "wg0" ct state established,related accept
       iifname "wg0" meta l4proto icmp accept
       iifname "wg0" ip saddr 10.99.0.1 tcp dport { 22, 8080 } accept
       iifname "wg0" drop
     }
   }
   ```
   Если SSH через туннель не нужен, уберите `22` из правила.
4. **Запуск туннеля** на обеих машинах:
   ```bash
   systemctl enable --now wg-quick@wg0
   ```
   Проверка с VPS: `ping 10.99.0.2`.
5. **Docker после туннеля.** Агент слушает адрес туннеля, поэтому при загрузке туннель должен подняться раньше Docker. На компьютере с агентом создайте `/etc/systemd/system/docker.service.d/10-after-wireguard.conf` и выполните `systemctl daemon-reload`:
   ```ini
   [Unit]
   Wants=wg-quick@wg0.service
   After=wg-quick@wg0.service
   ```
6. **Агент** на компьютере — без Caddy. `compose.override.yaml` в каталоге агента:
   ```yaml
   services:
     qabatix-slicer:
       ports: ["10.99.0.2:8080:8080"]
     caddy:
       profiles: ["off"]
   ```
   ```bash
   chmod 600 compose.override.yaml
   docker compose up -d
   ```
   Проверка с VPS: `curl http://10.99.0.2:8080/health`.
7. **HTTPS на VPS.** Поставьте Caddy (`apt install caddy` или по [инструкции Caddy](https://caddyserver.com/docs/install)). Откройте порты 80 и 443 (при ufw: `ufw allow 80,443/tcp`). Добавьте в `/etc/caddy/Caddyfile`:
   ```
   slicer.example.com {
       request_body {
           max_size 250MB
       }
       reverse_proxy 10.99.0.2:8080 {
           transport http {
               response_header_timeout 2m
           }
       }
   }
   ```
   ```bash
   caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy
   curl https://slicer.example.com/health
   ```
   При ошибке в файле `reload` не применяется, прежние сайты продолжают работать.
8. **Перезагрузка.** Перезагрузите компьютер с агентом и проверьте, что `https://slicer.example.com/health` снова отвечает сам, без ваших действий.

Если на VPS уже работают другие сайты, ничего не мешает: блок агента добавляется к ним. Нарезка на VPS не идёт, поэтому его мощность не важна.

### В. Проброс портов на роутере

Подходит, если у вашего подключения белый IP-адрес и вы можете настроить роутер. Многие провайдеры дают «серый» адрес (CGNAT): тогда снаружи до компьютера не достучаться, и нужен вариант Б.

Как проверить:
1. Посмотрите внешний IP на любом сайте вроде `ifconfig.me`.
2. Посмотрите адрес WAN (интернет) в настройках роутера.
3. Совпадают — адрес белый. Отличаются или в роутере адрес вида `10.x.x.x`, `100.64–127.x.x`, `172.16–31.x.x`, `192.168.x.x` — серый.

Если адрес белый:
1. Закрепите за компьютером постоянный адрес в локальной сети (резервирование DHCP в роутере).
2. Пробросьте на роутере TCP-порты 80 и 443 на этот адрес.
3. Направьте домен на внешний IP. Если IP меняется, используйте сервис динамического DNS.
4. Укажите домен в `.env` (`SLICER_DOMAIN=slicer.example.com`) и запустите агент вместе с Caddy этого проекта: `docker compose up -d`. Сертификат Caddy получит сам.

```bash
curl https://slicer.example.com/health
```

### Г. Агент прямо на сервере с доменом

Как вариант В, но без роутера: домен направлен на сервер, порты 80 и 443 открыты. Укажите `SLICER_DOMAIN` в `.env` и выполните `docker compose up -d`.

Если порты 80 и 443 уже заняты другим веб-сервером, Caddy этого проекта не нужен:
1. Создайте `compose.override.yaml`:
   ```yaml
   services:
     qabatix-slicer:
       ports: ["127.0.0.1:8080:8080"]
     caddy:
       profiles: ["off"]
   ```
2. В своём веб-сервере добавьте сайт с HTTPS и проксированием на `http://127.0.0.1:8080`. Ограничение размера запроса — не меньше `max_input_mb` (по умолчанию 200 МБ), таймаут ответа — 2 минуты. Для Caddy — блок как в шаге 7 варианта Б, с адресом `127.0.0.1:8080`.

### Другие способы

Подойдут и другие туннели, например Cloudflare Tunnel. Мы их не проверяли. Учтите ограничения таких сервисов на размер запроса: если он меньше 200 МБ, уменьшите `max_input_mb` в `config.toml`.

## Обновление

```bash
cd /opt/qabatix-slicer-agent
sudo git pull                          # или замените файлы новой версией
sudo docker compose build --pull
sudo docker compose up -d
```

- Задания в очереди сохраняются. Начатая нарезка после перезапуска выполняется заново.
- Новая версия OrcaSlicer — поменяйте `ORCA_URL` в `.env` и пересоберите образ.
- Перед обновлением прочитайте [CHANGELOG.md](../CHANGELOG.md).

## Резервная копия

Сохранить достаточно `config.toml`, `.env` и `compose.override.yaml`. Остальное собирается заново. Задания хранятся только до того, как программа их заберёт, и копировать их не нужно.

## Журнал и неполадки

```bash
sudo docker compose ps                 # состояние, healthy — работает
sudo docker compose logs --tail 100 qabatix-slicer
```

| Что видно | Что делать |
|---|---|
| `401` | неверный ключ: проверьте ключ в программе и `api_key_sha256` в `config.toml` |
| задание `failed`, код 137 или нехватка памяти | увеличьте `SLICER_MEM_LIMIT` в `.env` и выполните `docker compose up -d` |
| `413` | файл больше `max_input_mb` |
| `503` | очередь заполнена, повторите позже |
| `config.toml` оказался папкой | удалите её, создайте файл из `config.example.toml` (шаг 4) |
| после перезагрузки агент не отвечает через туннель | проверьте `systemctl status wg-quick@wg0` и шаг 5 варианта Б |

## Безопасность

- Агент работает в контейнере под отдельным пользователем (uid 10001), а не под root. Контейнер дополнительно ограничен:
  - все привилегии Linux отключены (`cap_drop: ALL`);
  - повышение прав запрещено (`no-new-privileges`);
  - корневая файловая система только для чтения;
  - писать можно только в том заданий и во временные каталоги в памяти;
  - число процессов, память и ядра ограничены.
- OrcaSlicer в образе принадлежит root, у агента к нему доступ только на чтение.
- Порт агента 8080 наружу не публикуется: он доступен только Caddy, адресу туннеля или `127.0.0.1`.
- На сервере хранится только хэш ключа (`api_key_sha256`). Сам ключ хранится в вашей программе. Ключ не попадает в журнал.
- Слайсер запускается без командной оболочки. Имена файлов от клиента не используются как пути, профили выбираются только по имени из списка.
- `.env`, `config.toml` и `compose.override.yaml` держите с правами 600 и не публикуйте. Они перечислены в `.gitignore`.
