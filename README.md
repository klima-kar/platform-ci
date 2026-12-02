# platform-ci

Wspólne workflowy i akcje GitHub Actions dla projektów Klima-Kar: testy w kontenerach, budowa obrazu do GHCR, wydania z pliku wersji i strażnicy jakości PR.

Projekty wołają je z gałęzi `main` (bez przypinania SHA). Zmiana tutaj działa we wszystkich projektach po scaleniu jednego PR; złą zmianę cofa jeden revert. Akcje zewnętrzne są przypięte po SHA. Wymagany runner ≥ 2.336.0 (składnia `$/` dla akcji z tego samego repo i commita).

| Element | Kiedy działa | Co robi |
|---|---|---|
| [`test.yml`](.github/workflows/test.yml) | PR i push | strażnicy (tylko PR) i testy z `compose.dev.yml` |
| [`build.yml`](.github/workflows/build.yml) | PR: sam build; push na gałąź domyślną: build i publikacja | jeden obraz na wywołanie |
| [`version.yml`](.github/workflows/version.yml) | tylko push | wydanie `vX.Y.Z` z pliku wersji |
| [`actions/guards`](actions/guards) | krok w jobie, tylko PR | cztery kontrole zmienionych plików |
| [`actions/route`](actions/route) | krok w jobie | czy przebieg może publikować |

## Szablon projektu

```yaml
name: platform
on:
  pull_request:
  push:
    branches: [main]
permissions: {}
concurrency:
  group: platform-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  test:
    uses: klima-kar/platform-ci/.github/workflows/test.yml@main
    with:
      docs-paths: '*.md docs/'
    permissions:
      contents: read
  build:
    needs: test
    uses: klima-kar/platform-ci/.github/workflows/build.yml@main
    with:
      paths: Dockerfile .dockerignore pyproject.toml src/ .github/workflows/platform.yml
    permissions:
      contents: read
      packages: write
      pull-requests: read
  version:
    needs: build
    uses: klima-kar/platform-ci/.github/workflows/version.yml@main
    with:
      version-file: pyproject.toml
      version-pattern: '^version\s*=\s*"([^"]+)"'
      images: ${{ needs.build.outputs.image }}@${{ needs.build.outputs.digest }}
      trusted: ${{ needs.build.outputs.trusted }}
      runs-on: ${{ needs.build.outputs.runs-on }}
    permissions:
      contents: write
      packages: write
```

Na PR zajmuje to dwa joby runnera (`test`, potem `build` albo jego pominięcie w kilka sekund), na pushu cztery (`test`, `route`, `build`, `version`). Drugi obraz: kolejny job `build-<wariant>` z `image`/`dockerfile`/`target` i oba obrazy w `images` oddzielone spacją. Repo bez obrazu: sam job `test` albo krok `actions/guards` we własnym jobie.

**Runner:** wejście `runs-on` (JSON, np. `'["self-hosted","linux"]'`) jest opcjonalne. Puste = zmienna repo projektu `CI_RUNS_ON`, a bez niej `"ubuntu-latest"`. Zmiana runnera projektu to zmiana jednej zmiennej, bez edycji workflowu. Repo publiczne przyjmujące PR z forków nie powinno kierować ich na runnery self-hosted.

**Wzorce ścieżek** (`paths`, `docs-paths`): oddzielone spacjami lub nowymi liniami; zakończony `/` = katalog z podkatalogami (od korzenia repo); inny = glob bash dopasowany do całej ścieżki, `*` przechodzi przez `/` (`*.md` = Markdown w całym repo).

## `test.yml`

Wejścia: `compose-file` (domyślnie `compose.dev.yml`), `docs-paths` (domyślnie puste), `runs-on`. Uprawnienia: `contents: read`.

