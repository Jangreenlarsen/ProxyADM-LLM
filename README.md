# LLM-server

Installerer en lokal sprogmodel på en Debian 13-VM, så ProxyADM senere kan få sine logs analyseret. Intet forlader huset: serveren svarer kun proxyen og kan ikke selv åbne forbindelser.

**Status:** ISO'en er prøvet i virtuelle maskiner (BIOS og UEFI) med en CPU uden AVX2/FMA og den lille model, også med afbrudt hentning, strømsvigt, genstart og ændringer i menuen. Den store model kører på en ældre Xeon-CPU uden AVX2 (ESXi) med 7-15 sekunder pr. svar. Qwen4 kører på serveren og har bestået prøven i afsnit 4. ProxyADM viser serverens tilstand og bruger den til natanalysen.

## 1. Lav VM'en på ESXi

| Indstilling | Værdi |
|---|---|
| Gæstesystem | Debian GNU/Linux 13 (64-bit), EFI |
| CPU | 12 vCPU som 1 socket × 12 kerner, så VM'en kan holdes på én fysisk CPU. Hot add slået fra |
| RAM | 64 GB med «Reserve all guest memory» |
| Disk | 60 GB |
| Netkort | VMXNET3 på det net, serveren skal stå på |
| EVC | fra, eller mindst «Ivy Bridge». CPU'en skal vise AVX og F16C |

VM'en skal kunne nå internettet: modellen (15 GB) hentes ved første start, og Debian opdaterer sig selv.

## 2. Installér fra ISO'en

1. Læg `llm-server-<version>-amd64.iso` på et datastore, vælg den som VM'ens cd, og start VM'en.
2. Vælg *Installer LLM-server*. **Disken slettes**, men først når du har bekræftet det.
3. Svar på spørgsmålene:
   - VM'ens faste adresse med netmaske (fx `192.168.77.20/24`), gateway og DNS. Gateway og DNS er gættet på forhånd; ret dem, hvis de er forkerte.
   - Password til brugeren `llmadmin` (Debians tekst er på engelsk). Den bruger `sudo`; root har intet password.
   - Proxyens adresse: den eneste maskine, der må bruge modellen.
   - Det net, der må logge ind med SSH.
4. VM'en genstarter og sætter resten op selv. Konsollen viser, hvor langt den er. Er internettet væk, prøver den igen hvert minut, og hentningen fortsætter, hvor den slap.
5. Når konsollen skriver *LLM-serveren er klar*, viser den adresse, port, modelnavn og certifikatets fingeraftryk. Log ind som `llmadmin`, så åbner menuen; der ses API-nøglen, som er hemmelig.

Med 24 GB RAM eller mere vælges den store model, ellers den lille.

**Uden ISO:** på en Debian 13, du selv har installeret, kopieres mappen dertil, og `./install.sh` køres som root. Den bygger llama.cpp på maskinen. Er du logget ind med SSH fra et net, der ikke får adgang, stopper den, før du bliver lukket ude.

## 3. Prøv modellen

```bash
sudo python3 /opt/llm-server/setup/prove.py --out /root/resultat.json --url https://127.0.0.1:8443 --key-file /etc/llm-server/api-key --ca /etc/llm-server/cert.pem
```

Prøven sender 20 opdigtede døgn, ét fund ad gangen, også fem med et angreb rettet mod modellen. Den finder opfundne tal og stier, svar, der bare gentager fundet, engelsk og svar, der følger angriberen, og måler tiden. `/root/resultat.md` viser modellens svar ved siden af en fast, håndskrevet tekst. Modellen skal være tydeligt bedre, ellers er den ikke værd at bruge til dagsrapporten. **Resultat 2026-12-24:** det var Gemma 4 26B ikke, så dagsrapporten bruger faste tekster.

## 4. Prøv natanalysen

