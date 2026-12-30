# PubMed-figyelő

Naponta átnézi a PubMedet és a ClinicalTrials.gov-ot öt szakmai témában. Az új tételeket
egy kanonikus SQLite-adatbázisba menti, letisztult HTML-összesítőt küld róluk e-mailben,
és egy csak olvasható JSON API-n átadja őket az n8n-nek (a későbbi szelekcióhoz és PDF-letöltéshez).
AI nincs benne: a szűrés átlátható PubMed-lekérdezésekkel történik.

## Témák

| # | Téma | Szűrés röviden |
|---|------|----------------|
| 1 | Gyermek-AMS | stewardship, antibiotikum-felírás/-expozíció × gyermek |
| 2 | Innováció a gyermekellátásban | digitális egészség, AI, telemedicina, új (gyors, molekuláris) diagnosztika × gyermek (címben) |
| 3 | Gyermekinfektológia | fertőzés × gyermek (címben), kb. 20 vezető folyóiratban, vagy RCT bárhol |
| 4 | Gyermekgyógyászati irányelvek és review-k | irányelv/konszenzus + szisztematikus review/metaanalízis × gyermek (címben) |
| 5 | Infektológiai irányelvek és review-k | irányelv/konszenzus + szisztematikus review/metaanalízis × fertőzés (címben / ID-folyóirat) |
| + | Folyamatban lévő vizsgálatok | új, nem lezárt ClinicalTrials.gov-regisztrációk (≤21 év, ID/AMS) és PubMed-vizsgálati protokollok |

Minden témából kiesnek a hozzászólások, levelek, editorialok, hírek, erratumok, visszavonások, laikus
összefoglalók, esetismertetések és a csak állatkísérletes cikkek. A 2026. okt.–nov. letöltéseinek tételes
átnézése alapján a 4. témából kimaradnak a nem klinikai (pedagógia, sportteljesítmény, kutatásmódszertan) és a csak
szülészeti témák (`ped_nonclinical`), az 5. témából a fertőzéses kulcsszavak nem fertőzéses jelentései (pl.
gyógyszerrezisztens epilepszia, alsó húgyúti tünetek, daganatvakcina), az állat- és növénygyógyászat, a TCM, a bibliometria
(`id_offtopic`) és a COVID-időszakban vizsgált nem fertőzéses témák (`covid_context_only`). A fertőzéses témájú
gyermek-cikkek akkor is bent maradnak, ha más szakma folyóiratában jelennek meg. A lekérdezések a [`config/config.yaml`](config/config.yaml)-ban vannak,
közös építőkövekből (`blocks`). Egy szűrőt elég egy helyen javítani.

## Napi levél

**Jelenleg ki van kapcsolva** (`send_mail: false` a `config/config.yaml`-ban), mert a cikkek a weboldalon látszanak.
Visszakapcsolás: `send_mail: true`. A napi összesítő levél nélkül is elkészül (`data/last_report.html`).

- Az elején összesítő tábla, utána a szekciók: **irányelvek** (a „frissített” cím külön jelölve),
  **gyermek-AMS**, **gyermekinfektológia**, **folyamatban lévő vizsgálatok** (adatlap abstract-részlettel),
  majd a **szisztematikus review-k** és az **innováció** tömör listában.
- Minden tételnél linkek: PubMed · DOI · Teljes szöveg · **PDF ↓** (ha van szabad hozzáférésű változat).
- Egy cikk egyszer szerepel. Ha több témába is esik, a config sorrendje szerinti első téma szekciójában
  jelenik meg, a többi téma az adatbázisban rögzül.
- Ha aznap nincs új tétel, nem megy levél (`send_empty: false`).
- Az első futás az elmúlt 7 napot tölti be az adatbázisba. A levél ilyenkor az utolsó 2 nap tételeit mutatja
  teljes tartalommal (`baseline_digest_days`), a többi az adatbázisban van.
- Egyszeri újraküldés: `DIGEST_ON_START_DAYS: "2"` a compose-ban és a projekt újraindítása. Az adatbázisból az utolsó 2
  nap összesítőjét küldi el (minden értéknél csak egyszer). Kézzel: `python -m pubmedwatch digest --days 2 --send`.

## Adatbázis és API (n8n)

