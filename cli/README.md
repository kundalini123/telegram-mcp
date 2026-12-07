# Telegram CLI

Самостоятельная версия для терминала. Использует тот же gotd/cli v0.11.0, что и Telegram MCP. Работает с твоим Telegram-аккаунтом через MTProto.

На macOS и Linux запусти `sh install.sh`. Установщик скачает официальный релиз, сверит SHA-256 и положит бинарник в `~/.local/bin/tg`. Если уже есть команда `tg` по этому пути, укажи отдельный каталог, например `sh install.sh ./bin`. Для Windows можно скачать готовый `tg.exe` из [релиза gotd/cli](https://github.com/gotd/cli/releases/tag/v0.11.0).

```sh
~/.local/bin/tg init
~/.local/bin/tg login
~/.local/bin/tg whoami
~/.local/bin/tg chats list --limit 10
~/.local/bin/tg history @username --limit 10
```

При входе отсканируй QR своим Telegram через «Настройки → Устройства → Подключить устройство». Примеры отправки, если она нужна:

```sh
~/.local/bin/tg send --peer @username "Привет!"
~/.local/bin/tg upload --peer @username --type file ./document.pdf
```

Конфигурация и сессия создаются при входе на твоём устройстве. Путь к конфигурации показывает `tg --help`.

Установщик распространяется по MIT. Лицензия gotd/cli указана в [репозитории проекта](https://github.com/gotd/cli/blob/v0.11.0/LICENSE).
