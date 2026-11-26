# Сторонние компоненты

Приложение создано с нуля в этом репозитории. Ранее написанный продуктовый код отсутствовал. Все демонстрационные тексты синтетические, реальные письма/протоколы не предоставлены. Логотип и интерфейс выполнены кодом, без заимствованных изображений. Образ аватара — собственная CSS-анимация, без лица или голоса реального человека.

Основные прямые компоненты и заявляемые upstream-лицензии (перед публичной поставкой сверить LICENSE именно закреплённой версии):

| Компонент | Назначение | Лицензия upstream |
|---|---|---|
| Python | Backend runtime | PSF |
| FastAPI, SQLAlchemy, Alembic | API, ORM, миграции | MIT |
| Uvicorn, Starlette, HTTPX | ASGI / HTTP | BSD-3-Clause |
| Pydantic, pydantic-settings | Валидация | MIT |
| cryptography | Шифрование | Apache-2.0 / BSD-3-Clause |
| psycopg | PostgreSQL | LGPL-3.0-only (psycopg 3.3.9) |
| PostgreSQL | БД | PostgreSQL License |
| pyTelegramBotAPI | Bot API | GPL-2.0; учитывать условия распространения производных работ |
| caldav | Календарь | GPL-3.0-or-later OR Apache-2.0 (caldav 2.2.6; метаданные установленного пакета) |
| icalendar | iCalendar | BSD-2-Clause |
| APScheduler | Планировщик | MIT |
| pypdf | PDF | BSD-3-Clause |
| python-docx | DOCX | MIT |
| Beautiful Soup | HTML → текст | MIT |
| React, Vite, Tailwind, Lucide | Интерфейс | MIT; Lucide также ISC для части иконок |
| TypeScript, Playwright | Типизация, браузерные тесты | Apache-2.0 |
| Pytest | Тесты | MIT |
| Nginx | Reverse proxy / static | BSD-2-Clause |
| PyAV 16.1.0 | Декодирование аудио STT | Метаданные и лицензии включённых FFmpeg-компонентов проверяются отдельно; см. инвентаризацию |
| Faster-Whisper 1.2.1 (опциональная установка) | Дополнительный STT | MIT; лицензия весов отдельно |

Точные Python-версии зафиксированы в `backend/requirements.lock`, npm — в `frontend/package-lock.json`. Метаданные всех установленных Python-компонентов (включая optional STT) и npm lock выгружены в [docs/DEPENDENCIES.json](docs/DEPENDENCIES.json); воспроизведение: `.venv/bin/python scripts/dependency-inventory.py`. Неполные метаданные требуют проверки LICENSE конкретного пакета. Инвентаризация не является юридическим заключением об условиях распространения.

## Внешние сервисы

OpenRouter, OpenAI-compatible API, Ollama — заменяемые LLM-провайдеры. Рабочая LLM не выбрана; модельные веса не включены в репозиторий. Для локального STT предусмотрена Systran/faster-whisper-base, отдельная загрузка весов Whisper. Лицензия модели определяется её поставщиком. Telegram, IMAP/SMTP-сервисы, CalDAV/Яндекс, Recall.ai — собственные условия, лимиты и тарифы провайдеров. Аккаунты и ключи не включены.

## Документация, использованная для видеоадаптера

- https://docs.recall.ai/reference/bot_create — создание и настройки бота.
- https://docs.recall.ai/docs/meeting-agents-share-and-control-an-agents-webpage-via-camera-or-screenshare — вывод страницы в камеру.
- https://docs.recall.ai/reference/bot_send_chat_message_create — сообщение в чат.
- https://docs.recall.ai/docs/download-schemas — загрузка транскриптов.
- https://developers.zoom.us/docs/rtms/ — альтернативный вариант получения живых медиа.
- https://yandex.ru/dev/yandex-360/telemost/ru/ — API Яндекс Телемоста.

Лицензии, цены и наличие API не означают проверенную интеграцию. Состояние реальных подключений описано в STATUS.md.