Az adatbázis a NAS-on van: `/volume1/docker/pubmed-watch/data/pubmed.db`. Az API ugyanebből olvas,
a `http://192.168.1.168:8765` címen:

| Végpont | Tartalom |
|---------|----------|
| `GET /health` | állapot, darabszámok, utolsó sikeres futás |
| `GET /articles` | cikkek; szűrők: `run_id`, `since`, `updated_since` (ISO dátum), `topic`, `section`, `kind`, `has_pdf=true/false`, `pdf_source`, `limit` (max. 1000), `offset` |
| `GET /articles/{pmid}` | egy cikk |
| `GET /trials` | vizsgálatok; szűrők: `run_id`, `since`, `status`, `limit`, `offset` |
| `GET /trials/{nct_id}` | egy vizsgálat |
| `GET /runs`, `GET /runs/latest` | futások története |
| `GET /topics` | témák (kifejtett lekérdezéssel) és szekciók |
| `GET /reports/latest` | az utolsó levél HTML-ben |
| `GET /downloads/due` | amit az n8n most letölthet (lásd lent); szűrő: `hours` (alapból 24) |
| `GET /downloads` | a letöltési nyilvántartás; szűrő: `status=ok/failed` |
| `POST /downloads/report` | az n8n jelenti egy letöltés eredményét (az API egyetlen írási művelete) |
| `GET /fetch/{pmid}` | **bármelyik** PubMed-cikk PDF-je kérésre, akkor is, ha a figyelő nem követi: a napi linkkeresés forrásait kérdezi végig a megszokott sorrendben (PMC S3, Unpaywall, Elsevier, Wiley, CORE, OpenAlex), és az első valódi PDF-et adja vissza (`X-PDF-Source` fejléc: a forrás). Az adatbázisba nem ír. Ha egyik forrás sem ad PDF-et: 404 és a `tried` lista arról, melyik forrás mit válaszolt. `?info=1`: csak a keresés eredménye JSON-ban, letöltés nélkül. A PDF másolata a PDF-mappa külön `_keresre` almappájába kerül (`downloads.on_demand`, `PMID<pmid>-…` névvel; a válasz `X-Saved-As` fejléce a hely), a napi letöltésekkel és azok nyilvántartásával nem keveredik. Az elutasítást (403, fizetős tartalom) itt sem kerüli meg. |

Egy cikk rekordja (rövidítve):

```json
{
  "pmid": "42814651", "title": "...", "journal": "...", "journal_abbrev": "JMIR Res Protoc",
  "pub_year": "2026", "volume": "15", "issue": "", "entrez_date": "2026-09-30", "doi": "10.2196/...", "pmcid": "PMC13626073",
  "kind": "protocol", "is_update": false, "section": "vizsgalatok", "topics": ["protokoll"],
  "abstract": [{"label": "BACKGROUND", "text": "..."}], "authors": ["..."], "mesh": [], "pub_types": ["..."],
  "oa": true, "pdf_source": "europepmc",
  "links": {"pubmed": "https://pubmed.ncbi.nlm.nih.gov/42814651/", "doi": "https://doi.org/...",
            "fulltext": "https://europepmc.org/articles/PMC13626073",
            "pdf": "https://europepmc.org/articles/PMC13626073?pdf=render"},
  "first_seen_at": "2026-10-04T06:30:12+02:00", "first_seen_run": 12, "updated_at": "..."
}
```

`kind`: `guideline` | `systematic_review` | `protocol` | `rct` | `review` | `other`.

**PDF-linkek és források.** Csak hivatalos, gépi hozzáférésre szánt csatornák. Minden cikknél a legjobb
elérhető szabad PDF tárolódik, ebben a sorrendben (az első hat programból is letölthető):

