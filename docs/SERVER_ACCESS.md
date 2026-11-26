# Доступ к собственному серверу

Развёртывание описано в DEPLOYMENT.md. Для native-варианта доступны scripts/install-native-server.sh, scripts/setup-native-server.py и scripts/backup-native-server.sh. Перед запуском проверьте пути, порты и конфигурацию под свой сервер.

Пример приватного доступа через SSH-туннель:

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8180:127.0.0.1:8180 USER@HOST
```

После подключения откройте http://127.0.0.1:8180. Создайте собственные секреты .env и храните резервные копии вместе с ключом шифрования отдельно от публичного репозитория. Реальные адреса и учётные данные не включены в поставку.

## Стенд для жюри

Публичный HTTPS: https://executive.109-245-66-196.sslip.io. Отдельный экземпляр `/mnt/executive/jury`, PostgreSQL-роль и база executive_jury, API 18110 и nginx 8181 только loopback. Службы executive-jury-api и executive-jury-web enabled; публичного worker нет. Реквизиты: локально data/private/jury-access.txt, на сервере jury/.local-access.txt. Секретов провайдеров в экземпляре нет. Демо-часы — 19 декабря, внешние действия выключены. Подробности ограничений: PUBLIC_DEMO.md.
