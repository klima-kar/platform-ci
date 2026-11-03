# platform-ci

Wspólne workflowy GitHub Actions platformy dev Klima-Kar (ADR-0001 w repo `infra`, §4.6).

| Workflow | Kiedy | Uprawnienia | Co |
|---|---|---|---|
| `test.yml` | PR i push | `contents: read` | `compose.dev.yml` + usługa testów z `x-platform.test` |
| `build.yml` | push na gałąź domyślną | `contents: read`, `packages: write` | obraz `ghcr.io/karpiq24/<repo>:sha-<commit>`, wynik: `image`, `digest` |
| `release-pr.yml` | po `build` | `contents: write`, `pull-requests: write` | PR „Wdrożenie” z gałęzi `deploy/<sha>` zmieniający `deploy/production.yml` |

Repo projektów wywołują je **po SHA** (szablon `devbox/template/platform.yml` w `infra`). Zmiany tutaj: PR, potem podbicie SHA w projektach.
Akcje zewnętrzne przypięte po SHA. Dostęp: *Settings → Actions → General → Access: Accessible from repositories owned by karpiq24*.
Repo zmienia agent infra albo właściciel — **nie** bot devboxa.
