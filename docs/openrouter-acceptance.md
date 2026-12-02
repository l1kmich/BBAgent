# Приёмка BBAgent с OpenRouter

Один ключ `OPENROUTER_API_KEY` из `.env` обслуживает все модельные запросы синтетического стенда.

| Назначение | Модель OpenRouter |
|---|---|
| Исполнитель и OCR | `qwen/qwen3.5-9b` |
| Проверяющий | `google/gemma-4-26b-a4b-it` |
| Эмбеддинги правил | `intfloat/multilingual-e5-large`, 1024 измерения |
| Распознавание речи | `openai/whisper-large-v3` |
| Озвучивание | `qwen/qwen3-tts-1.7b`, голос `serena` |

Запускайте команды из корня репозитория. Переменные `BBAGENT_ACCEPTANCE_USERNAME`, `BBAGENT_ACCEPTANCE_PASSWORD` и `BBAGENT_ACCEPTANCE_TEST_OTP` относятся к синтетической учётной записи.

```sh
docker compose -p bbagent-or-check -f docker-compose.yml -f docker-compose.acceptance.yml -f docker-compose.openrouter.yml up -d --build --wait web coordinator_worker voice
python services/web/e2e/release_acceptance.py --project bbagent-or-check --runtime openrouter --hardware "OpenRouter API, Docker Compose" --sign-repeat --output artifacts/openrouter.json
docker compose -p bbagent-or-check -f docker-compose.yml -f docker-compose.acceptance.yml -f docker-compose.openrouter.yml exec -T knowledge python -m knowledge.evaluate_retrieval --split acceptance
```

Для контрольного прогона FakeLLM используйте первые два Compose-файла и `--runtime fake`. Python-раннер использует `httpx`. Он сохраняет JSON и HTML с результатами, p50, p95, количеством запросов, известными токенами и исходами проверки. Параметр `--api-tariffs` принимает JSON с тарифами `input`, `output` и `cached` за миллион токенов по ID модели. `--fixed-run-cost` включает отдельно измеренные расходы, например заполнение эмбеддингов. Для подписания используйте свежий синтетический стенд: успешный прогон меняет его баланс.

Сравнивайте `AGENT_VERIFIER_MODE=OFF|ALL|SELECTIVE` на отдельных запусках с одним набором сценариев. `OFF` выводит шаблон из подтверждённых фактов. `KNOWLEDGE_SEARCH_MODE=lexical` включает поиск по ID и словам. Оба переключателя применяются при пересоздании соответствующих контейнеров.

Agent отправляет минимизированный текст и маскирует распознанные реквизиты. Проверяющий получает только кандидат и цитируемые факты. Для распознавания изображений и речи OpenRouter получает сами файлы, а для озвучивания — текст ответа. На этом стенде используйте синтетические материалы. Модельные запросы требуют маршруты Zero Data Retention. [Маршрутизация OpenRouter](https://openrouter.ai/docs/guides/routing/provider-selection)

## Проверки 2 декабря 2026 года

- Agent обработал синтетический запрос о подтверждении платежа. Qwen использовал 2 323 входных и 108 выходных токенов за 2 734 мс. Gemma использовала 362 входных и 106 выходных токенов за 2 078 мс и вернула `approve`. Agent опубликовал ответ с источником.
- OpenRouter вернул 1024-мерный вектор для контрольной фразы. Сравнение качества поиска по всему набору осталось без результата из-за таймаутов API эмбеддингов.
- OCR извлёк `123.00 BYN` из синтетического изображения. Синтетическая фраза прошла озвучивание и распознавание через OpenRouter.
- `mvn verify`, компонентные тесты Voice и Web, сборка Web и проверка конфигурации Compose прошли. Итоговый сквозной прогон остановился из-за сетевых таймаутов Docker Desktop, включая DNS внутри контейнера. Общую задержку и стоимость на 1 000 сценариев пока не измерили.
