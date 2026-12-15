# Сторонние компоненты

- `deploy/transcribe/transcribe_diarize.py` и `deploy/transcribe/transcribe_polza_conversation.py` взяты из навыка `transcribe`, который распространяется по [Apache 2.0](deploy/transcribe/LICENSE). В `transcribe_diarize.py` для модели `gpt-transcribe` убран параметр `chunking_strategy`.
- Установщик скачивает `tg-upstream` из [официального релиза gotd/cli v0.11.0](https://github.com/gotd/cli/releases/tag/v0.11.0). Клиент `tg` собран из [того же исходного кода](https://github.com/gotd/cli/tree/ed990651fb1dfbf7c18b6f8fe611f40baadfa970) с изменениями в `cli/video.patch` и `cli/video/`. Они добавляют обработку параметров видео при отправке и чтении истории. Вход остаётся в официальном клиенте. Лицензия gotd/cli — [MIT](cli/LICENSE.gotd).
