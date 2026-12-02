# Agenda Famiglia

**Chi porta i bambini a scuola? Chi li ritira? Dove pranzano giovedì?**

Un'app web da ospitare in casa per organizzare la settimana dei figli. I genitori la decidono in
pochi minuti, nonni e babysitter vedono sul telefono solo quello che tocca a loro, con i promemoria.

## Per chi accompagna

Un link personale, nessuna password. Si installa come app e funziona anche offline.

<p>
  <img src="docs/screenshots/nonni-giorno.png" alt="Gli impegni di domani, con il primo in grande" width="300">
  <img src="docs/screenshots/nonni-settimana.png" alt="La settimana di chi accompagna" width="300">
</p>

## Per i genitori

Un pannello per decidere la settimana giorno per giorno, con i buchi e i conflitti in evidenza.

![La settimana: chi fa cosa, per ogni bambino](docs/screenshots/genitori-settimana.png)

![Organizza: persone e luoghi, giorno per giorno](docs/screenshots/genitori-organizza.png)

## Cosa fa

- **Impegni fissi, persone no.** Scuola e sport si ripetono; chi fa cosa si decide ogni settimana.
  "Copia settimana scorsa" fa la maggior parte del lavoro.
- **Bozza e pubblicazione.** Chi aiuta non vede nulla finché la settimana non è pronta.
- **Promemoria push**: la sera prima, poco prima di ogni impegno e subito se cambia qualcosa.
- **Percorso con un tocco** verso scuola, palestra o casa dei nonni.
- **Imprevisti, eventi singoli e chiusure scolastiche** (anche importate da un file `.ics`).
- **Calendario ICS** personale, API JSON per Home Assistant e per un display e-ink.
- **I dati restano a casa tua**: un solo container, un file SQLite, backup ogni notte.

L'interfaccia è **solo in italiano** e il fuso orario previsto è Europe/Rome.

## Provala in due minuti

Serve Docker (immagine per `linux/amd64`). Salva questo come `docker-compose.yml`:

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
docker compose exec agenda python -m app.cli seed   # facoltativo: una famiglia di esempio
```

Apri `http://IP-DEL-SERVER:48326/admin` e crea il primo accesso.

Questa prova è **solo per la rete di casa**. Notifiche e installazione come app richiedono HTTPS.

## Installazione vera

Dietro un reverse proxy con HTTPS (le istruzioni usano [SWAG](https://docs.linuxserver.io/general/swag/)),
su un sottodominio dedicato: segui [deploy/README.md](deploy/README.md).

## Sviluppo

```bash
python3.15 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

Python, FastAPI, SQLAlchemy, SQLite, Jinja2 e HTMX, senza passi di build per il frontend.
Come funziona dentro: [docs/SVILUPPO.md](docs/SVILUPPO.md).

## Licenza

[MIT](LICENSE).
