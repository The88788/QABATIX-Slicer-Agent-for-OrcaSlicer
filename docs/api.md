# Работа с агентом

## Порядок работы

1. Узнать профили: `GET /v1/profiles` (принтеры), затем `GET /v1/profiles?machine=<принтер>` (профили печати и пластики для него). Список меняется только при обновлении OrcaSlicer, его можно хранить у себя.
2. Отправить файл: `POST /v1/jobs` (нарезка) или `POST /v1/inspect` (просмотр без нарезки). В ответе — номер задания.
3. Опрашивать `GET /v1/jobs/<id>`, пока статус не станет `done` или `failed`. Для фоновой обработки хватит опроса раз в минуту, для окна с индикатором — раз в 1–3 секунды.
4. Забрать результат: данные о расходе приходят в ответе на опрос, файл — `GET /v1/jobs/<id>/file`, картинки — `GET /v1/jobs/<id>/plates/<N>.png`.
5. Удалить задание: `DELETE /v1/jobs/<id>`. Не удалённые задания агент удаляет сам через 24 часа (`result_ttl_hours`).

## Ключ

Каждый запрос, кроме `/health`, передаёт ключ в заголовке:

```
Authorization: Bearer qsl_…
```

Ключ выпускается командой `--new-key` (см. [install.md](install.md#4-сборка-и-ключ)). Храните его на стороне сервера своей программы и не отдавайте в браузер: картинки и файлы скачивайте сервером и показывайте пользователю уже у себя.

## Запросы

| Запрос | Ответ |
|---|---|
| `GET /health` | `{ok:true}` — без ключа |
| `GET /v1/info` | версия агента и слайсера, длина очереди, число профилей, `limits` — размер очереди и число одновременных заданий |
| `GET /v1/profiles` | `{machines:[{name, vendor, model, nozzle}]}` |
| `GET /v1/profiles?machine=<принтер>` | `{machine, processes:[{name}], filaments:[{name, type, vendor, specific}]}` — только подходящие к принтеру; `specific` — профиль сделан именно для этого принтера |
| `POST /v1/inspect` | тело — файл 3MF или STL; просмотр файла без нарезки. Ответ `202 {job_id, kind:"inspect"}` |
| `POST /v1/jobs?machine=…&process=…&filament=…` | тело — файл 3MF или STL; нарезка. Ответ `202 {job_id, kind:"slice", status:"queued", format}` |
| `GET /v1/jobs/<id>` | `{job_id, kind, status, ahead?, stage?, progress?, error?, log_tail?, failure?, result?}` |
| `GET /v1/jobs/<id>/file` | нарезанный `.gcode.3mf`; пока не готово — `409` |
| `GET /v1/jobs/<id>/plates/<N>.png` | картинка стола N (общий вид) |
| `GET /v1/jobs/<id>/plates/<N>/top.png` | вид стола N сверху; `pos` моделей — место на этой картинке |
| `DELETE /v1/jobs/<id>` | `{ok:true}` |

Файл передаётся телом запроса как есть (`Content-Type: application/octet-stream`), не формой. Формат агент определяет по содержимому, имя файла не нужно.

### Параметры нарезки

- `machine` — принтер, `process` — профиль печати. Имена — из `/v1/profiles`.
- `filament` — пластик для каждого цвета (слота) модели, по порядку: первый — слот 1, второй — слот 2. Для STL ровно один. Для проектного 3MF — не больше, чем цветов в файле, иначе `400`: «В файле 5 цветов, а профилей пластика 7.» Если профилей меньше, остальные слайсер дополняет сам, и граммы этих цветов могут отличаться: лучше передать профиль для каждого цвета.
- `plate` — `0` (все столы, по умолчанию) или номер одного стола.
- `override.<параметр>=<значение>` — заменить параметр профиля печати. Примеры: `override.sparse_infill_density=8%`, `override.enable_support=1`, `override.layer_height=0.16`. Можно указать несколько. Неизвестный параметр — `400`.
- `objects=176,198` — нарезать только эти модели (`id` из просмотра файла). Модели должны лежать на одном столе. Время и граммы считаются только для них.

Заголовки:
- `Idempotency-Key` — ваш номер задания. Повторный запрос с тем же номером вернёт то же задание, а не создаст второе. Полезно при обрыве связи.
- `X-File-Sha256` — контрольная сумма файла, необязательно. Если файл пришёл повреждённым, агент ответит `400`.

### Статус задания

- `status`: `queued` (в очереди), `slicing` (в работе), `done` (готово), `failed` (ошибка: текст в `error`, хвост вывода слайсера в `log_tail`, причина отдельными полями в `failure`).
- `failure` — у `failed`, если слайсер сам завершился с ошибкой (см. [Причина ошибки](#причина-ошибки)).
- `ahead` — у `queued`: сколько заданий впереди в той же очереди, вместе с теми, что режутся сейчас. Просмотры (`kind: inspect`) идут своей очередью и нарезку не ждут. Если агент режет несколько заданий одновременно, задание начнёт резаться, когда `ahead` станет меньше числа заданий в работе.
- Если слайсер остановлен из-за нехватки памяти, задание возвращается в `queued` и режется снова, одно. Для CRM это выглядит как задание, которое ещё в очереди.
- `limits` в `/v1/info`: `{max_queue, workers, auto_workers, inspect_lane}`. CRM может не отправлять больше `max_queue` заданий одновременно; лишние получат `503` — их стоит отправить позже.
- `stage` — у `slicing`: `slice` (нарезка), `analyze` (разбор расхода и размеров) или `inspect` (просмотр файла).
- `progress` — у `slicing` на этапе `slice`: процент нарезки от 0 до 100. Его сообщает сам OrcaSlicer, поэтому в первые мгновения поля нет, а 100 может не прийти. Готовность определяйте по `status`.
- `created_at`, `started_at`, `finished_at` — время в unix-секундах.

### Коды ответов

| Код | Когда |
|---|---|
| `400` | неверные параметры: неизвестный или неподходящий профиль, файл не 3MF и не STL, у STL больше одного пластика, профилей пластика больше, чем цветов в 3MF, нет модели из `objects` |
| `401` | неверный ключ |
| `404` | задания нет (удалено или истёк срок хранения) |
| `409` | результат ещё не готов; задание сейчас режется, удалить нельзя |
| `411` | нет заголовка `Content-Length` |
| `413` | файл больше `max_input_mb` |
| `503` | очередь заполнена, повторите через `Retry-After` секунд |

Текст ошибки всегда в поле `error` ответа.

## Причина ошибки

```json
"failure": {
  "exit_code": 205,
  "slicer_code": -51,
  "signal": null,
  "reason": "текст ошибки от OrcaSlicer",
  "plate": 1
}
```

- `exit_code` — код завершения процесса как есть.
- `slicer_code` — код ошибки OrcaSlicer (`return_code` из его `result.json`). Если файла нет, считается из `exit_code` от 154 до 255 (`exit_code - 256`), иначе `null`.
- `signal` — номер сигнала, если слайсер закрылся аварийно: 11 — ошибка памяти в самом слайсере (Segmentation fault), 9 — остановлен системой, обычно не хватило памяти. Иначе `null`.
- `reason` — текст ошибки от OrcaSlicer (обычно на английском), до 500 символов, без путей сервера. Нет — пустая строка.
- `plate` — номер стола, если слайсер его назвал, иначе `null`.

Поля нет, если слайсер не завершался с ошибкой сам: истекло время нарезки, внутренняя ошибка агента, не создан файл. Нет его и у просмотров (`kind: inspect`). Поля `error` и `log_tail` остаются как прежде.

## Результат нарезки

```json
{
  "slicer": "OrcaSlicer 2.5.3",
  "seconds": 3551,
  "plates": [{
    "index": 1, "seconds": 3551, "exact": true,
    "slots": [{"slot": 1, "type": "PLA", "color": "#ffffff", "grams": 10.5, "model_grams": 8.0, "support_grams": 1.5,
               "prime_tower_grams": 0.7, "flush_grams": 0.3}],
    "objects": [{"id": 8, "name": "Кубик", "copy": 0, "grams": 4.25, "support_grams": 1.5, "size_mm": [20.0, 20.0, 20.0],
                 "pos": [0.05, 0.05], "grams_by_slot": {"1": 3.15}, "support_by_slot": {"1": 0.0}}],
    "other_by_slot": {"1": 1.0},
    "color_changes": 0, "color_change_seconds": 0
  }]
}
```

- `seconds` — время печати в секундах: всего и по столам.
- `exact: true` — значения из статистики самого слайсера, точные:
  - `slots[]` — по цвету: всего (`grams`), модели, поддержки, башня очистки, промывка;
  - `objects[]` — по модели: `grams` и `support_grams`.
- `other_by_slot` — башня очистки и промывка. Это общие затраты стола: если на столе несколько изделий, их можно поделить по весу.
- `color_changes`, `color_change_seconds` — смены цвета с промывкой в командах `;;;` (так их пишет профиль Anycubic Kobra X; сам OrcaSlicer такую промывку не считает). Агент добавляет её время к `seconds`, а граммы — к `grams` и `flush_grams`.
- `grams_by_slot` и `support_by_slot` у модели — оценка, как граммы модели делятся по цветам (по доле подачи пластика в G-code). Сам слайсер этого не считает.
- Время слайсер даёт только на весь стол. Точное время одной модели — отдельное задание с `objects=`.
- `exact: false` — у файла не оказалось статистики слайсера, граммы моделей и поддержек — оценка по G-code.
- Если разобрать результат не удалось, задание всё равно `done`, а текст — в `result.warning`. Если не удалось узнать размеры моделей — в `result.size_warning`.

## Просмотр файла

`POST /v1/inspect` с файлом в теле. Профили не нужны, обычно готово за секунды.

```json
{
  "format": "3mf", "kind": "project",
  "plates": [{"index": 1, "name": "Большие", "preview": true}],
  "objects": [{"id": 176, "name": "Ёлка.stl", "plate": 1, "copy": 0, "slots": [2],
               "size_mm": [70.0, 70.0, 78.0], "pos": [0.586, 0.35]}]
}
```

- `kind`: `project` — 3MF из OrcaSlicer или Bambu Studio со столами; `plain` — простой 3MF (один стол); `stl`.
- `id` — номер модели: его передают в `objects=`, и с тем же номером модель приходит в результате нарезки.
- `copy` — номер копии одинаковой модели (0, 1, …). `slots` — цвета модели по файлу; раскраска кистью видна только после нарезки.
- `size_mm` — размер X×Y×Z на столе в мм. Если не хватило памяти, придёт `null`, а причина — в `warning`.
- `pos` — центр модели на `plates/<N>/top.png` в долях ширины и высоты (0…1): по нему можно подписать номера моделей поверх картинки. Есть только у `project` с картинками в файле.
- `preview` — есть ли картинка стола в файле.

## Примеры

### curl

```bash
KEY=qsl_…                                # ваш ключ
API=https://slicer.example.com

curl -s -H "Authorization: Bearer $KEY" "$API/v1/info"

# нарезка STL пластиком PETG с заполнением 8%
curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/octet-stream" \
     -H "Idempotency-Key: order-123" --data-binary @model.stl \
     "$API/v1/jobs?machine=Anycubic%20Kobra%20X%200.4%20nozzle&process=0.20mm%20Standard%20%40Anycubic%20Kobra%20X&filament=Generic%20PETG%20%40System&override.sparse_infill_density=8%25"
# {"job_id": "…", "status": "queued", …}

curl -s -H "Authorization: Bearer $KEY" "$API/v1/jobs/<job_id>"
curl -s -H "Authorization: Bearer $KEY" -o model.gcode.3mf "$API/v1/jobs/<job_id>/file"
curl -s -H "Authorization: Bearer $KEY" -X DELETE "$API/v1/jobs/<job_id>"
```

Параметры в адресе кодируются: пробел — `%20`, `@` — `%40`, `%` — `%25`.

### Python

Только стандартная библиотека:

```python
import json, time, urllib.parse, urllib.request

API = "https://slicer.example.com"
KEY = "qsl_…"  # лучше читать из переменной окружения


def call(method, path, body=None, query=None):
    url = API + path + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": "Bearer " + KEY, "Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read()
        return json.loads(data) if "json" in resp.headers.get("Content-Type", "") else data


job = call("POST", "/v1/jobs", open("model.3mf", "rb").read(), {
    "machine": "Anycubic Kobra X 0.4 nozzle",
    "process": "0.20mm Standard @Anycubic Kobra X",
    "filament": ["Generic PLA @System", "Generic PLA @System"],  # слоты 1 и 2
    "override.sparse_infill_density": "8%",
})
while True:
    state = call("GET", f"/v1/jobs/{job['job_id']}")
    if state["status"] in ("done", "failed"):
        break
    print(state["status"], state.get("stage"), state.get("progress"), "впереди:", state.get("ahead"))
    time.sleep(2)

if state["status"] == "failed":
    raise SystemExit(state["error"])
result = state["result"]
grams = sum(s["grams"] for p in result["plates"] for s in p["slots"])
print(f"{grams:.1f} г, {result['seconds'] / 3600:.1f} ч")
open("model.gcode.3mf", "wb").write(call("GET", f"/v1/jobs/{job['job_id']}/file"))
call("DELETE", f"/v1/jobs/{job['job_id']}")
```

## Как использовать результат

### Себестоимость изделия

Агент отдаёт граммы и часы, а цены задаёт ваша программа. Например:

```
пластик       = граммы × цена катушки / вес катушки
электричество = часы × мощность принтера (кВт) × тариф
износ         = часы × (цена принтера / ресурс в часах)
себестоимость = пластик + электричество + износ + упаковка
```

Если на столе несколько изделий, граммы каждого берутся из `objects[]`. Общие затраты стола — башня очистки, промывка (`other_by_slot`), время — удобно делить по весу изделий.

### Карточка товара

Для маркетплейса или сайта: вес — `grams` модели, размеры — `size_mm`, время изготовления — `seconds`, картинка — `plates/<N>.png`. Чтобы не нарезать модель только ради размеров, хватит `POST /v1/inspect`.

### ИИ-ассистенты

Агент удобно подключить как инструмент (tool) для ИИ-агента. Вместо того чтобы читать файл модели или G-code на мегабайты, ассистент вызывает агент нарезки и получает несколько сотен байт JSON с точными граммами, временем и размерами. Так меньше токенов и лимитов, и цифры не выдумываются. Обёртку для MCP мы пока не делали — будем рады pull request.

## Команды на сервере

Запускаются в каталоге агента: `docker compose run --rm --no-deps qabatix-slicer <команда>`.

| Команда | Что делает |
|---|---|
| `--new-key` | выпустить ключ и строку для `config.toml` |
| `--check` | версия агента и слайсера, число профилей |
| `--profiles` | список принтеров |
| `--profiles "<принтер>"` | профили печати и пластики для принтера |
| `--slice-file <файл> --machine … --process … --filament … [--set К=З] [--plate N] [--objects id,id] [--out <файл>]` | нарезать файл тем же путём, что и задание по API, и напечатать результат |
| `--inspect-file <файл>` | столы и модели файла без нарезки |

Файлы для `--slice-file` и `--inspect-file` подключаются в контейнер томом, см. [install.md](install.md#5-проверка-без-программы).