Kan en model finde det, faste regler ikke ser? Skift først model i menuen til *Qwen4 35B* (33 GB, kræver 40 GB RAM), og vælg så *Prøv natanalysen*. Prøven kører videre, når menuen lukkes, og fortsætter efter en afbrydelse.

Modellen får 16 opdigtede døgn på engelsk: 10 med ét skjult forløb (fx en langsom scanning, en maskine, der ringer ud med faste mellemrum, eller en backup, der udeblev) og 6 uden noget. Den skal henvise til linjer i loggen, og i en ny gennemgang prøver den at modbevise sine egne fund. Koden afgør, om forløbet blev fundet, om beviserne findes, og om en tekst fra en angriber ændrede svaret. Resultatet ligger i `/root/natanalyse.md`. Grænsen for at gå videre: mindst halvdelen fundet og højst ét falsk fund pr. uge.

## Drift

**Menuen** åbner, når `llmadmin` logger ind på konsollen eller med SSH (ellers `sudo llm-menu`). Den spørger om `llmadmin`s password, fordi den kører som root. Her ses status, API-nøgle og certifikat, og her skiftes nøgle, certifikat, proxyens adresse, SSH-net, port og model. API'et prøves automatisk efter hver ændring. Ny nøgle, port eller nyt certifikat skal også lægges ind i ProxyADM.

Det samme fra kommandolinjen (som root; `install.sh` ligger i `/opt/llm-server/setup`):

| Opgave | Kommando |
|---|---|
| Status og log | `systemctl status llm-server`, `journalctl -u llm-server` |
| Skift model | `./install.sh --model e4b` (eller `26b`, `qwen4`), evt. med `--make-room` |
| Ny nøgle eller nyt certifikat | `./install.sh --new-key`, `./install.sh --new-cert` (skal også skiftes i ProxyADM) |
| Ny adresse på VM'en | `./install.sh --new-cert`, da adressen står i certifikatet |
| Fjern firewallen midlertidigt (fra konsollen) | `nft delete table inet llm_server` |

Debian opdaterer sig selv (`unattended-upgrades`). llama.cpp og modellen er låst til bestemte versioner i toppen af `install.sh` og skifter kun, når de rettes dér. Hold øje med sikkerhedsrettelser til llama.cpp.

## Opdatering

Vælg *Søg efter opdatering* i menuen. Serveren henter den nyeste udgivelse fra GitHub-repoet i filen `REPO`. Den installeres kun, hvis den er underskrevet med nøglen i `release.pub` og er nyere end den installerede. Nøgle, certifikat og indstillinger bevares. Kan den nye version ikke starte, lægges den gamle tilbage. Intet opdateres af sig selv. En ny ISO er kun nødvendig til nyinstallation.

Fra version 0.8.0 kan det samme gøres fra ProxyADM under Administration → LLM-server. Portalen kan kun bede serveren søge og installere den nyeste underskrevne udgivelse; den kan hverken vælge en anden udgave eller sende filer.

Ny udgivelse: ret `VERSION` og `CHANGELOG.md`, commit og push `main`, og kør `LLM_SIGN_KEY=<nøgle> bash release.sh --publish` på udviklingsmaskinen.

## Status i ProxyADM

