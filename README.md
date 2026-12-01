# platform-ci

Wspólne workflowy GitHub Actions platformy dev Klima-Kar (ADR-0001 w repo `infra`, §4.6).

| Workflow | Kiedy | Uprawnienia | Co |
|---|---|---|---|
| `test.yml` | PR i push | `contents: read` | `compose.dev.yml` + usługa testów z `x-platform.test`; wejście `docs-paths` — PR zmieniający tylko te ścieżki kończy się na zielono bez budowy i testów; czasy kroków w podsumowaniu przebiegu |
| `changes.yml` | PR (push i inne = wszystko) | `contents: read` | zmienione pliki PR i wyjście `sets` (`fromJSON(needs.changes.outputs.sets).<zestaw>`) dla zestawów ścieżek z wejścia `filters` |
| `build.yml` | push na gałąź domyślną (`push: true`) i PR (`push: false`) | `contents: read`, `packages: write`, `pull-requests: read` (zawsze, też przy `push: false`) | jeden obraz na wywołanie (`image`, `dockerfile`, `target`); push: `ghcr.io/klima-kar/<repo>:sha-<commit>`, artefakt digestu i retencja GHCR; PR: sam build bez poświadczeń. Wyniki: `image`, `digest`, `trusted`, `runs-on` (niżej: *Wydania*) |
| `version.yml` | po `build` na pushu | `contents: write`, `packages: write` | wydanie z pliku wersji: tag `vX.Y.Z` i `:X.Y.Z` na tym samym digeście (niżej: *Wydania*) |
| `guards.yml` | PR i push | `contents: read` | kontrole `agents`, komentarzy i budżetu `.md` oraz uwaga o plikach bramki (niżej) |
| `checks.yml` | PR i push w `platform-ci` | `contents: read` | własne CI: testy skryptów, `agents`, pliki bramki, komentarze, budżet `.md`, `actionlint`, `zizmor` |

Repo projektów wywołują je **po SHA** (szablon `devbox/template/platform.yml` w `infra`). Zmiany tutaj: PR, potem podbicie SHA w projektach.
Akcje zewnętrzne przypięte po SHA. Dostęp: *Settings → Actions → General → Access: Accessible from repositories in the 'klima-kar' organization*.
Wzorce ścieżek (`filters`, `docs-paths`): oddzielone spacjami; zakończony `/` = katalog z podkatalogami; inne = glob bash dopasowany do całej ścieżki, `*` przechodzi przez `/` (`*.md` = Markdown w całym repo).
Test lokalny dopasowania (bez CI w tym repo): `bash tests/test-changes.sh`.
**Retencja GHCR (`build.yml`, wejście `prune-keep`, domyślnie `10`, `0` = wyłączone):** po udanym pushu zostaje N najnowszych wersji z tagiem, właśnie zbudowany digest i każde wydanie (tag `X.Y.Z` z `version.yml`); starsze wersje z tagiem i wersje bez tagu starsze niż 24 h są usuwane. Digesty produkcji są w `infra` (`stacks/<projekt>/.env`), poza zasięgiem kroku — N musi pokryć buildy od ostatniego wdrożenia. Pakiety publiczne są pomijane. Błąd API (np. 403 — repo bez roli *Admin* w *Package settings → Manage Actions access*) to tylko ostrzeżenie: krok nigdy nie psuje budowania.
Repo zmienia agent infra albo właściciel — **nie** bot devboxa.

## Wydania (`build.yml` + `version.yml`, ADR-0006 w infra)

