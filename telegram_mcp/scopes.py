"""Permissions shared by OAuth consent and MCP tool authorization."""

LABELS = {
    "telegram:read": "читать переписки",
    "telegram:send": "отправлять сообщения в Telegram",
    "telegram:directory": "читать профили, контакты и сведения о чатах",
    "telegram:media": "получать фотографии и вложения",
    "telegram:compose": "отправлять вложения, отвечать и пересылать сообщения",
    "telegram:transcribe": "передавать выбранное медиа на расшифровку",
    "telegram:manage": "редактировать сообщения и управлять списком чатов",
    "telegram:admin": "управлять чатами, участниками, приглашениями и профилем",
}
STAGE_SCOPES = {
    0: frozenset(("telegram:read", "telegram:send")),
    1: frozenset(("telegram:directory", "telegram:media")),
    2: frozenset(("telegram:compose", "telegram:transcribe")),
    3: frozenset(("telegram:manage", "telegram:admin")),
}


def scopes_for_stage(stage: int) -> frozenset[str]:
    return frozenset(scope for level, scopes in STAGE_SCOPES.items() if level <= stage for scope in scopes)