| Forrás (`pdf_source`) | Mi ez | Kulcs |
|---|---|---|
| `pmc-s3` | a PMC Article Datasets nyilvános AWS-tárolója (`pmc-oa-opendata`), az újrafelhasználást engedő licencű cikkek; mindig a cikk saját PDF-je (`PMC….N.pdf`), sosem a melléklet | nem kell |
| `unpaywall` | kiadói vagy repozitóriumi szabad PDF, amely egyszeri, udvarias próbára valóban PDF-et adott | `UNPAYWALL_EMAIL` |
| `elsevier` | az Elsevier szövegbányászati (TDM) API-ja, a kulcs jogosultsága szerint (nyílt hozzáférésű cikkek) | `ELSEVIER_API_KEY` |
| `wiley` | a Wiley TDM API-ja (PDF DOI alapján; 60 kérés / 10 perc korlát) | `WILEY_TDM_TOKEN` |
| `core` | a CORE repozitórium-gyűjtő (gyakran szerzői kéziratok) | `CORE_API_KEY` |
| `openalex` | az OpenAlex saját PDF-tárolója (kb. 60 millió nyílt hozzáférésű mű); a napi ingyenes keretből fizet, ezért utolsó | `OPENALEX_API_KEY` |
| `europepmc`, `unpaywall-web` | szabad PDF, de böngészőellenőrzés mögött: csak a levélben, kattintható linkként | – |

A kulcsot igénylő forrásokat (Elsevier, Wiley, OpenAlex) az n8n nem közvetlenül tölti le, hanem a figyelőn keresztül
(`GET /downloads/file/<pmid>`), így a kulcs a NAS-on marad, nem kerül az n8n-be, a naplóba vagy a levélbe. Kulcs nélkül
az adott forrás egyszerűen kimarad. Hol kérhető ingyenes kulcs: OpenAlex: openalex.org fiók (API key); Elsevier:
dev.elsevier.com; Wiley: egyéni Wiley Online Library fiókkal a „Text and Data Mining” oldalon („Get a TDM token”);
CORE: core.ac.uk/services/api.

**Eredet (provenance).** Minden cikknél tárolódik az OA-státusz (`oa_status`: gold, green, hybrid, bronze, diamond,
closed), és a tárolt PDF licence (`pdf_license`) és verziója (`pdf_version`: publishedVersion, acceptedVersion,
submittedVersion). Az elfogadott kézirat a levélben jelölést kap.

**Preprintek.** Ha egy cikk megjelent változata programból nem tölthető le, de van preprintje (az Europe PMC kapcsolja
össze őket), a figyelő megkeresi a preprint PDF-jét (Europe PMC, a medRxiv/bioRxiv hivatalos API-ja, Unpaywall).
A preprint külön tétel: a fájlneve `-PREPRINT` végű, a levélben „Preprint ↓ (nem lektorált)” linket kap, és sosem
számít a megjelent cikknek: ha később a megjelent változat is szabaddá válik, azt is letölti.

**Zárt cikkek.** A levélben a „Szerző megkérése” link előre kitöltött e-mailt nyit a PubMedben feltüntetett levelező
szerzőnek (aláírás: `REQUEST_SIGNATURE`), és ha megadod a könyvtárad linkjét (`LIBRARY_LINK_TEMPLATE`, pl.
`https://proxy.example.org/login?url=https://doi.org/{doi}`), egy „Könyvtár” link is megjelenik.

A szabad példányt a figyelő a cikk korától függően újrakeresi: az első 7 napban naponta, 30 napig hetente, utána
havonta, egy évig. Ha jobb forrást talál, az `updated_at` frissül, és a következő letöltési futás felveszi.
Fizetős cikkekhez csak PubMed/DOI link van.

### PDF-letöltés (n8n) és nyilvántartás

A „mi töltődött le, mi nem” a figyelő adatbázisában van (`downloads` tábla), nem az n8n memóriájában, így
túléli a workflow újraimportálását és a kézi próbafutásokat is. Az n8n a figyelőtől kérdezi meg, mit töltsön le,
és ide jelent vissza. Szabályok:

- **Mit tölt le.** A `config.yaml` `downloads.sections` listájában szereplő szekciók (alapból az irányelvek, a
  gyermek-AMS, a gyermekinfektológia és a két review-szekció), opcionálisan cikktípusra szűkítve (`kinds`). Ezt
  a figyelőben kell állítani, az n8n-hez nem kell nyúlni hozzá.
- **Csak az elmúlt 24 óra.** A `GET /downloads/due` csak azokat a program által letölthető
  cikkeket ajánlja fel, amelyek az elmúlt 24 órában jelentek meg vagy kaptak PDF-linket (`downloads.window_hours`).
