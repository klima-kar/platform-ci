# platform-ci

Wspólne workflowy GitHub Actions platformy dev Klima-Kar (ADR-0001 w repo `infra`, §4.6).

| Workflow | Kiedy | Uprawnienia | Co |
|---|---|---|---|
| `test.yml` | PR i push | `contents: read` | `compose.dev.yml` + usługa testów z `x-platform.test`; wejście `docs-paths` — PR zmieniający tylko te ścieżki kończy się na zielono bez budowy i testów; czasy kroków w podsumowaniu przebiegu |
| `changes.yml` | PR (push i inne = wszystko) | `contents: read` | zmienione pliki PR i wyjście `sets` (`fromJSON(needs.changes.outputs.sets).<zestaw>`) dla zestawów ścieżek z wejścia `filters` |
| `build.yml` | push na gałąź domyślną | `contents: read`, `packages: write` | obraz `ghcr.io/karpiq24/<repo>:sha-<commit>`, wynik: `image`, `digest` |
| `release-pr.yml` | po `build` | `contents: write`, `pull-requests: write` | PR „Wdrożenie” z gałęzi `deploy/<sha>` zmieniający `deploy/production.yml` |

Repo projektów wywołują je **po SHA** (szablon `devbox/template/platform.yml` w `infra`). Zmiany tutaj: PR, potem podbicie SHA w projektach.
Akcje zewnętrzne przypięte po SHA. Dostęp: *Settings → Actions → General → Access: Accessible from repositories owned by karpiq24*.
Wzorce ścieżek (`filters`, `docs-paths`): oddzielone spacjami; zakończony `/` = katalog z podkatalogami; inne = glob bash dopasowany do całej ścieżki, `*` przechodzi przez `/` (`*.md` = Markdown w całym repo).
Test lokalny dopasowania (bez CI w tym repo): `bash tests/test-changes.sh`.
Repo zmienia agent infra albo właściciel — **nie** bot devboxa.
