# HetznerSniper

Небольшой монитор доступности Hetzner Cloud. Он проверяет выбранный тип сервера
и локацию каждые 30 секунд и отправляет сообщения в Telegram при запуске и при
появлении доступности. Серверы автоматически не создаются.

## Настройка

1. Создайте Hetzner Cloud API token с правом чтения и Telegram-бота.
2. Узнайте `TELEGRAM_CHAT_ID` получателя сообщений.
3. Скопируйте `.env.example` в `.env` и заполните секреты и chat ID. Пример уже
   настроен на `CX33` в `hel1`.

Переменные окружения:

| Переменная | Назначение |
| --- | --- |
| `HETZNER_API_TOKEN` | Hetzner Cloud API token |
| `SERVER_TYPE` | Тип сервера, например `CX33` |
| `LOCATION` | Локация, например `hel1` |
| `TELEGRAM_BOT_TOKEN` | Токен Telegram-бота |
| `TELEGRAM_CHAT_ID` | ID чата-получателя |

## Запуск

```powershell
Copy-Item .env.example .env
# Заполните значения в .env
docker compose up -d --build
```

При запуске контейнера бот отправит стартовое сообщение. Затем монитор будет
проверять доступность. Уведомление о доступности приходит при переходе из
недоступного состояния в доступное; состояние сохраняется в Docker volume
`sniper-state` между перезапусками.

Посмотреть логи:

```powershell
docker compose logs -f
```

Остановить контейнер:

```powershell
docker compose down
```

Токены и `TELEGRAM_CHAT_ID` храните в `.env`; файл `.env` исключён из Git.
