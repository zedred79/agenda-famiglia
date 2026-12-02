# Agenda Famiglia — note tecniche

Web app self-hosted per organizzare la settimana dei figli: chi li porta, chi li ritira,
con chi pranzano e stanno il pomeriggio, sport ed eventi singoli. Principio: **gli impegni sono fissi, le
persone no** — chi fa cosa si decide ogni settimana (di solito la domenica) e poi si pubblica.

## Stack

Python 3.15 · FastAPI · SQLAlchemy 2.1 + Alembic · SQLite · Jinja2 + HTMX 4 · python-dateutil (RRULE)
· pywebpush (VAPID) · APScheduler 3.11 · icalendar · pytest.

## Sviluppo

```bash
python3.15 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest

export DATABASE_URL=sqlite:///./data/agenda.db
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli seed          # famiglia di esempio
.venv/bin/uvicorn app.main:app --reload
```

## Pubblicazione e produzione

- Su questa macchina: `scripts/publish.sh` esegue i test, costruisce l'immagine, la prova e la
  pubblica su Docker Hub come `zedred/agenda-famiglia:<AAAA.MM.GG-commit>` e `:latest`.
- Sul server: solo i file di `deploy/` (vedi [deploy/README.md](../deploy/README.md)); per aggiornare `./aggiorna.sh`.

## Deploy da sorgente (dietro SWAG)

```bash
cp .env.example .env                       # compilare SECRET_KEY, EINK_KEY
docker compose run --rm agenda python -m app.cli gen-vapid   # incollare le chiavi in .env
docker compose up -d --build
docker compose exec agenda python -m app.cli create-admin --email mamma@example.it --name Mamma
```

- Copiare `agenda.subdomain.conf.sample` in `swag/config/nginx/proxy-confs/agenda.subdomain.conf`.
- Il container sta sulla rete docker esterna `swag`; i dati sono in `./data` (montato su `/data`).
- Senza SWAG, in locale: `docker compose -f docker-compose.yml -f docker-compose.local.yml up --build`
  (espone la porta 8000).

## Motore dell'agenda

`app/agenda.py` → `build_agenda(data, date_from, date_to)` è logica pura su un'istantanea del DB.

