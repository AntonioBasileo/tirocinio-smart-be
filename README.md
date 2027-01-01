# tirocinio-smart-be

Back end di Tirocinio Smart: Python 3.14, Django 5.2 (ORM, utenti, migrazioni, server OAuth2), FastAPI
(API REST sotto `/api`).
Database: solo MySQL. Il contratto con il front end sta nel repository `tirocinio-smart-fe`.

Sono sviluppati tutti gli endpoint del contratto, compresi disattivazione ed eliminazione degli utenti,
correzione della matricola, interruzione di un tirocinio e sostituzione del delegato. L'IA manca: i due endpoint `recommendations` rispondono sempre
`UNAVAILABLE`.

## Come funziona

Quattro ruoli, ciascuno con i propri endpoint:

- **Studente:** sceglie il professore, chiede un tirocinio su un'offerta e compila il registro delle presenze.
- **Professore:** segue i suoi studenti, propone offerte, approva richieste e registro.
- **Delegato dell'azienda:** gestisce le offerte, approva richieste e giornate, lascia un feedback.
- **Admin:** crea tutti gli account (studenti, professori, admin e, con l'azienda, il delegato), inserisce le
  aziende, gestisce utenti, convenzioni e ore predefinite e interrompe tirocini.

Non ci sono registrazione autonoma, inviti né email: il back end non ne manda nessuna.

Un tirocinio passa da `PENDING_PROFESSOR` a `PENDING_COMPANY`, `ACTIVE` e `COMPLETED`; può finire `REJECTED`,
`CANCELLED` o `INTERRUPTED`. Diventa `COMPLETED` quando il professore approva il registro, a monte ore
raggiunto.

Nel registro delle presenze si inseriscono e si correggono solo giornate dal giorno in cui il tirocinio è
diventato attivo (`startedAt`, data italiana) fino a oggi.

L'elenco degli endpoint, ciascuno con chi può chiamarlo, è nei file di `api/routes/`; con `DJANGO_DEBUG=true` lo schema completo, con corpi e
risposte, è in `GET /api/openapi.json`.

### Accesso

OAuth2 authorization code con PKCE (`S256`), un solo client pubblico `tirocinio-smart-fe`, scope `api`.

1. `POST /api/auth/login` con `{ email, password }` crea il cookie di accesso.
2. `GET /api/oauth/authorize` usa il cookie e rimanda al `redirect_uri` con il codice; senza cookie rimanda
   alla pagina `/accedi` del front end.
3. `POST /api/oauth/token` scambia il codice (e poi il refresh token) con un access token.
4. Ogni richiesta porta `Authorization: Bearer <token>`, salvo quelle di accesso.

Il codice dura 60 secondi, l'access token 10 minuti; il refresh token cambia a ogni uso. Tutto finisce 8 ore
dopo la password. `POST /api/auth/logout` chiude tutti i dispositivi.

### Utenti e password

- **Creazione:** l'admin crea l'account con `POST /api/users` (per uno studente anche matricola, livello di
  laurea, skill e, se vuole, il professore) o, per un delegato, con `POST /api/companies` e
  `PUT /api/companies/{company_id}/delegate`. La risposta contiene una **password provvisoria**, che non si può più
  rileggere: l'admin la consegna alla persona.
- **Primo accesso:** con la password provvisoria `POST /api/auth/login` risponde 403
  `PASSWORD_CHANGE_REQUIRED` e non dà cookie né token. La persona ne sceglie una sua con
  `POST /api/auth/first-password` (`{ email, temporaryPassword, newPassword }`), che la fa anche accedere.
- **Scadenza:** la password provvisoria vale 7 giorni, poi 403 `TEMPORARY_PASSWORD_EXPIRED`.
- **Password dimenticata:** l'admin ne genera un'altra con `POST /api/users/{user_id}/temporary-password`: la
  vecchia smette di valere, tutti i dispositivi vengono disconnessi e la persona trova una notifica. Lo
  stesso vale per chi viene riattivato.
- **Cambio password:** chi è collegato la cambia nell'app (`POST /api/me/password`).
- **Ultimo admin:** nessun admin può reimpostare la propria password dall'app. Se non ce n'è un altro, dal
  server: `.venv/bin/python manage.py changepassword <email in minuscolo>`. La password scelta così (come con
  `createsuperuser`) non è provvisoria. Dopo troppi tentativi sbagliati attendere 15 minuti.

Chi conosce la password provvisoria può usarla al posto del titolare finché questi non ne sceglie una sua:
un admin potrebbe quindi accedere come un altro utente. È un rischio accettato; ogni reimpostazione lascia
una notifica all'utente e una riga nel [log](#log-delle-azioni-dellamministratore).

### Notifiche

Ognuno vede e segna solo le proprie: `GET /api/notifications` (paginato, dalla più recente, con
`read=true|false`), `GET /api/notifications/unread-count`, `POST /api/notifications/{notification_id}/read` e
`POST /api/notifications/read-all`.

Quando un admin viene disattivato o riceve una nuova password (reimpostazione o riattivazione), gli altri
admin attivi, tranne chi ha agito, ricevono una notifica con l'admin coinvolto e chi ha agito. Con due soli
admin non c'è nessun altro da avvisare.

### Log delle azioni dell'amministratore

Ogni azione riuscita di un admin che cambia qualcosa scrive una riga sullo **standard error del server** (il
terminale di `uvicorn`), solo dopo la conferma della transazione:

```
2026-12-31 10:15:00,123 WARNING tirocinio.services.admin.actions: Administrator action: admin=<id> action=create_professor user=<id>
```

Ci sono solo identificativi: mai email, nomi, matricole, motivi o password. Le righe sulle azioni che
riguardano uno studente (creazione, reimpostazione, eliminazione, matricola, interruzione) non hanno l'id
dello studente né del tirocinio, perché un log non si può ripulire quando lo studente viene eliminato. I
comandi dati dal server (`createsuperuser`, `changepassword`) non vengono registrati. Il back end non salva
il log su file: conservarlo, con la sua durata e chi può leggerlo, è compito di chi gestisce il server (per
esempio redirigendo lo standard error o con journald). `--log-level` di uvicorn non cambia queste righe.

### Log di accesso

Il log di accesso di uvicorn (standard output) mostra metodo, percorso ed esito, **senza identificativi né
parametri**: ogni parte del percorso che non è scritta nelle rotte diventa `{id}` e tutto ciò che segue `?`
(ricerche con nomi, email o matricole comprese) viene tolto, così dopo l'eliminazione di uno studente non
resta nulla di lui:

```
INFO:     127.0.0.1:50000 - "POST /api/users/{id}/erase HTTP/1.1" 204
```

Lo fa l'applicazione (`api/access_log.py`), senza opzioni da ricordare. Restano gli indirizzi IP dei client.
`--log-level trace` registra le richieste intere: non usarlo con dati veri.

**Un proxy davanti al back end ha un proprio log di accesso**, che il back end non controlla: va configurato
allo stesso modo (nessun identificativo nei percorsi, nessuna query string, né nel `Referer`) oppure spento.
Vale anche per quello che serve il front end.

### Risposte

I corpi sono JSON in camelCase e non ammettono proprietà in più. Gli elenchi paginati accettano `page`,
`size` (massimo 100) e, quasi tutti, `q` e `sort`. Gli errori sono `application/problem+json`
(`{ status, code, detail, errors? }`), con i codici in `api/errors.py`; `token` e `revoke_token` usano il
formato OAuth2. Si controlla prima il ruolo (403), poi la proprietà: ciò che non si può vedere risponde 404.

## Struttura

| Cartella | Contenuto |
| --- | --- |
| `config/` | impostazioni, database, punto di ingresso ASGI |
| `tirocinio/` | `models/`, `services/`, `validators/` (divisi per ruolo), migrazioni, regole di dominio (`rules.py`), OAuth2 (`oauth.py`), limiti ai tentativi (`throttle.py`), comandi |
| `api/` | `main.py` (applicazione, middleware, errori), `auth.py` (interceptor), `security.py` (chi può chiamare una rotta), `routing.py` (base dei router), `routes/`, `schemas/` (divisi per ruolo), `presenters.py` |

## Installazione

```sh
python3 -m venv .venv
.venv/bin/pip install --only-binary :all: --no-deps -r requirements-dev.txt
```

## Configurazione

Le impostazioni leggono solo variabili d'ambiente. In locale si scrivono nel file `.env.example` nella
cartella del progetto: **è letto da solo** da `config/settings.py`, quindi da qualunque comando o programma
che carica le impostazioni (`manage.py`, il server, PyCharm, script propri).

> **`.env.example` contiene i valori veri.** In questo progetto, al contrario di quanto suggerisce il nome,
> non è un modello da condividere: contiene password e chiave segreta. Git lo ignora (riga
> `/.env.example` di `.gitignore`, da non togliere: è l'unica protezione contro un commit per errore). Non
> condividerlo, non copiarne il contenuto altrove, non aggiungerlo con `git add -f`, e proteggerlo con
> `chmod 600 .env.example`.

Il repository non contiene un modello: creare il file con questo contenuto, da compilare.

> **Attenzione:** `migrate`, `createsuperuser`, `create_frontend_client`, il server e gli altri comandi usano
> il database indicato in `.env.example`, senza chiedere conferma. Controllare a quale database punta prima di
> eseguirli.

```sh
DJANGO_SECRET_KEY=''          # obbligatoria, vedi sotto
DJANGO_DEBUG='true'           # solo in locale
DB_HOST='localhost'
DB_PORT='3306'
DB_NAME=''                    # obbligatoria
DB_USER=''                    # obbligatoria
DB_PASSWORD=''                # obbligatoria
```

La chiave segreta si genera così, e si incolla tra gli apici di `DJANGO_SECRET_KEY`:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(50))'
```

Regole di lettura (sono in cima a `config/settings.py`):

- Si legge solo `.env.example` nella cartella del progetto, da qualunque cartella si avvii il comando. Nessun
  altro file, per esempio `.env`, viene caricato. Se il file non c'è non è un errore.
- **Le variabili già presenti nell'ambiente hanno la precedenza** sul file, anche se vuote. Se in un terminale
  si erano caricate le variabili a mano (`set -a; . ./.env.example`), le modifiche al file valgono solo in un terminale
  nuovo.
- `${...}` non viene espanso: i valori sono letti come sono scritti.
- `PYTHON_DOTENV_DISABLED=1` disattiva la lettura del file. `config/test_settings.py` la imposta da sé; un
  processo figlio con un ambiente costruito da zero deve riceverla esplicitamente.
- Il file serve per lo sviluppo: su un server le variabili le fornisce l'ambiente di esecuzione.

Le altre variabili sono facoltative:

| Variabile | Valore predefinito | Note |
| --- | --- | --- |
| `DJANGO_DEBUG` | `false` | |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | separati da virgole; senza jolly fuori dallo sviluppo |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | vuoto | solo se l'origine del browser è diversa dall'host ricevuto |
| `DJANGO_FRONTEND_URL` | `http://localhost:4200` con debug, altrimenti `https://` e il primo host | indirizzo del front end visto dal browser |

### Database

| Variabile | Valore predefinito | Note |
| --- | --- | --- |
| `DB_HOST` | `localhost` | |
| `DB_PORT` | `3306` | |
| `DB_NAME` | nessuno | obbligatoria |
| `DB_USER` | nessuno | obbligatoria |
| `DB_PASSWORD` | nessuno | obbligatoria; tra apici singoli se contiene spazi o simboli |
| `DB_SSL_CA` | nessuno | certificato della CA, obbligatorio se il database è su un'altra macchina |

In `.env.example`, tra apici singoli spazi e simboli restano invariati, con due eccezioni: un apice singolo dentro
il valore si scrive `\'` (per esempio `'it\'s'`) e una barra rovesciata `\\`. Senza nome, utente o password
il server non parte e dice quale variabile manca, senza mostrare valori.

In sviluppo su `http://localhost` serve `DJANGO_DEBUG=true`: senza, i cookie sono `Secure` e i redirect URI
devono essere `https`.

### Preparare MySQL

Serve MySQL **8.0.16 o successivo**: con versioni precedenti Django parte, ma MySQL ignora i vincoli
`CHECK`. Un amministratore del server crea database e utente (nomi di esempio):

```sql
CREATE DATABASE tirocinio_smart CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'tirocinio_smart_usr'@'localhost' IDENTIFIED BY '...';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES
  ON tirocinio_smart.* TO 'tirocinio_smart_usr'@'localhost';
```

- La collazione `utf8mb4_0900_ai_ci` non distingue maiuscole e accenti: vale per ricerche, email e
  matricole uniche. Le tabelle prendono quella del database.
- `DB_HOST=localhost` con PyMySQL è una connessione TCP o socket secondo il server: l'host nel `GRANT` deve
  corrispondere a quello da cui il server vede arrivare il client (`localhost` o `127.0.0.1`).
- `CREATE`, `ALTER`, `INDEX`, `DROP` e `REFERENCES` servono solo a `migrate`: in produzione si possono
  riservare a un secondo utente.
- Le date sono salvate in UTC.

Le migrazioni fino alla `0008` risultano applicate senza errori a un MySQL. La `0003` elimina la tabella
del vecchio registro delle azioni con il suo contenuto.
La `0005` rende attivo chi non aveva ancora accettato l'invito, con una password provvisoria già scaduta:
l'admin gliene genera una. La `0006` elimina le tabelle degli inviti, dei link di recupero e delle
registrazioni in sospeso, con il loro contenuto. Le variabili `DJANGO_EMAIL_*` rimaste in `.env.example` o
nell'ambiente sono ignorate. La `0007` aggiunge le notifiche tra admin.

La `0008` elimina le due tabelle, sempre vuote, che collegavano gli utenti a gruppi e permessi di Django: i
ruoli stanno nella colonna `role` di `tirocinio_user`. Restano `auth_group`, `auth_group_permissions`,
`auth_permission` e `django_content_type`, che l'applicazione non usa: le creano le migrazioni di Django
stesso (l'app `django.contrib.auth` serve per `createsuperuser`, `changepassword` e l'accesso) e toglierle
farebbe fallire un database nuovo o un aggiornamento di Django. Lasciarle com'è: non vanno eliminate a mano.

**Se `migrate` si interrompe a metà su MySQL, non rilanciarlo:** MySQL non annulla le modifiche alle tabelle
già fatte, quindi il database resta a metà. Ripristinare il backup fatto prima, correggere la causa e solo
allora rieseguire `migrate`. Fare sempre un backup prima di `migrate`.

Dopo `migrate`
controllare che `SHOW CREATE TABLE tirocinio_internship` mostri `InnoDB` e `utf8mb4`.

## Avvio

Una volta sola: [installare](#installazione) le dipendenze, [preparare MySQL](#preparare-mysql) e compilare
`.env.example` (vedi [Configurazione](#configurazione), con `DJANGO_DEBUG='true'` in locale). Poi, dalla cartella del
progetto:

```sh
.venv/bin/python manage.py check             # controlla la configurazione, senza collegarsi al database
.venv/bin/python manage.py migrate           # scrive nel database di .env.example; anche dopo ogni nuova migrazione
.venv/bin/python manage.py createsuperuser   # primo amministratore, una volta
.venv/bin/python manage.py create_frontend_client http://localhost:4200/auth/callback   # una volta
.venv/bin/uvicorn config.asgi:app --port 8080   # a ogni avvio
```

Non serve caricare le variabili nel terminale.

**PyCharm:** anche i pulsanti Run e Debug leggono `.env.example`, senza configurare variabili. Per il server creare
una configurazione Python con "module name" `uvicorn`, parametri `config.asgi:app --port 8080` e cartella di
lavoro la radice del progetto. Non usare `runserver` né la configurazione "Django server": le API sono
FastAPI.

`createsuperuser` chiede email, nome, cognome e password. `create_frontend_client` registra il client
OAuth2 con l'indirizzo di ritorno del front end: senza, l'accesso non funziona.

Il front end chiama il back end dalla stessa origine, senza CORS: in locale il proxy di Angular inoltra
`/api` a `http://localhost:8080`, **senza** `changeOrigin: true`, che farebbe fallire il controllo di
`Origin`.

## Controlli di salute

Per le sonde di Kubernetes, pubblici e senza corpo quando va tutto bene. Sono **fuori da `/api`**, l'unico
prefisso che l'ingress inoltra al back end: le sonde chiamano direttamente la copia, e dall'esterno non si
raggiungono. L'ingress non deve inoltrare `/health` né riscrivere i percorsi.

- `GET /health/live`: 204 se il processo risponde. Non usa il database, per non far riavviare le copie
  quando è il database a non rispondere.
- `GET /health/ready`: 204 se risponde anche il database, altrimenti 503. Risponde entro 2,5 secondi.
  Ogni processo interroga il database al massimo una volta ogni 5 secondi, con una connessione propria che
  aspetta 2 secondi a operazione, qualunque sia il numero di richieste.

Un token inviato a questi due indirizzi è ignorato, senza cercarlo nel database.

Il controllo su `DJANGO_ALLOWED_HOSTS` vale anche qui, e le sonde chiamano l'IP del pod: ognuna deve
dichiarare in `Host` uno dei nomi ammessi. `timeoutSeconds` deve superare i 2,5 secondi:

```yaml
livenessProbe:
  httpGet:
    path: /health/live
    port: 8080
    httpHeaders:
      - name: Host
        value: tirocini.example.org   # uno dei nomi di DJANGO_ALLOWED_HOSTS
  timeoutSeconds: 3
readinessProbe:
  httpGet:
    path: /health/ready
    port: 8080
    httpHeaders:
      - name: Host
        value: tirocini.example.org
  timeoutSeconds: 3
```

Le risposte positive non compaiono nel log di accesso; quelle negative sì.

## Docker e Kubernetes

Un'immagine, la stessa per ogni installazione: tutto ciò che cambia o è segreto arriva dall'ambiente.

```sh
docker build -t tirocinio-smart-be .                          # per l'architettura della macchina
docker build --platform linux/amd64 -t tirocinio-smart-be .   # per un cluster amd64
```

- Nell'immagine entrano solo `manage.py`, `api/`, `config/`, `tirocinio/` e le dipendenze
  (`.dockerignore` elenca ciò che entra, non ciò che resta fuori): `.env.example` non ci finisce.
- Il server ascolta sulla porta 8080 con l'utente 10001, e alla chiusura aspetta fino a 25 secondi le
  richieste in corso: `terminationGracePeriodSeconds` di almeno 35.
- L'immagine base è fissata per digest. Va aggiornata a ogni patch di Python o di Debian; non va sostituita
  con `--build-arg`.

### Variabili

- Segrete (da un Secret): `DJANGO_SECRET_KEY`, `DB_USER`, `DB_PASSWORD`. La chiave è
  uguale tra le repliche di una stessa installazione e **diversa per ogni ente**.
- Obbligatorie: `DB_NAME`, `DB_HOST`, `DB_SSL_CA` (percorso del certificato, montato come file leggibile
  dall'utente 10001; serve per ogni database non su loopback), `DJANGO_ALLOWED_HOSTS` (il nome pubblico),
  `DJANGO_FRONTEND_URL` (in `https`), `FORWARDED_ALLOW_IPS`.
- Facoltative: `DB_PORT`, `DJANGO_CSRF_TRUSTED_ORIGINS`.
- `DJANGO_DEBUG` non va impostata.

### Una copia per ogni ente

Ogni ente ha la sua installazione, con la stessa immagine. Per ciascuna servono:

- un **database proprio** e un **utente del database proprio**, con permessi solo su quello (il server MySQL
  può essere lo stesso);
- un **Secret** e un **ConfigMap** propri (le [variabili](#variabili)), per esempio in un namespace dedicato;
- un **nome di sito proprio**, in `DJANGO_ALLOWED_HOSTS` e `DJANGO_FRONTEND_URL`. Più enti sullo stesso nome
  con percorsi diversi non sono supportati: percorsi `/api` e cookie di accesso coinciderebbero;
- `migrate` a ogni rilascio che ne ha, e una volta `createsuperuser` e `create_frontend_client` con il nome
  del sito di quell'ente (vedi [sotto](#migrazioni-e-primo-avvio)).

**Due copie configurate sullo stesso database non vengono rilevate:** condividerebbero utenti e dati. I
permessi dell'utente del database limitati al proprio la proteggono da questo errore.

- Nei `GRANT` di MySQL, sul nome del database `_` e `%` sono caratteri jolly: evitarli nei nomi, o scrivere
  `\_` (per esempio ``ON `tirocinio\_ente`.*``), altrimenti il permesso può valere anche per altri database.
- Prima del primo `migrate` di ogni ente controllare `DB_NAME` e `DB_USER`: devono essere i suoi.
- `DJANGO_CSRF_TRUSTED_ORIGINS` non deve mai contenere siti di altri enti.
- Con un server MySQL in comune, dare a ogni utente un limite di connessioni (`MAX_USER_CONNECTIONS`),
  sufficiente per le sue repliche (vedi [Note per il cluster](#note-per-il-cluster)).

### Migrazioni e primo avvio

Il server non esegue mai `migrate`. A ogni rilascio che ne ha, **un solo Job** con la stessa immagine,
prima delle nuove copie: `python manage.py migrate`, dopo un backup e senza ripetizioni automatiche
(`backoffLimit: 0`, `restartPolicy: Never`): vedi [sopra](#preparare-mysql) cosa fare se si interrompe.

Una volta per installazione: `python manage.py createsuperuser` (in un terminale dentro un contenitore,
`kubectl exec -it`) e `python manage.py create_frontend_client https://<nome>/auth/callback`. Da pianificare:
`python manage.py cleartokens`.

### Proxy

`FORWARDED_ALLOW_IPS` elenca gli indirizzi o le reti (CIDR) dell'ingress, **mai `*`**, con la rete più
stretta possibile: chiunque vi stia dentro può dichiarare l'indirizzo client che vuole. Senza, tutti gli
utenti risultano avere l'indirizzo dell'ingress (limite ai tentativi in comune) e lo schema `http`, e
l'accesso risponde 403. Valgono le altre regole di [Prima della produzione](#prima-della-produzione). Il log
di accesso dell'ingress registra id e ricerche con nomi ed email: va ridotto o disattivato.

### Note per il cluster

- `runAsNonRoot: true`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`,
  `capabilities: { drop: [ALL] }`, `seccompProfile: { type: RuntimeDefault }`.
- `automountServiceAccountToken: false`: l'applicazione non usa le API di Kubernetes.
- Limiti (`resources.limits`) di CPU e memoria, con valori scelti misurando l'installazione.
- Log raccolti in un sistema centrale, con accesso limitato e una durata di conservazione stabilita:
  contengono indirizzi dei client e id degli amministratori.
- NetworkPolicy che lascia raggiungere la porta 8080 solo dall'ingress (e dalle sonde del nodo).
- `max_connections` di MySQL oltre 40 per ogni copia.
- Le sonde sono descritte in [Controlli di salute](#controlli-di-salute).

## Standard delle API

Django possiede i dati (modello, migrazioni, utenti e password); tutto l'HTTP è di FastAPI. Non ci sono
viste, URLconf né middleware di Django.

- `api/routes/`, `api/schemas/`, `tirocinio/models/`, `tirocinio/services/` e `tirocinio/validators/` hanno
  gli stessi cinque file: `student.py`, `admin.py`, `company.py` (delegato dell'azienda), `professor.py` e
  `common.py` (nei servizi `common` è una cartella, vedi sotto). Ciò che riguarda un solo ruolo sta nel suo
  file; ciò che è usato da più ruoli, o è pubblico, sta in `common.py`, senza duplicati. Un endpoint con
  regole diverse per ruolo resta intero in `common.py`. Nessun file di ruolo importa quello di un altro
  ruolo, e `common.py` non importa i file di ruolo.
- In `tirocinio/services/`, `common` è una cartella divisa per argomento: `lookups.py` (ricerche,
  visibilità, pagine), `accounts.py` (accessi e password), `temporary_passwords.py`, `catalog.py` (offerte),
  `internships.py`, `register.py` (registro, notifiche, feedback) e `health.py` (database
  raggiungibile). Si importa il modulo che serve: `__init__.py` non riespone nulla.
- I modelli restano nell'app `tirocinio`: `tirocinio/models/__init__.py` li importa tutti, perché Django
  li cerca lì.
- Gli endpoint sono funzioni `def` (non `async`, salvo i due di salute, che non usano l'ORM): `DatabaseRoute` chiude la connessione nello stesso
  thread. Nei file di ruolo e in `common.py` si usa `router`, che nasce da `protected_router()`; in
  `common.py` le rotte pubbliche stanno su `public`. Chi può chiamarle lo dice l'annotazione, non il router:
  vedi [Dichiarare una rotta](#dichiarare-una-rotta). Un router nuovo usa `DatabaseRoute` (o `SecuredRoute`
  per funzioni `async`) e si aggiunge a `ROUTERS` in `api/routes/__init__.py`.
- Nessuna query complessa o regola nel router: le operazioni stanno in `tirocinio/services/`, con le loro
  transazioni. Prima il ruolo (`AuthMiddleware`), poi il filtro di proprietà nella query: ciò che non
  si può vedere risponde 404. Chi scrive per conto proprio ricontrolla l'accesso dopo aver bloccato le
  righe, perché nel frattempo può essere stato revocato.
- Le righe si bloccano sempre in quest'ordine: utenti, azienda, offerta, profilo dello studente, tirocinio.
  Fanno eccezione le scritture del delegato e la sua sostituzione: prima l'azienda, poi il delegato.
- Le regole violate sono `RuleViolation`; stato e testo di ogni codice stanno in `api/errors.py`.
- Richieste e risposte in `api/schemas/`: `Input` (proprietà in più rifiutate) e `Output`, camelCase sul
  filo; testi obbligatori con `_text` e facoltativi con `_optional_text`. Le risposte si compongono in
  `api/presenters.py`.
- `api/auth.py::AuthMiddleware` è l'interceptor, l'unico punto che controlla token e ruolo (letto dal
  database a ogni richiesta): applica ciò che la rotta dichiara.
- Errori sempre `application/problem+json` (`api/errors.py`), salvo il formato OAuth2 di `token` e
  `revoke_token`. Le eccezioni di dominio si traducono in `api/main.py`.
- Per OAuth2 si usano validatore e backend di django-oauth-toolkit, non le sue viste
  (`tirocinio/oauth.py`).

L'accesso è limitato a 5 tentativi ogni 15 minuti per indirizzo (per IPv6 la rete /64) e account, e a 50
per indirizzo; dopo 11 tentativi falliti su un account da qualsiasi indirizzo, dal dodicesimo ogni
verifica viene rallentata, fino a 5 secondi, senza bloccarlo. I contatori stanno nel database.

### Dichiarare una rotta

Ogni endpoint ha **una sola** annotazione di `api/security.py`, scritta **sotto** il decoratore della rotta:

```python
@router.post("/proposals", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.PROFESSOR)
def propose(...): ...
```

| Annotazione | Chi passa | Gli altri |
| --- | --- | --- |
| `@roles_allowed(ruolo, ...)` | utenti collegati con uno di quei ruoli | 401 senza token valido, 403 per ruolo |
| `@authenticated` | qualsiasi utente collegato | 401 |
| `@permit_all` | chiunque, anche con un token scaduto o non valido | |
| `@permit_all(read_token=False)` | chiunque; il token non viene cercato (sonde) | |

Se l'annotazione manca, o sta sopra il decoratore della rotta, **l'applicazione non parte**; il middleware
comunque nega la rotta. Due annotazioni sulla stessa funzione sono un errore. `@permit_all` non toglie le altre
protezioni: il controllo di `Origin` e i limiti ai tentativi restano.

Come seconda difesa, una rotta si esegue solo se è quella che il middleware ha controllato: altrimenti 403.
**Non usare `app.frontend()` né `router.frontend()`** di FastAPI, e non montare altre applicazioni: non
possono dichiarare chi le chiama, e all'avvio l'applicazione si ferma.

## Test

```sh
.venv/bin/python manage.py test tests --settings=config.test_settings
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

I test usano solo SQLite in memoria, qualunque valore abbiano le variabili `DB_*`, anche quelle di `.env.example`.
`--settings=config.test_settings` è obbligatorio: senza, le impostazioni puntano a MySQL. Con gli stessi
`--settings=config.test_settings` si generano le migrazioni (`makemigrations`) senza toccare MySQL.

## Changelog

`CHANGELOG.md` elenca tutti i commit, dal più recente, raggruppati per giorno. Non va modificato a mano: a
ogni push su `master`, comprese le pull request unite, `.github/workflows/changelog.yml` lo ricostruisce con
[git-cliff](https://git-cliff.org), configurato in `.git-cliff/cliff.toml`, e lo salva con un proprio commit.

- **Dopo ogni push eseguire `git pull --rebase`**, prima del successivo, per scaricare quel commit; con
  modifiche non salvate aggiungere `--autostash`.
- Mostra titolo, autore e data dei commit: non scrivere dati riservati nei titoli.
- Le date sono in UTC: un commit fatto in Italia poco dopo mezzanotte finisce sotto il giorno prima.
- Il push del workflow fallisce se `master` è protetto. Non dargli altri permessi per questo.

## Prima della produzione

- Impostare `DJANGO_FRONTEND_URL` (emittente OAuth2) e `DJANGO_ALLOWED_HOSTS`. Con
  `DJANGO_DEBUG` spento il server non si avvia se l'URL non è `https`, se gli host contengono jolly (`*` o
  un punto iniziale) o se `DJANGO_CSRF_TRUSTED_ORIGINS` contiene origini non `https` o jolly.
- Il limite ai tentativi dipende dall'indirizzo del client. Il proxy deve **sovrascrivere**
  `X-Forwarded-For`, non accodarlo, e se è su un'altra macchina va indicato con
  `uvicorn --forwarded-allow-ips`. **Senza proxy** avviare con `--no-proxy-headers`, o un client locale può
  dichiarare l'indirizzo che vuole.
- Il proxy deve **conservare `Host`** e **sovrascrivere `X-Forwarded-Proto`** con lo schema usato dal
  client, senza inoltrare quello ricevuto; altrimenti l'origine del front end va in
  `DJANGO_CSRF_TRUSTED_ORIGINS`.
- `FORWARDED_ALLOW_IPS` (o `--forwarded-allow-ips`) elenca solo gli indirizzi del proxy: **mai `*`**.
- TLS, HSTS, redirect a HTTPS e la CSP delle pagine sono a carico del proxy o di chi serve Angular.
- La cifratura verso il database remoto richiede `DB_SSL_CA`; non è stata provata con un server reale.
- Pianificare `manage.py cleartokens` per eliminare i token scaduti.
