# Agenda Famiglia

App web da ospitare in casa per decidere chi porta i bambini, chi li ritira e con chi stanno.
I genitori preparano la settimana, chi aiuta vede i propri impegni sul telefono.
Interfaccia in italiano, fuso orario Europe/Rome, immagine Docker per `linux/amd64`.

<p>
  <img src="docs/screenshots/nonni-giorno.png" alt="Gli impegni di domani sul telefono" width="300">
  <img src="docs/screenshots/nonni-settimana.png" alt="La settimana sul telefono" width="300">
</p>

![Il pannello dei genitori: la settimana](docs/screenshots/genitori-settimana.png)

## 1. Prova in rete locale

Salva come `docker-compose.yml`:

```yaml
services:
  agenda:
    image: zedred/agenda-famiglia:latest
    restart: unless-stopped
    ports:
      - "48326:8000"
    environment:
      - TZ=Europe/Rome
      - BASE_URL=http://192.168.1.10:48326   # l'indirizzo del tuo server
    volumes:
      - agenda-data:/data

volumes:
  agenda-data:
```

```bash
docker compose up -d
docker compose exec agenda python -m app.cli seed   # facoltativo: famiglia di esempio
```

Apri `http://IP-DEL-SERVER:48326/admin` e crea il primo accesso.

## 2. Il problema dell'HTTPS

La prova qui sopra funziona in `http`, ma **non del tutto**. Telefoni e browser consentono alcune funzioni
solo ai siti in HTTPS con un certificato valido:

| Funzione | `http://IP:porta` | HTTPS |
|---|---|---|
| Pannello dei genitori e pagine personali | sì | sì |
| Notifiche push | **no** | sì |
| Installazione come app sul telefono | **no** | sì |
| Consultazione offline | **no** | sì |

Inoltre in `http` password e link personali viaggiano in chiaro, e fuori casa l'indirizzo locale non è
raggiungibile. Un certificato autofirmato non risolve: il browser non lo considera valido.

Servono quindi:

- un **dominio** (anche un DNS dinamico) che punti all'IP di casa;
- la **porta 443** del router inoltrata al server (anche la 80, se il certificato si convalida via HTTP);
- un **reverse proxy** che gestisca il certificato.

Queste istruzioni usano **[SWAG](https://github.com/linuxserver/docker-swag)** di LinuxServer.io (nginx con
certificati Let's Encrypt automatici). Per installarlo segui la
[sua documentazione](https://docs.linuxserver.io/general/swag/).

L'app vuole un **sottodominio tutto suo** (`agenda.tuodominio.it`), non una sottocartella.

## 3. Installazione con SWAG

Parti da SWAG già funzionante. Il certificato deve comprendere il sottodominio `agenda`
(`SUBDOMAINS=agenda,...` oppure `wildcard`).

**a. La rete di SWAG.** Trova il nome e la sottorete:

```bash
docker network ls
docker network inspect NOME-RETE -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
```

**b. `docker-compose.yml`** in una cartella nuova (non serve pubblicare porte):

```yaml
services:
  agenda:
    image: zedred/agenda-famiglia:latest
    container_name: agenda-famiglia      # il nome usato nel file di SWAG
    restart: unless-stopped
    env_file: .env
    environment:
      - TZ=Europe/Rome
    volumes:
      - ./data:/data
    networks:
      - swag

networks:
  swag:
    external: true
    name: swag_default                   # il nome trovato al punto a
```

**c. `.env`** nella stessa cartella:

```ini
BASE_URL=https://agenda.tuodominio.it
SECRET_KEY=
VAPID_PUBLIC_KEY=
VAPID_PRIVATE_KEY=
VAPID_SUBJECT=mailto:tu@example.it
```

```bash
mkdir -p data && sudo chown -R 1000:1000 data                      # il container gira come utente 1000
python3 -c "import secrets; print(secrets.token_urlsafe(48))"      # copia in SECRET_KEY
docker compose run --rm agenda python -m app.cli gen-vapid         # copia le due chiavi VAPID
docker compose up -d
```

Se la sottorete di SWAG comincia con `192.168.` (e non con `172.` o `10.`), aggiungi al `.env`, con la tua
sottorete: `FORWARDED_ALLOW_IPS=127.0.0.1,192.168.48.0/20`

**d. Il file di configurazione di SWAG.** Salvalo come
`swag/config/nginx/proxy-confs/agenda.subdomain.conf`:

```nginx
## Agenda Famiglia — copiare in swag/config/nginx/proxy-confs/agenda.subdomain.conf
## Il container deve stare nella stessa rete docker di SWAG con nome agenda-famiglia.

server {
    listen 443 ssl;
    listen [::]:443 ssl;

    server_name agenda.*;

    include /config/nginx/ssl.conf;

    client_max_body_size 2m;

    location / {
        include /config/nginx/proxy.conf;
        include /config/nginx/resolver.conf;
        set $upstream_app agenda-famiglia;
        set $upstream_port 8000;
        set $upstream_proto http;
        proxy_pass $upstream_proto://$upstream_app:$upstream_port;
    }
}
```

```bash
docker restart swag
```

**e. Controlli.** `https://agenda.tuodominio.it/healthz` deve rispondere `"status":"ok"`. Poi, dal telefono
**su rete mobile**, apri `https://agenda.tuodominio.it/admin/benvenuto`: **non** deve comparire il modulo per
creare l'accesso. Se compare, ferma l'app e ricontrolla la sottorete.

**f. Primo accesso:**

```bash
docker compose exec agenda python -m app.cli create-admin --email tu@example.it --name Mamma
```

## 4. Come si usa

1. In **Persone e luoghi** inserisci bambini, adulti e indirizzi.
2. In **Impegni fissi** inserisci scuola, sport e le altre attività.
3. In **Organizza** scegli, giorno per giorno, chi porta, chi ritira e dove; poi **Pubblica e avvisa**.
4. Manda a ogni persona il suo **link personale**: lo apre sul telefono, installa l'app e attiva i promemoria.

Il link personale vale come una chiave: chi lo ha vede quella pagina. Puoi rigenerarlo in Persone e luoghi.

## 5. Aggiornamenti e backup

```bash
docker compose exec agenda python -m app.cli backup   # c'è anche un backup automatico ogni notte
docker compose pull && docker compose up -d
```

I backup sono in `/data/backups`.

Dettagli e ripristino: [deploy/README.md](deploy/README.md).

## Sviluppo

```bash
python3.15 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

Note tecniche: [docs/SVILUPPO.md](docs/SVILUPPO.md).

## Licenza

[MIT](LICENSE).
