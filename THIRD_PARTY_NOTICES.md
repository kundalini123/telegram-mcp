# Сторонние компоненты

- `deploy/transcribe/transcribe_diarize.py` и `deploy/transcribe/transcribe_polza_conversation.py` взяты из навыка `transcribe`, который распространяется по [Apache 2.0](deploy/transcribe/LICENSE). В `transcribe_diarize.py` для модели `gpt-transcribe` убран параметр `chunking_strategy`.
- Dockerfile и установщик CLI скачивают `tg` из [официального релиза gotd/cli v0.11.0](https://github.com/gotd/cli/releases/tag/v0.11.0). Проект распространяется по [MIT](https://github.com/gotd/cli/blob/v0.11.0/LICENSE). Бинарник скачивается на шаге сборки или установки.