- Ricorrenze RRULE in ora locale (16:45 resta 16:45 dopo il cambio d'ora); `starts_at` è un datetime
  con fuso Europe/Rome.
- Chiusure `school_only` sospendono le activity di tipo `school`, `meal` e `afternoon`;
  sport, visite e altro restano. Gli eventi singoli non vengono mai sospesi.
- Assegnatario: l'`Assignment` di quel compito in quella data, altrimenti nessuno (= buco). Non esistono
  assegnatari fissi né regole per giorno della settimana.
- **Pranzo e pomeriggio non hanno un luogo fisso**: il luogo si sceglie data per data (`ActivityDay`), come
  la **mensa**, che è una scelta esplicita solo per il pranzo. In mensa il pranzo è un solo compito
  "Mensa" e gli altri compiti di quel pranzo (es. "lo riprende") non servono. Un luogo non deciso conta
  come cosa da decidere, come un compito senza persona (`needs_decision`).
- **Dopo un ritiro** senza "poi" esplicito il bambino va al pranzo o al pomeriggio di quel giorno se
  iniziano entro un'ora ("Ritira Marco a scuola · Poi: Casa della nonna"), altrimenti a casa sua.
- Le settimane sono in **bozza** finché non esiste un `WeekPlan`, poi **pubblicate**. Con
  `drafts=False` (vista personale, notifiche, feed ICS, e-ink, API personale) le assegnazioni delle
  settimane in bozza non contano.
- Gli `Override` sono solo imprevisti di una data: annullato, orario cambiato, nota.
- Conflitto: stessa persona, stesso giorno, luoghi diversi a meno di N minuti (default 20,
  `CONFLICT_MINUTES`), intervalli "stay" compresi. Due compiti dello stesso bambino non sono mai in
  conflitto (chi li fa si sposta con lui).
- "Copia settimana scorsa" (`app/services.copy_previous_week`) riempie solo i compiti ancora da decidere,
  dai giorni non passati, con chi faceva lo stesso compito sette giorni prima (anche se l'attività ha
  cambiato versione: si confrontano bambino, attività, tipo e giorno). Copia prima i luoghi del giorno
  e la mensa, poi le persone. Salta le persone disattivate.

## Vista helper (`/p/{token}`)

- Tab **Oggi · Domani · Settimana**; ogni persona vede solo i propri compiti.
- I compiti uguali per più bambini diventano una riga ("Ritira Marco e Sara a scuola"); pranzo +
  pomeriggio dello stesso bambino diventano "Pranzo e pomeriggio con Marco, fino alle 17".
- PWA: manifest per persona (`/p/{token}/manifest.webmanifest`), service worker servito da `/sw.js`.
  L'ultima pagina vista resta consultabile offline con l'indicazione "Sei offline · aggiornato alle HH:MM".
  Installazione e notifiche richiedono HTTPS (SWAG) oppure `localhost`.
- La schermata "Ricevi i promemoria" registra la subscription push (`POST /p/{token}/push/subscribe`);
  l'invio delle notifiche arriva con la fase 5.
- Il token è confrontato in tempo costante; `Referrer-Policy: no-referrer` evita che finisca a Google Maps.

## Pannello admin (`/admin`)

- **Primo avvio**: finché non esiste un genitore con password, `/admin` porta alla pagina "Benvenuto"
  per creare il primo accesso; funziona solo da indirizzi della rete locale. In alternativa
  `python -m app.cli create-admin`. `X-Forwarded-For` è accettato solo dalle reti docker (SWAG),
  così da internet non si può fingere un indirizzo di casa.
- Login con email e password (argon2), cookie `HttpOnly; SameSite=Lax` (e `Secure` con `BASE_URL` https),
  CSRF su tutte le form, massimo 5 tentativi falliti in 15 minuti per IP e per email.
  Cambiare password chiude le altre sessioni.
- Con `BASE_URL` in https l'app non parte se `SECRET_KEY` non è impostata.
- **Settimana**: griglia per bambino con buchi, conflitti e imprevisti, eventi singoli, carico per persona.
  Un clic su una cella apre **Modifica compito** in un pannello laterale (HTMX 4, servito in locale).
- **Organizza** (`/admin/organizza`): la settimana giorno per giorno. Per ogni giorno le attività di ogni
  bambino in ordine di orario, ognuna con le sue tendine: dove (pranzo e pomeriggio, anche "Mensa"), chi
  porta, chi ritira/riprende, chi pranza o sta con lui; nelle tendine chi è già occupato o già con il
  bambino. Un solo "Salva" per tutta la settimana (o per il giorno), poi "Pubblica e avvisa". Di default,
  da venerdì in poi, apre la settimana dopo se è ancora in bozza.
- **Pianificare la settimana**: dalla settimana in corso un riquadro porta alla prossima finché è in bozza.
  In bozza: "decisi N compiti su M", **Copia settimana scorsa** e **Pubblica e avvisa** (ognuno riceve
  il riepilogo dei suoi compiti). Dopo la pubblicazione le modifiche sono subito visibili e il pulsante
  diventa "Rimanda il riepilogo".
- **Modifica compito**: disponibilità calcolata ("Disponibile", "Già con Marco", "Occupato 16:15–17:30"),
  "Da decidere", orario e nota della data, "Altra persona", "Non serve questa volta" / "Serve di nuovo".
  Per pranzo e pomeriggio c'è anche **Dove**: un luogo, "Mensa" (solo pranzo), "Da decidere" o
  "Altro luogo" (creato al volo); vale per tutta l'attività di quel giorno.
  **Salva e vai al prossimo da decidere** riapre il pannello sul buco successivo della settimana.
- **Persone e luoghi**: link personale (copia, QR, rigenera = revoca), stato dei promemoria, casa dei bambini.
  Ogni luogo ha indirizzo e link Google Maps facoltativo; senza link l'app apre la navigazione dall'indirizzo.
- Dopo un ritiro l'helper vede "Poi: …" con un secondo pulsante di percorso: di default la casa del
  bambino, oppure il luogo indicato nel compito (si imposta negli impegni fissi).

## Impegni fissi, eventi singoli, calendario scolastico

- **Impegni fissi** (`/admin/settimana-tipo`): attività per bambino con la ricorrenza in italiano
  ("Martedì e giovedì, 17:00–18:00"). Giorni a scelta, "ogni due settimane" o RRULE avanzata.
  Alla creazione si possono generare i compiti tipici (andata 15 minuti prima, ritiro alla fine…).
  I compiti dicono cosa c'è da fare e a che ora, non chi lo fa. Pranzo e pomeriggio non hanno luogo:
  i compiti tipici sono "pranzo con lui" / "sta con lui" e "lo riprende" (chi lo porta è chi lo ritira prima).
- **Lo storico non si riscrive.** Cambiare giorni, orari, luogo o i compiti di un'attività già
  iniziata crea una nuova versione ("Le modifiche valgono dal…", anche nel futuro): la vecchia si
  chiude il giorno prima, compiti, assegnazioni e imprevisti futuri passano alla nuova. "Termina" toglie
  l'attività da una data in poi; "Elimina del tutto" esiste solo per gli errori.
- **Eventi singoli** (`/admin/eventi`): visite, tornei… con uno o più compiti; compaiono nella striscia
  della settimana, nella vista helper e tra i buchi se senza accompagnatore.
- **Calendario scolastico** (`/admin/calendario`): chiusure "solo scuola" o "tutto", per tutti o un
  bambino. Import da file `.ics` con anteprima: si scelgono le voci, i doppioni vengono saltati.

## Migrazioni

Su SQLite Alembic ricrea le tabelle per modificarle: `migrations/env.py` usa una connessione con le
foreign key disattivate (altrimenti il DROP cancellerebbe a cascata i dati collegati) e alla fine
esegue `PRAGMA foreign_key_check`. `tests/test_migrations.py` migra un database pieno e conta le righe.

## Notifiche push

Chiavi VAPID: `docker compose run --rm agenda python -m app.cli gen-vapid` e copiarle in `.env`.
Senza chiavi l'app funziona ma non invia notifiche (avviso nei log all'avvio).

