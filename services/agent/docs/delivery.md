# Сборка и доставка Agent

GitHub Actions запускает `Verify agent` для pull request и каждого push в `main`. Задача собирает исполняемый JAR на JDK 25, прогоняет Maven-тесты и проверяет контейнер запросом `POST /steps` на синтетической фикстуре S6 с FakeLLM. [Workflow](../../../.github/workflows/agent.yml)

После успешной проверки push в `main` публикует тот же образ Linux amd64 в `ghcr.io/wittiden/bbagent-agent:<полный SHA коммита>`. Итог задачи `Publish agent image` содержит ссылку по digest. Владелец репозитория может добавить обязательную проверку `Verify agent` к правилам ветки `main` и проверить права чтения пакета для команды и среды запуска. [Публикация Docker-образов в GitHub Actions](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images)

## Локальная проверка

Из корня репозитория с JDK 25, Maven, Docker и Python 3 выполните:

```text
mvn -B -ntp -f services/agent/pom.xml clean verify
docker build -t bbagent-agent:local services/agent
docker run -d --rm --name bbagent-agent-smoke -p 127.0.0.1:18080:8080 -e SPRING_PROFILES_ACTIVE=test -e AGENT_SERVICE_TOKEN=local-dev-token bbagent-agent:local
python services/agent/scripts/smoke.py 18080
docker stop bbagent-agent-smoke
```

## Запуск в защищённом контуре

После согласования среды используйте digest из задачи публикации. Подготовьте существующую внутреннюю сеть Docker с доступом worker к агенту и агента к согласованной модели. Доставьте образ в контур через разрешённый реестр. Для доступа к закрытому пакету нужен доступ на чтение.

Передайте `OPENROUTER_API_KEY` и внутренний `AGENT_SERVICE_TOKEN` в окружении. Координатор использует тот же сервисный токен и вызывает `http://bbagent-agent:8080/steps` во внутренней сети.

```text
docker run -d --name bbagent-agent --restart unless-stopped --network bbagent-internal --env-file /secure/agent.env ghcr.io/wittiden/bbagent-agent@sha256:<digest>
```

Для приёмки запустите S1 и S4 через Celery worker и рабочую модель. Для отката замените контейнер предыдущим проверенным digest с тем же сетевым именем и конфигурацией и повторите эти сценарии. GitHub Actions доставляет артефакт в реестр. Выкатка в контур выполняется владельцем среды.
