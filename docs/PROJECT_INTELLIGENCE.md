# Project Intelligence

`Platform.scan()`, `praxismesh map scan` and workbench consume the same structured map. Deterministic extraction calls no models/project code; missing/stale maps do not gate ordinary tasks.

## Usage

```bash
python -m praxismesh map scan WSP_ID
python -m praxismesh map show WSP_ID --markdown
```

Python uses stdlib AST; Core has no third-party dependencies. Optional JS/JSX, TS/TSX, MJS/CJS and MTS/CTS extraction uses Tree-sitter:

```bash
python -m pip install -e '.[intelligence]'
python -m praxismesh map scan WSP_ID
```

Reproducible versions: `tree-sitter==0.26.1`, `tree-sitter-javascript==0.25.0`, `tree-sitter-typescript==0.23.2`. Missing/incompatible/unloadable dependencies retain files in Physical Map with `analysis.status=unsupported` and reasons in `semantic.parser_capabilities`, never fabricated empty-AST success.

Grammar dependencies load only from current-interpreter system/user installation locations, not scanned-project CWD, `tree_sitter.py` or forged local dist-info. Operators choose dependency installation; scanning never downloads, installs or calls models automatically.

## Three layers of one map

- **Physical**: stable file/region IDs, relative paths, directories, languages and incremental versions. IDs do not depend on time, traversal order, leading comments or absolute project location. Cross-Workspace consumption still needs `workspace_id` scope.
- **Semantic**: Python AST and, when installed, JS/TS functions/classes/methods/named arrows/interfaces/types/enums/namespaces/literal dependencies. Fake declarations in strings/comments are not symbols. Explicit existing `semantic_service` owns model-local summaries/global regions; static parsing is neither model understanding nor runtime verification.
- **Operational**: entry points, configured test methods, package dependencies and Git observations. Parsers execute no source, package scripts, builds, tests or entry points.

Markdown derives from the same map. Existing model understanding shows actual state, module responsibilities and global functional regions, labeled unverified model inference; missing understanding stays unknown, never runtime success.

JS/TS dependencies support static import/re-export, literal `require()` and dynamic `import()`. Relative references map to observed files with extension/index candidates and NodeNext `.js→.ts/.tsx`, `.mjs→.mts`, `.cjs→.cts`. Multiple matches remain `ambiguous`; single matches remain `candidate`, all `runtime_verified=false`. No guessed TypeScript paths, bundler aliases, package resolution, conditional exports, concatenated paths or cross-root references. Complex escaped literals remain unresolved.

## Incremental behavior and failures

Fingerprints invalidate indexes, not prove security/review/task success. Cache reuse requires matching source, extraction budget and `parser_revision`. Parser installation, grammar/algorithm changes or reduced symbol budgets reextract even unchanged source. File `incremental.unchanged` describes content, not unchanged parser versions.

`Limits` bounds per-file/total bytes, file count, depth and symbol/import counts. Tree-sitter also uses a soft 0.5-second/file budget and 128000 visited-node cap, stopping through native progress callbacks/traversal checks, not real-time guarantees. Insufficient budgets return partial; syntax errors, invalid UTF-8 and timeouts never count as complete extraction.

Pinned Tree-sitter avoids a known native-crash progress-callback defect. Removing callbacks would lose timeout bounds. The implementation uses verified `(byte_offset, has_error)` callback signature and rejects unverified runtime versions. See [official issue/reproducer](https://github.com/tree-sitter/py-tree-sitter/issues/511) and [0.26.1 release](https://github.com/tree-sitter/py-tree-sitter/releases/tag/v0.26.1).

Latest partial maps may display, without declaring unobserved old files deleted; SDK separately retains last-complete baselines. Paths reject secret names, symlinks, FIFOs and nonregular files. Filename filtering is no secret-content audit; users still control summaries/snippets explicitly sent to models.

Incremental, periodic and manual full static scans preserve valid model understanding. Original analysis budgets compare region versions/request projections, retaining unchanged local summaries, actual Task/Run references and original budgets. Changed/deleted/unobserved regions invalidate understanding and affected global regions. Static scans call no models and reread/store no explicit source snippets. Later explicit analysis reuses valid latest-map cache; `refresh=True` explicitly reanalyzes. Last-complete baselines remain deterministic-only; inference stays `runtime_verified=false`.

## Verification

```bash
# With intelligence extra: actual official grammars, not mock AST.
python -m pytest tests/test_intelligence_parsers.py tests/test_intelligence.py -o addopts= -q

# Core still runs: missing grammar cases explicitly skip, not pass native parsing.
python -m pytest tests/test_intelligence.py -o addopts= -q

# Synthetic Runtime verifies semantic → static rescan → explicit analysis cache/invalidation, without models.
python -m pytest tests/test_map_semantic_cache.py tests/test_intelligence_service.py -o addopts= -q
```

Tests cover public `analyze()` through actual files, symbols, file/region dependencies, incremental caches, dependency invalidation, syntax errors, sensitive paths and source nonexecution. No actual models or claims of Sub/Super cost/completion-rate benefits.

## Research and choices

- [Aider RepoMap](https://github.com/Aider-AI/aider/blob/main/aider/repomap.py): symbol/path projection reference, without copied implementation/full project packaging.
- [Repomix](https://github.com/yamadashy/repomix): bounded project aggregation reference, not default transfer of all content to models.
- [Serena](https://github.com/oraios/serena): semantic navigation reference, without copied GPL application code or required language servers.
- [py-tree-sitter](https://github.com/tree-sitter/py-tree-sitter), [JavaScript grammar](https://github.com/tree-sitter/tree-sitter-javascript), [TypeScript grammar](https://github.com/tree-sitter/tree-sitter-typescript): use official MIT dependencies/public APIs directly, without vendored parser source.
