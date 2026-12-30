# Ændringer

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
