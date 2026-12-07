# Telegram MCP для своего аккаунта

Telegram MCP подключает твой Telegram-аккаунт к ChatGPT и другим MCP-клиентам. Через него можно искать переписки, читать чаты, отправлять сообщения и работать с вложениями. Сервис запускается на твоём сервере через Docker, а вход в Telegram выполняется по QR-коду.

[Скачать Telegram MCP и отдельный установщик CLI](https://github.com/kundalini123/telegram-mcp/releases/tag/v0.2.0). Все подключённые клиенты работают от одного Telegram-аккаунта. Права выдаются каждому OAuth-подключению отдельно.

## Установка

Понадобятся Docker с Compose v2, домен с DNS-записью на сервер и HTTPS-прокси. В примере Caddy запущен на хосте. Скопируй настройки и укажи свой HTTPS-адрес без завершающего слеша.

```sh
umask 077
cp .env.example .env
# Измени TELEGRAM_MCP_BASE_URL в .env
docker compose config --quiet
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/healthz
```

Пример Caddyfile. Замени домен на свой. Если меняешь `TELEGRAM_MCP_LOCAL_PORT`, укажи тот же порт в конфигурации прокси. Прокси должен сохранять исходный заголовок `Host`, обслуживать TLS на 443-м порту и передавать на FastAPI все маршруты, включая OAuth и `/.well-known/`.

```caddyfile
telegram.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

После настройки прокси проверь `https://<твой-домен>/healthz`.

### Вход своим аккаунтом

```sh
docker compose exec telegram-mcp /opt/telegram-mcp/bin/tg --config /var/lib/telegram-mcp/gotd/gotd.cli.yaml init
docker compose exec telegram-mcp /opt/telegram-mcp/bin/tg --config /var/lib/telegram-mcp/gotd/gotd.cli.yaml login
docker compose exec telegram-mcp /opt/telegram-mcp/bin/tg --config /var/lib/telegram-mcp/gotd/gotd.cli.yaml whoami
```

Для входа отсканируй QR своим Telegram. В приложении открой «Настройки → Устройства → Подключить устройство». Релизный `tg` поддерживает вход с QR и собственные Telegram API ID и hash через `tg init --app-id … --app-hash …`.

По умолчанию отправка без адресата идёт в «Избранное» этого аккаунта. Чтобы задать другой адрес, укажи `TELEGRAM_MCP_OWNER_PEER=@username` в `.env` и выполни `docker compose up -d`. Инструменты принимают `@username`, `me` или `id:<число>` из списка чатов.

### Подключение MCP-клиента

1. Добавь приватный MCP с OAuth по адресу `https://<твой-домен>/mcp`.
2. Открой страницу согласия, проверь клиент и права, затем найди идентификатор запроса и сгенерируй код.

   ```sh
   docker compose exec -T telegram-mcp telegram-mcp-admin pending
   docker compose exec -T telegram-mcp telegram-mcp-admin approve-code FLOW_ID
   ```

3. Введи код на странице согласия. Код действует десять минут.

Динамическая регистрация поддерживает callback ChatGPT. Для другого клиента задай `TELEGRAM_MCP_STATIC_CLIENTS='{"my-agent":["https://agent.example/oauth/callback"]}'` в `.env`, пересоздай контейнер и настрой клиент на PKCE S256. В качестве OAuth resource укажи полный адрес `/mcp`. Запрашивай права под нужную задачу, например `telegram:read` для чтения.

```sh
docker compose exec -T telegram-mcp telegram-mcp-admin grants
docker compose exec -T telegram-mcp telegram-mcp-admin revoke GRANT_ID
```

Для действий, которые требуют подтверждения, открой выданную ссылку в том же браузере, где одобрял OAuth-подключение. Если права меняются, переподключи MCP и выбери их заново.

## Как это устроено

```text
MCP-клиент → HTTPS-прокси → FastAPI / FastMCP → gotd/cli (tg) → Telegram MTProto
                              │
                              └─ volume: OAuth SQLite, Telegram-сессия, кэш, медиа
```

- `telegram_mcp/app.py` поднимает MCP-транспорт и проверяет OAuth-токены и права. `oauth.py` реализует OAuth, а `admin.py` управляет кодами согласия и отзывом подключений.
- `tools.py` валидирует аргументы, запускает фиксированные команды `tg` под общей блокировкой и читает JSON-ответы. `operations.py` добавляет операции с сообщениями, чатами и профилем.
- `access.py` выдаёт временные ссылки на вложения и обрабатывает подтверждения. `media_read.py` и `media_actions.py` работают с файлами и расшифровкой.
- Dockerfile скачивает gotd/cli v0.11.0, проверяет SHA-256 и запускает приложение от непривилегированного пользователя. Сессия появляется в новом volume после твоего входа. Храни volume приватно, сохраняй его при обновлении и используй резервную копию для переноса собственной установки.

| `TELEGRAM_MCP_STAGE` | Доступные возможности |
| --- | --- |
| 0 | Список чатов, история, поиск, контекст, отправка текста |
| 1 | Плюс контакты, сведения о чатах, чтение и скачивание вложений |
| 2 | Плюс ответы, пересылка, реакции, файлы, альбомы и расшифровка |
| 3 | Плюс редактирование, удаление с подтверждением, управление чатами и профилем |

Для расшифровки добавь собственный `OPENAI_API_KEY` или `POLZA_API_KEY` в `.env`. Явный вызов расшифровки передаёт выбранное медиа соответствующему провайдеру. Остальные функции работают без этих ключей.

Тесты с подставным Telegram CLI запускаются командой `uv run --locked --extra test pytest -q`.

## Лицензии

Код Telegram MCP и установщик CLI распространяются по [MIT](LICENSE). Два скрипта транскрибации распространяются по [Apache 2.0](deploy/transcribe/LICENSE). Их происхождение и изменения описаны в [уведомлениях о сторонних компонентах](THIRD_PARTY_NOTICES.md).