- Checkout z `fetch-depth: 2`, potem na PR krok `actions/guards` z trybami domyślnymi (`enforce`) — także gdy PR zmienia tylko dokumentację. Inne tryby: krok `actions/guards` z `with:` we własnym jobie.
- Usługa testów: `x-platform.test` z pliku compose (domyślnie `test`), budowana i uruchamiana pod własną nazwą projektu compose (runner może dzielić demona Dockera).
- PR, którego wszystkie pliki pasują do `docs-paths`, kończy się bez budowy i testów. Testy idą też po czerwonych strażnikach, żeby jeden przebieg pokazał wszystkie problemy.
- Czasy kroków w podsumowaniu przebiegu.

## `build.yml`

Wejścia: `context` (`.`), `dockerfile` (`Dockerfile`), `target` (pusty = ostatni etap), `image` (domyślnie `ghcr.io/<owner>/<repo>`), `paths` (puste = zawsze buduj), `every-push` (`true`), `cache-scope` (domyślnie z nazwy obrazu), `prune-keep` (`10`), `runs-on`. Uprawnienia wywołującego: `contents: read`, `packages: write`, `pull-requests: read` (GitHub sprawdza je także dla przebiegu, który nic nie publikuje).

Wyniki: `image`, `digest` (`sha256:…`, pusty, gdy nic nie opublikowano), `trusted` (`'true'`/`'false'`), `runs-on` (runner budowy — dla `version.yml`).

- **Publikacja tylko na pushu na gałąź domyślną:** tag `sha-<commit>`, artefakt digestu i retencja GHCR. Każde inne zdarzenie (PR, push na inną gałąź, ręczne uruchomienie) = sam build bez logowania do GHCR. Na harmonogramie (`schedule`) job budowy jest pomijany i nie zajmuje runnera: nocny przebieg wywołującego nie buduje obrazów.
- **`paths` na PR:** gdy żaden zmieniony plik PR (lista z API, z poprzednią nazwą przy zmianie nazwy) nie pasuje, obraz nie jest budowany, a job kończy się na zielono. Brak listy, błąd API albo ≥ 3000 ścieżek = build.
- **`paths` na pushu:** push zawsze buduje; przy `every-push: false` wzorce sprawdzają zakres pushu (`before...sha` z API). Nieznany lub zerowy `before`, błąd porównania, push nie fast-forward albo ≥ 300 ścieżek = build. `version.yml` po pominiętym buildzie niczego nie wydaje.
- **Joby:** PR to jeden job (`route` pominięty). Na pushu na gałąź domyślną job `route` ([`actions/route`](actions/route)) decyduje o zaufaniu: zaufany build zostaje na runnerze projektu, niezaufany na runnerze self-hosted idzie na `ubuntu-latest`. „Re-run failed jobs” przez kogoś spoza właściciela i pierwotnego autora zatrzymuje się przed poświadczeniami.
- **Cache:** na runnerach GitHuba cache GHA w zakresie `cache-scope` (dwa obrazy z jednego repo nie nadpisują sobie cache); na self-hosted lokalny BuildKit demona. Poświadczenia GHCR na self-hosted tylko w `DOCKER_CONFIG` joba.
- **Artefakt digestu:** `image-digest-<obraz>-sha256-<hex>` z plikiem `image-digest.txt` (`<image>@sha256:<hex>`), retencja 90 dni.
- **Retencja GHCR (`prune-keep`, `0` = wyłączona):** po pushu zostaje N najnowszych wersji z tagiem, właśnie zbudowany digest i każde wydanie (`X.Y.Z`); starsze wersje z tagiem i bez tagu starsze niż 24 h są usuwane. N musi pokryć buildy od ostatniego wdrożenia. Pakiety publiczne są pomijane. Błąd API (np. 403 bez roli *Admin* w *Package settings → Manage Actions access*) to tylko ostrzeżenie.

## `version.yml`

