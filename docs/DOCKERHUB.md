# Agenda Famiglia

**Chi porta i bambini a scuola? Chi li ritira? Dove pranzano giovedì?**

Un'app web da ospitare in casa per organizzare la settimana dei figli. I genitori la decidono in pochi
minuti, nonni e babysitter vedono sul telefono solo quello che tocca a loro, con i promemoria.
Interfaccia **in italiano**, fuso orario Europe/Rome.

## Cosa fa

- Impegni fissi (scuola, sport); persone e luoghi decisi ogni settimana, poi pubblicati
- Link personale per chi aiuta, senza password, installabile come app
- Promemoria push: la sera prima, prima di ogni impegno e quando cambia qualcosa
- Buchi e conflitti in evidenza, eventi singoli, chiusure scolastiche
- Calendario ICS, API JSON, backup notturno di un unico file SQLite

## Prova in rete locale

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

Apri `http://IP-DEL-SERVER:48326/admin` e crea il primo accesso. Solo per la rete di casa.

## In produzione

Serve HTTPS (reverse proxy, per esempio SWAG) su un sottodominio dedicato.

| Variabile | A cosa serve |
|---|---|
| `BASE_URL` | Indirizzo pubblico, es. `https://agenda.example.it` |
| `SECRET_KEY` | Obbligatoria con https |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | Notifiche push |
| `VAPID_SUBJECT` | `mailto:` di contatto per le notifiche |
| `EINK_KEY`, `API_KEY` | Facoltative: display e-ink e API |
| `BACKUP_KEEP` | Quanti backup tenere (default 14) |
| `FORWARDED_ALLOW_IPS` | Reti del reverse proxy (default `127.0.0.1,172.16.0.0/12,10.0.0.0/8`) |

Chiavi VAPID: `docker compose run --rm agenda python -m app.cli gen-vapid`

- Porta interna: `8000`. Dati in `/data` (il container gira come utente `1000`).
- Controllo di salute e versione: `/healthz`.
- Architettura: `linux/amd64`.
- Tag: `latest` e versioni `AAAA.MM.GG-commit`.

## Codice sorgente

<https://github.com/zedred79/agenda-famiglia> · licenza MIT