- **Ami megvan, azt nem tölti le újra.** Három védelem van: (1) a 24 órás ablak, (2) a nyilvántartás: a sikeres
  letöltés végleges, és a későn érkező hibajelentés sem írhatja felül, (3) lemezellenőrzés: ami a PDF-mappában már
  ott van (a fájlnév tartalmazza a PMID-t, bárhol a mappafában), azt letöltöttnek veszi, akkor is, ha az n8n nem
  jelentett vissza.
- **Tényleg a cikk jött le?** A jelentés után a figyelő beleolvas a PDF első három oldalába (`pypdf`). Ha az csak egy
  melléklet (pl. „Data Sharing Statement”, „Supplemental Online Content”), vagy a cikk címének szavai alig szerepelnek
  benne (egy másik folyóirat azonos azonosítójú cikke), a fájl a `_hibas` mappába kerül olyan néven, amelyet a
  lemezellenőrzés nem számít a cikknek, a letöltés pedig sikertelennek minősül, és havonta újra felajánlódik (ha
  közben jobb forrás, pl. a PMC-másolat megjelenik, azonnal). Ami nem olvasható (szkennelt PDF), azt elfogadja; a nem
  angol cikkek fordított (szögletes zárójeles) címét nem veti össze. Bevezetésekor egyszer a már letöltött PDF-eket is
  átnézi (kézzel: `python -m pubmedwatch check-pdfs`).
- **Ami nem sikerült, azt havonta újrapróbálja, egy évig.** A hibás letöltést a figyelő 30 nap múlva ajánlja fel újra,
  az első próbálkozástól számított 365 napig (`retry_every_days`, `retry_for_days`). Ha közben a PDF-link megváltozott
  (új forrás), nem várja meg a hónapot. A mentési hibát (az n8n nem tudott írni a mappába) holnap újrapróbálja, mert az
  a mi oldalunk hibája, nem a cikké. Ha csak a hálózat szakította meg a letöltést (megszakadt kapcsolat, időtúllépés,
  túlterhelt szerver), a következő napi futás újra megpróbálja, legfeljebb háromszor (a figyelő újraindítása után
  azonnal); a kiadói elutasítás (403, nem PDF) a havi újrapróbálásra vár. Egy futásban legfeljebb 100 korábbi hibát ajánl fel újra (`max_retries_per_run`), a
  legrégebben várakozókat először, a többi másnap jön; a friss cikkekre nincs korlát.
- **Mappák: folyóirat, azon belül issue.** `Pediatr Infect Dis J/2026_vol-45_issue-10/2026-<pmid>-<cím>.pdf`
  (`downloads.folders`: `section`, `journal`, `issue`, `year` kombinálható). Az issue-t a PubMed kötet/szám adata adja;
  az online először megjelent, még issue nélküli cikk az `2026_online-first` mappába kerül, és áthelyezésre kerül a
  helyes issue-mappába, amint a PubMed kiadja az issue-t (csak akkor, ha a fájl még ott van, ahová tettük, a te
  kézzel máshová tett fájljaidhoz nem nyúl).

Az n8n nem tud mappát létrehozni, ezért minden PDF az `_inbox` mappába kerül, és a figyelő a jelentés után teszi át
a végleges mappába (sosem ír felül fájlt, és a PDF-mappán kívülre nem nyúl). A figyelő konténerének ehhez írható
módon kell látnia ugyanazt a mappát (`/volume1/docker/n8n/shared/pubmed-pdf:/pdfs`, lásd a compose-ot).

**Kész n8n-workflow: [`n8n/pubmed-pdf-letoltes.workflow.json`](n8n/pubmed-pdf-letoltes.workflow.json).**
Naponta 07:00-kor (a figyelő 06:30-as futása után): `GET /downloads/due?hours=24` (a letöltendők listáját és minden
szabályt a figyelő adja), a „Szelekció” Code node átadja a tételeket, az „Egyenként” (Loop Over Items) node egyesével
küldi őket tovább: letölti a PDF-et, ellenőrzi, hogy tényleg PDF, az `_inbox` mappába menti, és jelenti az eredményt
(`ok`, letöltési hiba, mentési hiba), csak utána jön a következő. Az egyesével letöltés fontos: az n8n HTTP-node-ja
a saját „batching” beállításával is egyszerre indítja a kéréseket, és a válaszokat addig olvasatlanul hagyja, amíg
az utolsó is meg nem jön; hosszú listánál a szerverek ezeket a kapcsolatokat bontják („aborted”). Importálás:
n8n → Workflows → Import from File (vagy Import from URL a GitHubon lévő nyers fájl címével), majd Publish. A régi
változatot előbb vond vissza (Unpublish/Archive), különben mindkettő lefut. Az `_inbox` mappát (`shared/pubmed-pdf/_inbox`)
előre létre kell hozni, és az n8n-nek írnia kell tudnia bele.

