"""Root entry point for BotHost and other file-based Python runners."""

if __name__ == "__main__":
    try:
        from santa.__main__ import main
    except ModuleNotFoundError as exc:
        if exc.name not in {"cryptography", "dotenv", "aiogram", "aiohttp"}:
            raise
        raise SystemExit(
            f"Нет пакета {exc.name}. Установите зависимости в образе через "
            "python -m pip install -r requirements.txt. На BotHost выполните новый деплой с Dockerfile."
        ) from None
    main()
