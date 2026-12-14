# React Compiler Runtime license provenance

The `react-compiler-runtime@1.0.0` npm package includes only `dist` and `src`, omitting a separate LICENSE file. Its `src/index.ts` header explicitly refers to the MIT License at the source tree root. Never fabricate license text from a package.json SPDX identifier alone.

- Exact-version metadata: https://registry.npmjs.org/react-compiler-runtime/1.0.0
- Metadata field `gitHead`: `5c15c1cd3442f28044217703b5625f98c40042ee`
- Upstream path:`facebook/react` in `compiler/packages/react-compiler-runtime`
- Full license text at the release commit: https://raw.githubusercontent.com/facebook/react/5c15c1cd3442f28044217703b5625f98c40042ee/LICENSE
- Local original:`react-compiler-runtime-1.0.0.LICENSE`, preserving the Meta copyright and all MIT terms.

The workbench preparation tool uses this trusted original only when that exact package and version lack an in-package license, and includes it in the release third-party-licenses.txt asset. A version change or missing text for any other dependency still fails preparation; the text is never silently reused and does not change the project MIT license boundary for third-party code. Runtime never visits these upstream URLs or downloads licenses.