Lo scheduler gira nello stesso processo, al secondo 5 di ogni minuto:

| Tipo | Quando | Esempio |
|------|--------|---------|
| evening | all'ora serale della persona (finestra di 15 minuti), se domani ha compiti | "Domani, mercoledì" · "12:30 ritiri Marco a scuola" |
| lead | `notify_lead_minutes` prima di ogni compito (0 = mai) | "Tra 30 minuti" · "16:45 porti Marco a calcio · Campo sportivo, Via dei Tigli 4", con "Apri percorso" |
| change | subito, se una modifica tocca oggi o domani, a chi guadagna e a chi perde il compito | "Alle 16:45 porti tu Marco a calcio (di solito va Nonna). Grazie!" |
| gap | agli admin, all'ora serale, se nei giorni rimasti di questa settimana ci sono buchi | "Mancano assegnazioni per giovedì 8" |
| gap (plan) | agli admin, la domenica all'ora serale, se la settimana dopo è ancora in bozza | "Pianifica la settimana prossima" · "12 compiti da assegnare dal Lunedì 12 ottobre." |
| week | alla pubblicazione (e con "Rimanda il riepilogo"), a ognuno tranne chi pubblica | "La tua settimana · 12 – 18 ottobre" · "lun 08:00 porti Marco a scuola · …" |

- I cambiamenti si calcolano confrontando oggi e domani prima e dopo la modifica, quindi valgono per
  Modifica compito (con "Avvisa subito"), impegni fissi, eventi singoli e chiusure. Chi fa la modifica
  non viene avvisato. Le modifiche a una settimana in bozza non avvisano nessuno. Anche il cambio di
  luogo avvisa: chi pranza con lui ("Cambio di luogo: … · Piscina") e chi lo ritira prima ("poi · Piscina").
- Deduplica con `notification_log`. Subscription che rispondono 404/410 vengono eliminate; gli altri
  errori segnano `failing_since`, visibile in "Promemoria" e in Persone e luoghi.
- "Notifica di prova" in Persone e luoghi per verificare un telefono.

## Altre interfacce

- **Feed ICS** per persona: `GET /p/{token}/calendar.ics` (14 giorni passati, 60 futuri, orari in UTC).
  Il link è anche in fondo alla Settimana della vista personale; su Google Calendar si aggiunge dal
  computer con "Altri calendari → Da URL".
- **E-ink**: `GET /api/eink/today?key=EINK_KEY` → JSON compatto con i compiti di oggi per bambino
  (senza `EINK_KEY` l'endpoint risponde 404). Il PNG 1-bit è rimandato.
- **API JSON**:
  - `GET /api/p/{token}/agenda?days=7` — i compiti di una persona (massimo 60 giorni);
  - `GET /api/week?date=AAAA-MM-GG` — la settimana completa con buchi, conflitti e carico; serve il
    login admin oppure l'header `X-Api-Key: API_KEY` (per Home Assistant).
- **Backup**: ogni notte alle 03:15 una copia coerente del database in `/data/backups`
  (`./data/backups` sull'host), tenendo le ultime `BACKUP_KEEP` (default 14). A mano:
  `docker compose exec agenda python -m app.cli backup`. Per ripristinare: fermare il container e
  copiare il backup scelto su `data/agenda.db`.

## Prove da fare (criteri di accettazione)

1. Dietro SWAG con HTTPS: un nonno apre il suo link su Android, installa l'app da Chrome, tocca
   "Attiva promemoria" e vede subito i compiti di oggi.
2. In Persone e luoghi, "Notifica di prova" arriva sul telefono.
3. Un genitore cambia l'accompagnatore di giovedì "solo questa volta" (con "Avvisa subito"): la
   griglia mostra l'eccezione, il nonno vede "Cambiato", entrambi ricevono la notifica.
4. "Da ora in poi" cambia le settimane future; quelle passate restano com'erano.
5. Con una chiusura "solo scuola" la scuola sparisce e lo sport resta.
6. Un compito senza accompagnatore è rosso nella griglia e la sera arriva l'avviso agli admin.
7. `docker compose restart`: dati, link personali e promemoria restano.
