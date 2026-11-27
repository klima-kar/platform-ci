# platform-ci

Wspólne workflowy GitHub Actions platformy dev Klima-Kar (ADR-0001 w repo `infra`, §4.6).

| Workflow | Kiedy | Uprawnienia | Co |
|---|---|---|---|
| `test.yml` | PR i push | `contents: read` | `compose.dev.yml` + usługa testów z `x-platform.test`; wejście `docs-paths` — PR zmieniający tylko te ścieżki kończy się na zielono bez budowy i testów; czasy kroków w podsumowaniu przebiegu |
| `changes.yml` | PR (push i inne = wszystko) | `contents: read` | zmienione pliki PR i wyjście `sets` (`fromJSON(needs.changes.outputs.sets).<zestaw>`) dla zestawów ścieżek z wejścia `filters` |
| `build.yml` | push na gałąź domyślną | `contents: read`, `packages: write`, `pull-requests: read` | obraz `ghcr.io/klima-kar/<repo>:sha-<commit>`, wynik: `image`, `digest`; BuildKit: lokalny demon Dockera na runnerze self-hosted (VM `ci-runner`), zdalny (`buildkit`) albo buildx z cache GHA na `ubuntu-latest`; potem retencja GHCR (`prune-keep`, niżej) |
| `release-pr.yml` | po `build` | `contents: write`, `pull-requests: write` | PR „Wdrożenie” z gałęzi `deploy/<sha>` zmieniający `deploy/production.yml` |
| `guards.yml` | PR i push | `contents: read` | kontrole `agents`, komentarzy i budżetu `.md` oraz uwaga o plikach bramki (niżej) |
| `checks.yml` | PR i push w `platform-ci` | `contents: read` | własne CI: testy skryptów, `agents`, pliki bramki, komentarze, budżet `.md`, `actionlint`, `zizmor` |

Repo projektów wywołują je **po SHA** (szablon `devbox/template/platform.yml` w `infra`). Zmiany tutaj: PR, potem podbicie SHA w projektach.
Akcje zewnętrzne przypięte po SHA. Dostęp: *Settings → Actions → General → Access: Accessible from repositories in the 'klima-kar' organization*.
Wzorce ścieżek (`filters`, `docs-paths`): oddzielone spacjami; zakończony `/` = katalog z podkatalogami; inne = glob bash dopasowany do całej ścieżki, `*` przechodzi przez `/` (`*.md` = Markdown w całym repo).
Test lokalny dopasowania (bez CI w tym repo): `bash tests/test-changes.sh`.
**Retencja GHCR (`build.yml`, wejście `prune-keep`, domyślnie `10`, `0` = wyłączone):** po udanym pushu zostaje N najnowszych wersji z tagiem oraz digesty, na których produkcja działa albo do których wraca (właśnie zbudowany, `deploy/production.yml` z 5 ostatnich zmian na gałęzi i z otwartych gałęzi `deploy/*`); starsze wersje z tagiem i wersje bez tagu starsze niż 24 h są usuwane. Pakiety publiczne są pomijane. Błąd API (np. 403 — repo bez roli *Admin* w *Package settings → Manage Actions access*) to tylko ostrzeżenie: krok nigdy nie psuje budowania.
Repo zmienia agent infra albo właściciel — **nie** bot devboxa.

## Strażnicy (`guards.yml`, infra#228)

