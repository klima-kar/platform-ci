# platform-ci

Wspólne workflowy i akcje GitHub Actions projektów Klima-Kar, wołane z gałęzi `main`: [`test.yml`](.github/workflows/test.yml) (strażnicy i testy w kontenerach), [`build.yml`](.github/workflows/build.yml) (obraz do GHCR), [`actions/guards`](actions/guards/action.yml) (kontrole plików zmienionych w PR), [`actions/route`](actions/route/action.yml) (czy przebieg może publikować).

Wejścia i wyniki opisuje pole `description` w każdym z tych plików, reguły i konfigurację strażników — początek plików [`actions/guards/*.py`](actions/guards), uruchomienie lokalne — `actions/guards/guards --help`.