Wejścia: `version-file`, `version-pattern` (regex Pythona z jedną grupą, tryb wieloliniowy), `images` (`<image>@sha256:<hex>` oddzielone spacją lub nową linią), `trusted`, `runs-on`. Wyniki: `version`, `tag`, `released`. Job działa tylko na pushu (na PR nie zajmuje runnera); wywołujący potrzebuje `concurrency` na gałąź.

- Wersja ma postać `X.Y.Z`. Brak taga `vX.Y.Z` → przy `trusted == 'true'` na pushu na gałąź domyślną dopina `:X.Y.Z` do każdego digestu (`imagetools create`), potem zakłada tag adnotowany przez API; bez zaufania tylko uwaga.
- Tag na tym commicie → nic. Tag na innym commicie → nic, jeśli to przodek, a ten commit nie zmienił wersji; inaczej błąd („podbij wersję”).
- `images` z samymi `<image>@` (build pominięty przez `paths`) → nic do wydania; część obrazów bez digestu → błąd.

## `actions/route`

```yaml
      - id: route
        uses: klima-kar/platform-ci/actions/route@main
      - if: steps.route.outputs.trusted == 'true'
        run: ./publish.sh
```

Wejście `owner` (domyślnie `karpiq24`); wyniki `trusted` (`'true'`/`'false'`) i `why`. Job potrzebuje `pull-requests: read`. Zaufany jest tylko przebieg na gałęzi domyślnej (pełny ref) i tylko gdy: uruchomił go właściciel, albo to push scalenia PR do gałęzi domyślnej (merge commit = ten SHA, a głowa PR ≠ ten SHA — PR „scalony” bezpośrednim pushem swojej głowy się nie liczy). GitHub łączy commit z PR z opóźnieniem: trzy próby co 10 s; trzy błędy API = błąd kroku. Ponowne uruchomienie przez kogoś innego niż właściciel lub pierwotny autor nie jest zaufane.

## `actions/guards`

```yaml
      - uses: actions/checkout@<sha>
        with:
          fetch-depth: 2
          persist-credentials: false
      - uses: klima-kar/platform-ci/actions/guards@main
```

Jeden krok; `test.yml` woła go sam. Tylko na `pull_request` — na innych zdarzeniach jedna uwaga i sukces. Zasada **„kto dotyka, ten naprawia”**: ocenia tylko pliki zmienione w PR (różnica względem `HEAD^1` checkoutu scalenia PR od GitHuba, więc ruch gałęzi bazowej się nie liczy), reszta to uwagi. Zaostrzona reguła nie czerwieni gałęzi głównej. Skrypty pochodzą z `platform-ci`, nie z PR, więc PR nie zmienia kodu kontroli; konfigurację i pliki bazowe kontrole czytają z PR — ich zmianę zgłasza gate files, a ocenia recenzent. Runner potrzebuje bash, git i Pythona 3.9+.

**Checkout:** minimum `fetch-depth: 2` na domyślnym checkoucie scalenia PR (także z `filter: blob:none`). Inny checkout (np. głowa PR) potrzebuje `fetch-depth: 0`. Przy `blob:none` bez poświadczeń lista `.github/gate-files` zmieniona w PR nie jest czytelna z bazy — wtedy ostrzeżenie i tylko wzorce domyślne.

Wejścia `agents-mode`, `comments-mode`, `docs-mode`: `enforce` (domyślnie), `observe` (problem = ostrzeżenie), `off`; dla komentarzy także `auto` (`observe` w repo z `.comment-baseline.json` lub `.github/comment-policy.json`, inaczej pominięte). Każda kontrola najpierw przechodzi test czułości (`--self-test`); raportowane są wszystkie cztery wyniki, także po błędzie wcześniejszej.