Fra version 0.5.0 kan proxyen spørge serveren om dens tilstand (model, modelfiler, disk, hukommelse og om API'et svarer). Opdatér serveren i menuen, vælg *Nøglen til status i ProxyADM*, og læg nøglen ind i ProxyADM under Administration → LLM-server. Står der en anden firewall mellem proxyen og serveren, skal den åbne for TCP 8444.

Fra version 0.6.0 kan modellen også skiftes og ubrugte modeller slettes fra samme side. En stor model hentes i baggrunden; den gamle kører, til den nye er hentet og kontrolleret. Er der ikke plads, slettes intet af sig selv: slet en model først.

Fra version 0.7.0 kan serveren desuden hente en ny model fra Hugging Face: indsæt adressen på en `.gguf`-fil i ProxyADM. Størrelse og SHA-256 slås op hos Hugging Face, og alle dele af en delt model hentes. Modellen skal kunne ligge i hukommelsen (fil × 1,1 + 3 GB), og llama.cpp i denne version skal kende den; kan den ikke startes, sættes den gamle tilbage. Hentede modeller får konteksten 16384 og vælges med *Brug* som de andre.

Samme version kan også modtage en modelfil fra din pc: vælg *Upload fil fra din PC* i ProxyADM, og åbn det link, der kommer frem. Siden ligger på LLM-serveren (`https://<serveren>:8445`), så pc'en skal være på admin-nettet (det, SSH er åbnet for), og en firewall imellem skal tillade TCP 8445. Certifikatet er serverens eget, så browseren advarer første gang; sammenlign fingeraftrykket med det i menuens status. Linket virker én gang og skal tages i brug inden en time.

## Sådan er den beskyttet

- llama.cpp bygges fra en bestemt commit af en bruger uden rettigheder, uden webside og værktøjer. Modelfilens SHA-256 kontrolleres.
- Tjenesten kører som egen bruger uden root, med https og API-nøgle, og kan kun skrive i sin egen midlertidige mappe.
- Firewallen lukker for alt andet end SSH fra admin-nettet og API'et fra proxyen. Tjenestens bruger kan ikke åbne forbindelser ud; det håndhæves både i nftables og i systemd.
- `/health` svarer uden nøgle, men kun til proxyen og maskinen selv.
- Administrationstjenesten kører som sin egen bruger uden rettigheder, kræver sin egen nøgle og nås kun af proxyen; den kan ikke selv åbne forbindelser ud.
- Den kan kun bestille «brug model», «slet model» og «hent model» fra huggingface.co. En root-enhed (`action.py`) kontrollerer bestillingen igen, og filerne hentes over https med kontrolsum. Der hentes fra alle udgivere (et bevidst valg), så en overtaget proxy kan lægge en hvilken som helst offentlig modelfil på serveren; modellen kører stadig uden rettigheder og uden net ud.
- Upload-tjenesten kører som en tredje bruger uden rettigheder og nås kun fra admin-nettet på port 8445; den kan ikke åbne forbindelser ud og kan kun skrive i `/srv/llm-server/incoming`. Den kræver en billet fra ProxyADM, som kun gemmes som kontrolsum. Root kontrollerer filerne igen (GGUF, hele delte modeller, RAM, ingen links), gør dem root-ejede og registrerer deres SHA-256. En overtaget upload-tjeneste kunne dog holde en fil åben og ændre den bagefter; modellen kører uden rettigheder.

## Valg

- **Gemma 4 26B A4B (Q4_0, Apache 2.0)**: en MoE-model, hvor kun ca. 3,8 af 25,2 mia. parametre bruges pr. ord, så den kan køre på en ældre CPU uden grafikkort. Filen er lavet af Googles version, der er trænet til 4 bit. Målt til 7-15 sekunder pr. svar på 12 kerner uden AVX2.
- **Qwen4 35B A3B (Q4_K_M, Apache 2.0)**: kun til natanalysen. Ca. 3 mia. parametre bruges pr. ord.
- **Tænkning er slået fra** (`--reasoning off`), fordi den ville gøre hvert svar flere gange langsommere. Natanalysen slår den til i sine egne kald.

## Byg ISO'en

Som root i en Debian 13-container, fra en ren udtjekning:

```bash
bash image/build-iso.sh --out <mappe> --cache <mappe>
```

Debians ISO og pakker kontrolleres mod Debians underskrifter. llama-server bygges i to udgaver, med og uden AVX2/FMA, og installationen vælger efter CPU'en. Nummeret står i `VERSION`.

## Licens

Copyright (C) 2026 Jan Green Larsen

GNU Affero General Public License v3.0 (se `LICENSE`). llama.cpp (MIT), Gemma 4 (Apache 2.0) og Debians pakker har deres egne licenser og hentes fra deres egne kilder.
