# Agenda Famiglia — installazione sul server

Sul server servono solo i file di questa cartella: `docker-compose.yml`, `.env` (da `.env.example`),
`aggiorna.sh` e il file per SWAG. Il codice no: l'immagine arriva da Docker Hub (`zedred/agenda-famiglia`).

## Prova veloce in rete locale (senza SWAG)

Basta `docker-compose.lan.yml`: niente `.env`, niente chiavi, i dati in un volume Docker.

```bash
# nel file metti l'IP del server in BASE_URL, poi:
docker compose -f docker-compose.lan.yml up -d
docker compose -f docker-compose.lan.yml exec agenda python -m app.cli seed   # facoltativo: famiglia di esempio
```

Apri `http://IP-DEL-SERVER:48326/admin`: al primo avvio compare "Benvenuto", dove crei il tuo accesso. Senza HTTPS non funzionano notifiche push e installazione
come app: si provano dopo, con l'installazione completa qui sotto. Per buttare via la prova:
`docker compose -f docker-compose.lan.yml down -v`.

## Prima installazione (dietro SWAG, sottodominio)

L'app vuole un sottodominio tutto suo (`agenda.tuodominio.it`), non una sottocartella
(`tuodominio.it/agenda`): i link, l'app installabile e le notifiche partono dalla radice. Avere un
dominio a sé tiene anche separati cookie e notifiche dalle altre app dietro SWAG.

### 1. DNS

`agenda.tuodominio.it` deve puntare all'IP di casa. Se c'è già un record `*` (wildcard), va bene così.
Prova: `ping agenda.tuodominio.it` risponde con il tuo IP pubblico.

### 2. Certificato di SWAG

Nel compose di SWAG:
- con `SUBDOMAINS=...` aggiungi `agenda` all'elenco (es. `SUBDOMAINS=nextcloud,agenda`);
- con `SUBDOMAINS=wildcard` (validazione DNS) non c'è niente da fare.

Poi `docker compose up -d swag` e nei log (`docker logs swag`) aspetta "Server ready".

### 3. Rete di SWAG

```bash
docker network ls                                         # nome della rete di SWAG
docker network inspect NOME-RETE -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
```

- Il nome va in `SWAG_NETWORK_NAME` nel `.env` (passo 4).
- La sottorete deve cominciare con `172.` o `10.`: l'app si fida di chi le dice "questo è l'IP vero
  del visitatore" solo da quelle reti. Se invece è `192.168.x`, aggiungila a `FORWARDED_ALLOW_IPS` nel
  `.env` (riga commentata in `.env.example`), altrimenti chiunque da internet risulta "di casa".

### 4. L'app

```bash
mkdir -p ~/agenda-famiglia && cd ~/agenda-famiglia
# copia qui da deploy/: docker-compose.yml, .env.example, aggiorna.sh, agenda.subdomain.conf.sample
mkdir -p data && sudo chown -R 1000:1000 data             # il container gira come utente 1000
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"    # → SECRET_KEY
docker compose run --rm agenda python -m app.cli gen-vapid       # → VAPID_PUBLIC_KEY e VAPID_PRIVATE_KEY
```

Nel `.env`: `BASE_URL=https://agenda.tuodominio.it` (senza `/` finale), `SECRET_KEY`, le chiavi VAPID,
`VAPID_SUBJECT=mailto:` con la tua email, `SWAG_NETWORK_NAME`. Lascia commentate le `ports` in
`docker-compose.yml`: si entra solo da SWAG. Poi:

```bash
docker compose up -d
docker compose ps                                         # dopo ~20 s: (healthy)
```

### 5. SWAG verso l'app

```bash
cp agenda.subdomain.conf.sample /percorso/swag/config/nginx/proxy-confs/agenda.subdomain.conf
docker restart swag
```

### 6. Primo accesso

Prima controlla che dall'esterno non si possa creare: col telefono **su rete mobile** (Wi-Fi spento)
apri `https://agenda.tuodominio.it/admin/benvenuto`. Deve dire "Per sicurezza il primo accesso si crea
dalla rete di casa", senza modulo. Se invece compare il modulo, ferma tutto (`docker compose stop`) e
ricontrolla il passo 3.

Passando dal dominio l'app vede il tuo IP pubblico anche se sei a casa, quindi crea l'accesso da riga
di comando:

```bash
docker compose exec agenda python -m app.cli create-admin --email tu@example.it --name Mamma
```

### 7. Verifica

- `https://agenda.tuodominio.it/healthz` → `{"status":"ok","version":"…"}`
- Login su `/admin`, poi apri un link personale da Persone e luoghi.
- Dal telefono: attiva i promemoria e installa l'app dal link personale (funzionano solo con HTTPS).

La prova in rete locale (`docker-compose.lan.yml`) usa un volume suo: la produzione parte con un
database vuoto. Quando hai finito di provare: `docker compose -f docker-compose.lan.yml down -v`.

## Aggiornare

```bash
./aggiorna.sh
```

Fa un backup del database, scarica l'ultima immagine, riavvia (le migrazioni partono da sole) e
controlla che il container risponda. La versione in uso si vede su `https://…/healthz`.

Per tornare a una versione precedente: in `.env` metti `AGENDA_TAG=<versione>` (l'elenco è su
Docker Hub) e lancia `docker compose up -d`; se serve, ripristina un backup (sotto).

## Backup e ripristino

Ogni notte alle 03:15 un backup in `data/backups` (ne restano `BACKUP_KEEP`). A mano:
`docker compose exec agenda python -m app.cli backup`.

Ripristino:
```bash
docker compose stop
cp data/backups/agenda-AAAAMMGG-HHMMSS.db data/agenda.db
rm -f data/agenda.db-wal data/agenda.db-shm
docker compose start
```