Egyéb minta: a compose-ban az `N8N_WEBHOOK_URL`-t egy n8n Webhook node URL-jére állítva minden futás után
POST érkezik `{event, run_id, window, counts, articles[], trials[]}` tartalommal.

## Szakirodalom: napi értékelés és webes nézet

A letöltött cikkeket a figyelő naponta (`RATING_AT`, alapból 08:30, az n8n 07:00-s letöltése után) értékelteti
Claude-dal (`RATING_MODEL`, alapból `claude-opus-5-6`), gyermekgyógyász-infektológus szemmel. Minden még nem értékelt
letöltött cikk egyszer megy el, a PubMed-rekordjával és a PDF elejével, a Message Batches API-n (fél ár; az eredmény
általában egy órán belül megjön, a figyelő legfeljebb `RATING_WAIT_HOURS` órát vár, a többit a következő futás olvassa be).

| Szint | Jelentés |
|---|---|
| 1 Kiemelt | gyakorlatot befolyásoló irányelv, RCT, metaanalízis, nagy kohorsz; magyar összefoglalóval |
| 2 Érdemes | releváns, de kisebb, regionális vagy másodlagos gyakorlati értékű |
| 3 Periférikus | gyermek-egészségügyi vagy fertőzéses téma, kis gyakorlati értékkel |
| 4 Karantén | se nem gyermekgyógyászati, se nem fertőzéses, vagy nem a cikk PDF-je; a PDF a `_karanten` mappába kerül |

Az eredmény a `ratings` táblába kerül; a régebbi, kézi értékeléseket a `data/ratings_import.json` egyszer betölti
indításkor (utána `.json.done` lesz a neve). Kulcs nélkül (`ANTHROPIC_API_KEY` üres) az értékelés nem fut.

### Webes nézet: egyirányú tükör a hemomir VPS-en

A webes nézet (külön repó: `szakirodalom-web`, `https://szakirodalom.hemomir.hu`) nem a NAS-hoz kapcsolódik, hanem
egy tükörből dolgozik, amelyet a NAS küld fel a VPS-re:

1. A figyelő félóránként, és minden értékelés után, kiírja a listát a `data/web-export` mappába: `library.json`
   (és tömörítve `.gz`), meg `pdfs.tsv` (PMID és a PDF helye a PDF-mappában). Csak azt írja át, ami változott.
2. A [`nas/szakirodalom-sync.sh`](nas/szakirodalom-sync.sh) a DSM Feladatütemezőjéből naponta egyszer, 10:00-kor fut (root; a reggeli letöltés és a 08:30-as értékelés után). A
   listában szereplő PDF-eket `web-sync/pdf/<pmid>.pdf` néven hardlinkeli (helyet nem foglal), és rsync-kel
   felküldi a VPS-re (`--delete`: amit itt törölnek vagy karanténba tesznek, ott is eltűnik), utána a listát.
   A VPS-en a kulcs csak a `/srv/szakirodalom-data` mappába írhat (rrsync), mást nem futtathat.
3. Napló: `data/szakirodalom-sync.log`. A kulcs `/root/.ssh/szakirodalom_sync`, a nyilvános fele
   `szakirodalom-sync-kulcs.pub` a projekt mappájában (ezt kell a VPS-re felvenni).

Beállítás a DSM-ben: Vezérlőpult → Feladatütemező → Létrehozás → Ütemezett feladat → Felhasználó által definiált
szkript; felhasználó: `root`; ütemezés: naponta, 10:00-kor (egyszer); szkript:
`bash /volume1/docker/pubmed-watch/szakirodalom-sync.sh` (a fájl ebből a repóból másolandó oda).

