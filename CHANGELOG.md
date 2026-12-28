# Changelog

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