| Akcja | Co sprawdza | Wynik |
|---|---|---|
| `actions/agents` ([agents_check.py](actions/agents/agents_check.py)) | budżet kontekstu: `AGENTS.md`/`CLAUDE.md` ≤ 10 000 B, `description` skilla ≤ 200 znaków (oraz `name`); układ plików agentów jak `agents-check` w infra | **kto dotyka, ten naprawia:** błąd tylko dla plików zmienionych w PR, reszta to uwagi. Najpierw test czułości (`--self-test`) |
| `actions/gate-files` ([gate_files.py](actions/gate-files/gate_files.py)) | PR zmienia pliki własnej bramki: plik bazowy zapadki, wyjątki, hooki, `REVIEW.md`, komenda weryfikacji, workflowy, konfiguracja kontroli komentarzy i `.md` oraz lista repo `.github/gate-files` (czytana z gałęzi bazowej) | ostrzeżenie i sekcja w podsumowaniu; nigdy nie blokuje |
| `actions/comments` ([check_comments.py](actions/comments/check_comments.py), infra#681) | polityka komentarzy z ERP (`bin/check-comments`): wolno tylko dyrektywy narzędzi, licencje, `TODO(#N)`, `WHY: <powód>` (z liniami kontynuacji) i JSDoc na `export ` w `jsdoc_export_dirs`; stare komentarze zamrożone w `.comment-baseline.json` (format ERP) | `comments-mode: auto` (domyślnie): `observe` tylko w repo z `.comment-baseline.json` lub `.github/comment-policy.json`, inaczej pominięte z uwagą; `observe`/`enforce` zawsze, `off` wyłącza. Kto dotyka, ten naprawia |
| `actions/docs-budget` ([docs_check.py](actions/docs-budget/docs_check.py), infra#681) | `.md` ≤ 15 000 B (większe zamrożone w `.docs-baseline.json` mogą tylko maleć); nowe pliki o nazwach roboczych (`SPEC.md`, `task.md`, `TODO.md`, `PLAN.md`, `*_PLAN.md`, `*_REPORT.md`, `RECON.md`, `STATE.md`, `HISTORY.md`, `deploy/*.md`) odrzucone — plany i stan do Issues, wdrożenia do `infra` | `docs-mode: observe` (domyślnie), `enforce`, `off`. Rozmiar liczy się dla plików zmienionych w PR, nazwa dla dodanych |

- **Języki komentarzy:** `.py`, `.js/.mjs/.cjs/.ts/.tsx/.jsx`, `.html` (HTML i Django/Jinja), `.astro` (HTML, `{/* */}`, frontmatter i `<script>`), `.sh`, `Dockerfile*`, skrypty bez rozszerzenia z shebangiem; w shellu i Dockerfile tylko komentarze całoliniowe. Bez `--base` liczy się całe drzewo (lokalnie, pre-commit, push).
- **Konfiguracja (opcjonalna, pliki bramki):** `.github/comment-policy.json` — `enabled`, `include`/`exclude` (wpis z `/` na końcu = katalog na dowolnej głębokości, inny = regex; domyślnie bez `migrations/`, `node_modules/`, `dist/`, `build/`, `.venv/`, `vendor/`, `static/`, `*.min.js`), `jsdoc_export_dirs`, `extra_directives`, `baseline_file`. `.github/docs-budget.json` — `max_bytes`, `exclude`/`extra_exclude` (globy jak w `gate_files.py`; domyślnie `CHANGELOG.md`, `content/`, `input/`, `build/`, `tests/golden/`, `**/rules/srd-*/`, `**/posnet/docs/` i katalogi zależności), `forbidden_patterns`/`extra_forbidden_patterns`, `allow_names`, `baseline_file`.
- **Włączenie w projekcie:** `python3 check_comments.py . --init` i `python3 docs_check.py . --init` zapisują pliki bazowe (zapadka: `--prune` tylko usuwa lub obniża wpisy, `check_comments.py . --move OLD NEW` przy zmianie nazwy pliku). Commit pliku bazowego to zmiana bramki — opisz ją w PR.
- **Tryb obserwacji:** nowe bramki startują z `agents-mode: observe` (problem w zmienionym pliku = ostrzeżenie) i `LINT_MODE: observe` w `checks.yml`. Przejście na `enforce` to osobny PR po okresie obserwacji.
- **Skrypty z gałęzi bazowej:** `guards.yml` woła akcje przez `uses: $/actions/...` (to samo repo i SHA, które przypiął wywołujący), więc PR projektu nie zmieni kontroli, która go ocenia; własne PR-y `platform-ci` uruchamiają kopie skryptów z `HEAD^1` (`checks.yml`). Zmienione pliki = różnica względem `HEAD^1` checkoutu scalenia PR od GitHuba (tylko zmiany PR, nawet gdy gałąź bazowa poszła dalej); przy innym checkoucie — względem SHA bazy PR. Wymaga runnera ≥ 2.336.0.
- **Wywołanie w repo projektu** (obok `test`, wymaga `actions/checkout` z `fetch-depth: 0` — robi to `guards.yml`):

```yaml
  guards:
    uses: klima-kar/platform-ci/.github/workflows/guards.yml@<sha>
    with:
      runs-on: ${{ vars.CI_RUNS_ON || '"ubuntu-latest"' }}
    permissions:
      contents: read
```

- **Repo publiczne** (OotD, klimakar-website) nie wywołają prywatnego `platform-ci`: kopiują skrypt (samodzielny, Python 3.9+ i git; tak samo `check_comments.py` i `docs_check.py`) do `.github/scripts/agents_check.py` z komentarzem o SHA źródła i uruchamiają **kopię z gałęzi bazowej**:

```yaml
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - name: agents (script from the base branch)
        if: github.event_name == 'pull_request'
        env:
          PR_BASE: ${{ github.event.pull_request.base.sha }}
          PR_HEAD: ${{ github.event.pull_request.head.sha }}
        run: |
          set -euo pipefail
          # HEAD^1 of GitHub's merge checkout (second parent = PR head) = the base branch as merged, else the PR base
          if [ "$(git rev-parse -q --verify 'HEAD^2' || true)" = "$PR_HEAD" ]; then base='HEAD^1'; else base=$PR_BASE; fi
          git cat-file -e "$base^{commit}"
          f=.github/scripts/agents_check.py
          # the first PR adding the copy has none on the base - it runs its own (gate file, the reviewer checks it)
          if git cat-file -e "$base:$f" 2>/dev/null; then git show "$base:$f" > "$RUNNER_TEMP/agents_check.py"; else cp "$f" "$RUNNER_TEMP/agents_check.py"; fi
          python3 "$RUNNER_TEMP/agents_check.py" --self-test
          python3 "$RUNNER_TEMP/agents_check.py" . --base "$base" --github
```

- **Testy:** `python3 -m unittest discover -s tests` (syntetyczne repo, bez sieci); lokalnie: `python3 actions/<akcja>/<skrypt>.py <repo> [--base origin/main] [--mode enforce]` i `--self-test`.