- **`build.yml`, wejścia:** `image` (domyślnie `ghcr.io/<owner>/<repo>`), `dockerfile`, `context`, `target` (etap Dockerfile, pusty = ostatni), `push` (`true` domyślnie; `false` = sam build na PR zamiast własnego `image-check`: bez logowania do GHCR, wypychania, artefaktu i `prune`), `cache-scope` (cache GHA na `ubuntu-latest`, domyślnie z nazwy obrazu — dwa obrazy z repo nie nadpisują sobie cache; dawny wspólny zakres `buildkit` znika, więc pierwszy build po podbiciu SHA idzie bez cache), `runs-on`, `buildkit` (nieużywany od infra#675), `prune-keep`.
- **`build.yml`, wyniki:** `image`, `digest` (pusty przy `push: false`), `trusted` (`'true'` tylko dla pushu/przebiegu właściciela albo scalenia PR na gałęzi domyślnej; ponowne uruchomienie przez kogoś innego niż właściciel lub pierwotny autor — `github.triggering_actor` — nie jest zaufane; przy „Re-run failed jobs” `build` i `version` sprawdzają to ponownie), `runs-on` (runner, na którym szedł build).
- **Artefakt digestu (`push: true`):** `image-digest-<obraz>-sha256-<hex>` (`<obraz>` = ostatni człon nazwy), plik `image-digest.txt` z linią `<image>@sha256:<hex>`, retencja 90 dni. Nie koliduje z dawnym `image-digest-sha256-<hex>` z jobów `digest` projektów.
- **`version.yml`, wejścia:** `version-file`, `version-pattern` (regex Pythona z jedną grupą, tryb wieloliniowy), `images` (`<image>@sha256:<hex>` oddzielone spacją lub nową linią), `trusted`, `runs-on`; wyniki `version`, `tag`, `released`. Wersja musi mieć postać `X.Y.Z`. Brak taga `vX.Y.Z` → przy `trusted == 'true'` dopina `:X.Y.Z` do każdego digestu (`imagetools create`, poświadczenia w osobnym `DOCKER_CONFIG`), potem zakłada tag (adnotowany, przez API); bez zaufania tylko uwaga. Tag na tym commicie → nic. Tag na innym commicie → nic, jeśli to przodek, a ten commit nie zmienił wersji (zwykła zmiana po wydaniu); inaczej błąd. Publikuje tylko push na gałąź domyślną. Błąd `version` czerwieni przebieg (`deploy verify` go nie przyjmie). Wywołujący potrzebuje `concurrency` na gałąź (jak szablon w infra).
- **Wywołanie (jeden obraz + wydanie)** — dwa obrazy: drugi job `build-<wariant>` z `image`/`dockerfile`/`target`, a w `images` obu oddzielonych spacją:

```yaml
  build:
    needs: test
    if: github.event_name == 'push' && github.ref_name == github.event.repository.default_branch
    uses: klima-kar/platform-ci/.github/workflows/build.yml@<sha>
    with:
      runs-on: ${{ vars.CI_BUILD_RUNS_ON || vars.CI_RUNS_ON || '"ubuntu-latest"' }}
    permissions: { contents: read, packages: write, pull-requests: read }
  image-check: # PR: ten sam build bez wypychania
    if: github.event_name == 'pull_request'
    uses: klima-kar/platform-ci/.github/workflows/build.yml@<sha>
    with:
      push: false
      runs-on: ${{ vars.CI_RUNS_ON || '"ubuntu-latest"' }}
    permissions: { contents: read, packages: write, pull-requests: read }
  version:
    needs: build
    uses: klima-kar/platform-ci/.github/workflows/version.yml@<sha>
    with:
      version-file: pyproject.toml
      version-pattern: '^version\s*=\s*"([^"]+)"'
      images: ${{ needs.build.outputs.image }}@${{ needs.build.outputs.digest }}
      trusted: ${{ needs.build.outputs.trusted }}
      runs-on: ${{ needs.build.outputs.runs-on }}
    permissions: { contents: write, packages: write }
```

- **`release-pr.yml` usunięty** (nieużywany od 2026-11-04; wdrożenia: ADR-0012 w infra). Projekty przypięte do starszych SHA działają dalej.

## Strażnicy (`guards.yml`, infra#228)

| Akcja | Co sprawdza | Wynik |
|---|---|---|
| `actions/agents` ([agents_check.py](actions/agents/agents_check.py)) | budżet kontekstu: `AGENTS.md`/`CLAUDE.md` ≤ 10 000 B, `description` skilla ≤ 200 znaków (oraz `name`); układ plików agentów jak `agents-check` w infra | **kto dotyka, ten naprawia:** błąd tylko dla plików zmienionych w PR, reszta to uwagi. Najpierw test czułości (`--self-test`) |
| `actions/gate-files` ([gate_files.py](actions/gate-files/gate_files.py)) | PR zmienia pliki własnej bramki: plik bazowy zapadki, wyjątki, hooki, `REVIEW.md`, komenda weryfikacji, workflowy, konfiguracja kontroli komentarzy i `.md` oraz lista repo `.github/gate-files` (czytana z gałęzi bazowej) | ostrzeżenie i sekcja w podsumowaniu; nigdy nie blokuje |
| `actions/comments` ([check_comments.py](actions/comments/check_comments.py), infra#681) | polityka komentarzy z ERP (`bin/check-comments`): wolno tylko dyrektywy narzędzi, licencje, `TODO(#N)`, `WHY: <powód>` (z liniami kontynuacji) i JSDoc na `export ` w `jsdoc_export_dirs`; stare komentarze zamrożone w `.comment-baseline.json` (format ERP) | `comments-mode: auto` (domyślnie): `observe` tylko w repo z `.comment-baseline.json` lub `.github/comment-policy.json`, inaczej pominięte z uwagą; `observe`/`enforce` zawsze, `off` wyłącza. Kto dotyka, ten naprawia |
| `actions/docs-budget` ([docs_check.py](actions/docs-budget/docs_check.py), infra#681) | `.md` ≤ 15 000 B (większe zamrożone w `.docs-baseline.json` mogą tylko maleć; nieaktualny wpis — plik usunięty albo już w limicie — to błąd niezależnie od zakresu PR, usuń go `--prune`); nowe pliki o nazwach roboczych (`SPEC.md`, `task.md`, `TODO.md`, `PLAN.md`, `*_PLAN.md`, `*_REPORT.md`, `RECON.md`, `STATE.md`, `HISTORY.md`, `deploy/*.md`) odrzucone — plany i stan do Issues, wdrożenia do `infra` | `docs-mode: observe` (domyślnie), `enforce`, `off`. Rozmiar liczy się dla plików zmienionych w PR, nazwa dla dodanych |

- **Języki komentarzy:** `.py`, `.js/.mjs/.cjs/.ts/.tsx/.jsx`, `.html` (HTML i Django/Jinja, `<script>` jako JS, `<style>` jako CSS), `.astro` (HTML, frontmatter, wyrażenia `{…}` z zagnieżdżonym JSX, `<script>`, `<style>`), `.sh/.bash`, `.yml/.yaml`, `.css`, `.scss/.less/.sass` (też `//`, poza napisami i `url(...)`), `.php`, `.pl/.pm`, `Dockerfile*` (bez `Dockerfile.md`), `.htaccess`, skrypty bez rozszerzenia z shebangiem (python, perl, node, sh). Shell, YAML, Python, JS i PHP: komentarze całoliniowe i na końcu linii (napisy, heredoki, `$#`, `${#a[@]}`, arytmetyka i wzorce `case` to nie komentarze); bloki `|`/`>` YAML to dane, poza `run:` (shell; Python przy `shell: python`; inne powłoki pominięte) i `script:` akcji `actions/github-script` (JS) — te sprawdzane jak kod; Dockerfile, Perl i `.htaccess`: tylko całoliniowe. Dyrektywy tylko we własnym języku (`noqa` w Pythonie, `shellcheck` w shellu, `syntax=`/`hadolint` w Dockerfile, `global` w bloku JS) plus wspólne (licencje, `i18n-pl`, `gitleaks:allow`); w YAML wolno `# vX.Y.Z` za pinem SHA akcji. Pusty komentarz i samo `WHY:` bez powodu to błąd. Bez `--base` liczy się całe drzewo (lokalnie, pre-commit, push).
- **Konfiguracja (opcjonalna, pliki bramki):** `.github/comment-policy.json` — `enabled`, `include`/`exclude` (wpis z `/` na końcu = katalog na dowolnej głębokości, inny = regex; domyślnie bez `migrations/`, `node_modules/`, `dist/`, `build/`, `.venv/`, `vendor/`, `static/`, `*.min.js`), `jsdoc_export_dirs`, `extra_directives`, `baseline_file`. `.github/docs-budget.json` — `max_bytes`, `exclude`/`extra_exclude` (globy jak w `gate_files.py`; domyślnie `CHANGELOG.md`, `content/`, `input/`, `build/`, `tests/golden/`, `**/rules/srd-*/`, `**/posnet/docs/` i katalogi zależności), `forbidden_patterns`/`extra_forbidden_patterns`, `allow_names`, `baseline_file`.
- **Włączenie w projekcie:** `python3 check_comments.py . --init` i `python3 docs_check.py . --init` zapisują pliki bazowe (zapadka: `--prune` tylko usuwa lub obniża wpisy, `check_comments.py . --move OLD NEW` przy zmianie nazwy pliku). Commit pliku bazowego to zmiana bramki — opisz ją w PR.
- **Tryb obserwacji:** nowe bramki w projektach startują z `agents-mode: observe` (problem w zmienionym pliku = ostrzeżenie); przejście na `enforce` to osobny PR po okresie obserwacji. Własne `checks.yml` działa z `LINT_MODE: enforce` (`agents`, komentarze, budżet `.md`, `actionlint`, `zizmor`).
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
          if [ "$(git rev-parse -q --verify 'HEAD^2' || true)" = "$PR_HEAD" ]; then base='HEAD^1'; else base=$PR_BASE; fi
          git cat-file -e "$base^{commit}"
          f=.github/scripts/agents_check.py
          # WHY: the first PR adding the copy has none on the base - it runs its own (a gate file the reviewer checks).
          if git cat-file -e "$base:$f" 2>/dev/null; then git show "$base:$f" > "$RUNNER_TEMP/agents_check.py"; else cp "$f" "$RUNNER_TEMP/agents_check.py"; fi
          python3 "$RUNNER_TEMP/agents_check.py" --self-test
          python3 "$RUNNER_TEMP/agents_check.py" . --base "$base" --github
```

- **Testy:** `python3 -m unittest discover -s tests` (syntetyczne repo, bez sieci); lokalnie: `python3 actions/<akcja>/<skrypt>.py <repo> [--base origin/main] [--mode enforce]` i `--self-test`.
