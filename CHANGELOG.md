# Ændringer

## 0.8.0 (2027-01-02)

- ProxyADM kan søge efter en ny udgave af LLM-serveren og installere den (Administration → LLM-server). Det er den samme opdatering som i menuen: kun en underskrevet og nyere udgave, og den gamle lægges tilbage, hvis den nye ikke kan startes.
- Denne udgave skal installeres fra menuen (*Søg efter opdatering*); derefter kan det gøres fra ProxyADM.

## 0.7.0 (2026-12-30)

- ProxyADM kan få serveren til at hente en ny model fra Hugging Face ud fra adressen på en `.gguf`-fil, også delte modeller. Størrelse og SHA-256 slås op, en afbrudt hentning fortsætter, og RAM og diskplads tjekkes først. Hentede modeller kan bruges og slettes som de andre.
- En modelfil kan uploades fra en pc på admin-nettet til port 8445. ProxyADM bestiller en billet til upload-siden; tjenesten kører som egen bruger, og root kontrollerer filerne, før de kommer i kataloget.

## 0.6.0 (2026-12-30)

- ProxyADM kan skifte model og slette modeller, der ikke er i brug. Kun de tre modeller i kataloget; en root-enhed kontrollerer bestillingen igen og udfører den.
- Kan den nye model ikke tages i brug, sættes den gamle tilbage. Intet slettes uden at være valgt.
- Et modelskift gemmes først, når den nye model er hentet; en afbrudt hentning skifter ikke model senere. En hentning, der går i stå, afbrydes og forsøges igen.

## 0.5.0 (2026-12-30)

- Ny administrationstjeneste, så ProxyADM kan vise serverens tilstand: model, modelfiler, disk og hukommelse. Den kan kun læse, har sin egen nøgle og svarer kun proxyen på port 8444.
- Menupunktet «Nøglen til status i ProxyADM».

## 0.4.0 (2026-12-24)

- Ny prøve, «Prøv natanalysen»: kan modellen finde det, faste regler ikke ser? 16 opdigtede døgn med kendt facit.
- Modellen Qwen4 35B kan vælges til prøven (33 GB at hente, 40 GB RAM).
- Er der ikke plads på disken, kan de andre modeller slettes først.

## 0.3.0 (2026-12-24)

- Menupunktet «Søg efter opdatering» henter nye versioner fra GitHub. Pakken skal være underskrevet.
- Modellen bliver bedt om at forklare betydning, årsag og første skridt i stedet for at gentage tallene.
- Prøven finder også opfundne stier og gentagelser og viser modellen ved siden af faste tekster.
- Prøvespørgsmålet i menuen siger nu tydeligt, at det er opdigtet.

## 0.2.0 (2026-12-24)

- Menu til API-indstillingerne på konsollen og via SSH.

## 0.1.0 (2026-12-24)

- Installations-ISO med Debian 13 og færdigbygget llama-server.
