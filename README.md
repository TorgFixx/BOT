# AMD Dashboard — Инструкция деплоя на Render

## Шаги

1. Залей папку на GitHub (новый репозиторий)

2. Зайди на render.com → New → Web Service → подключи репо

3. Настройки:
   - Build Command: pip install -r requirements.txt
   - Start Command: gunicorn server:app --bind 0.0.0.0:$PORT --workers 1 --threads 4
   - Environment Variable: ANTHROPIC_API_KEY = (твой ключ с console.anthropic.com)

4. Deploy → через 2-3 минуты сайт готов

## Получить API ключ Anthropic
https://console.anthropic.com/settings/keys
