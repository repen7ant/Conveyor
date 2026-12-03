# Conveyor

Распределённый сервис обработки файлов: принимает файлы через API, конвертирует их пулом обработчиков и сообщает клиенту о готовности. Первый клиент — Telegram-бот.

Статус: этап 1 (MVP) — изображения конвертируются через API, результат — опросом статуса. Полный README со схемой и скриншотами — на этапе 6.

## Документы

- [Техническое задание](docs/tz.md)
- [Решения (ADR)](docs/adr/)
- [Журнал приёмки](docs/acceptance.md)
- [Замер утилит обработчиков](docs/bench.md)
- Описание API: http://localhost:8090/docs после запуска, копия — [docs/openapi.json](docs/openapi.json)

## Быстрый старт

Нужны Docker с Compose, `make` и `openssl`.

```
make env            # создать .env со случайными секретами
make up             # собрать и поднять систему
make key name=me    # выдать ключ API; ключ показывается один раз
```

Конвертировать фото в WebP шириной до 1280 px:

```
K=cvy_...           # строка key: из make key

curl -s -H "X-API-Key: $K" -F file=@photo.jpg -F target_format=webp \
  -F 'params={"width":1280}' http://localhost:8090/api/v1/jobs
# {"job_id":"<id>","status":"queued"}

curl -s -H "X-API-Key: $K" http://localhost:8090/api/v1/jobs/<id>
# "status":"done"

curl -sL -H "X-API-Key: $K" http://localhost:8090/api/v1/jobs/<id>/result -o out.webp
```

Форматы и лимиты: `GET /api/v1/formats`. Вход — только `127.0.0.1:8090`, порт меняется в `.env` (`CONVEYOR_PORT`).

## Команды

| Команда | Что делает |
|---|---|
| `make env` | создаёт `.env` из `.env.example` со случайными секретами |
| `make up` | собирает образы и поднимает систему, ждёт готовности |
| `make down` | останавливает систему; данные остаются в томах |
| `make logs` | журналы всех частей |
| `make key name=<имя> [rate=<в минуту>]` | выдаёт ключ API, по умолчанию 60 запросов в минуту |
| `make revoke key=<префикс>` | отзывает ключ |
| `make lint` | ruff и mypy |
| `make test` | тесты с покрытием, без внешней сети |
| `make e2e` | сквозные тесты на поднятой системе (`E2E_API_KEY`) |

## Разработка

Нужен [uv](https://docs.astral.sh/uv/).

```
uv sync      # зависимости
make lint
make test
```

Ветка на этап — `stage-N-<тема>` от `main`, слияние через PR при зелёном CI (ТЗ, раздел 6).
