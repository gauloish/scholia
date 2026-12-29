# Changelog

## [0.16.2](https://github.com/gauloish/scholia/compare/scholia-v0.16.1...scholia-v0.16.2) (2026-12-29)


### Bug Fixes

* **docker:** add selinux shared relabel flag to frontend volume ([8d114a0](https://github.com/gauloish/scholia/commit/8d114a09203eec694aaf470279a8020065a23ad6))
* **docker:** add selinux shared relabel flag to frontend volume ([#38](https://github.com/gauloish/scholia/issues/38)) ([d3bce24](https://github.com/gauloish/scholia/commit/d3bce24031b5cf2b605c1aff0d9487ff56f81d83))

## [0.16.1](https://github.com/gauloish/scholia/compare/scholia-v0.16.0...scholia-v0.16.1) (2026-12-28)


### Bug Fixes

* **docker:** enable auto-migrations, fix qdrant auth and trim context ([61892c9](https://github.com/gauloish/scholia/commit/61892c96c0106c68d6072c07d0866fc42602b9e5))

## [0.16.0](https://github.com/gauloish/scholia/compare/scholia-v0.15.0...scholia-v0.16.0) (2026-12-28)


### Features

* **analytics:** add topic analytics, costs panel and traces modal ([0bd5099](https://github.com/gauloish/scholia/commit/0bd5099c794da47a1435fa82627c8bf123f54565))
* **frontend:** build topic analytics dashboard, llm cost panel and job traces viewer ([#33](https://github.com/gauloish/scholia/issues/33)) ([d7f50ea](https://github.com/gauloish/scholia/commit/d7f50ea774f254ecd5b747b9e5d664c754f22f4a))
* **frontend:** wire analytics and costs routes with vitest rtl tests ([6ca713a](https://github.com/gauloish/scholia/commit/6ca713a1d924f011c4ce5162430bd78b80e6bbd4))

## [0.15.0](https://github.com/gauloish/scholia/compare/scholia-v0.14.0...scholia-v0.15.0) (2026-12-28)


### Features

* **frontend:** build simulation configurator, player and scholia review screens ([#31](https://github.com/gauloish/scholia/issues/31)) ([9fc5424](https://github.com/gauloish/scholia/commit/9fc5424703f4fedbc1320bcdc7e494e84a154ed4))
* **simulations:** add configurator, player and review components ([ee94cd5](https://github.com/gauloish/scholia/commit/ee94cd51b7ba679b9002d047ff16ad03af15abc4))
* **simulations:** wire simulation routes and add vitest rtl suite ([ad848c3](https://github.com/gauloish/scholia/commit/ad848c3706783d655f497d33d15c9b38eb746761))

## [0.14.0](https://github.com/gauloish/scholia/compare/scholia-v0.13.0...scholia-v0.14.0) (2026-12-28)


### Features

* **documents:** add documents hub, multipart upload and chunks modal ([497ad57](https://github.com/gauloish/scholia/commit/497ad579b90002a3e25d281e7bee547bc9ffdd6d))
* **frontend:** build syllabus tree editor, documents hub and past questions curation ui ([#29](https://github.com/gauloish/scholia/issues/29)) ([1bbc86a](https://github.com/gauloish/scholia/commit/1bbc86ab41a4fa6291612987f990607ddd1f8d46))
* **past-questions:** add curation ui, wire routes and pr-15 tests ([4567440](https://github.com/gauloish/scholia/commit/45674406130b420180bc897fa15e235ad932b01b))
* **syllabus:** add syllabus tree utilities and topic editor components ([0ee5585](https://github.com/gauloish/scholia/commit/0ee558524e9bb4165ebbb4547bbfbeddd96e768d))

## [0.13.0](https://github.com/gauloish/scholia/compare/scholia-v0.12.0...scholia-v0.13.0) (2026-12-28)


### Features

* **frontend:** add markdown-katex renderer, sse client and job drawer ([5c49706](https://github.com/gauloish/scholia/commit/5c4970618239d0151076a64bd38a8f9675e522e4))
* **frontend:** build app shell, routing, and exams dashboard pages ([94f7f2e](https://github.com/gauloish/scholia/commit/94f7f2e6f9ef7c17e8c8b630426771b7c214193d))
* **frontend:** build app shell, shared markdown-katex renderer, sse job drawer and exams dashboard ([#27](https://github.com/gauloish/scholia/issues/27)) ([025d887](https://github.com/gauloish/scholia/commit/025d8877578408ae836727d859e7831534d9b449))

## [0.12.0](https://github.com/gauloish/scholia/compare/scholia-v0.11.0...scholia-v0.12.0) (2026-12-28)


### Features

* **analytics:** implement syllabus topic performance rollup and llm usage analytics api ([#25](https://github.com/gauloish/scholia/issues/25)) ([04c4fef](https://github.com/gauloish/scholia/commit/04c4feff5cf4bf50de64a029c91226f82b4dbfba))
* **analytics:** implement topic performance rollup and llm usage api ([d8a241d](https://github.com/gauloish/scholia/commit/d8a241d476ba98cfbbf7e1064e739564f93e4ec8))

## [0.11.0](https://github.com/gauloish/scholia/compare/scholia-v0.10.0...scholia-v0.11.0) (2026-12-28)


### Features

* **simulations:** implement scoring engine, lifecycle api, and worker ([41abbff](https://github.com/gauloish/scholia/commit/41abbff0c59f2e1b82f61305cf723406463ef359))
* **simulations:** implement simulation lifecycle, scoring engine and scholia projection api ([#23](https://github.com/gauloish/scholia/issues/23)) ([bb13296](https://github.com/gauloish/scholia/commit/bb132968bb725a87aecdfb8a16474d33e4250fa5))

## [0.10.0](https://github.com/gauloish/scholia/compare/scholia-v0.9.0...scholia-v0.10.0) (2026-12-28)


### Features

* **agents:** implement question generator and critic with v1 prompts ([996c62b](https://github.com/gauloish/scholia/commit/996c62bbdfa9f92264a53724b8319974ec27dc6b))
* **agents:** implement question generator, critic workflow and programmatic validator ([#21](https://github.com/gauloish/scholia/issues/21)) ([ca0c60c](https://github.com/gauloish/scholia/commit/ca0c60ca5d864201f855a81af3baccd4c9d0e943))
* **workflows:** add programmatic validator and generation workflow ([6dbf960](https://github.com/gauloish/scholia/commit/6dbf960c5e731f035d6305e4c706b663d06398e9))

## [0.9.0](https://github.com/gauloish/scholia/compare/scholia-v0.8.0...scholia-v0.9.0) (2026-12-28)


### Features

* **ai:** implement v1 prompts and syllabus/past-question extractors ([c81975a](https://github.com/gauloish/scholia/commit/c81975a79bdccdd7615276687f50817500e631de))
* **ingestion:** add chunker, answer key parser and exam segmenter ([0d2fd4e](https://github.com/gauloish/scholia/commit/0d2fd4e13b318bf6b3d3411105037a722a81866e))
* **ingestion:** implement ingestion pipelines and past-questions api ([453bead](https://github.com/gauloish/scholia/commit/453bead8797083d48e7f176ab3fed301945a5e47))
* **ingestion:** implement syllabus, bibliography and past-exam ingestion pipelines ([#19](https://github.com/gauloish/scholia/issues/19)) ([cf0cb13](https://github.com/gauloish/scholia/commit/cf0cb133b8e48a0ca11d7e8cb3da296b54ebb15a))

## [0.8.0](https://github.com/gauloish/scholia/compare/scholia-v0.7.0...scholia-v0.8.0) (2026-12-28)


### Features

* **ingestion:** implement hybrid pdf parser with triage and selective vlm fallback ([#17](https://github.com/gauloish/scholia/issues/17)) ([351d060](https://github.com/gauloish/scholia/commit/351d0601df4df9b2bb8625eede69f5c2abdef412))
* **ingestion:** implement hybrid pdf parser, triage and vlm fallback ([54bccaf](https://github.com/gauloish/scholia/commit/54bccafba0540c8aacf5e84be2cc7d7c6f2cadb4))

## [0.7.0](https://github.com/gauloish/scholia/compare/scholia-v0.6.0...scholia-v0.7.0) (2026-12-28)


### Features

* **rag:** implement embeddings service, bm25 sparse encoder and qdrant hybrid store ([#15](https://github.com/gauloish/scholia/issues/15)) ([7c9d5cb](https://github.com/gauloish/scholia/commit/7c9d5cbc6e44b42701652619d64fe32171fa55b8))
* **rag:** implement embeddings, bm25 encoder and qdrant hybrid store ([161d54a](https://github.com/gauloish/scholia/commit/161d54adc6293ac6171cfd6f0b68b6f3098b3a54))
* **system:** wire embedding guard, reindex endpoint and vector purges ([155a882](https://github.com/gauloish/scholia/commit/155a882deaaf0f99cb84b6e8b5a24cd55b9ec61c))

## [0.6.0](https://github.com/gauloish/scholia/compare/scholia-v0.5.0...scholia-v0.6.0) (2026-12-28)


### Features

* **ai:** implement litellm gateway, cost governance, response cache and traces ([#13](https://github.com/gauloish/scholia/issues/13)) ([50eccc9](https://github.com/gauloish/scholia/commit/50eccc973344a1d50ab7a20731550b32b25dba87))
* **ai:** implement LLMGateway, budget guardrails, cache, and traces ([dbf68f7](https://github.com/gauloish/scholia/commit/dbf68f708719fc44019e45b0e16200ff351e41ae))

## [0.5.0](https://github.com/gauloish/scholia/compare/scholia-v0.4.0...scholia-v0.5.0) (2026-12-28)


### Features

* **documents:** add upload validation, 2-level dedup repo, and blob GC ([6948608](https://github.com/gauloish/scholia/commit/69486085da3e11870bf7cc6201546c27f2a49f28))
* **documents:** implement multipart upload, two-level sha256 deduplication and document lifecycle ([#10](https://github.com/gauloish/scholia/issues/10)) ([42bbaf0](https://github.com/gauloish/scholia/commit/42bbaf0ff579e67da99945dc3b69b15d2b3065d7))
* **documents:** wire documents API, exam cascade blob GC, and tests ([b21c3fc](https://github.com/gauloish/scholia/commit/b21c3fc573e40839268a7b9aacb2bdf53fafa9f4))

## [0.4.0](https://github.com/gauloish/scholia/compare/scholia-v0.3.0...scholia-v0.4.0) (2026-12-28)


### Features

* **exams:** implement exams crud and hierarchical syllabus tree api ([#8](https://github.com/gauloish/scholia/issues/8)) ([ef97dae](https://github.com/gauloish/scholia/commit/ef97dae76e0ea38948c6d2f97b59e1c0517b0666))
* **exams:** implement owner-scoped exams CRUD and coverage summaries ([1fac33e](https://github.com/gauloish/scholia/commit/1fac33e17e7e7becec40e5cc86dfa33a02df0223))
* **syllabus:** add hierarchical syllabus tree API, reorder, and tests ([808b982](https://github.com/gauloish/scholia/commit/808b98270f2bddcde1e803d53365cfc798a9f811))

## [0.3.0](https://github.com/gauloish/scholia/compare/scholia-v0.2.0...scholia-v0.3.0) (2026-12-28)


### Features

* **jobs:** add REST/SSE jobs router, lifespan broker, and test suite ([d658de2](https://github.com/gauloish/scholia/commit/d658de2c288273019c137f3e52293a952f3c542d))
* **jobs:** implement postgres skip-locked worker, job api and listen-notify sse ([#6](https://github.com/gauloish/scholia/issues/6)) ([e5f098b](https://github.com/gauloish/scholia/commit/e5f098b80b4d71c93cb6fd35897badb82bff80ca))
* **jobs:** implement SKIP LOCKED worker, repository, and event broker ([52066a3](https://github.com/gauloish/scholia/commit/52066a3977e4901203a4eaddfe003d1db7ab7d64))


### Bug Fixes

* **logging:** keep intercepted stdlib loggers enabled across Alembic ([1e4467d](https://github.com/gauloish/scholia/commit/1e4467d52680cbf04c9a52ee088a3decfca9e7b6))

## [0.2.0](https://github.com/gauloish/scholia/compare/scholia-v0.1.0...scholia-v0.2.0) (2026-12-28)


### Features

* **db:** add Alembic setup, baseline schema migration and DB trigger ([23d3ed2](https://github.com/gauloish/scholia/commit/23d3ed28a792f06aa963a463678616e74c87799d))
* **db:** add async postgres session, alembic baseline and storage ([#3](https://github.com/gauloish/scholia/issues/3)) ([3c25c5d](https://github.com/gauloish/scholia/commit/3c25c5dfd76a3dff598384fe9ccf144758f139d3))
* **db:** add async session factory and SQLAlchemy 2.0 ORM models ([5461cc1](https://github.com/gauloish/scholia/commit/5461cc19e8601cbe01aeb0a3487b1f31b750686c))
* **storage:** add StorageService protocol, CAS local store and tests ([36087b5](https://github.com/gauloish/scholia/commit/36087b5bfc2d7d6a63f5d9e1e2e3dac551ea4c5c))


### Bug Fixes

* **openapi:** normalize integral floats for JS JSON parity ([dbf086c](https://github.com/gauloish/scholia/commit/dbf086cae4cbde9edce0a11209f509edd5d6d31a))
* **repo:** anchor root data and storage patterns in .gitignore ([e136f33](https://github.com/gauloish/scholia/commit/e136f33427b3e5aa3c88def3756b39355faf17cc))
* **tests:** capture entity UUIDs before async session rollback ([b5a3322](https://github.com/gauloish/scholia/commit/b5a3322137bacbcc11452313167c96ad84f6ab08))
* **tests:** expire session cache before checking ON DELETE SET NULL ([27a3b63](https://github.com/gauloish/scholia/commit/27a3b634add3a6f09dfc554f106db5cac29a3b70))