Az alábbi API-végpontok (`X-Library-Token: <LIBRARY_TOKEN>` fejléccel) a tükör óta nem kellenek a webes nézethez;
`LIBRARY_TOKEN` nélkül ki vannak kapcsolva:

| Végpont | Tartalom |
|---------|----------|
| `GET /library` | az értékelt cikkek listája (szűrő: `tier=1,2`) |
| `GET /library/stats` | darabszámok szintenként, utolsó értékelés, függő batchek |
| `GET /library/pdf/<pmid>` | a cikk PDF-je, bárhol van a PDF-mappában (a karanténban is) |

## Önfrissítés

A konténer minden induláskor a GitHubról tölti le a programot (`main` ág), ezért egy frissítéshez elég az
újraindítás. Ezt a figyelő maga intézi: naponta, fél órával a napi futás előtt (alapból 06:00-kor) megkérdezi a
GitHubtól a legújabb változat azonosítóját, és ha az eltér attól, amivel elindult, kilép; a Docker
(`restart: unless-stopped`) azonnal újraindítja, és az új kód tölti le magát. Az azonosítót a git-címről kérdezi
(mint a `git ls-remote`), nem az api.github.com-ról: annak óránként 60 kérés a kerete IP-címenként, amin az otthoni
hálózat minden eszköze osztozik, és 2026 decemberétől reggelente 429-cel elutasított; az API csak tartalék. Ha a
GitHub épp nem érhető el, nem indul újra. Ha induláskor nem derült ki, mi fut, az első sikeres ellenőrzéskor egyszer
újraindul, hogy biztosan a legújabb kód fusson. Kikapcsolás: `AUTO_UPDATE: "false"` a compose-ban. A futó változatot a
`GET /health` válaszának `version` mezője mutatja.

## Telepítés a NAS-ra

1. `\\Becalel\docker\pubmed-watch\` mappa, benne a [`compose.yaml`](compose.yaml) és egy üres `data` mappa.
2. Container Manager → Projekt → Létrehozás → név: `pubmed-watch`, útvonal: `/volume1/docker/pubmed-watch`.
3. A compose-ban írd be az `SMTP_PASSWORD` értékét. Opcionálisan: `API_TOKEN`, `N8N_WEBHOOK_URL`,
   `NCBI_API_KEY`, `UNPAYWALL_EMAIL`, `OPENALEX_API_KEY`, `ELSEVIER_API_KEY` (+ `ELSEVIER_INSTTOKEN`),
   `WILEY_TDM_TOKEN`, `CORE_API_KEY`, `LIBRARY_LINK_TEMPLATE`, `REQUEST_SIGNATURE`, `API_PUBLIC_URL`. Egyszeri műveletek: `DIGEST_ON_START_DAYS` (összesítő levél),
   `LINK_REFRESH_ON_START` (új érték = egyszeri teljes PDF-link frissítés, pl. új forrás bevezetése után).
4. Indítás. Az első próbához átmenetileg `RUN_ON_START: "true"`.

A program induláskor a GitHubról tölti le magát. Kód- vagy config-változás után: push a `main` ágra,
majd a projekt újraindítása. Napló: `data/pubmedwatch.log`, utolsó levél: `data/last_report.html`.

## Hangolás és fejlesztés

```bash
pip install -r requirements.txt pytest
python -m pytest                                   # offline tesztek, valódi PubMed/CT.gov válaszokból
PUBMEDWATCH_DATA=./data python -m pubmedwatch counts --days 30   # témánkénti napi átlag
PUBMEDWATCH_DATA=./data python -m pubmedwatch run --no-mail      # egy futás levél nélkül
PUBMEDWATCH_DATA=./data python -m pubmedwatch serve              # csak az API
PUBMEDWATCH_DATA=./data python -m pubmedwatch refresh-bibliography  # kötet/szám a PubMedből
PUBMEDWATCH_DATA=./data PDF_DIR=./pdfs python -m pubmedwatch organize  # PDF-ek mappákba rendezése
```

Források: NCBI E-utilities, Europe PMC REST API, ClinicalTrials.gov API v2, opcionálisan Unpaywall.
A program őszinte User-Agenttel, a szolgáltatók sebességkorlátait betartva kérdez le.