| Kontrola | Co sprawdza | Wynik |
|---|---|---|
| agents ([`agents_check.py`](actions/guards/agents_check.py)) | `AGENTS.md`/`CLAUDE.md` ≤ 10 000 B, `name` i `description` skilla ≤ 200 znaków, układ plików agentów (`AGENTS.md` zamiast `CLAUDE.md`) | błąd dla plików zmienionych w PR |
| gate files ([`gate_files.py`](actions/guards/gate_files.py)) | PR zmienia pliki własnej bramki: pliki bazowe zapadek, wyjątki, hooki, `REVIEW.md`, komenda weryfikacji, workflowy, konfiguracja kontroli i lista repo `.github/gate-files` (czytana z bazy) | ostrzeżenie i sekcja podsumowania; nigdy nie blokuje |
| comments ([`check_comments.py`](actions/guards/check_comments.py)) | komentarze to tylko dyrektywy narzędzi, licencje, `TODO(#N)`, `WHY: <powód>` (z liniami kontynuacji) i JSDoc na `export` w `jsdoc_export_dirs`; stare zamrożone w `.comment-baseline.json` | błąd dla nowych komentarzy w zmienionych plikach |
| docs budget ([`docs_check.py`](actions/guards/docs_check.py)) | `.md` ≤ 15 000 B (większe w `.docs-baseline.json` mogą tylko maleć; nieaktualny wpis to błąd); nowe pliki o nazwach roboczych (`SPEC.md`, `TODO.md`, `PLAN.md`, `*_REPORT.md`, `STATE.md`, `deploy/*.md` …) odrzucone — plany i stan do Issues | rozmiar dla zmienionych, nazwa dla dodanych |

- **Języki komentarzy:** Python, JS/TS (`.js/.mjs/.cjs/.ts/.tsx/.jsx`), HTML (też Django/Jinja, `<script>`, `<style>`), Astro, shell, YAML (bloki `run:` jak shell, `script:` `actions/github-script` jak JS; w YAML wolno `# vX.Y.Z` za pinem SHA), CSS/SCSS/Less/Sass, PHP, Perl, `Dockerfile*`, `.htaccess`, skrypty z shebangiem. Dyrektywy tylko we własnym języku (`noqa`, `shellcheck`, `hadolint` …) plus wspólne (licencje, `i18n-pl`, `gitleaks:allow`). Pusty komentarz i samo `WHY:` to błąd.
- **Konfiguracja (opcjonalna, pliki bramki):** `.github/comment-policy.json` — `enabled`, `include`/`exclude`, `jsdoc_export_dirs`, `extra_directives`, `baseline_file`. `.github/docs-budget.json` — `max_bytes`, `exclude`/`extra_exclude`, `forbidden_patterns`/`extra_forbidden_patterns`, `allow_names`, `baseline_file`.
- **Pliki bazowe:** `check_comments.py . --init` i `docs_check.py . --init` zamrażają stan; `--prune` tylko usuwa lub obniża wpisy; `check_comments.py . --move OLD NEW` przy zmianie nazwy pliku. Commit pliku bazowego to zmiana bramki — opisz ją w PR.

### Lokalnie (te same kontrole bez CI)

```sh
git clone https://github.com/klima-kar/platform-ci ~/platform-ci
~/platform-ci/actions/guards/guards . --base origin/main
```

`guards [REPO_DIR] [--base REF] [--agents-mode M] [--comments-mode M] [--docs-mode M] [--github]` — wymaga bash, git i Pythona 3.9+. Bez `--base`: agents tylko raport, komentarze i budżet `.md` dla całego drzewa, gate files pominięte. Kod wyjścia: 0 = wszystko przeszło, 1 = któraś kontrola nie przeszła, 2 = błąd użycia.

## Własne CI i zmiany

[`platform.yml`](.github/workflows/platform.yml) (PR i push na `main`, `ubuntu-latest`): testy (`python3 -m unittest discover -s tests` — syntetyczne repo, bez sieci), strażnicy z gałęzi bazowej (PR nie ocenia sam siebie) i z bieżącego commita, `actionlint`, `zizmor`. Zmiany przez PR z zielonym CI; zmiana wejść, wyjść lub uprawnień wymaga poprawki wywołujących w tym samym cyklu.
